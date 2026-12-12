"""CSV import (version 3.1): register records, users and SOP drafts.

Every import is a two-step, all-or-nothing process: 1) upload -> the whole file is checked and a preview with row-by-row
results is shown; 2) confirm -> the file is checked again on the server and saved only if every row is valid.
Imported SOPs are always Drafts (they still go through review and approval). Checklist, verification, audit, NCR and CAPA
history is deliberately not importable, because the server stamps who did what and when.
"""
import csv
import io
import json
import re
import secrets
from datetime import datetime

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

import m_registers as R
from core import ROLES, audit, can, get_db, is_privileged, next_sop_no, notify, now_ist, sync_user_acks

bp = Blueprint("csvi", __name__)

MAX_BYTES = 1_000_000
MAX_ROWS = 500
PW_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%y", "%d/%m/%y")

USER_COLS = [("Employee code", "emp_code", True), ("Full name", "full_name", True), ("Role", "role", True),
             ("Department", "department", False), ("Designation", "designation", False), ("Phone", "phone", False),
             ("Email", "email", False), ("Language", "lang", False)]
ROLE_ALIASES = {"employee": "employee", "supervisor": "supervisor", "dept_head": "dept_head", "department head": "dept_head",
                "dept head": "dept_head", "qms_manager": "qms_manager", "qms manager": "qms_manager",
                "management": "management"}

SOP_COLS = [("Department", "department", True), ("SOP title", "title", True), ("Process name", "process_name", False),
            ("Purpose", "purpose", False), ("Scope", "scope", False), ("Responsibility", "responsibility", False),
            ("Tools and materials", "tools_materials", False), ("Quality checkpoints", "quality_checkpoints", False),
            ("Safety precautions", "safety_precautions", False), ("Expected output", "expected_output", False),
            ("Common mistakes", "common_mistakes", False), ("Verification checklist", "verification_checklist", False),
            ("Steps", "steps", False), ("Critical step numbers", "critical", False), ("Photo step numbers", "photo", False)]


def _norm(s):
    return re.sub(r"\s+", " ", (s or "").replace("*", "").strip().lower())


# ------------------------------------------------------------------ reading the file

def parse_text(text):
    sample = text[:4000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO(text), dialect))
    rows = [(i + 1, r) for i, r in enumerate(rows) if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("The file has no data rows. The first row must be the column headings.")
    if len(rows) - 1 > MAX_ROWS:
        raise ValueError("Too many rows (limit 500 per file). Split it into smaller files.")
    return [c.strip() for c in rows[0][1]], rows[1:]


def map_columns(header, spec):
    """spec: list of (label, key, required). Returns (index-by-key, [errors])."""
    lookup = {}
    for label, key, _req in spec:
        lookup[_norm(label)] = key
        lookup[_norm(key)] = key
    idx, errs = {}, []
    for i, h in enumerate(header):
        k = lookup.get(_norm(h))
        if k is None:
            if h:
                errs.append(f"Unknown column heading '{h}'. Use the headings from the template.")
        elif k in idx:
            errs.append(f"Column '{h}' appears twice.")
        else:
            idx[k] = i
    for label, key, req in spec:
        if req and key not in idx:
            errs.append(f"The column '{label}' is missing.")
    return idx, errs


def cell(row, idx, key):
    i = idx.get(key)
    return row[i].strip() if i is not None and i < len(row) else ""


def to_iso_date(v):
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return v


def find_dept(db, v):
    v = _norm(v)
    for d in db.execute("SELECT * FROM departments WHERE is_active=1"):
        if v in (_norm(d["name"]), _norm(d["name_mr"]), _norm(d["code"])):
            return d
    return None


def find_user(db, v):
    n = _norm(v)
    for u in db.execute("SELECT * FROM users WHERE is_active=1"):
        if n in (_norm(u["emp_code"]), _norm(u["full_name"])):
            return u
    return None


# ------------------------------------------------------------------ what each kind may do

def _kind(kind):
    """-> (title, allowed?, cfg or None)."""
    if kind == "users":
        return "Users", can("manage_users"), None
    if kind == "sops":
        return "SOP drafts", can("create_sop"), None
    cfg = R.REGISTERS.get(kind)
    if not cfg:
        abort(404)
    return cfg["title"], R.can_view(cfg) and R.can_edit(cfg), cfg


def _reg_columns(cfg):
    cols = [(f["label"], f["key"], f["req"]) for f in cfg["fields"] if f["type"] != "computed"]
    return cols + [("Status", "status", False)]


def _columns(kind, cfg):
    if kind == "users":
        return USER_COLS
    if kind == "sops":
        return SOP_COLS
    return _reg_columns(cfg)


# ------------------------------------------------------------------ validators (return rows report, ready-to-save items)

def check_register(db, reg, cfg, header, rows):
    spec = _reg_columns(cfg)
    idx, errs = map_columns(header, spec)
    report, items = [], []
    if errs:
        return [], [], errs
    existing = {r["data"] for r in db.execute("SELECT data FROM reg_records WHERE reg=?", (reg,))}
    seen = set()
    ftypes = {f["key"]: f for f in cfg["fields"]}
    for line, row in rows:
        form = {}
        msg = None
        for _label, key, _req in spec:
            v = cell(row, idx, key)
            if not v:
                continue
            f = ftypes.get(key)
            if key == "status":
                match = next((s for s in cfg["statuses"] if _norm(s) == _norm(v)), None)
                if not match:
                    msg = f"Status must be one of: {', '.join(cfg['statuses'])}."
                    break
                v = match
            elif f["type"] == "date":
                v = to_iso_date(v)
            elif f["type"] == "num":
                try:
                    fv = float(v.replace(",", ""))
                    v = str(int(fv)) if fv == int(fv) else v
                except ValueError:
                    pass
            elif f["type"] == "select":
                v = next((o for o in f["opts"] if _norm(o) == _norm(v)), v)
            elif f["type"] == "dept":
                d = find_dept(db, v)
                if not d:
                    msg = f"'{f['label']}': department '{v}' not found (use its name or short code)."
                    break
                v = str(d["id"])
            elif f["type"] == "user":
                u = find_user(db, v)
                if not u:
                    msg = f"'{f['label']}': person '{v}' not found (use the employee code or full name)."
                    break
                v = str(u["id"])
            form[key] = v
        status = None
        if not msg:
            data, status, msg = R.parse_form(db, reg, cfg, form=form)
        if not msg and cfg["scoped"] and not is_privileged(g.user) and g.user["role"] not in R.TOP:
            d = R._flags(cfg, data)["dept"]
            if d is not None and d != g.user["department_id"]:
                msg = "You can only import records for your own department."
        if not msg:
            blob = json.dumps(data)
            if blob in existing or (reg, blob) in seen:
                msg = "This record already exists (identical to another record)."
            seen.add((reg, blob))
        title = form.get(cfg["fields"][0]["key"]) or "-"
        report.append((line, title, msg))
        if not msg:
            items.append((data, status))
    return report, items, []


def check_users(db, header, rows):
    idx, errs = map_columns(header, USER_COLS)
    if errs:
        return [], [], errs
    report, items, codes = [], [], set()
    for line, row in rows:
        v = {k: cell(row, idx, k) for _l, k, _r in USER_COLS}
        v["emp_code"] = v["emp_code"].upper()
        msg = None
        role = ROLE_ALIASES.get(_norm(v["role"]))
        dept = find_dept(db, v["department"]) if v["department"] else None
        if not v["emp_code"] or not v["emp_code"].replace("-", "").replace("_", "").isalnum():
            msg = "Employee code is required (letters, digits, - or _)."
        elif v["emp_code"] in codes or db.execute("SELECT 1 FROM users WHERE UPPER(emp_code)=?", (v["emp_code"],)).fetchone():
            msg = "This employee code is already used."
        elif not v["full_name"]:
            msg = "Full name is required."
        elif _norm(v["role"]) in ("super_admin", "super admin"):
            msg = "Super Admin users must be created on the Users screen, not by CSV."
        elif not role:
            msg = "Role must be one of: Employee, Supervisor, Department Head, QMS Manager, Management."
        elif v["department"] and not dept:
            msg = f"Department '{v['department']}' not found (use its name or short code)."
        elif role in ("dept_head", "supervisor", "employee") and not dept:
            msg = "This role needs a department."
        elif v["lang"] and _norm(v["lang"]) not in ("en", "mr", "english", "marathi"):
            msg = "Language must be English or Marathi (or en / mr)."
        codes.add(v["emp_code"])
        report.append((line, f"{v['emp_code']} {v['full_name']}", msg))
        if not msg:
            v["role"] = role
            v["department_id"] = dept["id"] if dept else None
            v["lang"] = "mr" if _norm(v["lang"]) in ("mr", "marathi") else "en"
            items.append(v)
    return report, items, []


def _step_numbers(v, n_steps):
    out = set()
    for part in re.split(r"[,\s;]+", v):
        if not part:
            continue
        if not part.isdigit() or not 1 <= int(part) <= n_steps:
            raise ValueError(part)
        out.add(int(part))
    return out


def check_sops(db, header, rows):
    idx, errs = map_columns(header, SOP_COLS)
    if errs:
        return [], [], errs
    report, items, titles = [], [], set()
    for line, row in rows:
        v = {k: cell(row, idx, k) for _l, k, _r in SOP_COLS}
        msg = None
        dept = find_dept(db, v["department"]) if v["department"] else None
        raw_steps = [re.sub(r"^\s*\d+\s*[.)]\s*", "", s).strip() for s in re.split(r"\r?\n|\|", v["steps"])]
        steps = [s for s in raw_steps if s]
        crit = photo = set()
        try:
            crit = _step_numbers(v["critical"], len(steps))
            photo = _step_numbers(v["photo"], len(steps))
        except ValueError as e:
            msg = f"Step number '{e.args[0]}' is not between 1 and the number of steps ({len(steps)})."
        if not msg:
            if not v["title"]:
                msg = "SOP title is required."
            elif not dept:
                msg = f"Department '{v['department']}' not found (use its name or short code)."
            elif g.user["role"] != "super_admin" and dept["id"] != g.user["department_id"]:
                msg = "You can only import SOPs for your own department."
            elif (dept["id"], _norm(v["title"])) in titles or db.execute(
                    "SELECT 1 FROM sop_revisions r JOIN sops s ON s.id=r.sop_id WHERE s.department_id=? AND LOWER(r.title)=? ",
                    (dept["id"], _norm(v["title"]))).fetchone():
                msg = "An SOP with this title already exists in this department."
        if not msg:
            titles.add((dept["id"], _norm(v["title"])))
        report.append((line, v["title"] or "-", msg))
        if not msg:
            v["dept"] = dept
            v["steps"] = [(t, 1 if i in crit else 0, 1 if i in photo else 0) for i, t in enumerate(steps, 1)]
            items.append(v)
    return report, items, []


# ------------------------------------------------------------------ savers

def save_register(db, reg, cfg, items):
    for data, status in items:
        rid, err = R._save(db, reg, cfg, data, status, attach=False)
        if err:
            raise ValueError(err)
    return len(items)


def save_users(db, items):
    out = []
    for v in items:
        pw = "".join(secrets.choice(PW_ALPHABET) for _ in range(8))
        cur = db.execute(
            "INSERT INTO users(emp_code,full_name,phone,email,role,department_id,designation,password_hash,"
            "must_change_password,lang,created_at) VALUES (?,?,?,?,?,?,?,?,1,?,?)",
            (v["emp_code"], v["full_name"], v["phone"] or None, v["email"] or None, v["role"], v["department_id"],
             v["designation"] or None, generate_password_hash(pw), v["lang"], now_ist()))
        sync_user_acks(db, cur.lastrowid)
        if v["department_id"]:
            n = db.execute("SELECT COUNT(*) FROM acknowledgements WHERE user_id=? AND status='Pending'",
                           (cur.lastrowid,)).fetchone()[0]
            if n:
                notify(db, [cur.lastrowid], "sop", f"{n} SOP(s) assigned to you - please read and acknowledge",
                       url_for("my_sops"))
        audit(db, "user_created", "user", cur.lastrowid, f"{v['emp_code']} role={v['role']} (CSV import)")
        out.append((v["emp_code"], v["full_name"], pw))
    return out


def save_sops(db, items):
    ts = now_ist()
    for v in items:
        dept = v["dept"]
        sop_no = next_sop_no(db, dept)
        cur = db.execute("INSERT INTO sops(sop_no,department_id,created_by,created_at) VALUES (?,?,?,?)",
                         (sop_no, dept["id"], g.user["id"], ts))
        sop_id = cur.lastrowid
        rc = db.execute(
            "INSERT INTO sop_revisions(sop_id,rev_no,title,process_name,purpose,scope,responsibility,"
            "tools_materials,quality_checkpoints,safety_precautions,expected_output,common_mistakes,"
            "verification_checklist,status,change_summary,change_reason,requires_ack,daily_checklist,created_by,created_at,"
            "updated_by,updated_at) VALUES (?,1,?,?,?,?,?,?,?,?,?,?,?, 'Draft', '', '', 1, 0, ?,?,?,?)",
            (sop_id, v["title"], v["process_name"], v["purpose"], v["scope"], v["responsibility"], v["tools_materials"],
             v["quality_checkpoints"], v["safety_precautions"], v["expected_output"], v["common_mistakes"],
             v["verification_checklist"], g.user["id"], ts, g.user["id"], ts))
        for n, (text, c, p) in enumerate(v["steps"], 1):
            db.execute("INSERT INTO sop_steps(revision_id,step_no,instruction,is_critical,photo_required) "
                       "VALUES (?,?,?,?,?)", (rc.lastrowid, n, text, c, p))
        audit(db, "sop_created", "sop", sop_id, f"{sop_no} Rev 1 in {dept['name']} (CSV import, Draft)")
    return len(items)


# ------------------------------------------------------------------ routes

@bp.route("/import")
def hub():
    items = []
    for kind, title in (("users", "Users"), ("sops", "SOP drafts")):
        t, ok, _c = _kind(kind)
        if ok:
            items.append((kind, "👤" if kind == "users" else "📘", t))
    for k, cfg in R.REGISTERS.items():
        if R.can_view(cfg) and R.can_edit(cfg):
            items.append((k, cfg["icon"], cfg["title"]))
    if not items:
        abort(403)
    return render_template("csv_hub.html", items=items)


def _template_rows(kind, cfg):
    cols = _columns(kind, cfg)
    header = [c[0] for c in cols]
    if kind == "users":
        ex = ["E1001", "Ramesh Patil", "Employee", "Production", "Operator", "9800000000", "", "Marathi"]
    elif kind == "sops":
        ex = ["Production", "Cleaning of cutting machine", "Cleaning", "Keep the machine clean", "Cutting section",
              "Operator", "Cloth, brush", "No oil leak", "Switch off power", "Clean machine", "Skipping steps", "",
              "Switch off the machine\nRemove dust\nWipe with cloth\nSwitch on and test", "1", "3"]
    else:
        ex = []
        for f in cfg["fields"]:
            if f["type"] == "computed":
                continue
            ex.append({"date": "2026-12-31", "num": "10", "dept": "Production", "user": "E1001",
                       "select": (f["opts"] or [""])[0]}.get(f["type"], "Example"))
        ex.append(cfg["statuses"][0])
    return header, ex


@bp.route("/import/<kind>/template.csv")
def template(kind):
    title, ok, cfg = _kind(kind)
    if not ok:
        abort(403)
    header, ex = _template_rows(kind, cfg)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerow(ex)
    body = "﻿" + buf.getvalue()
    return Response(body, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="import_{kind}_template.csv"'})


def _check(db, kind, cfg, text):
    try:
        header, rows = parse_text(text)
    except ValueError as e:
        return [], [], [str(e)]
    if kind == "users":
        return check_users(db, header, rows)
    if kind == "sops":
        return check_sops(db, header, rows)
    return check_register(db, kind, cfg, header, rows)


@bp.route("/import/<kind>", methods=["GET", "POST"])
def upload(kind):
    title, ok, cfg = _kind(kind)
    if not ok:
        abort(403)
    ctx = dict(kind=kind, title=title, cols=_columns(kind, cfg), cfg=cfg)
    if request.method == "GET":
        return render_template("csv_upload.html", **ctx)
    db = get_db()
    stage = request.form.get("stage")
    if stage == "commit":
        text = request.form.get("csv_text", "")
        fname = request.form.get("filename", "")[:80]
    else:
        f = request.files.get("file")
        if not f or not f.filename:
            flash("Choose a CSV file.", "error")
            return render_template("csv_upload.html", **ctx)
        try:
            raw = f.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("The file is too large (limit 1 MB, 500 rows). Split it into smaller files.")
            text = _dec(raw)
            if text is None or not text.strip():
                raise ValueError("The file is empty or could not be read. Save it as 'CSV UTF-8' from Excel.")
        except ValueError as e:
            flash(str(e), "error")
            return render_template("csv_upload.html", **ctx)
        fname = f.filename[:80]
    report, items, errs = _check(db, kind, cfg, text)
    bad = [r for r in report if r[2]]
    if stage != "commit" or errs or bad:
        if stage == "commit":
            flash("Nothing was imported because the file has errors.", "error")
        return render_template("csv_preview.html", report=report, errs=errs, good=len(items), bad=len(bad),
                               csv_text=text, filename=fname, **ctx)
    try:
        if kind == "users":
            created = save_users(db, items)
            audit(db, "csv_import", "import:users", None, f"{len(created)} users from {fname}")
            db.commit()
            resp = Response(render_template("csv_users_done.html", created=created, **ctx))
            resp.headers["Cache-Control"] = "no-store"
            return resp
        n = save_sops(db, items) if kind == "sops" else save_register(db, kind, cfg, items)
        audit(db, "csv_import", "import:" + kind, None, f"{n} rows from {fname}")
        db.commit()
    except ValueError as e:
        db.rollback()
        flash(str(e), "error")
        return render_template("csv_upload.html", **ctx)
    flash(f"{n} record(s) imported.", "ok")
    if kind == "sops":
        return redirect(url_for("library"))
    return redirect(url_for("reg.index", reg=kind, status="all"))


def _dec(raw):
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return None

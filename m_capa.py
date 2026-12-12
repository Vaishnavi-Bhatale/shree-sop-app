"""Non-conformance reports (NCR) and Corrective & Preventive Action (CAPA)  -  ISO 9001 clause 10.2.

NCR : raised by hand or from a deviation / audit finding. Containment (immediate fix) is recorded, then the NCR is either
      closed (minor) or sent to CAPA (major / critical must have a closed CAPA before they can be closed).
CAPA: Open -> In Progress -> Pending Verification -> Effectiveness Check -> Closed.
      The person who does the work never verifies it; effectiveness is checked after a waiting period by a QMS/management user.
"""
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, can, get_db, is_privileged, notify, now_ist, scoped_dept_id, today_ist, users_with_roles, xlsx_response
from m_common import add_event, dept_ok, events, next_no, users_options

bp = Blueprint("qa", __name__)
SEVERITIES = ("Minor", "Major", "Critical")
DEFAULT_EFFECTIVENESS_DAYS = 60


# ------------------------------------------------------------------ access

def _ncr(db, ncr_id):
    n = db.execute("SELECT n.*, d.name AS dname, d.name_mr AS dname_mr, s.sop_no, u.full_name AS raiser "
                   "FROM ncr n LEFT JOIN departments d ON d.id=n.department_id LEFT JOIN sops s ON s.id=n.sop_id "
                   "JOIN users u ON u.id=n.raised_by WHERE n.id=?", (ncr_id,)).fetchone()
    if not n:
        abort(404)
    if not can("raise_ncr") or not dept_ok(g.user, n["department_id"]) and n["raised_by"] != g.user["id"]:
        abort(403)
    return n


def can_close_ncr(u, n):
    if n["severity"] == "Critical":
        return u["role"] in ("super_admin", "management", "qms_manager")
    return u["role"] in ("super_admin", "management", "qms_manager") or (u["role"] == "dept_head" and dept_ok(u, n["department_id"]))


def _capa(db, capa_id):
    c = db.execute("SELECT c.*, d.name AS dname, d.name_mr AS dname_mr, s.sop_no, r.full_name AS responsible, "
                   "n.ncr_no, cr.full_name AS creator, vb.full_name AS verifier, eb.full_name AS effectiveness_checker "
                   "FROM capa c LEFT JOIN departments d ON d.id=c.department_id LEFT JOIN sops s ON s.id=c.sop_id "
                   "JOIN users r ON r.id=c.responsible_user_id JOIN users cr ON cr.id=c.created_by "
                   "LEFT JOIN ncr n ON n.id=c.ncr_id LEFT JOIN users vb ON vb.id=c.verified_by "
                   "LEFT JOIN users eb ON eb.id=c.effectiveness_by WHERE c.id=?", (capa_id,)).fetchone()
    if not c:
        abort(404)
    u = g.user
    ok = (is_privileged(u) or u["id"] in (c["responsible_user_id"], c["created_by"])
          or (u["role"] in ("dept_head", "supervisor") and dept_ok(u, c["department_id"])))
    if not ok:
        abort(403)
    return c


def _capa_verifiers(db, dept_id, exclude):
    ids = set(users_with_roles(db, ["qms_manager", "super_admin"])) | set(users_with_roles(db, ["dept_head"], dept_id))
    return [i for i in ids if i != exclude]


# ------------------------------------------------------------------ NCR

@bp.route("/ncr")
def ncr_list():
    if not can("raise_ncr"):
        abort(403)
    db = get_db()
    status = request.args.get("status", "open")
    sql = ("SELECT n.*, d.name AS dname, d.name_mr AS dname_mr, s.sop_no FROM ncr n LEFT JOIN departments d ON d.id=n.department_id "
           "LEFT JOIN sops s ON s.id=n.sop_id WHERE 1=1")
    args = []
    scoped = scoped_dept_id()
    if scoped is not None:
        sql += " AND (n.department_id=? OR n.raised_by=?)"
        args += [scoped, g.user["id"]]
    if status == "open":
        sql += " AND n.status<>'Closed'"
    rows = db.execute(sql + " ORDER BY n.id DESC LIMIT 300", args).fetchall()
    return render_template("ncr_list.html", rows=rows, status=status)


@bp.route("/export/ncr.xlsx")
def ncr_export():
    if not can("raise_ncr"):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT n.ncr_no,n.source,n.severity,n.status,d.name,s.sop_no,n.title,n.description,n.containment,n.created_at,n.closed_at,"
           "n.closure_note FROM ncr n LEFT JOIN departments d ON d.id=n.department_id LEFT JOIN sops s ON s.id=n.sop_id")
    args = []
    if scoped is not None:
        sql += " WHERE n.department_id=?"
        args.append(scoped)
    rows = [tuple(r) for r in db.execute(sql + " ORDER BY n.id", args)]
    audit(db, "export", "ncr", None, f"{len(rows)} rows")
    db.commit()
    return xlsx_response(["NCR No", "Source", "Severity", "Status", "Department", "SOP", "Title", "Description", "Containment",
                          "Raised", "Closed", "Closure note"], rows, "NCR", "ncr_register.xlsx")


def _insert_ncr(db, *, source, title, description, severity, dept_id, sop_id, containment, deviation_id=None, complaint_id=None):
    u = g.user
    ts = now_ist()
    no = next_no(db, "ncr", "ncr_no", "NCR")
    cur = db.execute(
        "INSERT INTO ncr(ncr_no,source,deviation_id,complaint_id,sop_id,department_id,raised_by,title,description,severity,"
        "containment,containment_by,containment_at,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (no, source, deviation_id, complaint_id, sop_id, dept_id, u["id"], title, description, severity,
         containment or None, u["id"] if containment else None, ts if containment else None, ts))
    add_event(db, "ncr", cur.lastrowid, f"NCR raised ({source}), severity {severity}")
    audit(db, "ncr_raised", "ncr", cur.lastrowid, f"{no}: {title[:100]}")
    targets = set(users_with_roles(db, ["dept_head"], dept_id)) | set(users_with_roles(db, ["qms_manager"]))
    if severity == "Critical":
        targets |= set(users_with_roles(db, ["management"]))
    notify(db, [i for i in targets if i != u["id"]], "compliance", f"New {severity} NCR {no}: {title[:60]}",
           url_for("qa.ncr_view", ncr_id=cur.lastrowid))
    return cur.lastrowid, no


@bp.route("/ncr/new", methods=["GET", "POST"])
def ncr_new():
    if not can("raise_ncr"):
        abort(403)
    db = get_db()
    u = g.user
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    if not is_privileged(u):
        depts = [d for d in depts if d["id"] == u["department_id"]]
    sops = db.execute("SELECT s.id, s.sop_no, s.department_id, v.title FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
                      "ORDER BY s.sop_no").fetchall()
    if request.method == "POST":
        f = request.form
        dept_id = f.get("department_id", type=int)
        title, desc = (f.get("title") or "").strip(), (f.get("description") or "").strip()
        sev = f.get("severity")
        sop_id = f.get("sop_id", type=int) or None
        if not any(d["id"] == dept_id for d in depts) or not title or not desc or sev not in SEVERITIES:
            flash("Fill in department, title, description and severity.", "error")
        elif sop_id and not any(s["id"] == sop_id for s in sops):
            flash("Choose a valid SOP.", "error")
        else:
            nid, no = _insert_ncr(db, source="Manual", title=title, description=desc, severity=sev, dept_id=dept_id,
                                  sop_id=sop_id, containment=(f.get("containment") or "").strip())
            db.commit()
            flash("NCR raised.", "ok")
            return redirect(url_for("qa.ncr_view", ncr_id=nid))
    return render_template("ncr_new.html", depts=depts, sops=sops, severities=SEVERITIES)


@bp.route("/deviations/<int:dev_id>/ncr", methods=["POST"])
def ncr_from_deviation(dev_id):
    if not can("raise_ncr"):
        abort(403)
    db = get_db()
    dv = db.execute("SELECT dv.*, s.sop_no FROM deviations dv LEFT JOIN sops s ON s.id=dv.sop_id WHERE dv.id=?", (dev_id,)).fetchone()
    if not dv:
        abort(404)
    if not dept_ok(g.user, dv["department_id"]):
        abort(403)
    if dv["status"] != "Open" or db.execute("SELECT 1 FROM ncr WHERE deviation_id=?", (dev_id,)).fetchone():
        flash("This deviation already has an NCR or is closed.", "error")
        return redirect(url_for("cmp.deviations"))
    sev = request.form.get("severity")
    if sev not in SEVERITIES:
        sev = "Minor"
    title = f"{dv['sop_no'] or 'Process'}: {dv['description'][:70]}"
    nid, no = _insert_ncr(db, source="Audit" if dv["source"] == "Audit" else "Deviation", title=title,
                          description=dv["description"], severity=sev, dept_id=dv["department_id"], sop_id=dv["sop_id"],
                          containment=None, deviation_id=dev_id)
    db.execute("UPDATE deviations SET status='In CAPA' WHERE id=?", (dev_id,))
    db.commit()
    flash(f"NCR {no} raised from the deviation.", "ok")
    return redirect(url_for("qa.ncr_view", ncr_id=nid))


@bp.route("/ncr/<int:ncr_id>")
def ncr_view(ncr_id):
    db = get_db()
    n = _ncr(db, ncr_id)
    capas = db.execute("SELECT c.*, r.full_name AS responsible FROM capa c JOIN users r ON r.id=c.responsible_user_id "
                       "WHERE c.ncr_id=? ORDER BY c.id", (ncr_id,)).fetchall()
    dev = db.execute("SELECT * FROM deviations WHERE id=?", (n["deviation_id"],)).fetchone() if n["deviation_id"] else None
    cpl = db.execute("SELECT id, complaint_no FROM complaints WHERE id=?", (n["complaint_id"],)).fetchone() if n["complaint_id"] else None
    open_capa = any(c["status"] != "Closed" for c in capas)
    return render_template("ncr_view.html", n=n, capas=capas, dev=dev, cpl=cpl, evs=events(db, "ncr", ncr_id),
                           can_close=n["status"] != "Closed" and can_close_ncr(g.user, n), open_capa=open_capa,
                           can_capa=can("manage_capa") and n["status"] != "Closed",
                           people=users_options(db, n["department_id"]), today=today_ist())


@bp.route("/ncr/<int:ncr_id>/containment", methods=["POST"])
def ncr_containment(ncr_id):
    db = get_db()
    n = _ncr(db, ncr_id)
    if n["status"] == "Closed":
        abort(403)
    text = (request.form.get("containment") or "").strip()
    if not text:
        flash("Describe the immediate action taken to contain the problem.", "error")
    else:
        db.execute("UPDATE ncr SET containment=?, containment_by=?, containment_at=? WHERE id=?",
                   (text, g.user["id"], now_ist(), ncr_id))
        add_event(db, "ncr", ncr_id, "Containment recorded: " + text[:150])
        audit(db, "ncr_containment", "ncr", ncr_id, n["ncr_no"])
        db.commit()
        flash("Containment saved.", "ok")
    return redirect(url_for("qa.ncr_view", ncr_id=ncr_id))


@bp.route("/ncr/<int:ncr_id>/close", methods=["POST"])
def ncr_close(ncr_id):
    db = get_db()
    n = _ncr(db, ncr_id)
    if n["status"] == "Closed" or not can_close_ncr(g.user, n):
        abort(403)
    note = (request.form.get("note") or "").strip()
    capas = db.execute("SELECT status FROM capa WHERE ncr_id=?", (ncr_id,)).fetchall()
    err = None
    if not note:
        err = "Write the closure note."
    elif not n["containment"]:
        err = "Record the containment (immediate action) before closing."
    elif any(c["status"] != "Closed" for c in capas):
        err = "All CAPA linked to this NCR must be closed first."
    elif n["severity"] in ("Major", "Critical") and not capas:
        err = "A Major or Critical NCR needs a CAPA (root cause and prevention) before it can be closed."
    if err:
        flash(err, "error")
        return redirect(url_for("qa.ncr_view", ncr_id=ncr_id))
    ts = now_ist()
    db.execute("UPDATE ncr SET status='Closed', closure_note=?, closed_by=?, closed_at=? WHERE id=?", (note, g.user["id"], ts, ncr_id))
    if n["deviation_id"]:
        db.execute("UPDATE deviations SET status='Closed', closed_at=?, closed_by=?, closure_note=? WHERE id=?",
                   (ts, g.user["id"], f"Closed through {n['ncr_no']}: {note}", n["deviation_id"]))
    add_event(db, "ncr", ncr_id, "NCR closed: " + note[:150])
    audit(db, "ncr_closed", "ncr", ncr_id, n["ncr_no"])
    db.commit()
    flash("NCR closed.", "ok")
    return redirect(url_for("qa.ncr_view", ncr_id=ncr_id))


# ------------------------------------------------------------------ CAPA

def _create_capa(db, *, problem, dept_id, sop_id, ncr_id, complaint_id, capa_type, responsible, target):
    u = g.user
    ts = now_ist()
    no = next_no(db, "capa", "capa_no", "CAPA")
    cur = db.execute(
        "INSERT INTO capa(capa_no,ncr_id,complaint_id,sop_id,department_id,capa_type,problem,responsible_user_id,target_date,"
        "created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (no, ncr_id, complaint_id, sop_id, dept_id, capa_type, problem, responsible, target, u["id"], ts))
    cid = cur.lastrowid
    if ncr_id:
        db.execute("UPDATE ncr SET status='In CAPA' WHERE id=? AND status='Open'", (ncr_id,))
    add_event(db, "capa", cid, f"{capa_type} CAPA created; responsible user id {responsible}, target {target}")
    audit(db, "capa_created", "capa", cid, f"{no}: {problem[:100]}")
    if responsible != u["id"]:
        notify(db, [responsible], "approval", f"CAPA {no} assigned to you (target {target})", url_for("qa.capa_view", capa_id=cid))
    return cid, no


def _validate_capa_form(db, dept_id):
    f = request.form
    responsible = f.get("responsible", type=int)
    target = (f.get("target_date") or "")[:10]
    capa_type = f.get("capa_type") if f.get("capa_type") in ("Corrective", "Preventive") else "Corrective"
    person = db.execute("SELECT id, department_id, role FROM users WHERE id=? AND is_active=1", (responsible,)).fetchone()
    try:
        ok_date = datetime.strptime(target, "%Y-%m-%d").strftime("%Y-%m-%d") >= today_ist()
    except ValueError:
        ok_date = False
    if not person or not ok_date:
        return None, "Choose the responsible person and a target date that is today or later."
    if person["role"] not in ("management", "qms_manager", "super_admin") and person["department_id"] != dept_id:
        return None, "The responsible person must belong to the department (or be QMS / management)."
    return (responsible, target, capa_type), None


@bp.route("/ncr/<int:ncr_id>/capa", methods=["POST"])
def capa_from_ncr(ncr_id):
    db = get_db()
    n = _ncr(db, ncr_id)
    if not can("manage_capa") or n["status"] == "Closed":
        abort(403)
    res, err = _validate_capa_form(db, n["department_id"])
    if err:
        flash(err, "error")
        return redirect(url_for("qa.ncr_view", ncr_id=ncr_id))
    responsible, target, capa_type = res
    cid, no = _create_capa(db, problem=n["title"] + " - " + n["description"], dept_id=n["department_id"], sop_id=n["sop_id"],
                           ncr_id=ncr_id, complaint_id=n["complaint_id"], capa_type=capa_type, responsible=responsible, target=target)
    add_event(db, "ncr", ncr_id, f"CAPA {no} opened")
    db.commit()
    flash(f"CAPA {no} created.", "ok")
    return redirect(url_for("qa.capa_view", capa_id=cid))


@bp.route("/capa/new", methods=["GET", "POST"])
def capa_new():
    if not can("manage_capa"):
        abort(403)
    db = get_db()
    u = g.user
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    if not is_privileged(u):
        depts = [d for d in depts if d["id"] == u["department_id"]]
    if request.method == "POST":
        dept_id = request.form.get("department_id", type=int)
        problem = (request.form.get("problem") or "").strip()
        res, err = (None, "Choose a department and describe the problem.")
        if any(d["id"] == dept_id for d in depts) and problem:
            res, err = _validate_capa_form(db, dept_id)
        if err:
            flash(err, "error")
        else:
            responsible, target, capa_type = res
            cid, no = _create_capa(db, problem=problem, dept_id=dept_id, sop_id=None, ncr_id=None, complaint_id=None,
                                   capa_type=capa_type, responsible=responsible, target=target)
            db.commit()
            flash(f"CAPA {no} created.", "ok")
            return redirect(url_for("qa.capa_view", capa_id=cid))
    return render_template("capa_new.html", depts=depts, people=users_options(db), today=today_ist())


@bp.route("/capa")
def capa_list():
    db = get_db()
    u = g.user
    status = request.args.get("status", "open")
    sql = ("SELECT c.*, d.name AS dname, d.name_mr AS dname_mr, r.full_name AS responsible FROM capa c "
           "LEFT JOIN departments d ON d.id=c.department_id JOIN users r ON r.id=c.responsible_user_id WHERE 1=1")
    args = []
    if not is_privileged(u):
        if u["role"] in ("dept_head", "supervisor"):
            sql += " AND (c.department_id=? OR c.responsible_user_id=? OR c.created_by=?)"
            args += [u["department_id"] or -1, u["id"], u["id"]]
        else:
            sql += " AND (c.responsible_user_id=? OR c.created_by=?)"
            args += [u["id"], u["id"]]
    if status == "open":
        sql += " AND c.status<>'Closed'"
    elif status == "overdue":
        sql += " AND c.status IN ('Open','In Progress') AND c.target_date<?"
        args.append(today_ist())
    rows = db.execute(sql + " ORDER BY c.target_date LIMIT 300", args).fetchall()
    return render_template("capa_list.html", rows=rows, status=status, today=today_ist())


@bp.route("/export/capa.xlsx")
def capa_export():
    if not can("export"):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT c.capa_no,n.ncr_no,c.capa_type,c.status,d.name,c.problem,c.root_cause,c.immediate_action,c.action_plan,"
           "r.full_name,c.target_date,c.completed_at,c.verified_at,c.effectiveness_due,c.effectiveness_result,c.closed_at,c.cycle "
           "FROM capa c LEFT JOIN ncr n ON n.id=c.ncr_id LEFT JOIN departments d ON d.id=c.department_id "
           "JOIN users r ON r.id=c.responsible_user_id")
    args = []
    if scoped is not None:
        sql += " WHERE c.department_id=?"
        args.append(scoped)
    rows = [tuple(r) for r in db.execute(sql + " ORDER BY c.id", args)]
    audit(db, "export", "capa", None, f"{len(rows)} rows")
    db.commit()
    return xlsx_response(["CAPA No", "NCR", "Type", "Status", "Department", "Problem", "Root cause", "Immediate action",
                          "Action plan", "Responsible", "Target date", "Completed", "Verified", "Effectiveness due",
                          "Effectiveness", "Closed", "Cycle"], rows, "CAPA", "capa_register.xlsx")


@bp.route("/capa/<int:capa_id>")
def capa_view(capa_id):
    db = get_db()
    c = _capa(db, capa_id)
    u = g.user
    is_resp = u["id"] == c["responsible_user_id"]
    can_work = c["status"] in ("Open", "In Progress") and (is_resp or can("verify_capa") and dept_ok(u, c["department_id"]))
    can_verify = (c["status"] == "Pending Verification" and can("verify_capa") and not is_resp and dept_ok(u, c["department_id"]))
    can_eff = c["status"] == "Effectiveness Check" and can("check_effectiveness") and not is_resp
    return render_template("capa_view.html", c=c, evs=events(db, "capa", capa_id), can_work=can_work, can_submit=can_work and is_resp,
                           can_verify=can_verify, can_eff=can_eff, today=today_ist(), default_days=DEFAULT_EFFECTIVENESS_DAYS,
                           overdue=c["status"] in ("Open", "In Progress") and c["target_date"] < today_ist())


def _editable(c):
    u = g.user
    is_resp = u["id"] == c["responsible_user_id"]
    return c["status"] in ("Open", "In Progress") and (is_resp or can("verify_capa") and dept_ok(u, c["department_id"])), is_resp


@bp.route("/capa/<int:capa_id>/plan", methods=["POST"])
def capa_plan(capa_id):
    db = get_db()
    c = _capa(db, capa_id)
    ok, _ = _editable(c)
    if not ok:
        abort(403)
    f = request.form
    rc, ia, ap = ((f.get(k) or "").strip() for k in ("root_cause", "immediate_action", "action_plan"))
    status = "In Progress" if (rc and ap) else c["status"]
    db.execute("UPDATE capa SET root_cause=?, immediate_action=?, action_plan=?, status=? WHERE id=?",
               (rc or None, ia or None, ap or None, status, capa_id))
    add_event(db, "capa", capa_id, "Root cause / action plan saved" + (" - work started" if status != c["status"] else ""))
    db.commit()
    flash("Saved." if status != "Open" else "Saved. Add both root cause and action plan to start work.", "ok")
    return redirect(url_for("qa.capa_view", capa_id=capa_id))


@bp.route("/capa/<int:capa_id>/submit", methods=["POST"])
def capa_submit(capa_id):
    db = get_db()
    c = _capa(db, capa_id)
    if c["status"] != "In Progress" or g.user["id"] != c["responsible_user_id"]:
        abort(403)
    note = (request.form.get("completion_note") or "").strip()
    if not (c["root_cause"] and c["action_plan"] and note):
        flash("Root cause, action plan and a completion note (what was done) are required.", "error")
        return redirect(url_for("qa.capa_view", capa_id=capa_id))
    db.execute("UPDATE capa SET status='Pending Verification', completion_note=?, completed_at=? WHERE id=?", (note, now_ist(), capa_id))
    add_event(db, "capa", capa_id, "Work completed, sent for verification: " + note[:150])
    notify(db, _capa_verifiers(db, c["department_id"], g.user["id"]), "approval",
           f"CAPA {c['capa_no']} is ready for verification", url_for("qa.capa_view", capa_id=capa_id))
    db.commit()
    flash("Sent for verification.", "ok")
    return redirect(url_for("qa.capa_view", capa_id=capa_id))


@bp.route("/capa/<int:capa_id>/verify", methods=["POST"])
def capa_verify(capa_id):
    db = get_db()
    c = _capa(db, capa_id)
    u = g.user
    if c["status"] != "Pending Verification" or not can("verify_capa") or u["id"] == c["responsible_user_id"] \
            or not dept_ok(u, c["department_id"]):
        abort(403)
    decision = request.form.get("decision")
    note = (request.form.get("note") or "").strip()
    if decision == "Rejected":
        if not note:
            flash("Give the reason for sending it back.", "error")
            return redirect(url_for("qa.capa_view", capa_id=capa_id))
        db.execute("UPDATE capa SET status='In Progress', verify_note=? WHERE id=?", (note, capa_id))
        add_event(db, "capa", capa_id, "Verification rejected: " + note[:150])
        notify(db, [c["responsible_user_id"]], "approval", f"CAPA {c['capa_no']} returned: {note[:60]}", url_for("qa.capa_view", capa_id=capa_id))
    elif decision == "Approved":
        days = min(max(request.form.get("days", type=int) or DEFAULT_EFFECTIVENESS_DAYS, 1), 365)
        due = (datetime.strptime(today_ist(), "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
        db.execute("UPDATE capa SET status='Effectiveness Check', verified_by=?, verified_at=?, verify_note=?, effectiveness_due=? WHERE id=?",
                   (u["id"], now_ist(), note or None, due, capa_id))
        add_event(db, "capa", capa_id, f"Verified. Effectiveness check due {due}")
        notify(db, users_with_roles(db, ["qms_manager"]), "approval", f"CAPA {c['capa_no']}: effectiveness check due {due}",
               url_for("qa.capa_view", capa_id=capa_id))
    else:
        abort(400)
    audit(db, "capa_verify_" + decision.lower(), "capa", capa_id, c["capa_no"])
    db.commit()
    flash("Done.", "ok")
    return redirect(url_for("qa.capa_view", capa_id=capa_id))


@bp.route("/capa/<int:capa_id>/effectiveness", methods=["POST"])
def capa_effectiveness(capa_id):
    db = get_db()
    c = _capa(db, capa_id)
    u = g.user
    if c["status"] != "Effectiveness Check" or not can("check_effectiveness") or u["id"] == c["responsible_user_id"]:
        abort(403)
    result = request.form.get("result")
    note = (request.form.get("note") or "").strip()
    if result not in ("Effective", "Not Effective") or not note:
        flash("Choose the result and write what you checked.", "error")
    elif today_ist() < (c["effectiveness_due"] or ""):
        flash(f"The effectiveness check cannot be done before {c['effectiveness_due']}: wait to see that the problem does not come back.", "error")
    elif result == "Effective":
        ts = now_ist()
        db.execute("UPDATE capa SET status='Closed', effectiveness_result='Effective', effectiveness_note=?, effectiveness_by=?, "
                   "effectiveness_at=?, closed_at=? WHERE id=?", (note, u["id"], ts, ts, capa_id))
        add_event(db, "capa", capa_id, "Effectiveness confirmed - CAPA closed: " + note[:150])
        if c["ncr_id"]:
            nn = db.execute("SELECT raised_by, ncr_no, department_id FROM ncr WHERE id=?", (c["ncr_id"],)).fetchone()
            notify(db, set([nn["raised_by"]] + users_with_roles(db, ["dept_head"], nn["department_id"])), "approval",
                   f"CAPA {c['capa_no']} closed: you can now close {nn['ncr_no']}", url_for("qa.ncr_view", ncr_id=c["ncr_id"]))
        audit(db, "capa_closed", "capa", capa_id, c["capa_no"])
        db.commit()
        flash("CAPA closed.", "ok")
    else:
        target = (request.form.get("target_date") or "")[:10]
        if target < today_ist():
            flash("Give a new target date (today or later) for the repeat action.", "error")
        else:
            db.execute("UPDATE capa SET status='Open', cycle=cycle+1, target_date=?, effectiveness_result=NULL, effectiveness_note=?, "
                       "effectiveness_by=?, effectiveness_at=?, completion_note=NULL, completed_at=NULL, verified_by=NULL, "
                       "verified_at=NULL, effectiveness_due=NULL WHERE id=?", (target, note, u["id"], now_ist(), capa_id))
            add_event(db, "capa", capa_id, "Not effective - reopened (cycle %d): %s" % (c["cycle"] + 1, note[:150]))
            notify(db, [c["responsible_user_id"]], "approval", f"CAPA {c['capa_no']} was not effective - new action needed",
                   url_for("qa.capa_view", capa_id=capa_id))
            audit(db, "capa_not_effective", "capa", capa_id, c["capa_no"])
            db.commit()
            flash("CAPA reopened for a new action.", "ok")
    return redirect(url_for("qa.capa_view", capa_id=capa_id))

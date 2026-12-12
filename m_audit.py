"""Internal SOP audits (ISO 9001 clause 9.2). Findings that do not conform become deviations (feed clause 10.2)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, can, get_db, is_privileged, notify, now_ist, scoped_dept_id, today_ist, users_with_roles

bp = Blueprint("aud", __name__)

RESULTS = ("Conforming", "Non-conforming", "Observation", "Not Applicable")


def _audit_row(db, audit_id):
    a = db.execute(
        "SELECT a.*, d.name AS dname, d.name_mr AS dname_mr, s.sop_no, v.title, v.rev_no, au.full_name AS auditor, "
        "au.department_id AS auditor_dept FROM audits a JOIN departments d ON d.id=a.department_id "
        "LEFT JOIN sops s ON s.id=a.sop_id LEFT JOIN sop_revisions v ON v.id=a.revision_id "
        "JOIN users au ON au.id=a.auditor_id WHERE a.id=?", (audit_id,)).fetchone()
    if not a:
        abort(404)
    u = g.user
    scoped = scoped_dept_id()
    if not (can("conduct_audit", u) or can("view_compliance", u)):
        abort(403)
    if scoped is not None and a["department_id"] != scoped and a["auditor_id"] != u["id"]:
        abort(403)
    return a


@bp.route("/audits")
def index():
    if not (can("conduct_audit") or can("view_compliance")):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT a.*, d.name AS dname, d.name_mr AS dname_mr, s.sop_no, au.full_name AS auditor FROM audits a "
           "JOIN departments d ON d.id=a.department_id LEFT JOIN sops s ON s.id=a.sop_id JOIN users au ON au.id=a.auditor_id WHERE 1=1")
    args = []
    if scoped is not None:
        sql += " AND (a.department_id=? OR a.auditor_id=?)"
        args += [scoped, g.user["id"]]
    rows = db.execute(sql + " ORDER BY (a.status='Planned') DESC, a.audit_date DESC LIMIT 200", args).fetchall()
    return render_template("audits.html", rows=rows, today=today_ist(), can_plan=can("conduct_audit"))


@bp.route("/audits/new", methods=["GET", "POST"])
def new():
    if not can("conduct_audit"):
        abort(403)
    db = get_db()
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    auditors = db.execute("SELECT id, full_name, emp_code, department_id FROM users WHERE is_active=1 AND role IN "
                          "('super_admin','management','qms_manager','dept_head','supervisor') ORDER BY full_name").fetchall()
    sops = db.execute("SELECT s.id, s.sop_no, s.department_id, v.title FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
                      "ORDER BY s.sop_no").fetchall()
    if request.method == "POST":
        dept_id = request.form.get("department_id", type=int)
        auditor_id = request.form.get("auditor_id", type=int) or g.user["id"]
        date = (request.form.get("audit_date") or "")[:10]
        sop_id = request.form.get("sop_id", type=int)
        dept = next((d for d in depts if d["id"] == dept_id), None)
        auditor = next((x for x in auditors if x["id"] == auditor_id), None)
        sop = next((x for x in sops if x["id"] == sop_id and x["department_id"] == dept_id), None) if sop_id else None
        if not dept or not auditor or len(date) != 10:
            flash("Choose the department, the auditor and the audit date.", "error")
        else:
            rev = db.execute("SELECT active_revision_id FROM sops WHERE id=?", (sop["id"],)).fetchone()[0] if sop else None
            cur = db.execute("INSERT INTO audits(department_id,sop_id,revision_id,auditor_id,planned_by,audit_date,created_at) "
                             "VALUES (?,?,?,?,?,?,?)", (dept_id, sop["id"] if sop else None, rev, auditor_id, g.user["id"], date, now_ist()))
            if auditor_id != g.user["id"]:
                notify(db, [auditor_id], "audit", f"Audit assigned to you: {dept['name']} on {date}", url_for("aud.run", audit_id=cur.lastrowid))
            audit(db, "audit_planned", "audit", cur.lastrowid, f"{dept['name']} {date} auditor={auditor['emp_code']}")
            db.commit()
            if auditor["department_id"] == dept_id:
                flash("Note: the auditor belongs to the audited department. ISO 9001 expects auditors to be objective and "
                      "impartial; a person from another department is better.", "warn")
            flash("Audit planned.", "ok")
            return redirect(url_for("aud.run", audit_id=cur.lastrowid))
    return render_template("audit_new.html", depts=depts, auditors=auditors, sops=sops, today=today_ist())


@bp.route("/audit/<int:audit_id>", methods=["GET", "POST"])
def run(audit_id):
    db = get_db()
    a = _audit_row(db, audit_id)
    u = g.user
    can_conduct = a["status"] == "Planned" and can("conduct_audit", u) and (a["auditor_id"] == u["id"] or u["role"] in ("super_admin", "qms_manager"))
    if a["revision_id"]:
        steps = db.execute("SELECT st.*, i.result, i.remarks FROM sop_steps st LEFT JOIN audit_items i "
                           "ON i.step_id=st.id AND i.audit_id=? WHERE st.revision_id=? ORDER BY st.step_no",
                           (audit_id, a["revision_id"])).fetchall()
    else:
        steps = []
    if request.method == "POST":
        if not can_conduct:
            abort(403)
        obs = (request.form.get("observations") or "").strip()
        answers = {}
        for st in steps:
            r = request.form.get(f"r{st['id']}")
            if r in RESULTS:
                answers[st["id"]] = (r, (request.form.get(f"m{st['id']}") or "").strip())
        complete = request.form.get("action") == "complete"
        errors = []
        if complete:
            if steps and len(answers) < len(steps):
                errors.append("Give a finding for every step before completing the audit.")
            for st in steps:
                if st["id"] in answers and answers[st["id"]][0] == "Non-conforming" and not answers[st["id"]][1]:
                    errors.append(f"Step {st['step_no']}: write the observation for the non-conformity.")
            if not steps and not obs:
                errors.append("Write your observations.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("aud.run", audit_id=audit_id))
        for sid, (r, m) in answers.items():
            db.execute("INSERT INTO audit_items(audit_id,step_id,result,remarks) VALUES (?,?,?,?) "
                       "ON CONFLICT(audit_id,step_id) DO UPDATE SET result=excluded.result, remarks=excluded.remarks",
                       (audit_id, sid, r, m or None))
        db.execute("UPDATE audits SET observations=? WHERE id=?", (obs or None, audit_id))
        if complete:
            applicable = [r for r, _ in answers.values() if r != "Not Applicable"]
            score = round(100.0 * sum(1 for r in applicable if r == "Conforming") / len(applicable), 1) if applicable else None
            db.execute("UPDATE audits SET status='Completed', score_percent=?, completed_at=? WHERE id=?", (score, now_ist(), audit_id))
            ncs = [(sid, m) for sid, (r, m) in answers.items() if r == "Non-conforming"]
            for sid, m in ncs:
                step_no = next(s["step_no"] for s in steps if s["id"] == sid)
                db.execute("INSERT INTO deviations(source,sop_id,revision_id,step_id,audit_id,department_id,reported_by,description,created_at) "
                           "VALUES ('Audit',?,?,?,?,?,?,?,?)",
                           (a["sop_id"], a["revision_id"], sid, audit_id, a["department_id"], u["id"],
                            f"Audit finding, step {step_no}: {m}", now_ist()))
            if ncs:
                notify(db, users_with_roles(db, ["dept_head", "supervisor"], a["department_id"]), "compliance",
                       f"Audit completed with {len(ncs)} non-conformity(ies): {a['dname']}", url_for("aud.run", audit_id=audit_id))
            audit(db, "audit_completed", "audit", audit_id, f"{a['dname']} score={score} NC={len(ncs)}")
            flash("Audit completed and recorded.", "ok")
        else:
            flash("Progress saved.", "ok")
        db.commit()
        return redirect(url_for("aud.run", audit_id=audit_id))
    findings = db.execute("SELECT * FROM deviations WHERE audit_id=? ORDER BY id", (audit_id,)).fetchall() if a["status"] == "Completed" else []
    independent = a["auditor_dept"] != a["department_id"]
    return render_template("audit_run.html", a=a, steps=steps, can_conduct=can_conduct, findings=findings,
                           independent=independent, results=RESULTS)

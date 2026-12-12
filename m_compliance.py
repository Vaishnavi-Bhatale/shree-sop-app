"""Compliance dashboard and deviations (ISO 9001 clauses 9.1.1, 9.1.3, 10.2)."""
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, can, get_db, is_assigned, is_privileged, notify, now_ist, same_dept, scoped_dept_id, today_ist, users_with_roles

bp = Blueprint("cmp", __name__)


def _days(n):
    return (datetime.now(core.IST) - timedelta(days=n)).strftime("%Y-%m-%d")


def compliance_summary(db, days, dept_id=None):
    """All numbers for the dashboard. dept_id=None means every department."""
    since = _days(days)
    dsql, dargs = ("", [])
    if dept_id is not None:
        dsql, dargs = (" AND s.department_id=?", [dept_id])
    base = ("FROM checklist_runs r JOIN sops s ON s.id=r.sop_id WHERE r.run_date>=? AND r.compliance_pct IS NOT NULL "
            "AND r.status IN ('Submitted','Verified')" + dsql)
    overall = db.execute("SELECT AVG(r.compliance_pct) AS pct, COUNT(*) AS n " + base, [since] + dargs).fetchone()
    by_dept = db.execute(
        "SELECT d.id, d.name, d.name_mr, AVG(r.compliance_pct) AS pct, COUNT(r.id) AS n FROM departments d "
        "LEFT JOIN sops s ON s.department_id=d.id "
        "LEFT JOIN checklist_runs r ON r.sop_id=s.id AND r.run_date>=? AND r.compliance_pct IS NOT NULL "
        "AND r.status IN ('Submitted','Verified') WHERE d.is_active=1" + (" AND d.id=?" if dept_id is not None else "") +
        " GROUP BY d.id ORDER BY d.sort_order, d.name", [since] + ([dept_id] if dept_id is not None else [])).fetchall()
    by_emp = db.execute(
        "SELECT u.id, u.full_name, u.emp_code, AVG(r.compliance_pct) AS pct, COUNT(r.id) AS n "
        "FROM checklist_runs r JOIN sops s ON s.id=r.sop_id JOIN users u ON u.id=r.user_id "
        "WHERE r.run_date>=? AND r.compliance_pct IS NOT NULL AND r.status IN ('Submitted','Verified')" + dsql +
        " GROUP BY u.id ORDER BY pct, u.full_name", [since] + dargs).fetchall()
    today = today_ist()
    pending_open = db.execute(
        "SELECT r.id, r.run_date, s.sop_no, v.title, p.full_name AS person FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
        "JOIN sop_revisions v ON v.id=r.revision_id JOIN users p ON p.id=r.user_id "
        "WHERE r.status IN ('Open','Returned')" + dsql + " ORDER BY r.run_date, r.id LIMIT 50", dargs).fetchall()
    awaiting = db.execute(
        "SELECT r.id, r.run_date, s.sop_no, v.title, p.full_name AS person FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
        "JOIN sop_revisions v ON v.id=r.revision_id JOIN users p ON p.id=r.user_id "
        "WHERE r.status='Submitted'" + dsql + " ORDER BY r.run_date, r.id LIMIT 50", dargs).fetchall()
    missed_open = db.execute("SELECT COUNT(*) FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
                             "WHERE r.status IN ('Open','Returned') AND r.run_date<?" + dsql, [today] + dargs).fetchone()[0]
    missed_steps = db.execute(
        "SELECT COUNT(*) FROM checklist_entries e JOIN checklist_runs r ON r.id=e.run_id JOIN sops s ON s.id=r.sop_id "
        "WHERE e.result='Not Completed' AND r.run_date>=?" + dsql, [since] + dargs).fetchone()[0]
    repeated = db.execute(
        "SELECT s.sop_no, v.title, st.step_no, st.instruction, COUNT(*) AS n FROM deviations dv "
        "JOIN sops s ON s.id=dv.sop_id JOIN sop_steps st ON st.id=dv.step_id JOIN sop_revisions v ON v.id=st.revision_id "
        "WHERE dv.created_at>=? AND dv.step_id IS NOT NULL" + dsql + " GROUP BY dv.step_id HAVING COUNT(*)>=2 "
        "ORDER BY n DESC LIMIT 20", [since] + dargs).fetchall()
    open_dev = db.execute("SELECT COUNT(*) FROM deviations dv JOIN sops s ON s.id=dv.sop_id "
                          "WHERE dv.status<>'Closed'" + dsql, dargs).fetchone()[0]
    pend_audits = db.execute("SELECT COUNT(*) FROM audits a WHERE a.status='Planned'" +
                             (" AND a.department_id=?" if dept_id is not None else ""), dargs).fetchone()[0]
    trend = db.execute(
        "SELECT r.run_date AS d, AVG(r.compliance_pct) AS pct FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
        "WHERE r.run_date>=? AND r.compliance_pct IS NOT NULL AND r.status IN ('Submitted','Verified')" + dsql +
        " GROUP BY r.run_date ORDER BY r.run_date", [_days(13)] + dargs).fetchall()
    ack = db.execute(
        "SELECT SUM(a.status='Completed') AS done, COUNT(*) AS total FROM acknowledgements a "
        "JOIN sops s ON s.active_revision_id=a.revision_id WHERE a.status IN ('Pending','Completed')" + dsql, dargs).fetchone()
    return dict(overall=overall, by_dept=by_dept, by_emp=by_emp, pending_open=pending_open, awaiting=awaiting,
                missed_open=missed_open, missed_steps=missed_steps, repeated=repeated, open_dev=open_dev,
                pend_audits=pend_audits, trend=trend, ack=ack, days=days)


@bp.route("/compliance")
def dashboard():
    if not can("view_compliance"):
        abort(403)
    db = get_db()
    days = request.args.get("days", 30, type=int)
    days = days if days in (7, 30, 90) else 30
    scoped = scoped_dept_id()
    dept_id = scoped if scoped is not None else request.args.get("dept", type=int)
    data = compliance_summary(db, days, dept_id)
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    return render_template("compliance.html", d=data, days=days, dept_id=dept_id, depts=depts, scoped=scoped is not None)


@bp.route("/export/compliance.xlsx")
def export():
    if not can("view_compliance"):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT r.run_date, d.name, s.sop_no, v.title, p.emp_code, p.full_name, r.status, r.compliance_pct, "
           "r.submitted_at, r.verified_at, vb.full_name FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
           "JOIN departments d ON d.id=s.department_id JOIN sop_revisions v ON v.id=r.revision_id "
           "JOIN users p ON p.id=r.user_id LEFT JOIN users vb ON vb.id=r.verified_by WHERE 1=1")
    args = []
    if scoped is not None:
        sql += " AND s.department_id=?"
        args.append(scoped)
    rows = [tuple(x) for x in db.execute(sql + " ORDER BY r.run_date DESC, d.name", args)]
    audit(db, "export", "checklist_runs", None, f"{len(rows)} rows")
    db.commit()
    return core.xlsx_response(["Date", "Department", "SOP", "Title", "Emp Code", "Employee", "Status", "Compliance %",
                               "Submitted", "Verified", "Verified By"], rows, "Checklists", f"Checklist_Compliance_{today_ist()}.xlsx")


# ------------------------------------------------------------------ deviations

@bp.route("/deviations")
def deviations():
    db = get_db()
    u = g.user
    status = request.args.get("status", "open")
    sql = ("SELECT dv.*, s.sop_no, d.name AS dname, d.name_mr AS dname_mr, p.full_name AS reporter, st.step_no "
           "FROM deviations dv LEFT JOIN sops s ON s.id=dv.sop_id LEFT JOIN departments d ON d.id=dv.department_id "
           "LEFT JOIN users p ON p.id=dv.reported_by LEFT JOIN sop_steps st ON st.id=dv.step_id WHERE 1=1")
    args = []
    if can("view_compliance", u):
        scoped = scoped_dept_id()
        if scoped is not None:
            sql += " AND dv.department_id=?"
            args.append(scoped)
    else:
        sql += " AND dv.reported_by=?"
        args.append(u["id"])
    if status == "open":
        sql += " AND dv.status<>'Closed'"
    rows = db.execute(sql + " ORDER BY dv.id DESC LIMIT 200", args).fetchall()
    return render_template("deviations.html", rows=rows, status=status, can_close=can("verify_checklist", u))


@bp.route("/deviations/new", methods=["GET", "POST"])
def deviation_new():
    db = get_db()
    u = g.user
    sops = db.execute(
        "SELECT s.id, s.sop_no, v.title, s.department_id FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
        "WHERE (s.department_id=? OR s.id IN (SELECT sop_id FROM sop_assignments WHERE user_id=?) OR ?=1) ORDER BY s.sop_no",
        (u["department_id"] or -1, u["id"], 1 if is_privileged(u) else 0)).fetchall()
    if request.method == "POST":
        sop_id = request.form.get("sop_id", type=int)
        sop = next((x for x in sops if x["id"] == sop_id), None)
        text = (request.form.get("description") or "").strip()
        if not sop or not text:
            flash("Choose the SOP and describe what happened.", "error")
        else:
            step_id = request.form.get("step_id", type=int)
            step = db.execute("SELECT id FROM sop_steps WHERE id=? AND revision_id=(SELECT active_revision_id FROM sops WHERE id=?)",
                              (step_id, sop_id)).fetchone() if step_id else None
            cur = db.execute(
                "INSERT INTO deviations(source,sop_id,revision_id,step_id,department_id,reported_by,description,created_at) "
                "VALUES ('Manual',?,(SELECT active_revision_id FROM sops WHERE id=?),?,?,?,?,?)",
                (sop_id, sop_id, step["id"] if step else None, sop["department_id"], u["id"], text, now_ist()))
            notify(db, [i for i in users_with_roles(db, ["supervisor", "dept_head"], sop["department_id"]) if i != u["id"]],
                   "compliance", f"Process deviation reported: {sop['sop_no']}", url_for("cmp.deviations"))
            audit(db, "deviation_reported", "deviation", cur.lastrowid, f"{sop['sop_no']}: {text[:120]}")
            db.commit()
            flash("Deviation reported. Thank you.", "ok")
            return redirect(url_for("cmp.deviations"))
    steps = {}
    for s in sops:
        steps[s["id"]] = db.execute("SELECT id, step_no, instruction FROM sop_steps WHERE revision_id="
                                    "(SELECT active_revision_id FROM sops WHERE id=?) ORDER BY step_no", (s["id"],)).fetchall()
    return render_template("deviation_new.html", sops=sops, steps=steps)


@bp.route("/deviations/<int:dev_id>/close", methods=["POST"])
def deviation_close(dev_id):
    if not can("verify_checklist"):
        abort(403)
    db = get_db()
    dv = db.execute("SELECT * FROM deviations WHERE id=?", (dev_id,)).fetchone()
    if not dv:
        abort(404)
    if g.user["role"] != "super_admin" and dv["department_id"] != g.user["department_id"]:
        abort(403)
    note = (request.form.get("note") or "").strip()
    if dv["status"] != "Open":
        flash("This deviation is already closed or is being handled through an NCR.", "error")
        return redirect(url_for("cmp.deviations"))
    if not note:
        flash("Write what was done to resolve this deviation.", "error")
        return redirect(url_for("cmp.deviations"))
    db.execute("UPDATE deviations SET status='Closed', closed_at=?, closed_by=?, closure_note=? WHERE id=?",
               (now_ist(), g.user["id"], note, dev_id))
    audit(db, "deviation_closed", "deviation", dev_id, note[:120])
    db.commit()
    flash("Deviation closed.", "ok")
    return redirect(url_for("cmp.deviations"))

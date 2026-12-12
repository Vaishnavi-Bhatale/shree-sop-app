"""Daily SOP checklists with supervisor verification.

ISO 9001 link: 7.5 (documented information is actually used), 8.5.1 (controlled production),
9.1 (monitoring), 10.2 (deviations feed corrective action).

Rules enforced on the server (not just in the screen):
  * date, time and person are stamped by the server;
  * "Not Completed" always needs a remark; a step that needs photo proof cannot be Completed without one;
  * a CRITICAL step marked Completed (or Not Applicable) only counts after a supervisor verifies it;
  * the verifier must be a different person from the one who marked the step;
  * a rejected step goes back to the employee and a deviation is recorded.
"""
import sqlite3

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_from_directory, url_for

import core
from core import audit, can, get_db, is_assigned, is_privileged, notify, now_ist, same_dept, today_ist, users_with_roles

bp = Blueprint("chk", __name__)

RESULTS = ("Completed", "Not Completed", "Not Applicable")


# ------------------------------------------------------------------ helpers

def _sop(db, sop_id):
    return db.execute("SELECT s.*, d.name AS dept_name, d.name_mr AS dept_name_mr FROM sops s "
                      "JOIN departments d ON d.id=s.department_id WHERE s.id=?", (sop_id,)).fetchone()


def can_perform(db, user, sop):
    """May this user do this SOP's checklist? (own department or assigned, SOP must be Active)"""
    return (can("run_checklist", user) and bool(sop["active_revision_id"]) and
            (same_dept(user, sop["department_id"]) or is_assigned(db, user, sop["id"])))


def is_manager(user, sop):
    """Supervisor / Department Head of the SOP's department, or Super Admin."""
    if user["role"] == "super_admin":
        return True
    return user["role"] in ("supervisor", "dept_head") and same_dept(user, sop["department_id"])


def load_run(run_id):
    db = get_db()
    run = db.execute("SELECT r.*, u.full_name AS person, u.emp_code FROM checklist_runs r "
                     "JOIN users u ON u.id=r.user_id WHERE r.id=?", (run_id,)).fetchone()
    if not run:
        abort(404)
    sop = _sop(db, run["sop_id"])
    u = g.user
    if not (run["user_id"] == u["id"] or is_manager(u, sop) or
            (can("view_compliance", u) and (is_privileged(u) or same_dept(u, sop["department_id"])))):
        abort(403)
    return run, sop


def entry_rows(db, run_id):
    return db.execute(
        "SELECT e.*, s.step_no, s.instruction, s.is_critical, s.photo_required, "
        "mu.full_name AS marker, vu.full_name AS verifier FROM checklist_entries e "
        "JOIN sop_steps s ON s.id=e.step_id LEFT JOIN users mu ON mu.id=e.marked_by "
        "LEFT JOIN users vu ON vu.id=e.verified_by WHERE e.run_id=? ORDER BY s.step_no", (run_id,)).fetchall()


def needs_verification(e):
    return bool(e["is_critical"]) and e["result"] in ("Completed", "Not Applicable") and e["verify_result"] is None


def compute_compliance(rows):
    """% of applicable steps done correctly. Critical steps count only once verified. None if nothing applies."""
    applicable = [e for e in rows if e["result"] != "Not Applicable"]
    if not applicable:
        return None
    ok = 0
    for e in applicable:
        if e["result"] == "Completed" and (not e["is_critical"] or e["verify_result"] == "Verified"):
            ok += 1
    return round(100.0 * ok / len(applicable), 1)


def create_run(db, sop, user_id, assigned_by=None, run_date=None):
    """Create today's checklist for a person, one entry per SOP step. Returns the run id (existing one if any)."""
    rev_id = sop["active_revision_id"]
    run_date = run_date or today_ist()
    existing = db.execute("SELECT id FROM checklist_runs WHERE revision_id=? AND user_id=? AND run_date=?",
                          (rev_id, user_id, run_date)).fetchone()
    if existing:
        return existing["id"], False
    cur = db.execute("INSERT INTO checklist_runs(sop_id,revision_id,user_id,assigned_by,run_date,status,created_at) "
                     "VALUES (?,?,?,?,?,'Open',?)", (sop["id"], rev_id, user_id, assigned_by, run_date, now_ist()))
    run_id = cur.lastrowid
    for st in db.execute("SELECT id FROM sop_steps WHERE revision_id=? ORDER BY step_no", (rev_id,)).fetchall():
        db.execute("INSERT INTO checklist_entries(run_id,step_id) VALUES (?,?)", (run_id, st["id"]))
    return run_id, True


def _supervisors(db, sop, exclude=()):
    ids = set(users_with_roles(db, ["supervisor", "dept_head"], sop["department_id"]))
    return [i for i in ids if i not in exclude]


def _add_deviation(db, source, sop, run, entry_row, description):
    db.execute(
        "INSERT INTO deviations(source,sop_id,revision_id,step_id,run_id,department_id,reported_by,description,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (source, sop["id"], run["revision_id"], entry_row["step_id"], run["id"], sop["department_id"],
         g.user["id"], description, now_ist()))


def _finish_if_clear(db, run, sop):
    """Close the checklist when nothing is waiting for a supervisor. Returns True if closed."""
    rows = entry_rows(db, run["id"])
    if any(e["result"] is None for e in rows) or any(needs_verification(e) for e in rows):
        return False
    pct = compute_compliance(rows)
    db.execute("UPDATE checklist_runs SET status='Verified', compliance_pct=?, verified_at=?, verified_by=? WHERE id=?",
               (pct, now_ist(), g.user["id"], run["id"]))
    return True


# ------------------------------------------------------------------ pages

@bp.route("/checklists")
def index():
    db = get_db()
    u = g.user
    today = today_ist()
    mine = db.execute(
        "SELECT r.*, s.sop_no, v.title, d.name AS dname, d.name_mr AS dname_mr FROM checklist_runs r "
        "JOIN sops s ON s.id=r.sop_id JOIN sop_revisions v ON v.id=r.revision_id JOIN departments d ON d.id=s.department_id "
        "WHERE r.user_id=? AND (r.status IN ('Open','Returned') OR r.run_date=?) ORDER BY r.run_date DESC, r.id DESC",
        (u["id"], today)).fetchall()
    available = []
    if can("run_checklist", u):
        available = db.execute(
            "SELECT s.id, s.sop_no, v.title, v.daily_checklist, d.name AS dname, d.name_mr AS dname_mr FROM sops s "
            "JOIN sop_revisions v ON v.id=s.active_revision_id JOIN departments d ON d.id=s.department_id "
            "WHERE (s.department_id=? OR s.id IN (SELECT sop_id FROM sop_assignments WHERE user_id=?)) "
            "AND EXISTS (SELECT 1 FROM sop_steps WHERE revision_id=v.id) "
            "AND NOT EXISTS (SELECT 1 FROM checklist_runs r WHERE r.revision_id=v.id AND r.user_id=? AND r.run_date=?) "
            "ORDER BY v.daily_checklist DESC, s.sop_no", (u["department_id"] or -1, u["id"], u["id"], today)).fetchall()
    to_verify, team_today, assign_sops, assign_people = [], [], [], []
    if can("verify_checklist", u):
        scope, args = "", []
        if u["role"] != "super_admin":
            scope, args = " AND s.department_id=?", [u["department_id"] or -1]
        to_verify = db.execute(
            "SELECT r.*, s.sop_no, v.title, p.full_name AS person FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
            "JOIN sop_revisions v ON v.id=r.revision_id JOIN users p ON p.id=r.user_id "
            "WHERE r.status='Submitted' AND r.user_id<>?" + scope + " ORDER BY r.run_date, r.id", [u["id"]] + args).fetchall()
        team_today = db.execute(
            "SELECT r.*, s.sop_no, v.title, p.full_name AS person FROM checklist_runs r JOIN sops s ON s.id=r.sop_id "
            "JOIN sop_revisions v ON v.id=r.revision_id JOIN users p ON p.id=r.user_id "
            "WHERE r.run_date=?" + scope + " ORDER BY r.id DESC LIMIT 50", [today] + args).fetchall()
    if can("assign_checklist", u):
        scope, args = "", []
        if u["role"] != "super_admin":
            scope, args = " AND s.department_id=?", [u["department_id"] or -1]
        assign_sops = db.execute(
            "SELECT s.id, s.sop_no, v.title FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
            "WHERE 1=1" + scope + " ORDER BY s.sop_no", args).fetchall()
        pscope, pargs = "", []
        if u["role"] != "super_admin":
            pscope, pargs = " AND department_id=?", [u["department_id"] or -1]
        assign_people = db.execute("SELECT id, full_name, emp_code FROM users WHERE is_active=1 AND "
                                   "role IN ('dept_head','supervisor','employee')" + pscope + " ORDER BY full_name", pargs).fetchall()
    return render_template("checklists.html", mine=mine, available=available, to_verify=to_verify,
                           team_today=team_today, assign_sops=assign_sops, assign_people=assign_people, today=today)


@bp.route("/checklists/start/<int:sop_id>", methods=["POST"])
def start(sop_id):
    db = get_db()
    sop = _sop(db, sop_id)
    if not sop or not can_perform(db, g.user, sop):
        abort(403)
    run_id, created = create_run(db, sop, g.user["id"])
    if created:
        audit(db, "checklist_started", "checklist_run", run_id, f"{sop['sop_no']} {today_ist()}")
    db.commit()
    return redirect(url_for("chk.run_view", run_id=run_id))


@bp.route("/checklists/assign", methods=["POST"])
def assign():
    db = get_db()
    sop = _sop(db, request.form.get("sop_id", type=int) or 0)
    target = db.execute("SELECT * FROM users WHERE id=? AND is_active=1", (request.form.get("user_id", type=int) or 0,)).fetchone()
    if not sop or not target or not can("assign_checklist") or not is_manager(g.user, sop):
        abort(403)
    if not can_perform(db, target, sop):
        flash("This person cannot do this SOP (different department and not assigned, or SOP not active).", "error")
        return redirect(url_for("chk.index"))
    run_date = (request.form.get("run_date") or today_ist())[:10]
    if run_date < today_ist():
        flash("Choose today or a future date.", "error")
        return redirect(url_for("chk.index"))
    run_id, created = create_run(db, sop, target["id"], assigned_by=g.user["id"], run_date=run_date)
    if created:
        notify(db, [target["id"]], "checklist", f"Checklist assigned to you: {sop['sop_no']} ({run_date})",
               url_for("chk.run_view", run_id=run_id))
        audit(db, "checklist_assigned", "checklist_run", run_id, f"{sop['sop_no']} -> {target['emp_code']} {run_date}")
        flash("Checklist assigned.", "ok")
    else:
        flash("This person already has this checklist for that date.", "warn")
    db.commit()
    return redirect(url_for("chk.index"))


@bp.route("/checklist/<int:run_id>")
def run_view(run_id):
    db = get_db()
    run, sop = load_run(run_id)
    u = g.user
    rows = entry_rows(db, run_id)
    manager = is_manager(u, sop)
    owner_or_mgr = run["user_id"] == u["id"] or manager
    can_edit = owner_or_mgr and (can("run_checklist", u) or manager) and run["status"] in ("Open", "Returned")
    answered = sum(1 for e in rows if e["result"] is not None)
    pending_verify = [e for e in rows if needs_verification(e)]
    return render_template("checklist_run.html", run=run, sop=sop, entries=rows, can_edit=can_edit, manager=manager,
                           can_verify=manager and can("verify_checklist", u) and run["status"] in ("Submitted", "Returned"),
                           answered=answered, total=len(rows), pending_verify=len(pending_verify),
                           live_pct=compute_compliance(rows), me=u["id"], needs_verification=needs_verification)


@bp.route("/checklist/<int:run_id>/entry/<int:eid>", methods=["POST"])
def entry_save(run_id, eid):
    db = get_db()
    run, sop = load_run(run_id)
    u = g.user
    if not (run["user_id"] == u["id"] or is_manager(u, sop)) or not (can("run_checklist", u) or is_manager(u, sop)):
        abort(403)
    back = redirect(url_for("chk.run_view", run_id=run_id) + f"#e{eid}")
    if run["status"] not in ("Open", "Returned"):
        flash("This checklist is already submitted.", "error")
        return back
    e = db.execute("SELECT e.*, s.is_critical, s.photo_required FROM checklist_entries e JOIN sop_steps s ON s.id=e.step_id "
                   "WHERE e.id=? AND e.run_id=?", (eid, run_id)).fetchone()
    if not e:
        abort(404)
    if run["status"] == "Returned" and e["verify_result"] != "Rejected":
        flash("Only steps rejected by the supervisor can be changed now.", "error")
        return back
    result = request.form.get("result")
    remarks = (request.form.get("remarks") or "").strip()
    if result not in RESULTS:
        abort(400)
    if result == "Not Completed" and not remarks:
        flash("Write a remark explaining why the step was not completed.", "error")
        return back
    if result == "Not Applicable" and e["is_critical"] and not remarks:
        flash("A critical step marked Not Applicable needs a remark.", "error")
        return back
    photo_name = e["photo_stored_name"]
    f = request.files.get("photo")
    if f and f.filename:
        kind, _ext = core.classify_upload(f.filename)
        if kind != "photo":
            flash("Proof must be a photo (jpg, png, gif or webp).", "error")
            return back
        saved = core.save_upload(f)
        if saved:
            old = photo_name
            photo_name = saved[2]
            if old:
                import os
                try:
                    os.remove(os.path.join(current_app.config["UPLOAD_DIR"], old))
                except OSError:
                    pass
    if result == "Completed" and e["photo_required"] and not photo_name:
        flash("This step needs a photo as proof. Take a photo and try again.", "error")
        return back
    db.execute("UPDATE checklist_entries SET result=?, remarks=?, photo_stored_name=?, marked_by=?, marked_at=?, "
               "verify_result=NULL, verified_by=NULL, verified_at=NULL, verify_remarks=NULL WHERE id=?",
               (result, remarks or None, photo_name, u["id"], now_ist(), eid))
    db.commit()
    return back


@bp.route("/checklist/<int:run_id>/submit", methods=["POST"])
def submit(run_id):
    db = get_db()
    run, sop = load_run(run_id)
    u = g.user
    if not (run["user_id"] == u["id"] or is_manager(u, sop)) or not (can("run_checklist", u) or is_manager(u, sop)):
        abort(403)
    if run["status"] not in ("Open", "Returned"):
        return redirect(url_for("chk.run_view", run_id=run_id))
    rows = entry_rows(db, run_id)
    missing = [e for e in rows if e["result"] is None]
    if missing:
        flash(f"{len(missing)} step(s) are not answered yet. Mark every step Completed, Not Completed or Not Applicable.", "error")
        return redirect(url_for("chk.run_view", run_id=run_id))
    # deviations for steps that were not done (one per step per checklist)
    failed = 0
    for e in rows:
        if e["result"] == "Not Completed":
            failed += 1
            if not db.execute("SELECT 1 FROM deviations WHERE run_id=? AND step_id=? AND source='Checklist'",
                              (run_id, e["step_id"])).fetchone():
                _add_deviation(db, "Checklist", sop, run, e, f"Step {e['step_no']} not completed: {e['remarks']}")
    ts = now_ist()
    pending = [e for e in rows if needs_verification(e)]
    pct = compute_compliance(rows)
    if pending:
        db.execute("UPDATE checklist_runs SET status='Submitted', submitted_at=?, compliance_pct=? WHERE id=?", (ts, pct, run_id))
        notify(db, _supervisors(db, sop, exclude=(run["user_id"], u["id"])), "approval",
               f"Checklist waiting for your verification: {sop['sop_no']} ({run['person']})",
               url_for("chk.run_view", run_id=run_id))
        flash("Submitted. A supervisor must now verify the critical steps.", "ok")
    else:
        db.execute("UPDATE checklist_runs SET status='Verified', submitted_at=?, verified_at=?, compliance_pct=? WHERE id=?",
                   (ts, ts, pct, run_id))
        flash("Checklist completed.", "ok")
    if failed:
        notify(db, _supervisors(db, sop, exclude=(run["user_id"],)), "compliance",
               f"Failed compliance check: {sop['sop_no']} - {failed} step(s) not completed ({run['person']})",
               url_for("chk.run_view", run_id=run_id))
    audit(db, "checklist_submitted", "checklist_run", run_id,
          f"{sop['sop_no']} {run['run_date']} {run['emp_code']} compliance={pct}")
    db.commit()
    return redirect(url_for("chk.run_view", run_id=run_id))


@bp.route("/checklist/<int:run_id>/entry/<int:eid>/verify", methods=["POST"])
def verify(run_id, eid):
    db = get_db()
    run, sop = load_run(run_id)
    u = g.user
    if not can("verify_checklist", u) or not is_manager(u, sop):
        abort(403)
    back = redirect(url_for("chk.run_view", run_id=run_id) + f"#e{eid}")
    if run["status"] not in ("Submitted", "Returned"):
        flash("This checklist is not waiting for verification.", "error")
        return back
    e = db.execute("SELECT e.*, s.is_critical, s.step_no FROM checklist_entries e JOIN sop_steps s ON s.id=e.step_id "
                   "WHERE e.id=? AND e.run_id=?", (eid, run_id)).fetchone()
    if not e:
        abort(404)
    if not needs_verification(e):
        flash("This step does not need verification.", "error")
        return back
    if u["id"] in (e["marked_by"], run["user_id"]):
        flash("You cannot verify work that you did yourself. Another supervisor must verify it.", "error")
        return back
    decision = request.form.get("decision")
    remarks = (request.form.get("remarks") or "").strip()
    if decision not in ("Verified", "Rejected"):
        abort(400)
    ts = now_ist()
    if decision == "Rejected":
        if not remarks:
            flash("Write the reason for rejecting this step.", "error")
            return back
        db.execute("UPDATE checklist_entries SET verify_result='Rejected', verified_by=?, verified_at=?, verify_remarks=?, "
                   "result=NULL WHERE id=?", (u["id"], ts, remarks, eid))
        _add_deviation(db, "Verification", sop, run, e, f"Step {e['step_no']} rejected by supervisor: {remarks}")
        db.execute("UPDATE checklist_runs SET status='Returned' WHERE id=?", (run_id,))
        notify(db, {run["user_id"], e["marked_by"]} - {None}, "compliance",
               f"Step rejected by supervisor in {sop['sop_no']}: redo and submit again",
               url_for("chk.run_view", run_id=run_id))
        audit(db, "checklist_step_rejected", "checklist_entry", eid, f"{sop['sop_no']} step {e['step_no']}: {remarks}")
        flash("Step rejected and sent back. A deviation was recorded.", "warn")
    else:
        db.execute("UPDATE checklist_entries SET verify_result='Verified', verified_by=?, verified_at=?, verify_remarks=? WHERE id=?",
                   (u["id"], ts, remarks or None, eid))
        audit(db, "checklist_step_verified", "checklist_entry", eid, f"{sop['sop_no']} step {e['step_no']}")
        run = db.execute("SELECT * FROM checklist_runs WHERE id=?", (run_id,)).fetchone()
        if run["status"] == "Submitted" and _finish_if_clear(db, run, sop):
            notify(db, [run["user_id"]], "checklist", f"Checklist verified: {sop['sop_no']} ({run['run_date']})",
                   url_for("chk.run_view", run_id=run_id))
            flash("All critical steps verified. Checklist closed.", "ok")
    db.commit()
    return back


@bp.route("/checklist/photo/<int:eid>")
def photo(eid):
    db = get_db()
    e = db.execute("SELECT * FROM checklist_entries WHERE id=?", (eid,)).fetchone()
    if not e or not e["photo_stored_name"]:
        abort(404)
    load_run(e["run_id"])  # enforces who may look
    return send_from_directory(current_app.config["UPLOAD_DIR"], e["photo_stored_name"])

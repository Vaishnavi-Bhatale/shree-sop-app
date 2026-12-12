"""Improvement suggestions (ISO 9001 clause 10.3 continual improvement)."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from core import audit, can, get_db, is_privileged, notify, now_ist, scoped_dept_id, users_with_roles, xlsx_response
from m_common import add_event, dept_ok, events, next_no, save_optional_attachment, send_attachment

bp = Blueprint("imp", __name__)


def _sug(db, sid):
    s = db.execute("SELECT g.*, d.name AS dname, d.name_mr AS dname_mr, so.sop_no, u.full_name AS submitter "
                   "FROM suggestions g LEFT JOIN departments d ON d.id=g.department_id LEFT JOIN sops so ON so.id=g.sop_id "
                   "JOIN users u ON u.id=g.submitted_by WHERE g.id=?", (sid,)).fetchone()
    if not s:
        abort(404)
    u = g.user
    ok = (is_privileged(u) or s["submitted_by"] == u["id"]
          or (u["role"] in ("dept_head", "supervisor") and dept_ok(u, s["department_id"])))
    if not ok:
        abort(403)
    return s


def _can_review(s):
    u = g.user
    return can("review_suggestion") and dept_ok(u, s["department_id"]) and u["id"] != s["submitted_by"]


@bp.route("/improve")
def index():
    db = get_db()
    u = g.user
    status = request.args.get("status", "open")
    sop_id = request.args.get("sop", type=int)
    sql = ("SELECT g.*, so.sop_no, us.full_name AS submitter FROM suggestions g LEFT JOIN sops so ON so.id=g.sop_id "
           "JOIN users us ON us.id=g.submitted_by WHERE 1=1")
    args = []
    if not is_privileged(u):
        if u["role"] in ("dept_head", "supervisor"):
            sql += " AND (g.department_id=? OR g.submitted_by=?)"
            args += [u["department_id"] or -1, u["id"]]
        else:
            sql += " AND g.submitted_by=?"
            args.append(u["id"])
    if status == "open":
        sql += " AND g.status IN ('Submitted','Modification Requested','Approved')"
    if sop_id:
        sql += " AND g.sop_id=?"
        args.append(sop_id)
    rows = db.execute(sql + " ORDER BY g.id DESC LIMIT 300", args).fetchall()
    return render_template("improve_list.html", rows=rows, status=status, sop_id=sop_id)


@bp.route("/export/suggestions.xlsx")
def export():
    if not can("export"):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT g.sug_no,g.status,d.name,so.sop_no,us.full_name,g.existing_problem,g.suggested_improvement,g.expected_benefit,"
           "g.estimated_saving,g.created_at,g.review_note,g.implemented_at FROM suggestions g "
           "LEFT JOIN departments d ON d.id=g.department_id LEFT JOIN sops so ON so.id=g.sop_id JOIN users us ON us.id=g.submitted_by")
    args = []
    if scoped is not None:
        sql += " WHERE g.department_id=?"
        args.append(scoped)
    rows = [tuple(r) for r in db.execute(sql + " ORDER BY g.id", args)]
    audit(db, "export", "suggestions", None, f"{len(rows)} rows")
    db.commit()
    return xlsx_response(["No", "Status", "Department", "SOP", "Submitted by", "Problem", "Suggestion", "Benefit", "Saving",
                          "Date", "Review note", "Implemented"], rows, "Suggestions", "improvement_suggestions.xlsx")


@bp.route("/improve/new", methods=["GET", "POST"])
def new():
    db = get_db()
    u = g.user
    sops = db.execute("SELECT s.id, s.sop_no, s.department_id, v.title FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
                      "WHERE (s.department_id=? OR ?=1) ORDER BY s.sop_no", (u["department_id"] or -1, 1 if is_privileged(u) else 0)).fetchall()
    if request.method == "POST":
        f = request.form
        problem, idea = (f.get("existing_problem") or "").strip(), (f.get("suggested_improvement") or "").strip()
        sop_id = f.get("sop_id", type=int) or None
        sop = next((s for s in sops if s["id"] == sop_id), None) if sop_id else None
        if not problem or not idea:
            flash("Describe the problem and your suggestion.", "error")
        elif sop_id and not sop:
            flash("Choose a valid SOP.", "error")
        else:
            try:
                aname, astored = save_optional_attachment()
            except ValueError as e:
                flash(str(e), "error")
                return render_template("improve_new.html", sops=sops)
            ts = now_ist()
            dept = sop["department_id"] if sop else u["department_id"]
            no = next_no(db, "suggestions", "sug_no", "IMP")
            cur = db.execute(
                "INSERT INTO suggestions(sug_no,submitted_by,department_id,sop_id,existing_problem,current_process,suggested_improvement,"
                "expected_benefit,estimated_saving,attachment_name,attachment_stored_name,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (no, u["id"], dept, sop_id, problem, (f.get("current_process") or "").strip() or None, idea,
                 (f.get("expected_benefit") or "").strip() or None, (f.get("estimated_saving") or "").strip() or None,
                 aname, astored, ts, ts))
            add_event(db, "suggestion", cur.lastrowid, "Suggestion submitted")
            notify(db, [i for i in users_with_roles(db, ["dept_head"], dept) + users_with_roles(db, ["qms_manager"]) if i != u["id"]],
                   "approval", f"New improvement suggestion {no}", url_for("imp.view", sid=cur.lastrowid))
            audit(db, "suggestion_submitted", "suggestion", cur.lastrowid, no)
            db.commit()
            flash("Thank you! Your suggestion was submitted.", "ok")
            return redirect(url_for("imp.view", sid=cur.lastrowid))
    return render_template("improve_new.html", sops=sops)


@bp.route("/improve/<int:sid>")
def view(sid):
    db = get_db()
    s = _sug(db, sid)
    return render_template("improve_view.html", s=s, evs=events(db, "suggestion", sid), can_review=_can_review(s) and s["status"] == "Submitted",
                           can_implement=_can_review(s) and s["status"] == "Approved",
                           can_resubmit=s["submitted_by"] == g.user["id"] and s["status"] == "Modification Requested")


@bp.route("/improve/<int:sid>/file")
def file(sid):
    s = _sug(get_db(), sid)
    if not s["attachment_stored_name"]:
        abort(404)
    return send_attachment(s["attachment_stored_name"])


@bp.route("/improve/<int:sid>/review", methods=["POST"])
def review(sid):
    db = get_db()
    s = _sug(db, sid)
    if s["status"] != "Submitted" or not _can_review(s):
        abort(403)
    decision = request.form.get("decision")
    note = (request.form.get("note") or "").strip()
    if decision not in ("Approved", "Rejected", "Modification Requested"):
        abort(400)
    if decision != "Approved" and not note:
        flash("Give the reason or what must be changed.", "error")
        return redirect(url_for("imp.view", sid=sid))
    db.execute("UPDATE suggestions SET status=?, reviewed_by=?, reviewed_at=?, review_note=?, updated_at=? WHERE id=?",
               (decision, g.user["id"], now_ist(), note or None, now_ist(), sid))
    add_event(db, "suggestion", sid, f"{decision}" + (": " + note[:150] if note else ""))
    notify(db, [s["submitted_by"]], "sop", f"Your suggestion {s['sug_no']}: {decision}", url_for("imp.view", sid=sid))
    audit(db, "suggestion_" + decision.lower().replace(" ", "_"), "suggestion", sid, s["sug_no"])
    db.commit()
    flash("Saved.", "ok")
    return redirect(url_for("imp.view", sid=sid))


@bp.route("/improve/<int:sid>/resubmit", methods=["POST"])
def resubmit(sid):
    db = get_db()
    s = _sug(db, sid)
    if s["status"] != "Modification Requested" or s["submitted_by"] != g.user["id"]:
        abort(403)
    f = request.form
    problem, idea = (f.get("existing_problem") or "").strip(), (f.get("suggested_improvement") or "").strip()
    if not problem or not idea:
        flash("Describe the problem and your suggestion.", "error")
        return redirect(url_for("imp.view", sid=sid))
    db.execute("UPDATE suggestions SET existing_problem=?, suggested_improvement=?, expected_benefit=?, estimated_saving=?, "
               "status='Submitted', updated_at=? WHERE id=?",
               (problem, idea, (f.get("expected_benefit") or "").strip() or None, (f.get("estimated_saving") or "").strip() or None,
                now_ist(), sid))
    add_event(db, "suggestion", sid, "Re-submitted after changes")
    notify(db, [i for i in users_with_roles(db, ["dept_head"], s["department_id"]) if i != g.user["id"]], "approval",
           f"Suggestion {s['sug_no']} re-submitted", url_for("imp.view", sid=sid))
    db.commit()
    flash("Re-submitted.", "ok")
    return redirect(url_for("imp.view", sid=sid))


@bp.route("/improve/<int:sid>/implement", methods=["POST"])
def implement(sid):
    db = get_db()
    s = _sug(db, sid)
    if s["status"] != "Approved" or not _can_review(s):
        abort(403)
    note = (request.form.get("note") or "").strip()
    if not note:
        flash("Write what was changed (for example the new SOP revision).", "error")
        return redirect(url_for("imp.view", sid=sid))
    db.execute("UPDATE suggestions SET status='Implemented', implemented_by=?, implemented_at=?, implemented_note=?, updated_at=? WHERE id=?",
               (g.user["id"], now_ist(), note, now_ist(), sid))
    add_event(db, "suggestion", sid, "Implemented: " + note[:150])
    notify(db, [s["submitted_by"]], "sop", f"Your suggestion {s['sug_no']} was implemented. Thank you!", url_for("imp.view", sid=sid))
    audit(db, "suggestion_implemented", "suggestion", sid, s["sug_no"])
    db.commit()
    flash("Marked as implemented.", "ok")
    return redirect(url_for("imp.view", sid=sid))

"""Comments on records and the Help board (version 3.2).

* Comments: a conversation under an SOP revision, NCR, CAPA, suggestion, complaint or register record. Whoever may open the
  record may comment; the owner and earlier commenters get a bell notification. Comments cannot be edited or deleted.
* Help board: any user posts a problem or question (optionally with a photo), people answer in comments, and the poster,
  department head or QMS marks it Solved with a short solution. Visible to the poster's department, or to everyone if shared.
"""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import m_capa
import m_complaints
import m_improve
import m_registers as R
from core import audit, can_view_rev, get_db, is_privileged, notify, now_ist, today_ist, users_with_roles
from m_common import dept_ok, next_no, save_optional_attachment, send_attachment

bp = Blueprint("dsc", __name__)
MAX_LEN = 2000


# ------------------------------------------------------------------ per-record access (reuses each module's own rule)

def _help(db, hid):
    h = db.execute("SELECT h.*, d.name AS dname, d.name_mr AS dname_mr, u.full_name AS poster, sb.full_name AS solver, "
                   "s.sop_no FROM help_threads h LEFT JOIN departments d ON d.id=h.department_id "
                   "JOIN users u ON u.id=h.created_by LEFT JOIN users sb ON sb.id=h.solved_by LEFT JOIN sops s ON s.id=h.sop_id "
                   "WHERE h.id=?", (hid,)).fetchone()
    if not h:
        abort(404)
    u = g.user
    if not (is_privileged(u) or u["role"] == "qms_manager" or h["is_public"] or h["created_by"] == u["id"]
            or (h["department_id"] is not None and h["department_id"] == u["department_id"])):
        abort(403)
    return h


def _rev(db, rid):
    rev = db.execute("SELECT * FROM sop_revisions WHERE id=?", (rid,)).fetchone()
    if not rev:
        abort(404)
    sop = db.execute("SELECT * FROM sops WHERE id=?", (rev["sop_id"],)).fetchone()
    if not can_view_rev(db, g.user, rev, sop):
        abort(403)
    return rev, sop


def resolve(db, entity, eid):
    """-> (label, url, user ids to notify). Aborts 403/404 when the current user may not open the record."""
    u = g.user
    if entity == "help":
        h = _help(db, eid)
        t = {h["created_by"]} | set(users_with_roles(db, ["dept_head"], h["department_id"]) if h["department_id"] else [])
        return h["thread_no"], url_for("dsc.view", hid=eid), t
    if entity == "rev":
        rev, sop = _rev(db, eid)
        t = {rev["created_by"]} | set(users_with_roles(db, ["dept_head"], sop["department_id"]))
        return f"{sop['sop_no']} Rev {rev['rev_no']}", url_for("rev_view", rev_id=eid), t
    if entity == "ncr":
        n = m_capa._ncr(db, eid)
        return n["ncr_no"], url_for("qa.ncr_view", ncr_id=eid), {n["raised_by"]} | set(users_with_roles(db, ["dept_head"], n["department_id"]))
    if entity == "capa":
        c = m_capa._capa(db, eid)
        return c["capa_no"], url_for("qa.capa_view", capa_id=eid), {c["responsible_user_id"], c["created_by"]}
    if entity == "suggestion":
        s = m_improve._sug(db, eid)
        return s["sug_no"], url_for("imp.view", sid=eid), {s["submitted_by"]} | set(users_with_roles(db, ["dept_head"], s["department_id"]))
    if entity == "complaint":
        c = m_complaints._cpl(db, eid)
        return c["complaint_no"], url_for("cpl.view", cid=eid), {c["logged_by"]} | set(users_with_roles(db, ["dept_head"], c["department_id"]))
    if entity.startswith("reg:"):
        reg = entity[4:]
        cfg = R._cfg(reg)
        r = R._record(db, reg, eid)
        if not R._visible(cfg, r):
            abort(403)
        t = {r["created_by"]}
        if r["owner_id"]:
            t.add(r["owner_id"])
        return r["rec_no"], url_for("reg.view", reg=reg, rid=eid), t
    abort(404)


# ------------------------------------------------------------------ comments

@bp.app_context_processor
def _inject():
    def comments_for(entity, eid):
        return get_db().execute("SELECT * FROM comments WHERE entity=? AND entity_id=? ORDER BY id", (entity, eid)).fetchall()
    return dict(comments_for=comments_for)


@bp.route("/comment/<path:entity>/<int:eid>", methods=["POST"])
def add_comment(entity, eid):
    db = get_db()
    label, url, targets = resolve(db, entity, eid)
    body = (request.form.get("body") or "").strip()
    if not body:
        flash("Write a comment first.", "error")
        return redirect(url)
    if len(body) > MAX_LEN:
        flash(f"The comment is too long (limit {MAX_LEN} characters).", "error")
        return redirect(url)
    if entity == "help" and _help(db, eid)["status"] == "Solved":
        flash("This question is marked Solved. Reopen it to add more comments.", "error")
        return redirect(url)
    try:
        aname, astored = save_optional_attachment()
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url)
    u = g.user
    cur = db.execute("INSERT INTO comments(entity,entity_id,user_id,user_name,body,attachment_name,attachment_stored_name,created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)", (entity, eid, u["id"], u["full_name"], body, aname, astored, now_ist()))
    earlier = {r["user_id"] for r in db.execute("SELECT DISTINCT user_id FROM comments WHERE entity=? AND entity_id=?", (entity, eid))}
    notify(db, [i for i in (targets | earlier) if i != u["id"]], "comment", f"{u['full_name']} commented on {label}", url)
    audit(db, "comment_added", entity, eid, f"{label} (comment {cur.lastrowid})")
    db.commit()
    flash("Comment added.", "ok")
    return redirect(url + "#comments")


@bp.route("/comment/<int:cid>/file")
def comment_file(cid):
    db = get_db()
    c = db.execute("SELECT * FROM comments WHERE id=?", (cid,)).fetchone()
    if not c or not c["attachment_stored_name"]:
        abort(404)
    resolve(db, c["entity"], c["entity_id"])
    return send_attachment(c["attachment_stored_name"])


# ------------------------------------------------------------------ help board

def _can_close(h):
    u = g.user
    return (u["id"] == h["created_by"] or u["role"] in ("super_admin", "management", "qms_manager")
            or (u["role"] == "dept_head" and dept_ok(u, h["department_id"])))


@bp.route("/help")
def index():
    db = get_db()
    u = g.user
    status = request.args.get("status", "open")
    q = (request.args.get("q") or "").strip()
    sql = ("SELECT h.*, d.name AS dname, d.name_mr AS dname_mr, us.full_name AS poster, "
           "(SELECT COUNT(*) FROM comments c WHERE c.entity='help' AND c.entity_id=h.id) AS ncomments "
           "FROM help_threads h LEFT JOIN departments d ON d.id=h.department_id JOIN users us ON us.id=h.created_by WHERE 1=1")
    args = []
    if not (is_privileged(u) or u["role"] == "qms_manager"):
        sql += " AND (h.is_public=1 OR h.created_by=? OR h.department_id=?)"
        args += [u["id"], u["department_id"] if u["department_id"] is not None else -1]
    if status == "open":
        sql += " AND h.status='Open'"
    elif status == "solved":
        sql += " AND h.status='Solved'"
    if q:
        sql += " AND (h.title LIKE ? OR h.body LIKE ? OR h.thread_no LIKE ? OR h.solution LIKE ?)"
        args += [f"%{q}%"] * 4
    rows = db.execute(sql + " ORDER BY h.status='Solved', h.id DESC LIMIT 200", args).fetchall()
    return render_template("help_list.html", rows=rows, status=status, q=q)


@bp.route("/help/new", methods=["GET", "POST"])
def new():
    db = get_db()
    u = g.user
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    sops = db.execute("SELECT s.id, s.sop_no, r.title FROM sops s JOIN sop_revisions r ON r.id=s.active_revision_id "
                      "ORDER BY s.sop_no").fetchall()
    if request.method == "POST":
        f = request.form
        title, body = (f.get("title") or "").strip(), (f.get("body") or "").strip()
        dept = u["department_id"]
        if dept is None:
            dept = f.get("department_id", type=int)
        sop_id = f.get("sop_id", type=int)
        err = None
        if not title or not body:
            err = "Enter a short title and describe the problem or question."
        elif len(title) > 150 or len(body) > 4000:
            err = "The title or description is too long."
        elif dept is None:
            err = "Choose a department."
        elif sop_id and sop_id not in {s["id"] for s in sops}:
            err = "Choose an SOP from the list."
        if not err:
            try:
                aname, astored = save_optional_attachment()
            except ValueError as e:
                err = str(e)
        if err:
            flash(err, "error")
            return render_template("help_new.html", depts=depts, sops=sops, form=f)
        no = next_no(db, "help_threads", "thread_no", "HLP")
        cur = db.execute("INSERT INTO help_threads(thread_no,title,body,department_id,sop_id,is_public,created_by,created_at,"
                         "attachment_name,attachment_stored_name) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (no, title, body, dept, sop_id or None, 1 if f.get("is_public") else 0, u["id"], now_ist(), aname, astored))
        targets = set(users_with_roles(db, ["dept_head", "supervisor"], dept)) | set(users_with_roles(db, ["qms_manager"]))
        notify(db, [i for i in targets if i != u["id"]], "comment", f"New help request {no}: {title[:60]}", url_for("dsc.view", hid=cur.lastrowid))
        audit(db, "help_posted", "help", cur.lastrowid, f"{no}: {title[:100]}")
        db.commit()
        flash("Your question was posted.", "ok")
        return redirect(url_for("dsc.view", hid=cur.lastrowid))
    return render_template("help_new.html", depts=depts, sops=sops, form={})


@bp.route("/help/<int:hid>")
def view(hid):
    db = get_db()
    h = _help(db, hid)
    return render_template("help_view.html", h=h, can_close=_can_close(h))


@bp.route("/help/<int:hid>/file")
def file(hid):
    h = _help(get_db(), hid)
    if not h["attachment_stored_name"]:
        abort(404)
    return send_attachment(h["attachment_stored_name"])


@bp.route("/help/<int:hid>/solve", methods=["POST"])
def solve(hid):
    db = get_db()
    h = _help(db, hid)
    if not _can_close(h):
        abort(403)
    if h["status"] != "Open":
        flash("It is already marked Solved.", "warn")
        return redirect(url_for("dsc.view", hid=hid))
    sol = (request.form.get("solution") or "").strip()
    if len(sol) < 3:
        flash("Write the solution or answer in a few words before marking it Solved.", "error")
        return redirect(url_for("dsc.view", hid=hid))
    db.execute("UPDATE help_threads SET status='Solved', solution=?, solved_by=?, solved_at=? WHERE id=?",
               (sol[:2000], g.user["id"], now_ist(), hid))
    notify(db, [i for i in {h["created_by"]} if i != g.user["id"]], "comment", f"{h['thread_no']} was marked Solved",
           url_for("dsc.view", hid=hid))
    audit(db, "help_solved", "help", hid, h["thread_no"])
    db.commit()
    flash("Marked as Solved.", "ok")
    return redirect(url_for("dsc.view", hid=hid))


@bp.route("/help/<int:hid>/reopen", methods=["POST"])
def reopen(hid):
    db = get_db()
    h = _help(db, hid)
    if not _can_close(h):
        abort(403)
    if h["status"] == "Solved":
        db.execute("UPDATE help_threads SET status='Open', solution=NULL, solved_by=NULL, solved_at=NULL WHERE id=?", (hid,))
        audit(db, "help_reopened", "help", hid, h["thread_no"])
        db.commit()
        flash("Reopened.", "ok")
    return redirect(url_for("dsc.view", hid=hid))

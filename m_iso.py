"""ISO 9001 clause mapping. Every SOP can be tagged with the clauses it provides evidence for."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, can, get_db, same_dept

bp = Blueprint("iso", __name__)


@bp.route("/iso")
def index():
    if not can("view_iso"):
        abort(403)
    db = get_db()
    edition = request.args.get("edition", "all")
    clauses = db.execute("SELECT * FROM iso_clauses ORDER BY sort_order").fetchall()
    tags = {}
    scoped = core.scoped_dept_id()
    sql = ("SELECT sc.clause_id, s.id AS sop_id, s.sop_no, v.title, v.status, v.id AS rev_id FROM sop_clauses sc "
           "JOIN sops s ON s.id=sc.sop_id JOIN sop_revisions v ON v.id=COALESCE(s.active_revision_id,(SELECT MAX(id) FROM sop_revisions WHERE sop_id=s.id))")
    args = []
    if scoped is not None:
        sql += " WHERE s.department_id=?"
        args.append(scoped)
    for r in db.execute(sql + " ORDER BY s.sop_no", args):
        tags.setdefault(r["clause_id"], []).append(r)
    if edition in ("2015", "2026"):
        clauses = [c for c in clauses if c["edition"] in ("both", edition)]
    covered = sum(1 for c in clauses if "." in c["code"] and c["id"] in tags)
    total = sum(1 for c in clauses if "." in c["code"])
    return render_template("iso.html", clauses=clauses, tags=tags, edition=edition, covered=covered, total=total)


@bp.route("/sop/<int:sop_id>/clauses", methods=["POST"])
def set_clauses(sop_id):
    db = get_db()
    sop = db.execute("SELECT * FROM sops WHERE id=?", (sop_id,)).fetchone()
    if not sop:
        abort(404)
    u = g.user
    if not can("tag_iso", u) or (u["role"] == "dept_head" and not same_dept(u, sop["department_id"])):
        abort(403)
    ids = {int(x) for x in request.form.getlist("clause") if x.isdigit()}
    valid = {r["id"] for r in db.execute("SELECT id FROM iso_clauses")}
    ids &= valid
    db.execute("DELETE FROM sop_clauses WHERE sop_id=?", (sop_id,))
    for cid in ids:
        db.execute("INSERT INTO sop_clauses(sop_id,clause_id) VALUES (?,?)", (sop_id, cid))
    audit(db, "sop_iso_tags", "sop", sop_id, f"{sop['sop_no']}: {len(ids)} clause(s)")
    db.commit()
    flash("ISO clause tags saved.", "ok")
    rid = sop["active_revision_id"] or db.execute("SELECT MAX(id) FROM sop_revisions WHERE sop_id=?", (sop_id,)).fetchone()[0]
    return redirect(url_for("rev_view", rev_id=request.form.get("rev_id", type=int) or rid))


@bp.route("/export/iso-map.xlsx")
def export():
    if not can("view_iso"):
        abort(403)
    db = get_db()
    rows = [tuple(r) for r in db.execute(
        "SELECT c.code, c.title, COALESCE(s.sop_no,''), COALESCE(v.title,''), COALESCE(v.status,'') FROM iso_clauses c "
        "LEFT JOIN sop_clauses sc ON sc.clause_id=c.id LEFT JOIN sops s ON s.id=sc.sop_id "
        "LEFT JOIN sop_revisions v ON v.id=COALESCE(s.active_revision_id,(SELECT MAX(id) FROM sop_revisions WHERE sop_id=s.id)) "
        "ORDER BY c.sort_order, s.sop_no")]
    audit(db, "export", "iso_map", None, f"{len(rows)} rows")
    db.commit()
    return core.xlsx_response(["ISO 9001 Clause", "Clause Title", "SOP No", "SOP Title", "Status"], rows, "ISO Map",
                              f"ISO_Clause_Map_{core.today_ist()}.xlsx")

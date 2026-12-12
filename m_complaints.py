"""Customer complaints (ISO 9001 clauses 8.2.1 and 9.1.2): received -> investigated -> responded -> closed."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from core import audit, can, get_db, is_privileged, notify, now_ist, scoped_dept_id, today_ist, users_with_roles, xlsx_response
from m_capa import SEVERITIES, _insert_ncr
from m_common import add_event, dept_ok, events, next_no, save_optional_attachment, send_attachment

bp = Blueprint("cpl", __name__)


def _cpl(db, cid):
    c = db.execute("SELECT c.*, d.name AS dname, d.name_mr AS dname_mr, u.full_name AS logger FROM complaints c "
                   "LEFT JOIN departments d ON d.id=c.department_id JOIN users u ON u.id=c.logged_by WHERE c.id=?", (cid,)).fetchone()
    if not c:
        abort(404)
    if not can("log_complaint") or not (dept_ok(g.user, c["department_id"]) or c["logged_by"] == g.user["id"]):
        abort(403)
    return c


def _can_manage(c):
    u = g.user
    return u["role"] in ("super_admin", "management", "qms_manager") or (u["role"] == "dept_head" and dept_ok(u, c["department_id"]))


@bp.route("/complaints")
def index():
    if not can("log_complaint"):
        abort(403)
    db = get_db()
    status = request.args.get("status", "open")
    sql = ("SELECT c.*, d.name AS dname, d.name_mr AS dname_mr FROM complaints c LEFT JOIN departments d ON d.id=c.department_id WHERE 1=1")
    args = []
    scoped = scoped_dept_id()
    if scoped is not None:
        sql += " AND (c.department_id=? OR c.logged_by=?)"
        args += [scoped, g.user["id"]]
    if status == "open":
        sql += " AND c.status<>'Closed'"
    rows = db.execute(sql + " ORDER BY c.id DESC LIMIT 300", args).fetchall()
    return render_template("complaints.html", rows=rows, status=status, today=today_ist())


@bp.route("/export/complaints.xlsx")
def export():
    if not can("log_complaint"):
        abort(403)
    db = get_db()
    scoped = scoped_dept_id()
    sql = ("SELECT c.complaint_no,c.received_date,c.customer_name,c.contact,c.product,c.reference_no,c.severity,c.status,d.name,"
           "c.description,c.investigation,c.response_text,c.response_date,c.closure_note,c.closed_at FROM complaints c "
           "LEFT JOIN departments d ON d.id=c.department_id")
    args = []
    if scoped is not None:
        sql += " WHERE c.department_id=?"
        args.append(scoped)
    rows = [tuple(r) for r in db.execute(sql + " ORDER BY c.id", args)]
    audit(db, "export", "complaints", None, f"{len(rows)} rows")
    db.commit()
    return xlsx_response(["No", "Received", "Customer", "Contact", "Product", "Reference", "Severity", "Status", "Department",
                          "Complaint", "Investigation", "Response", "Response date", "Closure note", "Closed"], rows, "Complaints",
                         "complaints_register.xlsx")


@bp.route("/complaints/new", methods=["GET", "POST"])
def new():
    if not can("log_complaint"):
        abort(403)
    db = get_db()
    u = g.user
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    if request.method == "POST":
        f = request.form
        name, desc = (f.get("customer_name") or "").strip(), (f.get("description") or "").strip()
        dept_id = f.get("department_id", type=int) or u["department_id"]
        date = (f.get("received_date") or today_ist())[:10]
        sev = f.get("severity") if f.get("severity") in SEVERITIES else "Minor"
        if not name or not desc or not any(d["id"] == dept_id for d in depts):
            flash("Customer name, complaint and responsible department are required.", "error")
        elif date > today_ist():
            flash("The received date cannot be in the future.", "error")
        else:
            try:
                aname, astored = save_optional_attachment()
            except ValueError as e:
                flash(str(e), "error")
                return render_template("complaint_new.html", depts=depts, today=today_ist())
            no = next_no(db, "complaints", "complaint_no", "CMP")
            cur = db.execute(
                "INSERT INTO complaints(complaint_no,received_date,customer_name,contact,product,reference_no,description,severity,"
                "department_id,logged_by,attachment_name,attachment_stored_name,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (no, date, name, (f.get("contact") or "").strip() or None, (f.get("product") or "").strip() or None,
                 (f.get("reference_no") or "").strip() or None, desc, sev, dept_id, u["id"], aname, astored, now_ist()))
            add_event(db, "complaint", cur.lastrowid, f"Complaint logged ({sev})")
            targets = set(users_with_roles(db, ["dept_head"], dept_id)) | set(users_with_roles(db, ["qms_manager"]))
            notify(db, [i for i in targets if i != u["id"]], "compliance", f"Customer complaint {no}: {name}",
                   url_for("cpl.view", cid=cur.lastrowid))
            audit(db, "complaint_logged", "complaint", cur.lastrowid, no)
            db.commit()
            flash("Complaint logged.", "ok")
            return redirect(url_for("cpl.view", cid=cur.lastrowid))
    return render_template("complaint_new.html", depts=depts, today=today_ist())


@bp.route("/complaints/<int:cid>")
def view(cid):
    db = get_db()
    c = _cpl(db, cid)
    ncrs = db.execute("SELECT id, ncr_no, status FROM ncr WHERE complaint_id=?", (cid,)).fetchall()
    return render_template("complaint_view.html", c=c, ncrs=ncrs, evs=events(db, "complaint", cid), can_manage=_can_manage(c),
                           can_ncr=can("raise_ncr") and c["status"] != "Closed", severities=SEVERITIES, today=today_ist())


@bp.route("/complaints/<int:cid>/file")
def file(cid):
    c = _cpl(get_db(), cid)
    if not c["attachment_stored_name"]:
        abort(404)
    return send_attachment(c["attachment_stored_name"])


@bp.route("/complaints/<int:cid>/investigate", methods=["POST"])
def investigate(cid):
    db = get_db()
    c = _cpl(db, cid)
    if c["status"] not in ("Received", "Under Investigation"):
        abort(403)
    text = (request.form.get("investigation") or "").strip()
    if not text:
        flash("Write what was found in the investigation.", "error")
    else:
        db.execute("UPDATE complaints SET investigation=?, investigated_by=?, status='Under Investigation' WHERE id=?",
                   (text, g.user["id"], cid))
        add_event(db, "complaint", cid, "Investigation recorded: " + text[:150])
        db.commit()
        flash("Saved.", "ok")
    return redirect(url_for("cpl.view", cid=cid))


@bp.route("/complaints/<int:cid>/respond", methods=["POST"])
def respond(cid):
    db = get_db()
    c = _cpl(db, cid)
    if c["status"] != "Under Investigation" or not c["investigation"]:
        flash("Record the investigation before the reply to the customer.", "error")
        return redirect(url_for("cpl.view", cid=cid))
    text = (request.form.get("response_text") or "").strip()
    date = (request.form.get("response_date") or today_ist())[:10]
    if not text or date > today_ist() or date < c["received_date"]:
        flash("Write the reply and give a valid date (not before the complaint, not in the future).", "error")
        return redirect(url_for("cpl.view", cid=cid))
    db.execute("UPDATE complaints SET response_text=?, response_date=?, responded_by=?, status='Responded' WHERE id=?",
               (text, date, g.user["id"], cid))
    add_event(db, "complaint", cid, "Reply sent to customer: " + text[:150])
    db.commit()
    flash("Saved.", "ok")
    return redirect(url_for("cpl.view", cid=cid))


@bp.route("/complaints/<int:cid>/close", methods=["POST"])
def close(cid):
    db = get_db()
    c = _cpl(db, cid)
    if c["status"] != "Responded" or not _can_manage(c):
        abort(403)
    note = (request.form.get("note") or "").strip()
    open_ncr = db.execute("SELECT 1 FROM ncr WHERE complaint_id=? AND status<>'Closed'", (cid,)).fetchone()
    if not note:
        flash("Write the closure note (customer satisfied? action taken?).", "error")
    elif open_ncr:
        flash("Close the NCR raised for this complaint first.", "error")
    else:
        db.execute("UPDATE complaints SET status='Closed', closure_note=?, closed_by=?, closed_at=? WHERE id=?",
                   (note, g.user["id"], now_ist(), cid))
        add_event(db, "complaint", cid, "Closed: " + note[:150])
        audit(db, "complaint_closed", "complaint", cid, c["complaint_no"])
        db.commit()
        flash("Complaint closed.", "ok")
    return redirect(url_for("cpl.view", cid=cid))


@bp.route("/complaints/<int:cid>/ncr", methods=["POST"])
def to_ncr(cid):
    db = get_db()
    c = _cpl(db, cid)
    if not can("raise_ncr") or c["status"] == "Closed":
        abort(403)
    sev = request.form.get("severity") if request.form.get("severity") in SEVERITIES else c["severity"]
    nid, no = _insert_ncr(db, source="Complaint", title=f"{c['complaint_no']}: {c['customer_name']}", description=c["description"],
                          severity=sev, dept_id=c["department_id"], sop_id=None, containment=None, complaint_id=cid)
    add_event(db, "complaint", cid, f"NCR {no} raised")
    db.commit()
    flash(f"NCR {no} raised.", "ok")
    return redirect(url_for("qa.ncr_view", ncr_id=nid))

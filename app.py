"""SHREE SOP - Standardization & Continuous Improvement System
Standardize Every Process. Improve Every Day.

Run:  python app.py        (then open http://localhost:5000)
"""
import io
import os
import secrets
import sqlite3
from datetime import datetime, timedelta

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,
                   send_file, send_from_directory, session, url_for)
from markupsafe import Markup, escape
from werkzeug.security import check_password_hash, generate_password_hash

import core
from core import (PERMS, ROLES, STATUSES, audit, can, can_activate_rev, can_approve_rev,
                  can_edit_rev, can_review_rev, can_view_rev, create_acks, get_db, is_assigned,
                  is_privileged, next_sop_no, notify, now_ist, same_dept, scoped_dept_id, sync_user_acks,
                  today_ist, users_with_roles, xlsx_response)
from i18n import translate
from migrations import ensure_schema

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_DEPARTMENTS = [
    ("PUR", "Purchase & Procurement", "खरेदी व प्रोक्युअरमेंट"),
    ("SAL", "Sales & Marketing", "विक्री व विपणन"),
    ("ENG", "Design & Engineering", "डिझाइन व अभियांत्रिकी"),
    ("LSR", "Laser Cutting", "लेसर कटिंग"),
    ("CNC", "CNC Bending", "सीएनसी बेंडिंग"),
    ("FAB", "Fabrication & Welding", "फॅब्रिकेशन व वेल्डिंग"),
    ("GRD", "Grinding & Finishing", "ग्रायंडिंग व फिनिशिंग"),
    ("PWC", "Powder Coating", "पावडर कोटिंग"),
    ("ASM", "Assembly", "असेंब्ली"),
    ("QC", "Quality Control", "गुणवत्ता नियंत्रण"),
    ("PKG", "Packing & Dispatch", "पॅकिंग व डिस्पॅच"),
    ("STR", "Stores & Inventory", "स्टोअर्स व साठा व्यवस्थापन"),
    ("ACC", "Accounts & Finance", "लेखा व वित्त"),
    ("HR", "HR & Administration", "मनुष्यबळ व प्रशासन"),
    ("MNT", "Maintenance", "देखभाल"),
]

PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def temp_password():
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(8))


# =============================================================== app factory

def create_app(db_path=None):
    app = Flask(__name__)
    instance = os.path.join(BASE_DIR, "instance")
    os.makedirs(instance, exist_ok=True)

    app.config["DATABASE"] = db_path or os.environ.get("SOP_DB") or os.path.join(instance, "shree_sop.db")
    app.config["UPLOAD_DIR"] = os.path.join(os.path.dirname(app.config["DATABASE"]), "uploads")
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)
    app.config["MAX_CONTENT_LENGTH"] = core.MAX_UPLOAD_MB * 1024 * 1024
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=12)
    app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SOP_HTTPS") == "1"

    # persistent secret key (generated once, never committed to code)
    key_file = os.path.join(os.path.dirname(app.config["DATABASE"]), "secret_key")
    if os.path.exists(key_file):
        app.secret_key = open(key_file).read().strip()
    else:
        app.secret_key = secrets.token_hex(32)
        with open(key_file, "w") as fh:
            fh.write(app.secret_key)
        try:
            os.chmod(key_file, 0o600)
        except OSError:
            pass

    app.teardown_appcontext(core.close_db)
    init_database(app)
    register_hooks(app)
    register_routes(app)
    from m_checklist import bp as chk_bp
    from m_compliance import bp as cmp_bp
    from m_audit import bp as aud_bp
    from m_iso import bp as iso_bp
    from m_capa import bp as qa_bp
    from m_improve import bp as imp_bp
    from m_complaints import bp as cpl_bp
    from m_registers import bp as reg_bp
    from m_kpi import bp as kpi_bp
    from m_csvimport import bp as csv_bp
    from m_discuss import bp as dsc_bp
    for bp in (chk_bp, cmp_bp, aud_bp, iso_bp, qa_bp, imp_bp, cpl_bp, reg_bp, kpi_bp, csv_bp, dsc_bp):
        app.register_blueprint(bp)
    return app


def init_database(app):
    status = ensure_schema(app.config["DATABASE"], os.path.join(BASE_DIR, "schema.sql"))
    if "upgraded" in status:
        print("*** " + status)
    con = sqlite3.connect(app.config["DATABASE"])
    con.row_factory = sqlite3.Row
    ts = now_ist()
    if con.execute("SELECT COUNT(*) FROM departments").fetchone()[0] == 0:
        for i, (code, name, mr) in enumerate(DEFAULT_DEPARTMENTS, 1):
            con.execute("INSERT INTO departments(code,name,name_mr,sort_order,created_at) VALUES (?,?,?,?,?)",
                        (code, name, mr, i, ts))
    if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        pw = temp_password()
        con.execute("INSERT INTO users(emp_code,full_name,role,password_hash,must_change_password,created_at) "
                    "VALUES ('ADMIN','System Administrator','super_admin',?,1,?)",
                    (generate_password_hash(pw), ts))
        cred = os.path.join(os.path.dirname(app.config["DATABASE"]), "FIRST_RUN_CREDENTIALS.txt")
        with open(cred, "w") as fh:
            fh.write("SHREE SOP first-run login\nLogin ID : ADMIN\nPassword : %s\n"
                     "You must change this password at first login. Delete this file afterwards.\n" % pw)
        print("=" * 60)
        print(" First run: Super Admin created")
        print("   Login ID : ADMIN")
        print("   Password : %s" % pw)
        print("   (also saved in %s)" % cred)
        print("=" * 60)
    con.commit()
    con.close()


# =============================================================== hooks

PUBLIC_ENDPOINTS = {"login", "static", "set_lang"}
PASSWORD_EXEMPT = {"change_password", "logout", "static", "set_lang"}


def register_hooks(app):
    @app.before_request
    def load_user():
        g.user = None
        uid = session.get("uid")
        if uid:
            u = get_db().execute("SELECT * FROM users WHERE id=? AND is_active=1", (uid,)).fetchone()
            if u:
                g.user = u
            else:
                session.clear()
        ep = request.endpoint
        if ep is None:
            return
        if g.user is not None and ep != "static":
            from m_jobs import run_daily_if_due
            run_daily_if_due(get_db())
        if g.user is None and ep not in PUBLIC_ENDPOINTS:
            return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))
        if g.user and g.user["must_change_password"] and ep not in PASSWORD_EXEMPT:
            return redirect(url_for("change_password"))

    @app.before_request
    def csrf_protect():
        if request.method == "POST":
            token = session.get("_csrf")
            if not token or not secrets.compare_digest(token, request.form.get("_csrf", "")):
                abort(400, "Session expired or invalid form. Please go back, refresh and try again.")

    @app.after_request
    def security_headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; media-src 'self'; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")
        if g.get("user") is not None:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.context_processor
    def inject():
        lang = session.get("lang", "en")

        def _(s):
            return translate(s, lang)

        def dname(d, prefix=""):
            """Department name in the current language. Works with any row that has name/name_mr."""
            if d is None:
                return "-"
            name = d[prefix + "name"]
            mr = d[prefix + "name_mr"]
            return mr if (lang == "mr" and mr) else name

        unread = 0
        if g.get("user"):
            unread = get_db().execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                                      (g.user["id"],)).fetchone()[0]
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_hex(16)
        return dict(app_version=core.APP_VERSION, require_video=core.REQUIRE_VIDEO, _=_, lang=lang, dname=dname, can=can, unread=unread, STATUSES=STATUSES, ROLES=ROLES,
                    csrf_token=session["_csrf"], current_user=g.get("user"),
                    csrf_input=Markup('<input type="hidden" name="_csrf" value="%s">' % session["_csrf"]))

    @app.template_filter("fdt")
    def fdt(v):
        if not v:
            return "-"
        try:
            return datetime.strptime(v, "%Y-%m-%d %H:%M:%S").strftime("%d %b %Y, %I:%M %p")
        except ValueError:
            return v

    @app.template_filter("fdate")
    def fdate(v):
        if not v:
            return "-"
        try:
            return datetime.strptime(v[:10], "%Y-%m-%d").strftime("%d %b %Y")
        except ValueError:
            return v

    @app.template_filter("lines")
    def lines(v):
        return [x.strip() for x in (v or "").splitlines() if x.strip()]

    @app.template_filter("para")
    def para(v):
        return Markup("<br>".join(str(escape(x)) for x in (v or "").splitlines()))

    @app.errorhandler(403)
    def e403(_e):
        return render_template("error.html", code=403, msg="You do not have permission to do this."), 403

    @app.errorhandler(404)
    def e404(_e):
        return render_template("error.html", code=404, msg="Page not found."), 404

    @app.errorhandler(400)
    def e400(e):
        return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request.")), 400

    @app.errorhandler(413)
    def e413(_e):
        return render_template("error.html", code=413, msg="File too large (limit 300 MB)."), 413


# =============================================================== helpers

def require(action):
    if not can(action):
        abort(403)


def load_rev(rev_id):
    db = get_db()
    rev = db.execute("SELECT * FROM sop_revisions WHERE id=?", (rev_id,)).fetchone()
    if not rev:
        abort(404)
    sop = db.execute("SELECT s.*, d.name AS dept_name, d.name_mr AS dept_name_mr, d.code AS dept_code "
                     "FROM sops s JOIN departments d ON d.id=s.department_id WHERE s.id=?",
                     (rev["sop_id"],)).fetchone()
    if not can_view_rev(db, g.user, rev, sop):
        abort(403)
    return rev, sop


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return None


def user_name(db, uid):
    if not uid:
        return None
    r = db.execute("SELECT full_name FROM users WHERE id=?", (uid,)).fetchone()
    return r["full_name"] if r else None


def parse_rev_form(f):
    """Read the SOP form. Returns (fields, steps, quiz, errors)."""
    keys = ["title", "process_name", "purpose", "scope", "responsibility", "tools_materials",
            "quality_checkpoints", "safety_precautions", "expected_output", "common_mistakes",
            "verification_checklist", "change_summary", "change_reason"]
    d = {k: (f.get(k) or "").strip() for k in keys}
    d["requires_ack"] = 1 if f.get("requires_ack") else 0
    d["daily_checklist"] = 1 if f.get("daily_checklist") else 0
    errors = []

    crit, photo = set(f.getlist("step_critical")), set(f.getlist("step_photo"))
    steps = []
    for i, text in enumerate(f.getlist("step_text")):
        text = text.strip()
        if text:
            steps.append((text, 1 if str(i) in crit else 0, 1 if str(i) in photo else 0))

    quiz = []
    qa = [f.getlist(k) for k in ("q_a", "q_b", "q_c", "q_d")]
    for i, q in enumerate(f.getlist("q_text")):
        q = q.strip()
        if not q:
            continue
        raw = [(qa[j][i].strip() if i < len(qa[j]) else "") for j in range(4)]
        try:
            correct_raw = int(f.get(f"q_correct_{i}", ""))
        except ValueError:
            correct_raw = -1
        opts = [o for o in raw if o]
        if len(opts) < 2:
            errors.append(f"Quiz question {len(quiz) + 1}: give at least two answer options.")
            continue
        if not (0 <= correct_raw <= 3) or not raw[correct_raw]:
            errors.append(f"Quiz question {len(quiz) + 1}: select the correct answer.")
            continue
        new_correct = sum(1 for o in raw[:correct_raw] if o)
        padded = opts + [None] * (4 - len(opts))
        quiz.append((q, padded[0], padded[1], padded[2], padded[3], new_correct))
    return d, steps, quiz, errors


def validate_for_submit(d, steps, rev_no, has_video=True):
    errs = []
    if core.REQUIRE_VIDEO and not has_video:
        errs.append("Attach at least one instructional video before submitting.")
    for key, label in (("title", "SOP Title"), ("process_name", "Process Name"), ("purpose", "Purpose"),
                       ("scope", "Scope"), ("responsibility", "Responsibility")):
        if not d[key]:
            errs.append(f"{label} is required.")
    if not steps:
        errs.append("Add at least one work-instruction step.")
    if rev_no > 1:
        if not d["change_summary"]:
            errs.append("Describe what has changed in this revision.")
        if not d["change_reason"]:
            errs.append("Explain why this revision was needed.")
    return errs


def write_steps_quiz(db, rev_id, steps, quiz):
    db.execute("DELETE FROM sop_steps WHERE revision_id=?", (rev_id,))
    for n, (text, crit, photo) in enumerate(steps, 1):
        db.execute("INSERT INTO sop_steps(revision_id,step_no,instruction,is_critical,photo_required) "
                   "VALUES (?,?,?,?,?)", (rev_id, n, text, crit, photo))
    db.execute("DELETE FROM quiz_questions WHERE revision_id=?", (rev_id,))
    for n, (q, a, b, c, d_, correct) in enumerate(quiz, 1):
        db.execute("INSERT INTO quiz_questions(revision_id,q_no,question,opt_a,opt_b,opt_c,opt_d,correct) "
                   "VALUES (?,?,?,?,?,?,?,?)", (rev_id, n, q, a, b, c, d_, correct))


def new_upload_has_video(files):
    return any(f and f.filename and core.classify_upload(f.filename)[0] == "video" for f in files)


def handle_uploads(db, rev_id, files):
    skipped = 0
    for fs in files:
        if not fs or not fs.filename:
            continue
        saved = core.save_upload(fs)
        if not saved:
            skipped += 1
            continue
        kind, original, stored = saved
        db.execute("INSERT INTO sop_attachments(revision_id,kind,original_name,stored_name,uploaded_by,uploaded_at) "
                   "VALUES (?,?,?,?,?,?)", (rev_id, kind, original, stored, g.user["id"], now_ist()))
    if skipped:
        flash(f"{skipped} file(s) skipped: unsupported type. Allowed: photos, mp4/webm/mov videos, "
              "pdf/word/excel/powerpoint documents.", "warn")


def remove_attachment(db, att):
    db.execute("DELETE FROM sop_attachments WHERE id=?", (att["id"],))
    still_used = db.execute("SELECT 1 FROM sop_attachments WHERE stored_name=?", (att["stored_name"],)).fetchone()
    if not still_used:
        try:
            os.remove(os.path.join(core.current_app.config["UPLOAD_DIR"], att["stored_name"]))
        except OSError:
            pass


def supersede_pending(db, rev_id):
    db.execute("UPDATE acknowledgements SET status='Superseded' WHERE revision_id=? AND status='Pending'",
               (rev_id,))


def rev_context(rev, sop):
    db = get_db()
    ctx = dict(
        rev=rev, sop=sop,
        steps=db.execute("SELECT * FROM sop_steps WHERE revision_id=? ORDER BY step_no", (rev["id"],)).fetchall(),
        attachments=db.execute("SELECT * FROM sop_attachments WHERE revision_id=? ORDER BY id", (rev["id"],)).fetchall(),
        quiz=db.execute("SELECT * FROM quiz_questions WHERE revision_id=? ORDER BY q_no", (rev["id"],)).fetchall(),
        created_by=user_name(db, rev["created_by"]), approved_by=user_name(db, rev["approved_by"]),
        reviewed_by=user_name(db, rev["reviewed_by"]),
    )
    return ctx


# =============================================================== routes

def register_routes(app):

    # ------------------------------------------------------------ auth

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            db = get_db()
            code = (request.form.get("emp_code") or "").strip().upper()
            pw = request.form.get("password") or ""
            u = db.execute("SELECT * FROM users WHERE UPPER(emp_code)=?", (code,)).fetchone()
            generic = "Incorrect Login ID or password."
            if u and u["locked_until"] and u["locked_until"] > now_ist():
                flash("Too many wrong attempts. Account is locked for 15 minutes.", "error")
            elif u and u["is_active"] and check_password_hash(u["password_hash"], pw):
                db.execute("UPDATE users SET failed_attempts=0, locked_until=NULL, last_login=? WHERE id=?",
                           (now_ist(), u["id"]))
                lang = session.get("lang") or u["lang"]
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                session["lang"] = u["lang"] if u["lang"] in ("en", "mr") else lang
                session["_csrf"] = secrets.token_hex(16)
                sync_user_acks(db, u["id"])
                audit(db, "login", "user", u["id"], user=u)
                db.commit()
                return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
            else:
                if u:
                    n = u["failed_attempts"] + 1
                    lock = (datetime.now(core.IST) + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S") \
                        if n >= 5 else None
                    db.execute("UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?",
                               (0 if lock else n, lock, u["id"]))
                    audit(db, "login_failed", "user", u["id"], user=u)
                    db.commit()
                flash(generic, "error")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        db = get_db()
        audit(db, "logout", "user", g.user["id"])
        db.commit()
        lang = session.get("lang", "en")
        session.clear()
        session["lang"] = lang
        return redirect(url_for("login"))

    @app.route("/lang/<code>")
    def set_lang(code):
        if code in ("en", "mr"):
            session["lang"] = code
            if g.user:
                db = get_db()
                db.execute("UPDATE users SET lang=? WHERE id=?", (code, g.user["id"]))
                db.commit()
        ref = request.referrer or ""
        host = request.host_url
        return redirect(ref if ref.startswith(host) else url_for("dashboard"))

    @app.route("/change-password", methods=["GET", "POST"])
    def change_password():
        if request.method == "POST":
            db = get_db()
            cur, new, conf = (request.form.get(k) or "" for k in ("current", "new", "confirm"))
            if not check_password_hash(g.user["password_hash"], cur):
                flash("Current password is incorrect.", "error")
            elif len(new) < 8:
                flash("New password must be at least 8 characters.", "error")
            elif new == cur:
                flash("New password must be different from the current one.", "error")
            elif new != conf:
                flash("New password and confirmation do not match.", "error")
            else:
                db.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                           (generate_password_hash(new), g.user["id"]))
                audit(db, "password_changed", "user", g.user["id"])
                db.commit()
                flash("Password changed.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("change_password.html")

    # ------------------------------------------------------------ dashboard

    @app.route("/")
    def dashboard():
        db = get_db()
        u = g.user
        dept = scoped_dept_id()
        where, args = ("", [])
        if dept is not None:
            where, args = " WHERE s.department_id=?", [dept]

        def count(extra=""):
            q = ("SELECT COUNT(*) FROM sops s JOIN sop_revisions r ON r.id = "
                 "COALESCE(s.active_revision_id,(SELECT MAX(id) FROM sop_revisions WHERE sop_id=s.id))" + where)
            if extra:
                q += (" AND " if where else " WHERE ") + extra
            return db.execute(q, args).fetchone()[0]

        stats = None
        dept_bars = []
        pending_review = []
        if u["role"] != "employee":
            stats = dict(
                total=count(), active=count("r.status='Active'"),
                review=db.execute("SELECT COUNT(*) FROM sop_revisions r JOIN sops s ON s.id=r.sop_id "
                                  "WHERE r.status='Under Review'" + (" AND s.department_id=?" if dept is not None else ""),
                                  args).fetchone()[0],
                draft=db.execute("SELECT COUNT(*) FROM sop_revisions r JOIN sops s ON s.id=r.sop_id "
                                 "WHERE r.status='Draft'" + (" AND s.department_id=?" if dept is not None else ""),
                                 args).fetchone()[0],
                pending_acks=db.execute(
                    "SELECT COUNT(*) FROM acknowledgements a JOIN sops s ON s.active_revision_id=a.revision_id "
                    "WHERE a.status='Pending'" + (" AND s.department_id=?" if dept is not None else ""),
                    args).fetchone()[0])
            for d in db.execute("SELECT d.* FROM departments d WHERE d.is_active=1" +
                                (" AND d.id=?" if dept is not None else "") + " ORDER BY d.sort_order, d.name", args):
                row = db.execute(
                    "SELECT SUM(a.status='Completed') AS done, COUNT(*) AS total FROM acknowledgements a "
                    "JOIN sops s ON s.active_revision_id=a.revision_id "
                    "WHERE s.department_id=? AND a.status IN ('Pending','Completed')", (d["id"],)).fetchone()
                total = row["total"] or 0
                done = row["done"] or 0
                nsop = db.execute("SELECT COUNT(*) FROM sops WHERE department_id=? AND active_revision_id IS NOT NULL",
                                  (d["id"],)).fetchone()[0]
                dept_bars.append(dict(dept=d, total=total, done=done, sops=nsop,
                                      pct=round(100 * done / total) if total else None))
            if can("review_sop"):
                q = ("SELECT r.id, r.title, r.rev_no, r.status, s.sop_no, d.name, d.name_mr FROM sop_revisions r "
                     "JOIN sops s ON s.id=r.sop_id JOIN departments d ON d.id=s.department_id "
                     "WHERE r.status IN ('Under Review','Approved')")
                a = []
                if dept is not None:
                    q += " AND s.department_id=?"
                    a.append(dept)
                pending_review = db.execute(q + " ORDER BY r.submitted_at", a).fetchall()

        my_pending = db.execute(
            "SELECT a.*, r.title, r.rev_no, r.id AS rid, s.sop_no, d.name, d.name_mr FROM acknowledgements a "
            "JOIN sops s ON s.active_revision_id=a.revision_id JOIN sop_revisions r ON r.id=a.revision_id "
            "JOIN departments d ON d.id=s.department_id WHERE a.user_id=? AND a.status='Pending' "
            "ORDER BY a.assigned_at", (u["id"],)).fetchall()
        recent = db.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 5",
                            (u["id"],)).fetchall()
        return render_template("dashboard.html", stats=stats, dept_bars=dept_bars,
                               pending_review=pending_review, my_pending=my_pending, recent=recent)

    # ------------------------------------------------------------ library

    def library_rows(q="", dept_id=None, status=None):
        db = get_db()
        u = g.user
        sql = ("SELECT s.id AS sop_id, s.sop_no, d.id AS dept_id, d.name, d.name_mr, r.id AS rev_id, r.title, "
               "r.process_name, r.rev_no, r.status, r.updated_at, "
               "(SELECT COUNT(*) FROM sop_revisions x WHERE x.sop_id=s.id AND x.status IN "
               "('Draft','Under Review','Approved')) AS open_revs "
               "FROM sops s JOIN departments d ON d.id=s.department_id "
               "JOIN sop_revisions r ON r.id=COALESCE(s.active_revision_id,"
               "(SELECT MAX(id) FROM sop_revisions WHERE sop_id=s.id)) WHERE 1=1")
        args = []
        if not is_privileged(u):
            if u["role"] == "dept_head":
                sql += (" AND (s.department_id=? OR (r.status='Active' AND s.id IN "
                        "(SELECT sop_id FROM sop_assignments WHERE user_id=?)))")
            else:
                sql += (" AND r.status='Active' AND (s.department_id=? OR s.id IN "
                        "(SELECT sop_id FROM sop_assignments WHERE user_id=?))")
            args += [u["department_id"] or -1, u["id"]]
        if dept_id:
            sql += " AND s.department_id=?"
            args.append(dept_id)
        if status in STATUSES:
            sql += " AND r.status=?"
            args.append(status)
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            sql += (" AND (s.sop_no LIKE ? ESCAPE '\\' OR r.title LIKE ? ESCAPE '\\' OR r.process_name LIKE ? ESCAPE '\\' "
                    "OR r.purpose LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM sop_steps st WHERE st.revision_id=r.id "
                    "AND st.instruction LIKE ? ESCAPE '\\'))")
            args += [like] * 5
        sql += " ORDER BY d.sort_order, s.sop_no LIMIT 500"
        return db.execute(sql, args).fetchall()

    @app.route("/library")
    def library():
        db = get_db()
        q = (request.args.get("q") or "").strip()
        dept_id = request.args.get("dept", type=int)
        status = request.args.get("status")
        rows = library_rows(q, dept_id, status)
        depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
        return render_template("library.html", rows=rows, depts=depts, q=q, dept_id=dept_id, status=status,
                               privileged_view=is_privileged(g.user) or g.user["role"] == "dept_head")

    @app.route("/export/sops.xlsx")
    def export_sops():
        require("export")
        rows = library_rows()
        out = [(r["sop_no"], r["title"], r["name"], r["process_name"], r["rev_no"], r["status"],
                r["updated_at"]) for r in rows]
        audit(get_db(), "export", "sop_register", None, f"{len(out)} rows")
        get_db().commit()
        return xlsx_response(["SOP No", "Title", "Department", "Process", "Revision", "Status", "Last Updated"],
                             out, "SOP Register", f"SOP_Register_{today_ist()}.xlsx")

    # ------------------------------------------------------------ SOP create / edit

    def editable_depts():
        db = get_db()
        if g.user["role"] == "super_admin":
            return db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
        return db.execute("SELECT * FROM departments WHERE id=? AND is_active=1",
                          (g.user["department_id"] or -1,)).fetchall()

    @app.route("/sop/new", methods=["GET", "POST"])
    def sop_new():
        require("create_sop")
        db = get_db()
        depts = editable_depts()
        if not depts:
            flash("You are not linked to an active department. Ask the Super Admin.", "error")
            return redirect(url_for("library"))
        if request.method == "POST":
            dept = next((d for d in depts if d["id"] == request.form.get("department_id", type=int)), None)
            d, steps, quiz, errs = parse_rev_form(request.form)
            if not dept:
                errs.append("Choose a department.")
            if not d["title"]:
                errs.append("SOP Title is required.")
            submit = request.form.get("action") == "submit"
            if submit:
                errs += validate_for_submit(d, steps, 1, new_upload_has_video(request.files.getlist("files")))
            if errs:
                for e in errs:
                    flash(e, "error")
                return render_template("rev_form.html", depts=depts, form=request.form, rev=None, sop=None,
                                       steps=_steps_from_form(request.form), quiz=[], attachments=[])
            ts = now_ist()
            sop_no = next_sop_no(db, dept)
            cur = db.execute("INSERT INTO sops(sop_no,department_id,created_by,created_at) VALUES (?,?,?,?)",
                             (sop_no, dept["id"], g.user["id"], ts))
            sop_id = cur.lastrowid
            rev_id = _insert_revision(db, sop_id, 1, d, ts)
            write_steps_quiz(db, rev_id, steps, quiz)
            handle_uploads(db, rev_id, request.files.getlist("files"))
            audit(db, "sop_created", "sop", sop_id, f"{sop_no} Rev 1 in {dept['name']}")
            if submit:
                _submit_revision(db, rev_id, sop_id, dept["id"], d, sop_no)
            db.commit()
            flash(f"{sop_no} saved as {'Under Review' if submit else 'Draft'}.", "ok")
            return redirect(url_for("rev_view", rev_id=rev_id))
        return render_template("rev_form.html", depts=depts, form={}, rev=None, sop=None,
                               steps=[], quiz=[], attachments=[])

    def _steps_from_form(f):
        crit, photo = set(f.getlist("step_critical")), set(f.getlist("step_photo"))
        return [dict(instruction=t, is_critical=str(i) in crit, photo_required=str(i) in photo)
                for i, t in enumerate(f.getlist("step_text")) if t.strip()]

    def _insert_revision(db, sop_id, rev_no, d, ts):
        cur = db.execute(
            "INSERT INTO sop_revisions(sop_id,rev_no,title,process_name,purpose,scope,responsibility,"
            "tools_materials,quality_checkpoints,safety_precautions,expected_output,common_mistakes,"
            "verification_checklist,status,change_summary,change_reason,requires_ack,daily_checklist,created_by,created_at,"
            "updated_by,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'Draft', ?,?,?,?,?,?,?,?)",
            (sop_id, rev_no, d["title"], d["process_name"], d["purpose"], d["scope"], d["responsibility"],
             d["tools_materials"], d["quality_checkpoints"], d["safety_precautions"], d["expected_output"],
             d["common_mistakes"], d["verification_checklist"], d["change_summary"], d["change_reason"],
             1 if rev_no == 1 else d["requires_ack"], d.get("daily_checklist", 0), g.user["id"], ts, g.user["id"], ts))
        return cur.lastrowid

    def _submit_revision(db, rev_id, sop_id, dept_id, d, sop_no):
        rev = db.execute("SELECT * FROM sop_revisions WHERE id=?", (rev_id,)).fetchone()
        prev = db.execute("SELECT id FROM sop_revisions WHERE sop_id=? AND rev_no<? ORDER BY rev_no DESC LIMIT 1",
                          (sop_id, rev["rev_no"])).fetchone()
        auto = core.diff_revisions(db, prev["id"], rev_id) if prev else None
        db.execute("UPDATE sop_revisions SET status='Under Review', submitted_at=?, auto_changes=? WHERE id=?",
                   (now_ist(), auto, rev_id))
        reviewers = set(users_with_roles(db, ["management", "qms_manager", "super_admin"])) | \
            set(users_with_roles(db, ["dept_head"], dept_id))
        reviewers.discard(g.user["id"])
        notify(db, reviewers, "approval", f"SOP awaiting your review/approval: {sop_no} Rev {rev['rev_no']}",
               url_for("rev_view", rev_id=rev_id))
        audit(db, "sop_submitted", "sop_revision", rev_id, f"{sop_no} Rev {rev['rev_no']} submitted for review")

    @app.route("/rev/<int:rev_id>/edit", methods=["GET", "POST"])
    def rev_edit(rev_id):
        db = get_db()
        rev, sop = load_rev(rev_id)
        if not can_edit_rev(g.user, rev, sop):
            abort(403)
        if request.method == "POST":
            d, steps, quiz, errs = parse_rev_form(request.form)
            if not d["title"]:
                errs.append("SOP Title is required.")
            submit = request.form.get("action") == "submit"
            if submit:
                kept = db.execute("SELECT id FROM sop_attachments WHERE revision_id=? AND kind='video'", (rev_id,)).fetchall()
                removed = set(request.form.getlist("remove_att"))
                has_video = any(str(k["id"]) not in removed for k in kept) or \
                    new_upload_has_video(request.files.getlist("files"))
                errs += validate_for_submit(d, steps, rev["rev_no"], has_video)
            if errs:
                for e in errs:
                    flash(e, "error")
                ctx = rev_context(rev, sop)
                ctx.update(depts=[], form=request.form, steps=_steps_from_form(request.form))
                return render_template("rev_form.html", **ctx)
            db.execute(
                "UPDATE sop_revisions SET title=?,process_name=?,purpose=?,scope=?,responsibility=?,"
                "tools_materials=?,quality_checkpoints=?,safety_precautions=?,expected_output=?,common_mistakes=?,"
                "verification_checklist=?,change_summary=?,change_reason=?,requires_ack=?,daily_checklist=?,updated_by=?,updated_at=? "
                "WHERE id=?",
                (d["title"], d["process_name"], d["purpose"], d["scope"], d["responsibility"], d["tools_materials"],
                 d["quality_checkpoints"], d["safety_precautions"], d["expected_output"], d["common_mistakes"],
                 d["verification_checklist"], d["change_summary"], d["change_reason"],
                 1 if rev["rev_no"] == 1 else d["requires_ack"], d["daily_checklist"], g.user["id"], now_ist(), rev_id))
            write_steps_quiz(db, rev_id, steps, quiz)
            for att_id in request.form.getlist("remove_att"):
                att = db.execute("SELECT * FROM sop_attachments WHERE id=? AND revision_id=?",
                                 (att_id, rev_id)).fetchone()
                if att:
                    remove_attachment(db, att)
            handle_uploads(db, rev_id, request.files.getlist("files"))
            audit(db, "sop_edited", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']} edited")
            if submit:
                _submit_revision(db, rev_id, sop["id"], sop["department_id"], d, sop["sop_no"])
            db.commit()
            flash("Submitted for review." if submit else "Draft saved.", "ok")
            return redirect(url_for("rev_view", rev_id=rev_id))
        ctx = rev_context(rev, sop)
        ctx.update(depts=[], form={}, quiz=ctx["quiz"])
        return render_template("rev_form.html", **ctx)

    @app.route("/rev/<int:rev_id>/delete", methods=["POST"])
    def rev_delete(rev_id):
        db = get_db()
        rev, sop = load_rev(rev_id)
        if not can_edit_rev(g.user, rev, sop) or rev["submitted_at"]:
            flash("Only a draft that was never submitted can be deleted.", "error")
            return redirect(url_for("rev_view", rev_id=rev_id))
        for att in db.execute("SELECT * FROM sop_attachments WHERE revision_id=?", (rev_id,)).fetchall():
            remove_attachment(db, att)
        db.execute("DELETE FROM sop_revisions WHERE id=?", (rev_id,))
        left = db.execute("SELECT COUNT(*) FROM sop_revisions WHERE sop_id=?", (sop["id"],)).fetchone()[0]
        if left == 0:
            db.execute("DELETE FROM sop_assignments WHERE sop_id=?", (sop["id"],))
            db.execute("DELETE FROM sops WHERE id=?", (sop["id"],))
        audit(db, "sop_draft_deleted", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']} draft deleted")
        db.commit()
        flash("Draft deleted.", "ok")
        return redirect(url_for("library"))

    # ------------------------------------------------------------ SOP view & workflow

    @app.route("/rev/<int:rev_id>")
    def rev_view(rev_id):
        db = get_db()
        rev, sop = load_rev(rev_id)
        u = g.user
        ctx = rev_context(rev, sop)
        ack = None
        if rev["status"] == "Active" and rev["requires_ack"]:
            if (same_dept(u, sop["department_id"]) or is_assigned(db, u, sop["id"])):
                create_acks(db, rev_id, [u["id"]])
            ack = db.execute("SELECT * FROM acknowledgements WHERE revision_id=? AND user_id=?",
                             (rev_id, u["id"])).fetchone()
            if ack and not ack["opened_at"]:
                db.execute("UPDATE acknowledgements SET opened_at=? WHERE id=?", (now_ist(), ack["id"]))
            db.commit()
            ack = db.execute("SELECT * FROM acknowledgements WHERE revision_id=? AND user_id=?",
                             (rev_id, u["id"])).fetchone()
        history = db.execute(
            "SELECT r.*, c.full_name AS creator, a.full_name AS approver FROM sop_revisions r "
            "LEFT JOIN users c ON c.id=r.created_by LEFT JOIN users a ON a.id=r.approved_by "
            "WHERE r.sop_id=? ORDER BY r.rev_no DESC", (sop["id"],)).fetchall()
        open_rev = db.execute("SELECT 1 FROM sop_revisions WHERE sop_id=? AND status IN "
                              "('Draft','Under Review','Approved')", (sop["id"],)).fetchone()
        can_new_rev = (rev["status"] == "Active" and not open_rev and can("create_sop") and
                       (u["role"] == "super_admin" or same_dept(u, sop["department_id"])))
        ctx.update(
            ack=ack, history=history,
            can_edit=can_edit_rev(u, rev, sop),
            can_review=rev["status"] in ("Under Review", "Approved") and can_review_rev(u, sop),
            can_approve=rev["status"] == "Under Review" and can_approve_rev(u, rev),
            can_activate=rev["status"] == "Approved" and can_activate_rev(u, sop),
            can_obsolete=rev["status"] == "Active" and can_activate_rev(u, sop),
            can_new_rev=can_new_rev,
            can_delete=can_edit_rev(u, rev, sop) and not rev["submitted_at"],
            can_assign=can("assign_sop") and (u["role"] == "super_admin" or same_dept(u, sop["department_id"])),
            has_quiz=len(ctx["quiz"]) > 0,
            can_start_checklist=(rev["status"] == "Active" and can("run_checklist") and len(ctx["steps"]) > 0 and
                                 (same_dept(u, sop["department_id"]) or is_assigned(db, u, sop["id"]))),
            iso_all=db.execute("SELECT * FROM iso_clauses ORDER BY sort_order").fetchall() if can("view_iso") else [],
            iso_tagged={r["clause_id"] for r in db.execute("SELECT clause_id FROM sop_clauses WHERE sop_id=?", (sop["id"],))},
            can_tag_iso=can("tag_iso") and (u["role"] != "dept_head" or same_dept(u, sop["department_id"])),
            ack_stats=db.execute(
                "SELECT SUM(status='Completed') AS done, COUNT(*) AS total FROM acknowledgements "
                "WHERE revision_id=? AND status IN ('Pending','Completed')", (rev_id,)).fetchone()
            if can("view_training") else None)
        return render_template("rev_view.html", **ctx)

    @app.route("/rev/<int:rev_id>/print")
    def rev_print(rev_id):
        rev, sop = load_rev(rev_id)
        ctx = rev_context(rev, sop)
        audit(get_db(), "sop_printed", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']}")
        get_db().commit()
        return render_template("rev_print.html", now_text=now_ist(), **ctx)

    def _workflow(rev_id, from_states, perm_fn):
        db = get_db()
        rev, sop = load_rev(rev_id)
        if rev["status"] not in from_states or not perm_fn(rev, sop):
            abort(403)
        return db, rev, sop

    @app.route("/rev/<int:rev_id>/return", methods=["POST"])
    def rev_return(rev_id):
        db, rev, sop = _workflow(rev_id, ("Under Review", "Approved"), lambda r, s: can_review_rev(g.user, s))
        note = (request.form.get("note") or "").strip()
        if not note:
            flash("Please write what needs to be corrected.", "error")
            return redirect(url_for("rev_view", rev_id=rev_id))
        db.execute("UPDATE sop_revisions SET status='Draft', reviewed_by=?, reviewed_at=?, review_note=?, "
                   "approved_by=NULL, approved_at=NULL WHERE id=?", (g.user["id"], now_ist(), note, rev_id))
        notify(db, [rev["created_by"]], "sop", f"SOP returned for changes: {sop['sop_no']} Rev {rev['rev_no']}",
               url_for("rev_view", rev_id=rev_id))
        audit(db, "sop_returned", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']}: {note}")
        db.commit()
        flash("Returned to the author for changes.", "ok")
        return redirect(url_for("rev_view", rev_id=rev_id))

    @app.route("/rev/<int:rev_id>/approve", methods=["POST"])
    def rev_approve(rev_id):
        db, rev, sop = _workflow(rev_id, ("Under Review",), lambda r, s: can_approve_rev(g.user, r))
        note = (request.form.get("note") or "").strip() or None
        ts = now_ist()
        db.execute("UPDATE sop_revisions SET status='Approved', approved_by=?, approved_at=?, reviewed_by=?, "
                   "reviewed_at=?, review_note=? WHERE id=?", (g.user["id"], ts, g.user["id"], ts, note, rev_id))
        notify(db, [rev["created_by"]] + users_with_roles(db, ["dept_head"], sop["department_id"]), "approval",
               f"SOP approved: {sop['sop_no']} Rev {rev['rev_no']} - ready to activate",
               url_for("rev_view", rev_id=rev_id))
        audit(db, "sop_approved", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']} approved")
        db.commit()
        flash("Approved. It becomes an official working instruction once activated.", "ok")
        return redirect(url_for("rev_view", rev_id=rev_id))

    @app.route("/rev/<int:rev_id>/activate", methods=["POST"])
    def rev_activate(rev_id):
        db, rev, sop = _workflow(rev_id, ("Approved",), lambda r, s: can_activate_rev(g.user, s))
        ts = now_ist()
        old = sop["active_revision_id"]
        if old:
            db.execute("UPDATE sop_revisions SET status='Obsolete', obsolete_at=?, obsolete_reason=? WHERE id=?",
                       (ts, f"Superseded by Revision {rev['rev_no']}", old))
            supersede_pending(db, old)
        db.execute("UPDATE sop_revisions SET status='Active', effective_date=? WHERE id=?", (today_ist(), rev_id))
        db.execute("UPDATE sops SET active_revision_id=? WHERE id=?", (rev_id, sop["id"]))
        people = core.affected_user_ids(db, sop["id"], sop["department_id"])
        if rev["requires_ack"]:
            create_acks(db, rev_id, people)
        first = rev["rev_no"] == 1
        notify(db, people, "sop",
               (f"New SOP assigned: {sop['sop_no']}" if first else f"SOP revised: {sop['sop_no']} Rev {rev['rev_no']}")
               + (" - please read and acknowledge" if rev["requires_ack"] else ""),
               url_for("rev_view", rev_id=rev_id))
        audit(db, "sop_activated", "sop_revision", rev_id,
              f"{sop['sop_no']} Rev {rev['rev_no']} active; {len(people)} people notified")
        db.commit()
        flash(f"Activated. {len(people)} employee(s) notified.", "ok")
        return redirect(url_for("rev_view", rev_id=rev_id))

    @app.route("/rev/<int:rev_id>/obsolete", methods=["POST"])
    def rev_obsolete(rev_id):
        db, rev, sop = _workflow(rev_id, ("Active",), lambda r, s: can_activate_rev(g.user, s))
        reason = (request.form.get("note") or "").strip()
        if not reason:
            flash("Please give a reason for withdrawing this SOP.", "error")
            return redirect(url_for("rev_view", rev_id=rev_id))
        db.execute("UPDATE sop_revisions SET status='Obsolete', obsolete_at=?, obsolete_reason=? WHERE id=?",
                   (now_ist(), reason, rev_id))
        db.execute("UPDATE sops SET active_revision_id=NULL WHERE id=?", (sop["id"],))
        supersede_pending(db, rev_id)
        notify(db, core.affected_user_ids(db, sop["id"], sop["department_id"]), "sop",
               f"SOP withdrawn: {sop['sop_no']} - do not use", url_for("rev_view", rev_id=rev_id))
        audit(db, "sop_obsoleted", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']}: {reason}")
        db.commit()
        flash("SOP withdrawn. The record is kept for audit.", "ok")
        return redirect(url_for("rev_view", rev_id=rev_id))

    @app.route("/sop/<int:sop_id>/new-revision", methods=["POST"])
    def sop_new_revision(sop_id):
        db = get_db()
        sop = db.execute("SELECT * FROM sops WHERE id=?", (sop_id,)).fetchone()
        if not sop:
            abort(404)
        u = g.user
        if not (can("create_sop") and (u["role"] == "super_admin" or same_dept(u, sop["department_id"]))):
            abort(403)
        if not sop["active_revision_id"]:
            flash("Only an Active SOP can be revised.", "error")
            return redirect(url_for("library"))
        if db.execute("SELECT 1 FROM sop_revisions WHERE sop_id=? AND status IN ('Draft','Under Review','Approved')",
                      (sop_id,)).fetchone():
            flash("A revision is already in progress for this SOP.", "error")
            return redirect(url_for("library"))
        src = db.execute("SELECT * FROM sop_revisions WHERE id=?", (sop["active_revision_id"],)).fetchone()
        new_no = db.execute("SELECT MAX(rev_no) FROM sop_revisions WHERE sop_id=?", (sop_id,)).fetchone()[0] + 1
        d = {k: src[k] for k in ("title", "process_name", "purpose", "scope", "responsibility", "tools_materials",
                                 "quality_checkpoints", "safety_precautions", "expected_output", "common_mistakes",
                                 "verification_checklist")}
        d.update(change_summary=None, change_reason=None, requires_ack=1, daily_checklist=src["daily_checklist"])
        new_id = _insert_revision(db, sop_id, new_no, d, now_ist())
        for s in db.execute("SELECT * FROM sop_steps WHERE revision_id=?", (src["id"],)).fetchall():
            db.execute("INSERT INTO sop_steps(revision_id,step_no,instruction,is_critical,photo_required) "
                       "VALUES (?,?,?,?,?)", (new_id, s["step_no"], s["instruction"], s["is_critical"], s["photo_required"]))
        for q in db.execute("SELECT * FROM quiz_questions WHERE revision_id=?", (src["id"],)).fetchall():
            db.execute("INSERT INTO quiz_questions(revision_id,q_no,question,opt_a,opt_b,opt_c,opt_d,correct) "
                       "VALUES (?,?,?,?,?,?,?,?)", (new_id, q["q_no"], q["question"], q["opt_a"], q["opt_b"],
                                                    q["opt_c"], q["opt_d"], q["correct"]))
        for a in db.execute("SELECT * FROM sop_attachments WHERE revision_id=?", (src["id"],)).fetchall():
            db.execute("INSERT INTO sop_attachments(revision_id,kind,original_name,stored_name,uploaded_by,uploaded_at) "
                       "VALUES (?,?,?,?,?,?)", (new_id, a["kind"], a["original_name"], a["stored_name"],
                                                a["uploaded_by"], a["uploaded_at"]))
        audit(db, "sop_revision_created", "sop_revision", new_id, f"{sop['sop_no']} Rev {new_no} started from Rev {src['rev_no']}")
        db.commit()
        flash(f"Revision {new_no} created as a draft. The current Active revision stays in force until this is approved.", "ok")
        return redirect(url_for("rev_edit", rev_id=new_id))

    @app.route("/sop/<int:sop_id>")
    def sop_redirect(sop_id):
        db = get_db()
        sop = db.execute("SELECT * FROM sops WHERE id=?", (sop_id,)).fetchone()
        if not sop:
            abort(404)
        rid = sop["active_revision_id"] or db.execute("SELECT MAX(id) FROM sop_revisions WHERE sop_id=?",
                                                       (sop_id,)).fetchone()[0]
        return redirect(url_for("rev_view", rev_id=rid))

    @app.route("/sop/<int:sop_id>/assign", methods=["GET", "POST"])
    def sop_assign(sop_id):
        require("assign_sop")
        db = get_db()
        sop = db.execute("SELECT s.*, d.name, d.name_mr FROM sops s JOIN departments d ON d.id=s.department_id "
                         "WHERE s.id=?", (sop_id,)).fetchone()
        if not sop:
            abort(404)
        if g.user["role"] != "super_admin" and not same_dept(g.user, sop["department_id"]):
            abort(403)
        if request.method == "POST":
            act = request.form.get("action")
            uid = request.form.get("user_id", type=int)
            target = db.execute("SELECT * FROM users WHERE id=? AND is_active=1", (uid,)).fetchone()
            if not target:
                abort(400)
            if act == "add":
                db.execute("INSERT OR IGNORE INTO sop_assignments(sop_id,user_id,assigned_by,assigned_at) "
                           "VALUES (?,?,?,?)", (sop_id, uid, g.user["id"], now_ist()))
                sync_user_acks(db, uid)
                if sop["active_revision_id"]:
                    notify(db, [uid], "sop", f"New SOP assigned: {sop['sop_no']}",
                           url_for("rev_view", rev_id=sop["active_revision_id"]))
                audit(db, "sop_assigned", "sop", sop_id, f"{sop['sop_no']} -> {target['emp_code']}")
            elif act == "remove":
                db.execute("DELETE FROM sop_assignments WHERE sop_id=? AND user_id=?", (sop_id, uid))
                audit(db, "sop_unassigned", "sop", sop_id, f"{sop['sop_no']} x {target['emp_code']}")
            db.commit()
            return redirect(url_for("sop_assign", sop_id=sop_id))
        assigned = db.execute("SELECT u.*, d.name AS dname, d.name_mr AS dname_mr FROM sop_assignments a "
                              "JOIN users u ON u.id=a.user_id LEFT JOIN departments d ON d.id=u.department_id "
                              "WHERE a.sop_id=? ORDER BY u.full_name", (sop_id,)).fetchall()
        candidates = db.execute(
            "SELECT u.*, d.name AS dname, d.name_mr AS dname_mr FROM users u LEFT JOIN departments d ON d.id=u.department_id "
            "WHERE u.is_active=1 AND u.role IN ('dept_head','supervisor','employee') "
            "AND COALESCE(u.department_id,-1)<>? AND u.id NOT IN (SELECT user_id FROM sop_assignments WHERE sop_id=?) "
            "ORDER BY u.full_name", (sop["department_id"], sop_id)).fetchall()
        return render_template("sop_assign.html", sop=sop, assigned=assigned, candidates=candidates)

    # ------------------------------------------------------------ acknowledgement & quiz

    def _ack_for(rev_id):
        db = get_db()
        rev, sop = load_rev(rev_id)
        if rev["status"] != "Active" or not rev["requires_ack"]:
            abort(403)
        if not (same_dept(g.user, sop["department_id"]) or is_assigned(db, g.user, sop["id"])):
            abort(403)
        create_acks(db, rev_id, [g.user["id"]])
        ack = db.execute("SELECT * FROM acknowledgements WHERE revision_id=? AND user_id=?",
                         (rev_id, g.user["id"])).fetchone()
        return db, rev, sop, ack

    @app.route("/rev/<int:rev_id>/ack", methods=["POST"])
    def rev_ack(rev_id):
        db, rev, sop, ack = _ack_for(rev_id)
        if ack["status"] == "Completed":
            return redirect(url_for("rev_view", rev_id=rev_id))
        if not request.form.get("confirm"):
            flash("Please tick the box to confirm you have read and understood this SOP.", "error")
            return redirect(url_for("rev_view", rev_id=rev_id))
        if db.execute("SELECT COUNT(*) FROM quiz_questions WHERE revision_id=?", (rev_id,)).fetchone()[0]:
            return redirect(url_for("rev_quiz", rev_id=rev_id))
        db.execute("UPDATE acknowledgements SET status='Completed', completed_at=? WHERE id=?",
                   (now_ist(), ack["id"]))
        audit(db, "sop_acknowledged", "sop_revision", rev_id, f"{sop['sop_no']} Rev {rev['rev_no']}")
        db.commit()
        flash("Thank you. Your acknowledgement is recorded.", "ok")
        return redirect(url_for("rev_view", rev_id=rev_id))

    @app.route("/rev/<int:rev_id>/quiz", methods=["GET", "POST"])
    def rev_quiz(rev_id):
        db, rev, sop, ack = _ack_for(rev_id)
        questions = db.execute("SELECT * FROM quiz_questions WHERE revision_id=? ORDER BY q_no", (rev_id,)).fetchall()
        if not questions or ack["status"] == "Completed":
            return redirect(url_for("rev_view", rev_id=rev_id))
        result = None
        if request.method == "POST":
            score = 0
            for q in questions:
                if request.form.get(f"q{q['id']}", "") == str(q["correct"]):
                    score += 1
            total = len(questions)
            passed = 100 * score >= core.QUIZ_PASS_PERCENT * total
            ts = now_ist()
            db.execute("INSERT INTO quiz_attempts(revision_id,user_id,score,total,passed,attempted_at) "
                       "VALUES (?,?,?,?,?,?)", (rev_id, g.user["id"], score, total, int(passed), ts))
            if passed:
                db.execute("UPDATE acknowledgements SET status='Completed', completed_at=?, quiz_score=?, "
                           "quiz_total=?, quiz_passed=1 WHERE id=?", (ts, score, total, ack["id"]))
                audit(db, "sop_acknowledged", "sop_revision", rev_id,
                      f"{sop['sop_no']} Rev {rev['rev_no']} quiz {score}/{total}")
            else:
                db.execute("UPDATE acknowledgements SET quiz_score=?, quiz_total=?, quiz_passed=0 WHERE id=?",
                           (score, total, ack["id"]))
            db.commit()
            result = dict(score=score, total=total, passed=passed)
            if passed:
                flash(f"Quiz passed ({score}/{total}). Your acknowledgement is recorded.", "ok")
                return redirect(url_for("rev_view", rev_id=rev_id))
        return render_template("quiz.html", rev=rev, sop=sop, questions=questions, result=result,
                               pass_pct=core.QUIZ_PASS_PERCENT)

    @app.route("/my-sops")
    def my_sops():
        db = get_db()
        sync_user_acks(db, g.user["id"])
        db.commit()
        rows = db.execute(
            "SELECT a.*, r.title, r.rev_no, r.status AS rev_status, r.requires_ack, s.sop_no, s.active_revision_id, "
            "d.name, d.name_mr FROM acknowledgements a JOIN sop_revisions r ON r.id=a.revision_id "
            "JOIN sops s ON s.id=r.sop_id JOIN departments d ON d.id=s.department_id "
            "WHERE a.user_id=? AND a.status IN ('Pending','Completed') ORDER BY a.status DESC, a.assigned_at DESC",
            (g.user["id"],)).fetchall()
        return render_template("my_sops.html", rows=rows)

    # ------------------------------------------------------------ files

    @app.route("/files/<int:att_id>")
    def attachment(att_id):
        db = get_db()
        att = db.execute("SELECT * FROM sop_attachments WHERE id=?", (att_id,)).fetchone()
        if not att:
            abort(404)
        load_rev(att["revision_id"])  # enforces view permission
        return send_from_directory(app.config["UPLOAD_DIR"], att["stored_name"],
                                   download_name=att["original_name"], as_attachment=att["kind"] == "document")

    # ------------------------------------------------------------ training records

    def training_summary(dept_filter):
        db = get_db()
        sql = ("SELECT u.id, u.emp_code, u.full_name, u.role, d.name, d.name_mr, "
               "SUM(a.status='Completed') AS done, SUM(a.status='Pending') AS pending "
               "FROM users u LEFT JOIN departments d ON d.id=u.department_id "
               "LEFT JOIN acknowledgements a ON a.user_id=u.id AND a.status IN ('Pending','Completed') "
               "AND a.revision_id IN (SELECT active_revision_id FROM sops WHERE active_revision_id IS NOT NULL) "
               "WHERE u.is_active=1 AND u.role IN ('dept_head','supervisor','employee')")
        args = []
        if dept_filter:
            sql += " AND u.department_id=?"
            args.append(dept_filter)
        sql += " GROUP BY u.id ORDER BY d.sort_order, u.full_name"
        return db.execute(sql, args).fetchall()

    @app.route("/training")
    def training():
        require("view_training")
        db = get_db()
        scoped = scoped_dept_id()
        dept_id = scoped if scoped is not None else request.args.get("dept", type=int)
        rows = training_summary(dept_id)
        depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
        return render_template("training.html", rows=rows, depts=depts, dept_id=dept_id, scoped=scoped is not None)

    @app.route("/training/user/<int:uid>")
    def training_user(uid):
        require("view_training")
        db = get_db()
        target = db.execute("SELECT u.*, d.name AS dname, d.name_mr AS dname_mr FROM users u "
                            "LEFT JOIN departments d ON d.id=u.department_id WHERE u.id=?", (uid,)).fetchone()
        if not target:
            abort(404)
        scoped = scoped_dept_id()
        if scoped is not None and target["department_id"] != scoped:
            abort(403)
        rows = db.execute(
            "SELECT a.*, r.title, r.rev_no, r.status AS rev_status, s.sop_no FROM acknowledgements a "
            "JOIN sop_revisions r ON r.id=a.revision_id JOIN sops s ON s.id=r.sop_id "
            "WHERE a.user_id=? ORDER BY a.assigned_at DESC", (uid,)).fetchall()
        return render_template("training_user.html", target=target, rows=rows)

    @app.route("/export/training.xlsx")
    def export_training():
        require("export")
        db = get_db()
        scoped = scoped_dept_id()
        sql = ("SELECT u.emp_code, u.full_name, d.name AS dept, s.sop_no, r.title, r.rev_no, a.status, a.assigned_at, "
               "a.opened_at, a.completed_at, a.quiz_score, a.quiz_total FROM acknowledgements a "
               "JOIN users u ON u.id=a.user_id LEFT JOIN departments d ON d.id=u.department_id "
               "JOIN sop_revisions r ON r.id=a.revision_id JOIN sops s ON s.id=r.sop_id WHERE 1=1")
        args = []
        if scoped is not None:
            sql += " AND u.department_id=?"
            args.append(scoped)
        elif request.args.get("dept", type=int):
            sql += " AND u.department_id=?"
            args.append(request.args.get("dept", type=int))
        rows = [tuple(r) for r in db.execute(sql + " ORDER BY d.name, u.full_name, s.sop_no", args)]
        audit(db, "export", "training_records", None, f"{len(rows)} rows")
        db.commit()
        return xlsx_response(["Emp Code", "Name", "Department", "SOP No", "SOP Title", "Rev", "Status", "Assigned",
                              "First Opened", "Completed", "Quiz Score", "Quiz Total"], rows,
                             "Training Records", f"SOP_Training_Records_{today_ist()}.xlsx")

    # ------------------------------------------------------------ departments (Super Admin)

    @app.route("/departments", methods=["GET", "POST"])
    def departments():
        require("manage_depts")
        db = get_db()
        if request.method == "POST":
            code = (request.form.get("code") or "").strip().upper()
            name = (request.form.get("name") or "").strip()
            name_mr = (request.form.get("name_mr") or "").strip() or None
            if not code or not name or not code.isalnum() or len(code) > 6:
                flash("Enter a department name and a short code (letters/digits, max 6).", "error")
            elif db.execute("SELECT 1 FROM departments WHERE code=? OR name=?", (code, name)).fetchone():
                flash("A department with this name or code already exists.", "error")
            else:
                order = db.execute("SELECT COALESCE(MAX(sort_order),0)+1 FROM departments").fetchone()[0]
                cur = db.execute("INSERT INTO departments(code,name,name_mr,sort_order,created_at) VALUES (?,?,?,?,?)",
                                 (code, name, name_mr, order, now_ist()))
                audit(db, "department_added", "department", cur.lastrowid, name)
                db.commit()
                flash("Department added.", "ok")
            return redirect(url_for("departments"))
        rows = db.execute(
            "SELECT d.*, (SELECT COUNT(*) FROM users u WHERE u.department_id=d.id AND u.is_active=1) AS n_users, "
            "(SELECT COUNT(*) FROM sops s WHERE s.department_id=d.id) AS n_sops FROM departments d "
            "ORDER BY d.sort_order, d.name").fetchall()
        return render_template("departments.html", rows=rows)

    @app.route("/departments/<int:dept_id>/edit", methods=["GET", "POST"])
    def department_edit(dept_id):
        require("manage_depts")
        db = get_db()
        d = db.execute("SELECT * FROM departments WHERE id=?", (dept_id,)).fetchone()
        if not d:
            abort(404)
        n_sops = db.execute("SELECT COUNT(*) FROM sops WHERE department_id=?", (dept_id,)).fetchone()[0]
        if request.method == "POST":
            name = (request.form.get("name") or "").strip()
            name_mr = (request.form.get("name_mr") or "").strip() or None
            code = (request.form.get("code") or d["code"]).strip().upper()
            if n_sops:
                code = d["code"]  # code is part of existing SOP numbers
            clash = db.execute("SELECT 1 FROM departments WHERE (code=? OR name=?) AND id<>?",
                               (code, name, dept_id)).fetchone()
            if not name or not code.isalnum() or len(code) > 6:
                flash("Enter a name and a valid short code.", "error")
            elif clash:
                flash("Another department already uses this name or code.", "error")
            else:
                db.execute("UPDATE departments SET name=?, name_mr=?, code=?, is_active=? WHERE id=?",
                           (name, name_mr, code, 1 if request.form.get("is_active") else 0, dept_id))
                audit(db, "department_edited", "department", dept_id, name)
                db.commit()
                flash("Department updated.", "ok")
                return redirect(url_for("departments"))
        return render_template("department_edit.html", d=d, n_sops=n_sops)

    @app.route("/departments/<int:dept_id>/delete", methods=["POST"])
    def department_delete(dept_id):
        require("manage_depts")
        db = get_db()
        d = db.execute("SELECT * FROM departments WHERE id=?", (dept_id,)).fetchone()
        if not d:
            abort(404)
        used = db.execute("SELECT (SELECT COUNT(*) FROM users WHERE department_id=?) + "
                          "(SELECT COUNT(*) FROM sops WHERE department_id=?)", (dept_id, dept_id)).fetchone()[0]
        if used:
            db.execute("UPDATE departments SET is_active=0 WHERE id=?", (dept_id,))
            audit(db, "department_deactivated", "department", dept_id, d["name"])
            flash("This department has users or SOPs, so it was deactivated instead of deleted "
                  "(records are kept for audit).", "warn")
        else:
            db.execute("DELETE FROM departments WHERE id=?", (dept_id,))
            audit(db, "department_deleted", "department", dept_id, d["name"])
            flash("Department deleted.", "ok")
        db.commit()
        return redirect(url_for("departments"))

    # ------------------------------------------------------------ users (Super Admin)

    def _user_form_values():
        f = request.form
        return dict(emp_code=(f.get("emp_code") or "").strip().upper(), full_name=(f.get("full_name") or "").strip(),
                    phone=(f.get("phone") or "").strip() or None, email=(f.get("email") or "").strip() or None,
                    role=f.get("role"), department_id=f.get("department_id", type=int),
                    designation=(f.get("designation") or "").strip() or None,
                    lang=f.get("lang") if f.get("lang") in ("en", "mr") else "en")

    def _validate_user(v, db, uid=None):
        errs = []
        if not v["emp_code"] or not v["emp_code"].replace("-", "").replace("_", "").isalnum():
            errs.append("Login ID / Employee code is required (letters, digits, - or _).")
        elif db.execute("SELECT 1 FROM users WHERE UPPER(emp_code)=? AND id<>?", (v["emp_code"], uid or -1)).fetchone():
            errs.append("This Login ID is already used.")
        if not v["full_name"]:
            errs.append("Full name is required.")
        if v["role"] not in ROLES:
            errs.append("Choose a role.")
        if v["role"] in ("dept_head", "supervisor", "employee") and not v["department_id"]:
            errs.append("Choose a department for this role.")
        return errs

    @app.route("/users")
    def users():
        require("manage_users")
        db = get_db()
        q = (request.args.get("q") or "").strip()
        sql = ("SELECT u.*, d.name AS dname, d.name_mr AS dname_mr FROM users u "
               "LEFT JOIN departments d ON d.id=u.department_id WHERE 1=1")
        args = []
        if q:
            sql += " AND (u.full_name LIKE ? OR u.emp_code LIKE ?)"
            args += [f"%{q}%"] * 2
        rows = db.execute(sql + " ORDER BY u.is_active DESC, u.full_name", args).fetchall()
        return render_template("users.html", rows=rows, q=q)

    @app.route("/users/new", methods=["GET", "POST"])
    def user_new():
        require("manage_users")
        db = get_db()
        depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
        if request.method == "POST":
            v = _user_form_values()
            errs = _validate_user(v, db)
            if errs:
                for e in errs:
                    flash(e, "error")
                return render_template("user_form.html", u=v, depts=depts, new=True)
            pw = temp_password()
            cur = db.execute(
                "INSERT INTO users(emp_code,full_name,phone,email,role,department_id,designation,password_hash,"
                "must_change_password,lang,created_at) VALUES (?,?,?,?,?,?,?,?,1,?,?)",
                (v["emp_code"], v["full_name"], v["phone"], v["email"], v["role"], v["department_id"],
                 v["designation"], generate_password_hash(pw), v["lang"], now_ist()))
            sync_user_acks(db, cur.lastrowid)
            if v["department_id"]:
                n = db.execute("SELECT COUNT(*) FROM acknowledgements WHERE user_id=? AND status='Pending'",
                               (cur.lastrowid,)).fetchone()[0]
                if n:
                    notify(db, [cur.lastrowid], "sop", f"{n} SOP(s) assigned to you - please read and acknowledge",
                           url_for("my_sops"))
            audit(db, "user_created", "user", cur.lastrowid, f"{v['emp_code']} role={v['role']}")
            db.commit()
            flash(Markup("User created. Give them this one-time password (they must change it at first login): "
                         "<b class='mono'>%s</b>" % escape(pw)), "ok")
            return redirect(url_for("users"))
        return render_template("user_form.html", u={"lang": "en", "role": "employee"}, depts=depts, new=True)

    @app.route("/users/<int:uid>/edit", methods=["GET", "POST"])
    def user_edit(uid):
        require("manage_users")
        db = get_db()
        u = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            abort(404)
        depts = db.execute("SELECT * FROM departments WHERE is_active=1 OR id=? ORDER BY sort_order,name",
                           (u["department_id"] or -1,)).fetchall()
        if request.method == "POST":
            v = _user_form_values()
            active = 1 if request.form.get("is_active") else 0
            errs = _validate_user(v, db, uid)
            if uid == g.user["id"] and (v["role"] != "super_admin" or not active):
                errs.append("You cannot remove your own Super Admin access or deactivate yourself.")
            if u["role"] == "super_admin" and (v["role"] != "super_admin" or not active):
                others = db.execute("SELECT COUNT(*) FROM users WHERE role='super_admin' AND is_active=1 AND id<>?",
                                    (uid,)).fetchone()[0]
                if not others:
                    errs.append("At least one active Super Admin is required.")
            if errs:
                for e in errs:
                    flash(e, "error")
                v.update(id=uid, is_active=active)
                return render_template("user_form.html", u=v, depts=depts, new=False)
            db.execute("UPDATE users SET emp_code=?,full_name=?,phone=?,email=?,role=?,department_id=?,"
                       "designation=?,lang=?,is_active=? WHERE id=?",
                       (v["emp_code"], v["full_name"], v["phone"], v["email"], v["role"], v["department_id"],
                        v["designation"], v["lang"], active, uid))
            sync_user_acks(db, uid)
            audit(db, "user_edited", "user", uid, f"{v['emp_code']} role={v['role']} active={active}")
            db.commit()
            flash("User updated.", "ok")
            return redirect(url_for("users"))
        return render_template("user_form.html", u=u, depts=depts, new=False)

    @app.route("/users/<int:uid>/reset-password", methods=["POST"])
    def user_reset_password(uid):
        require("manage_users")
        db = get_db()
        u = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            abort(404)
        pw = temp_password()
        db.execute("UPDATE users SET password_hash=?, must_change_password=1, failed_attempts=0, locked_until=NULL "
                   "WHERE id=?", (generate_password_hash(pw), uid))
        audit(db, "password_reset", "user", uid, u["emp_code"])
        db.commit()
        flash(Markup("New one-time password for %s: <b class='mono'>%s</b>" % (escape(u["full_name"]), escape(pw))), "ok")
        return redirect(url_for("users"))

    # ------------------------------------------------------------ notifications & audit log

    @app.route("/notifications", methods=["GET", "POST"])
    def notifications():
        db = get_db()
        if request.method == "POST":
            db.execute("UPDATE notifications SET is_read=1 WHERE user_id=?", (g.user["id"],))
            db.commit()
            return redirect(url_for("notifications"))
        rows = db.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 100",
                          (g.user["id"],)).fetchall()
        return render_template("notifications.html", rows=rows)

    @app.route("/notifications/<int:nid>/go")
    def notification_go(nid):
        db = get_db()
        n = db.execute("SELECT * FROM notifications WHERE id=? AND user_id=?", (nid, g.user["id"])).fetchone()
        if not n:
            abort(404)
        db.execute("UPDATE notifications SET is_read=1 WHERE id=?", (nid,))
        db.commit()
        return redirect(safe_next(n["link"]) or url_for("notifications"))

    @app.route("/audit-log")
    def audit_log():
        require("view_audit_log")
        db = get_db()
        action = (request.args.get("action") or "").strip()
        q = (request.args.get("q") or "").strip()
        page = max(request.args.get("page", 1, type=int), 1)
        sql, args = " FROM audit_log WHERE 1=1", []
        if action:
            sql += " AND action=?"
            args.append(action)
        if q:
            sql += " AND (user_name LIKE ? OR details LIKE ?)"
            args += [f"%{q}%"] * 2
        total = db.execute("SELECT COUNT(*)" + sql, args).fetchone()[0]
        rows = db.execute("SELECT *" + sql + " ORDER BY id DESC LIMIT 100 OFFSET ?", args + [(page - 1) * 100]).fetchall()
        actions = [r[0] for r in db.execute("SELECT DISTINCT action FROM audit_log ORDER BY action")]
        return render_template("audit_log.html", rows=rows, action=action, q=q, page=page, total=total, actions=actions)


app = create_app() if os.environ.get("SOP_NO_AUTOSTART") != "1" else None

if __name__ == "__main__":
    host = os.environ.get("SOP_HOST", "127.0.0.1")
    app.run(host=host, port=int(os.environ.get("SOP_PORT", "5000")), debug=False)

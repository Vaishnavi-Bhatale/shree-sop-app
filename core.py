"""Shared helpers: database access, time, permissions, audit trail, notifications."""
import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from flask import g, current_app, request

IST = timezone(timedelta(hours=5, minutes=30))

APP_VERSION = "3.2"
ROLES = ["super_admin", "management", "qms_manager", "dept_head", "supervisor", "employee"]
# Roles that see every department (QMS Manager = Management Representative for ISO 9001).
TOP_ROLES = ("super_admin", "management", "qms_manager")
STATUSES = ["Draft", "Under Review", "Approved", "Active", "Obsolete"]

# Who may do what. Department-scoped rules (dept_head only for own department)
# are applied on top of these in the can_* functions below.
PERMS = {
    "manage_users":   {"super_admin"},
    "manage_depts":   {"super_admin"},
    "create_sop":     {"super_admin", "dept_head"},
    "review_sop":     {"super_admin", "management", "qms_manager", "dept_head"},
    "approve_sop":    {"super_admin", "management", "qms_manager"},
    "activate_sop":   {"super_admin", "management", "qms_manager", "dept_head"},
    "assign_sop":     {"super_admin", "dept_head"},
    "view_all":       {"super_admin", "management", "qms_manager"},
    "view_audit_log": {"super_admin", "management", "qms_manager"},
    "view_training":  {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "export":         {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    # Phase 2 - checklists, compliance, audits
    "run_checklist":    {"dept_head", "supervisor", "employee"},
    "assign_checklist": {"super_admin", "dept_head", "supervisor"},
    "verify_checklist": {"super_admin", "dept_head", "supervisor"},
    "view_compliance":  {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "conduct_audit":    {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "view_iso":         {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "tag_iso":          {"super_admin", "qms_manager", "dept_head"},
    # Stage B - NCR, CAPA, suggestions, complaints
    "raise_ncr":         {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "manage_capa":       {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
    "verify_capa":       {"super_admin", "management", "qms_manager", "dept_head"},
    "check_effectiveness": {"super_admin", "management", "qms_manager"},
    "review_suggestion": {"super_admin", "management", "qms_manager", "dept_head"},
    "log_complaint":     {"super_admin", "management", "qms_manager", "dept_head", "supervisor"},
}

QUIZ_PASS_PERCENT = 70

# Videos, photos and documents are optional on every SOP.
# Set environment variable SOP_REQUIRE_VIDEO=1 if you ever want to make a video compulsory.
REQUIRE_VIDEO = os.environ.get("SOP_REQUIRE_VIDEO", "0") == "1"
MAX_UPLOAD_MB = 300

ALLOWED_UPLOADS = {
    "photo": {"jpg", "jpeg", "png", "gif", "webp"},
    "video": {"mp4", "webm", "mov"},
    "document": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx"},
}


# ------------------------------------------------------------------ time

def now_ist():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def today_ist():
    return datetime.now(IST).strftime("%Y-%m-%d")


# ------------------------------------------------------------------ database

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ------------------------------------------------------------------ permissions

def can(action, user=None):
    user = user or getattr(g, "user", None)
    return bool(user) and user["role"] in PERMS.get(action, set())


def is_privileged(user):
    """Management and Super Admin see every department and every status."""
    return user["role"] in PERMS["view_all"]


def same_dept(user, dept_id):
    return user["department_id"] is not None and user["department_id"] == dept_id


def is_assigned(db, user, sop_id):
    return db.execute("SELECT 1 FROM sop_assignments WHERE sop_id=? AND user_id=?",
                      (sop_id, user["id"])).fetchone() is not None


def can_view_rev(db, user, rev, sop):
    if is_privileged(user):
        return True
    own_dept = same_dept(user, sop["department_id"])
    if user["role"] == "dept_head" and own_dept:
        return True
    # everyone else: only the Active (official) revision, own department or assigned
    return rev["status"] == "Active" and (own_dept or is_assigned(db, user, sop["id"]))


def can_edit_rev(user, rev, sop):
    if rev["status"] != "Draft":
        return False
    if user["role"] == "super_admin":
        return True
    return user["role"] == "dept_head" and same_dept(user, sop["department_id"])


def can_review_rev(user, sop):
    if user["role"] in TOP_ROLES:
        return True
    return user["role"] == "dept_head" and same_dept(user, sop["department_id"])


def can_approve_rev(user, rev):
    if not can("approve_sop", user):
        return False
    # separation of duties: authors cannot approve their own SOP (except Super Admin)
    return rev["created_by"] != user["id"] or user["role"] == "super_admin"


def can_activate_rev(user, sop):
    if user["role"] in TOP_ROLES:
        return True
    return user["role"] == "dept_head" and same_dept(user, sop["department_id"])


# ------------------------------------------------------------------ audit & notifications

def audit(db, action, entity=None, entity_id=None, details=None, user=None):
    user = user or getattr(g, "user", None)
    ip = request.remote_addr if request else None
    db.execute(
        "INSERT INTO audit_log(ts,user_id,user_name,action,entity,entity_id,details,ip) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (now_ist(), user["id"] if user else None,
         f'{user["full_name"]} ({user["emp_code"]})' if user else "system",
         action, entity, entity_id, details, ip))


def notify(db, user_ids, kind, title, link=None):
    ts = now_ist()
    for uid in set(user_ids):
        db.execute("INSERT INTO notifications(user_id,kind,title,link,created_at) VALUES (?,?,?,?,?)",
                   (uid, kind, title, link, ts))


def users_with_roles(db, roles, dept_id=None):
    q = "SELECT id FROM users WHERE is_active=1 AND role IN (%s)" % ",".join("?" * len(roles))
    args = list(roles)
    if dept_id is not None:
        q += " AND department_id=?"
        args.append(dept_id)
    return [r["id"] for r in db.execute(q, args)]


# ------------------------------------------------------------------ SOP helpers

def next_sop_no(db, dept):
    prefix = f"SOP-{dept['code']}-"
    rows = db.execute("SELECT sop_no FROM sops WHERE sop_no LIKE ?", (prefix + "%",)).fetchall()
    nums = []
    for r in rows:
        m = re.search(r"(\d+)$", r["sop_no"])
        if m:
            nums.append(int(m.group(1)))
    return f"{prefix}{(max(nums) + 1 if nums else 1):03d}"


def affected_user_ids(db, sop_id, dept_id):
    rows = db.execute(
        "SELECT id FROM users WHERE is_active=1 AND (department_id=? OR id IN "
        "(SELECT user_id FROM sop_assignments WHERE sop_id=?))", (dept_id, sop_id)).fetchall()
    return [r["id"] for r in rows]


def create_acks(db, rev_id, user_ids):
    ts = now_ist()
    for uid in user_ids:
        db.execute("INSERT OR IGNORE INTO acknowledgements(revision_id,user_id,status,assigned_at) "
                   "VALUES (?,?, 'Pending', ?)", (rev_id, uid, ts))


def sync_user_acks(db, user_id):
    """Make sure a user has an acknowledgement row for every Active SOP they must follow."""
    u = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not u or not u["is_active"]:
        return
    rows = db.execute(
        "SELECT s.active_revision_id AS rid FROM sops s "
        "JOIN sop_revisions r ON r.id = s.active_revision_id "
        "WHERE r.requires_ack=1 AND (s.department_id=? OR s.id IN "
        "(SELECT sop_id FROM sop_assignments WHERE user_id=?))",
        (u["department_id"], user_id)).fetchall()
    for r in rows:
        create_acks(db, r["rid"], [user_id])


SECTION_FIELDS = [
    ("title", "Title"), ("process_name", "Process Name"), ("purpose", "Purpose"),
    ("scope", "Scope"), ("responsibility", "Responsibility"),
    ("tools_materials", "Required Tools & Materials"),
    ("quality_checkpoints", "Quality Checkpoints"), ("safety_precautions", "Safety Precautions"),
    ("expected_output", "Expected Output"), ("common_mistakes", "Common Mistakes to Avoid"),
    ("verification_checklist", "Checklist for Verification"),
]


def diff_revisions(db, old_id, new_id):
    """Names of the sections that differ between two revisions (shown in revision history)."""
    old = db.execute("SELECT * FROM sop_revisions WHERE id=?", (old_id,)).fetchone()
    new = db.execute("SELECT * FROM sop_revisions WHERE id=?", (new_id,)).fetchone()
    changed = [label for key, label in SECTION_FIELDS
               if (old[key] or "").strip() != (new[key] or "").strip()]

    def steps(rid):
        return [(s["instruction"].strip(), s["is_critical"], s["photo_required"]) for s in
                db.execute("SELECT * FROM sop_steps WHERE revision_id=? ORDER BY step_no", (rid,))]
    if steps(old_id) != steps(new_id):
        changed.append("Step-by-step Work Instructions")

    def quiz(rid):
        return [(q["question"], q["opt_a"], q["opt_b"], q["opt_c"], q["opt_d"], q["correct"]) for q in
                db.execute("SELECT * FROM quiz_questions WHERE revision_id=? ORDER BY q_no", (rid,))]
    if quiz(old_id) != quiz(new_id):
        changed.append("Understanding Quiz")

    def files(rid):
        return sorted(r["stored_name"] for r in
                      db.execute("SELECT stored_name FROM sop_attachments WHERE revision_id=?", (rid,)))
    if files(old_id) != files(new_id):
        changed.append("Photos / Videos / Documents")
    return ", ".join(changed)


def classify_upload(filename):
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    for kind, exts in ALLOWED_UPLOADS.items():
        if ext in exts:
            return kind, ext
    return None, ext


def save_upload(file_storage):
    """Save an uploaded file under a random name. Returns (kind, original, stored) or None."""
    original = os.path.basename(file_storage.filename or "")
    kind, ext = classify_upload(original)
    if not kind:
        return None
    stored = f"{secrets.token_hex(16)}.{ext}"
    file_storage.save(os.path.join(current_app.config["UPLOAD_DIR"], stored))
    return kind, original, stored


# ------------------------------------------------------------------ shared helpers used by several modules

def scoped_dept_id():
    """Department filter for roles limited to their own department (None = all departments)."""
    u = g.user
    if is_privileged(u):
        return None
    return u["department_id"] or -1


def xlsx_response(headers, rows, sheet, filename):
    import io
    from flask import send_file
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = sheet[:31]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
        c.alignment = Alignment(vertical="center", wrap_text=True)
    for r in rows:
        ws.append(list(r))
    for i, h in enumerate(headers, 1):
        width = max([len(str(h))] + [len(str(r[i - 1] or "")) for r in rows[:200]]) + 2
        ws.column_dimensions[ws.cell(1, i).column_letter].width = min(width, 60)
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=filename,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

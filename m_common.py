"""Shared helpers for the quality registers (numbering, record history, attachments, access)."""
import os

from flask import current_app, g, send_from_directory

import core
from core import get_db, is_privileged, now_ist, today_ist


def next_no(db, table, col, prefix):
    """NCR-2026-001 style number, restarting each calendar year."""
    pre = f"{prefix}-{today_ist()[:4]}-"
    row = db.execute(f"SELECT MAX(CAST(substr({col}, ?) AS INTEGER)) AS n FROM {table} WHERE {col} LIKE ?",
                     (len(pre) + 1, pre + "%")).fetchone()
    return f"{pre}{(row['n'] or 0) + 1:03d}"


def add_event(db, entity, entity_id, text, user=None):
    user = user or getattr(g, "user", None)
    db.execute("INSERT INTO record_events(entity,entity_id,ts,user_id,user_name,text) VALUES (?,?,?,?,?,?)",
               (entity, entity_id, now_ist(), user["id"] if user else None, user["full_name"] if user else "system", text))


def events(db, entity, entity_id):
    return db.execute("SELECT * FROM record_events WHERE entity=? AND entity_id=? ORDER BY id DESC",
                      (entity, entity_id)).fetchall()


def dept_ok(user, dept_id):
    """Privileged roles see every department; others only their own."""
    return is_privileged(user) or (user["department_id"] is not None and user["department_id"] == dept_id)


def save_optional_attachment(field="attachment"):
    """Return (original, stored) for an optional upload, or (None, None). Raises ValueError for a bad type."""
    from flask import request
    f = request.files.get(field)
    if not f or not f.filename:
        return None, None
    saved = core.save_upload(f)
    if not saved:
        raise ValueError("This file type is not allowed (use jpg, png, pdf, doc, xls, ppt, mp4).")
    return saved[1], saved[2]


def send_attachment(stored):
    return send_from_directory(current_app.config["UPLOAD_DIR"], stored)


def users_options(db, dept_id=None, roles=None):
    q = "SELECT id, full_name, emp_code, role, department_id FROM users WHERE is_active=1"
    args = []
    if dept_id is not None:
        q += " AND (department_id=? OR role IN ('management','qms_manager','super_admin'))"
        args.append(dept_id)
    if roles:
        q += " AND role IN (%s)" % ",".join("?" * len(roles))
        args += list(roles)
    return db.execute(q + " ORDER BY full_name", args).fetchall()

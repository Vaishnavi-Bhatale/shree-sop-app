"""Once-a-day reminders. Runs the first time anyone uses the system each day (no separate scheduler needed).

* Daily-checklist SOPs: people who have not started today's checklist get a reminder.
* Checklists left open from earlier days, checklists waiting for supervisor verification.
* SOP acknowledgements that have been pending for 3 days or more.
* Planned audits that are due today or overdue.
"""
from datetime import datetime, timedelta

import core
from core import notify, now_ist, today_ist, users_with_roles

ACK_REMINDER_DAYS = 3


def run_daily_if_due(db):
    today = today_ist()
    row = db.execute("SELECT value FROM settings WHERE key='last_daily_job'").fetchone()
    if row and row["value"] == today:
        return False
    # claim the day first so two simultaneous requests do not both send reminders
    cur = db.execute("INSERT INTO settings(key,value) VALUES ('last_daily_job',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE settings.value<>excluded.value", (today,))
    db.commit()
    if cur.rowcount == 0:
        return False
    send_reminders(db, today)
    db.commit()
    return True


def send_reminders(db, today):
    # 1. daily checklist not started today
    for r in db.execute(
            "SELECT u.id AS uid, s.sop_no, v.title, s.id AS sop_id FROM sops s JOIN sop_revisions v ON v.id=s.active_revision_id "
            "JOIN users u ON u.is_active=1 AND u.role IN ('dept_head','supervisor','employee') AND "
            "(u.department_id=s.department_id OR u.id IN (SELECT user_id FROM sop_assignments WHERE sop_id=s.id)) "
            "WHERE v.daily_checklist=1 AND EXISTS (SELECT 1 FROM sop_steps WHERE revision_id=v.id) "
            "AND NOT EXISTS (SELECT 1 FROM checklist_runs c WHERE c.revision_id=v.id AND c.user_id=u.id AND c.run_date=?) "
            "AND u.role IN ('supervisor','employee')", (today,)).fetchall():
        notify(db, [r["uid"]], "checklist", f"Daily checklist reminder: {r['sop_no']} {r['title']}", "/checklists")
    # 2. older checklists still open
    for r in db.execute("SELECT c.id, c.user_id, s.sop_no, c.run_date FROM checklist_runs c JOIN sops s ON s.id=c.sop_id "
                        "WHERE c.status IN ('Open','Returned') AND c.run_date<?", (today,)).fetchall():
        notify(db, [r["user_id"]], "checklist", f"Checklist not finished: {r['sop_no']} ({r['run_date']})", f"/checklist/{r['id']}")
    # 3. waiting for supervisor verification
    for r in db.execute("SELECT c.id, s.sop_no, s.department_id, p.full_name FROM checklist_runs c JOIN sops s ON s.id=c.sop_id "
                        "JOIN users p ON p.id=c.user_id WHERE c.status='Submitted'").fetchall():
        notify(db, [i for i in users_with_roles(db, ["supervisor", "dept_head"], r["department_id"])
                    if i != db.execute("SELECT user_id FROM checklist_runs WHERE id=?", (r["id"],)).fetchone()[0]],
               "approval", f"Verification pending: {r['sop_no']} ({r['full_name']})", f"/checklist/{r['id']}")
    # 4. acknowledgements pending too long
    cutoff = (datetime.now(core.IST) - timedelta(days=ACK_REMINDER_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
    for r in db.execute("SELECT a.user_id, a.revision_id, s.sop_no FROM acknowledgements a JOIN sop_revisions v ON v.id=a.revision_id "
                        "JOIN sops s ON s.id=v.sop_id WHERE a.status='Pending' AND a.assigned_at<? "
                        "AND s.active_revision_id=a.revision_id", (cutoff,)).fetchall():
        notify(db, [r["user_id"]], "sop", f"Reminder: please read and acknowledge {r['sop_no']}", f"/rev/{r['revision_id']}")
    # 5. audits due
    for r in db.execute("SELECT a.id, a.auditor_id, a.audit_date, d.name FROM audits a JOIN departments d ON d.id=a.department_id "
                        "WHERE a.status='Planned' AND a.audit_date<=?", (today,)).fetchall():
        notify(db, [r["auditor_id"]], "audit", f"Audit due: {r['name']} ({r['audit_date']})", f"/audit/{r['id']}")
    send_quality_reminders(db, today)


def send_quality_reminders(db, today):
    """NCR / CAPA / suggestions / complaints / register items that need attention."""
    # CAPA past its target date (responsible person, department head, QMS)
    for r in db.execute("SELECT id, capa_no, responsible_user_id, department_id, target_date FROM capa "
                        "WHERE status IN ('Open','In Progress') AND target_date<?", (today,)).fetchall():
        who = [r["responsible_user_id"]] + users_with_roles(db, ["dept_head"], r["department_id"]) + users_with_roles(db, ["qms_manager"])
        notify(db, who, "compliance", f"CAPA overdue: {r['capa_no']} (target {r['target_date']})", f"/capa/{r['id']}")
    # CAPA waiting for verification / effectiveness check
    for r in db.execute("SELECT id, capa_no, department_id, responsible_user_id FROM capa WHERE status='Pending Verification'").fetchall():
        notify(db, [i for i in users_with_roles(db, ["dept_head"], r["department_id"]) + users_with_roles(db, ["qms_manager"])
                    if i != r["responsible_user_id"]], "approval", f"CAPA waiting for verification: {r['capa_no']}", f"/capa/{r['id']}")
    for r in db.execute("SELECT id, capa_no, effectiveness_due FROM capa WHERE status='Effectiveness Check' AND effectiveness_due<=?",
                        (today,)).fetchall():
        notify(db, users_with_roles(db, ["qms_manager"]), "approval", f"CAPA effectiveness check due: {r['capa_no']}", f"/capa/{r['id']}")
    # suggestions not reviewed for a week
    week = (datetime.now(core.IST) - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    for r in db.execute("SELECT id, sug_no, department_id FROM suggestions WHERE status='Submitted' AND created_at<?", (week,)).fetchall():
        notify(db, users_with_roles(db, ["dept_head"], r["department_id"]), "approval", f"Suggestion waiting for review: {r['sug_no']}",
               f"/improve/{r['id']}")
    # complaints open for more than a week
    for r in db.execute("SELECT id, complaint_no, department_id FROM complaints WHERE status<>'Closed' AND created_at<?", (week,)).fetchall():
        notify(db, users_with_roles(db, ["dept_head"], r["department_id"]) + users_with_roles(db, ["qms_manager"]), "compliance",
               f"Complaint still open: {r['complaint_no']}", f"/complaints/{r['id']}")
    # register items (calibration due, reviews due, etc.)
    try:
        import m_registers
        m_registers.send_due_reminders(db, today)
    except ImportError:
        pass

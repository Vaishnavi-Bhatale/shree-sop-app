"""KPI dashboard (ISO 9001 clause 9.1): figures taken live from every module."""
from datetime import datetime, timedelta

from flask import Blueprint, abort, g, render_template, request

from core import audit, can, get_db, now_ist, today_ist, xlsx_response

bp = Blueprint("kpi", __name__)


def _one(db, sql, *a):
    v = db.execute(sql, a).fetchone()[0]
    return v if v is not None else 0


def snapshot(db, days=90):
    today = today_ist()
    since = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    k = {"days": days, "since": since}
    # checklists / compliance (verified-correct steps / applicable steps)
    tot = _one(db, "SELECT COUNT(*) FROM checklist_entries e JOIN checklist_runs r ON r.id=e.run_id "
                   "WHERE r.run_date>=? AND r.status IN ('Submitted','Verified','Returned') AND e.result IS NOT NULL AND e.result<>'Not Applicable'", since)
    ok = _one(db, "SELECT COUNT(*) FROM checklist_entries e JOIN checklist_runs r ON r.id=e.run_id JOIN sop_steps s ON s.id=e.step_id "
                  "WHERE r.run_date>=? AND r.status IN ('Submitted','Verified','Returned') AND e.result='Completed' "
                  "AND (s.is_critical=0 OR e.verify_result='Verified')", since)
    k["compliance"] = round(100.0 * ok / tot, 1) if tot else 0
    k["checklists"] = _one(db, "SELECT COUNT(*) FROM checklist_runs WHERE run_date>=?", since)
    k["dev_open"] = _one(db, "SELECT COUNT(*) FROM deviations WHERE status<>'Closed'")
    # NCR / CAPA
    k["ncr_total"] = _one(db, "SELECT COUNT(*) FROM ncr WHERE created_at>=?", since)
    k["ncr_open"] = _one(db, "SELECT COUNT(*) FROM ncr WHERE status<>'Closed'")
    k["ncr_critical_open"] = _one(db, "SELECT COUNT(*) FROM ncr WHERE status<>'Closed' AND severity='Critical'")
    k["capa_open"] = _one(db, "SELECT COUNT(*) FROM capa WHERE status<>'Closed'")
    k["capa_overdue"] = _one(db, "SELECT COUNT(*) FROM capa WHERE status IN ('Open','In Progress') AND target_date<?", today)
    k["capa_closed"] = _one(db, "SELECT COUNT(*) FROM capa WHERE status='Closed' AND closed_at>=?", since)
    k["capa_days"] = round(_one(db, "SELECT AVG(julianday(closed_at)-julianday(created_at)) FROM capa WHERE status='Closed' AND closed_at>=?", since), 1)
    k["capa_not_effective"] = _one(db, "SELECT COUNT(*) FROM capa WHERE cycle>1")
    # complaints
    k["complaints_total"] = _one(db, "SELECT COUNT(*) FROM complaints WHERE received_date>=?", since)
    k["complaints_open"] = _one(db, "SELECT COUNT(*) FROM complaints WHERE status<>'Closed'")
    k["complaint_days"] = round(_one(db, "SELECT AVG(julianday(closed_at)-julianday(created_at)) FROM complaints WHERE status='Closed' AND closed_at>=?", since), 1)
    # audits
    k["audits_done"] = _one(db, "SELECT COUNT(*) FROM audits WHERE status='Completed' AND audit_date>=?", since)
    k["audit_avg"] = round(_one(db, "SELECT AVG(score_percent) FROM audits WHERE status='Completed' AND audit_date>=?", since), 1)
    k["audits_late"] = _one(db, "SELECT COUNT(*) FROM audits WHERE status='Planned' AND audit_date<?", today)
    # suggestions
    k["sug_total"] = _one(db, "SELECT COUNT(*) FROM suggestions WHERE created_at>=?", since)
    k["sug_done"] = _one(db, "SELECT COUNT(*) FROM suggestions WHERE status='Implemented' AND created_at>=?", since)
    # training
    a_tot = _one(db, "SELECT COUNT(*) FROM acknowledgements a JOIN sops s ON s.active_revision_id=a.revision_id")
    a_ok = _one(db, "SELECT COUNT(*) FROM acknowledgements a JOIN sops s ON s.active_revision_id=a.revision_id WHERE a.status='Completed'")
    k["training"] = round(100.0 * a_ok / a_tot, 1) if a_tot else 0
    # registers
    reg = lambda r, cond, *a: _one(db, f"SELECT COUNT(*) FROM reg_records WHERE reg=? AND {cond}", r, *a)  # noqa: E731
    k["obj_total"] = reg("objectives", "1=1")
    k["obj_achieved"] = reg("objectives", "status='Achieved'")
    k["obj_at_risk"] = reg("objectives", "status IN ('At Risk','Missed')")
    k["risk_open"] = reg("risks", "status='Open'")
    k["risk_high"] = reg("risks", "status='Open' AND data LIKE '%\"level\": \"High\"%'")
    k["cal_overdue"] = reg("calibration", "status='In Use' AND due_date<?", today)
    k["mnt_overdue"] = reg("maintenance", "status='Planned' AND due_date<?", today)
    k["sup_approved"] = reg("suppliers", "status='Approved'")
    k["sup_other"] = reg("suppliers", "status IN ('Conditional','Pending','Not Approved')")
    k["sup_reeval_late"] = reg("suppliers", "status NOT IN ('Removed') AND due_date<?", today)
    k["docs_review_late"] = reg("controlled_docs", "status<>'Obsolete' AND due_date<?", today)
    return k


def _tiles(k):
    """(group, label, value, unit, good) where good is True/False/None for colouring."""
    return [
        ("Process control", "SOP checklist compliance", k["compliance"], "%", k["compliance"] >= 90 if k["checklists"] else None),
        ("Process control", "Open deviations", k["dev_open"], "", k["dev_open"] == 0),
        ("Process control", "SOP training completed", k["training"], "%", k["training"] >= 95),
        ("Problems & fixes", "NCR raised", k["ncr_total"], "", None),
        ("Problems & fixes", "NCR open (critical)", f"{k['ncr_open']} ({k['ncr_critical_open']})", "", k["ncr_critical_open"] == 0),
        ("Problems & fixes", "CAPA overdue", k["capa_overdue"], "", k["capa_overdue"] == 0),
        ("Problems & fixes", "Average days to close a CAPA", k["capa_days"], "d", None),
        ("Problems & fixes", "CAPA that needed a second cycle", k["capa_not_effective"], "", k["capa_not_effective"] == 0),
        ("Customer", "Complaints received", k["complaints_total"], "", None),
        ("Customer", "Complaints open", k["complaints_open"], "", k["complaints_open"] == 0),
        ("Customer", "Average days to close a complaint", k["complaint_days"], "d", None),
        ("Audit & improvement", "Audits completed", k["audits_done"], "", None),
        ("Audit & improvement", "Average audit score", k["audit_avg"], "%", k["audit_avg"] >= 85 if k["audits_done"] else None),
        ("Audit & improvement", "Planned audits overdue", k["audits_late"], "", k["audits_late"] == 0),
        ("Audit & improvement", "Suggestions implemented / received", f"{k['sug_done']} / {k['sug_total']}", "", None),
        ("Resources & risks", "Calibration overdue", k["cal_overdue"], "", k["cal_overdue"] == 0),
        ("Resources & risks", "Maintenance overdue", k["mnt_overdue"], "", k["mnt_overdue"] == 0),
        ("Resources & risks", "Open high risks", k["risk_high"], "", k["risk_high"] == 0),
        ("Resources & risks", "Objectives achieved / total", f"{k['obj_achieved']} / {k['obj_total']}", "", None),
        ("Suppliers & documents", "Suppliers approved / not fully approved", f"{k['sup_approved']} / {k['sup_other']}", "", None),
        ("Suppliers & documents", "Supplier re-evaluation overdue", k["sup_reeval_late"], "", k["sup_reeval_late"] == 0),
        ("Suppliers & documents", "Controlled documents overdue for review", k["docs_review_late"], "", k["docs_review_late"] == 0),
    ]


def _days():
    d = request.args.get("days", 90, type=int)
    return d if d in (30, 90, 180, 365) else 90


@bp.route("/kpi")
def dashboard():
    if not can("view_compliance"):
        abort(403)
    k = snapshot(get_db(), _days())
    groups = {}
    for grp, label, val, unit, good in _tiles(k):
        groups.setdefault(grp, []).append((label, val, unit, good))
    return render_template("kpi.html", k=k, groups=groups)


@bp.route("/export/kpi.xlsx")
def export():
    if not can("view_compliance"):
        abort(403)
    db = get_db()
    k = snapshot(db, _days())
    rows = [(grp, label, val, unit) for grp, label, val, unit, _g in _tiles(k)]
    audit(db, "export", "kpi", None, f"{k['days']} days")
    db.commit()
    return xlsx_response(["Area", "Indicator", "Value", "Unit"], rows, "KPI", f"kpi_{k['days']}days.xlsx")

"""Configurable quality registers (ISO 9001 clauses 4 to 10, stages C-F).

Every register is described by a small definition below (fields, statuses, who may view / edit, which date drives reminders).
One shared engine provides the list, form, record page, history, Excel export, access control and due-date reminders, so a
new register costs only a definition. Records are never deleted: set the status to a closed one (Retired, Obsolete ...).
"""
import json
from datetime import datetime, timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from core import audit, can, get_db, is_privileged, notify, now_ist, today_ist, users_with_roles, xlsx_response
from m_common import add_event, dept_ok, events, next_no, save_optional_attachment, send_attachment

bp = Blueprint("reg", __name__)

TOP = ("super_admin", "management", "qms_manager")
DH = TOP + ("dept_head",)
SUP = DH + ("supervisor",)


def F(key, label, typ="text", req=False, opts=None, flag=None, help=None):
    return dict(key=key, label=label, type=typ, req=req, opts=opts or [], flag=flag, help=help)


# stage -> ordering used by the hub page
REGISTERS = {
    # ------------------------------------------------------------- Stage C: audit programme, review
    "audit_programme": dict(
        title="Internal Audit Programme", icon="🗓", clause="9.2", group="Monitor & review", prefix="AUP",
        about="Yearly plan of internal audits: what will be audited, when, by whom. Do each audit in the Audits screen.",
        view=SUP, edit=TOP, scoped=False, closed=("Done", "Cancelled"), statuses=["Planned", "Done", "Postponed", "Cancelled"],
        fields=[F("audit_title", "Audit title", req=True, flag="title"),
                F("area", "Department / process audited", "dept", req=True, flag="dept"),
                F("planned_date", "Planned date", "date", req=True, flag="due"),
                F("auditor", "Auditor", "user", req=True, flag="owner"),
                F("scope", "Scope / SOPs to audit", "area"),
                F("result", "Result summary (after the audit)", "area")]),
    "mgmt_review": dict(
        title="Management Review", icon="🧑‍💼", clause="9.3", group="Monitor & review", prefix="MRV",
        about="Top management reviews the QMS at planned intervals. The form is pre-filled with live figures from this system.",
        view=SUP, edit=TOP, scoped=False, closed=("Closed",), statuses=["Draft", "Held", "Closed"],
        fields=[F("meeting_title", "Meeting title", req=True, flag="title"),
                F("meeting_date", "Meeting date", "date", req=True, flag="due"),
                F("chair", "Chaired by", "user", req=True, flag="owner"),
                F("attendees", "Attendees", "area"),
                F("prev_actions", "Status of actions from the last review", "area"),
                F("context_changes", "Changes in external / internal issues", "area"),
                F("customer", "Customer satisfaction and complaints", "area"),
                F("objectives_perf", "Quality objectives: achieved?", "area"),
                F("process_perf", "Process performance, non-conformities, corrective actions", "area"),
                F("audit_results", "Audit results", "area"),
                F("suppliers", "Performance of suppliers", "area"),
                F("resources", "Adequacy of resources", "area"),
                F("risk_effect", "Effectiveness of actions on risks and opportunities", "area"),
                F("out_improve", "DECISIONS: opportunities for improvement", "area"),
                F("out_changes", "DECISIONS: changes needed in the QMS", "area"),
                F("out_resources", "DECISIONS: resources needed", "area"),
                F("actions", "Action list (who, what, by when)", "area")]),
    # ------------------------------------------------------------- Stage D: system documents
    "quality_policy": dict(
        title="Quality Policy", icon="📜", clause="5.2", group="Leadership & planning", prefix="QPL",
        about="The signed quality policy, its versions, and proof that it was communicated to staff.",
        view=None, edit=TOP, scoped=False, closed=("Superseded",), statuses=["Current", "Superseded", "Draft"],
        fields=[F("version", "Version", req=True, flag="title"),
                F("policy_text", "Policy text", "area", req=True),
                F("approved_by", "Approved by", "user", req=True, flag="owner"),
                F("approval_date", "Approval date", "date", req=True),
                F("communicated", "How and when it was communicated to staff", "area"),
                F("review_date", "Next review date", "date", flag="due")]),
    "objectives": dict(
        title="Quality Objectives", icon="🎯", clause="6.2", group="Leadership & planning", prefix="OBJ",
        about="Measurable objectives for departments, with target, owner and progress.",
        view=None, edit=DH, scoped=True, closed=("Achieved", "Missed", "Cancelled"),
        statuses=["Planned", "On Track", "At Risk", "Achieved", "Missed", "Cancelled"],
        fields=[F("objective", "Objective", req=True, flag="title"),
                F("department", "Department", "dept", req=True, flag="dept"),
                F("measure", "How it is measured", req=True),
                F("target", "Target", req=True),
                F("actual", "Actual so far"),
                F("owner", "Owner", "user", req=True, flag="owner"),
                F("due", "Achieve by", "date", req=True, flag="due"),
                F("plan", "What will be done, resources, how it is evaluated", "area")]),
    "context_issues": dict(
        title="Context & Interested Parties", icon="🌐", clause="4.1 / 4.2", group="Leadership & planning", prefix="CTX",
        about="External and internal issues and the needs of interested parties (customers, regulators, staff, suppliers).",
        view=SUP, edit=TOP, scoped=False, closed=("Closed",), statuses=["Active", "Closed"],
        fields=[F("item", "Issue / interested party", req=True, flag="title"),
                F("kind", "Type", "select", req=True, opts=["External issue", "Internal issue", "Interested party"]),
                F("needs", "Needs, expectations or effect on the QMS", "area", req=True),
                F("monitor", "How it is monitored"),
                F("owner", "Owner", "user", flag="owner"),
                F("review_date", "Review on", "date", flag="due")]),
    "process_register": dict(
        title="Process Register", icon="🔁", clause="4.4", group="Leadership & planning", prefix="PRC",
        about="Each process with its owner, inputs, outputs, linked SOPs and measures.",
        view=None, edit=DH, scoped=True, closed=("Retired",), statuses=["Active", "Retired"],
        fields=[F("process", "Process name", req=True, flag="title"),
                F("department", "Department", "dept", req=True, flag="dept"),
                F("owner", "Process owner", "user", req=True, flag="owner"),
                F("inputs", "Inputs", "area"), F("outputs", "Outputs", "area"),
                F("sops", "Related SOPs (numbers)"),
                F("measures", "How performance is measured"),
                F("risks", "Main risks"),
                F("review_date", "Review on", "date", flag="due")]),
    "controlled_docs": dict(
        title="Controlled Documents", icon="🗂", clause="7.5", group="Support", prefix="DOC",
        about="Register of non-SOP documents: manual, formats, drawings, external standards. Shows when each is due for review.",
        view=None, edit=DH, scoped=False, closed=("Obsolete",), statuses=["Current", "Under Revision", "Obsolete"],
        fields=[F("doc_no", "Document number", req=True),
                F("name", "Document title", req=True, flag="title"),
                F("doc_type", "Type", "select", req=True, opts=["Manual", "Format / Form", "Drawing", "Work instruction",
                                                               "External standard", "Certificate", "Other"]),
                F("version", "Version / revision", req=True),
                F("issue_date", "Issue date", "date", req=True),
                F("owner", "Owner", "user", flag="owner"),
                F("location", "Where the master is kept"),
                F("review_date", "Review due", "date", flag="due")]),
    # ------------------------------------------------------------- Stage E: planning & support
    "risks": dict(
        title="Risks & Opportunities", icon="⚖", clause="6.1", group="Leadership & planning", prefix="RSK",
        about="Risks and opportunities with a score (likelihood × impact, 1-5 each) and the action taken.",
        view=SUP, edit=DH, scoped=True, closed=("Closed",), statuses=["Open", "Treated", "Accepted", "Closed"],
        fields=[F("description", "Risk / opportunity", req=True, flag="title"),
                F("kind", "Type", "select", req=True, opts=["Risk", "Opportunity"]),
                F("department", "Department / process", "dept", req=True, flag="dept"),
                F("likelihood", "Likelihood (1 rare - 5 almost certain)", "num", req=True),
                F("impact", "Impact (1 small - 5 severe)", "num", req=True),
                F("score", "Score", "computed"), F("level", "Level", "computed"),
                F("treatment", "Action planned", "area"),
                F("owner", "Owner", "user", req=True, flag="owner"),
                F("review_date", "Review on", "date", req=True, flag="due")]),
    "change_mgmt": dict(
        title="Change Management", icon="🔀", clause="6.3", group="Leadership & planning", prefix="CHG",
        about="Planned changes to processes, machines, materials or the QMS, with impact and approval.",
        view=SUP, edit=DH, scoped=True, closed=("Implemented", "Rejected", "Cancelled"),
        statuses=["Proposed", "Approved", "Implemented", "Rejected", "Cancelled"],
        fields=[F("change", "Change", req=True, flag="title"),
                F("department", "Department", "dept", req=True, flag="dept"),
                F("reason", "Reason", "area", req=True),
                F("impact", "Impact on quality, safety, delivery", "area", req=True),
                F("approved_by", "Approved by", "user", flag="owner"),
                F("planned_date", "Planned date", "date", req=True, flag="due"),
                F("review", "Review of the effect after the change", "area")]),
    "calibration": dict(
        title="Calibration of Instruments", icon="📏", clause="7.1.5", group="Support", prefix="CAL",
        about="Measuring instruments with their calibration due dates. Reminders go to the owner and the QMS manager.",
        view=SUP, edit=SUP, scoped=True, closed=("Retired",), statuses=["In Use", "Out of Service", "Retired"],
        fields=[F("instrument", "Instrument name", req=True, flag="title"),
                F("tag", "Tag / ID number", req=True),
                F("department", "Department / location", "dept", req=True, flag="dept"),
                F("range", "Range and least count"),
                F("agency", "Calibration agency"),
                F("last_cal", "Last calibrated on", "date", req=True),
                F("interval_days", "Calibration interval (days)", "num", req=True),
                F("next_due", "Next due", "computed", flag="due"),
                F("certificate", "Certificate number"),
                F("owner", "Responsible person", "user", flag="owner")]),
    "maintenance": dict(
        title="Equipment Maintenance", icon="🔧", clause="7.1.3", group="Support", prefix="MNT",
        about="Planned and breakdown maintenance of machines and infrastructure.",
        view=SUP, edit=SUP, scoped=True, closed=("Done", "Cancelled"), statuses=["Planned", "Done", "Cancelled"],
        fields=[F("equipment", "Equipment", req=True, flag="title"),
                F("department", "Department", "dept", req=True, flag="dept"),
                F("kind", "Type", "select", req=True, opts=["Preventive", "Breakdown", "Inspection"]),
                F("planned_date", "Planned date", "date", req=True, flag="due"),
                F("done_date", "Done on", "date"),
                F("owner", "Done by / responsible", "user", flag="owner"),
                F("remarks", "Work done / findings", "area")]),
    "skills": dict(
        title="Skill Matrix", icon="🧩", clause="7.2", group="Support", prefix="SKL",
        about="Who can do which operation and at what level (0 none - 4 can train others), with re-assessment dates.",
        view=SUP, edit=DH, scoped=True, closed=("Retired",), statuses=["Current", "Retired"],
        fields=[F("person", "Employee", "user", req=True, flag="owner"),
                F("operation", "Operation / skill", req=True, flag="title"),
                F("department", "Department", "dept", req=True, flag="dept"),
                F("level", "Level (0-4)", "num", req=True),
                F("assessed_on", "Assessed on", "date", req=True),
                F("next_due", "Re-assess by", "date", flag="due"),
                F("remarks", "Remarks / training needed", "area")]),
    "knowledge": dict(
        title="Knowledge Base", icon="💡", clause="7.1.6", group="Support", prefix="KNW",
        about="Lessons learned and know-how worth keeping: what we learned from problems, trials and experts.",
        view=None, edit=SUP, scoped=False, closed=("Archived",), statuses=["Published", "Draft", "Archived"],
        fields=[F("topic", "Topic", req=True, flag="title"),
                F("category", "Category", "select", req=True, opts=["Lesson learned", "Tip / know-how", "Reference", "Training material"]),
                F("body", "What we learned", "area", req=True),
                F("source", "Source (NCR, trial, expert ...)"),
                F("department", "Department", "dept", flag="dept")]),
    # ------------------------------------------------------------- Stage F: operation
    "suppliers": dict(
        title="Suppliers", icon="🚚", clause="8.4", group="Operation", prefix="SUP",
        about="Approved supplier list with evaluation score and re-evaluation date.",
        view=SUP, edit=DH, scoped=False, closed=("Removed",), statuses=["Approved", "Conditional", "Pending", "Not Approved", "Removed"],
        fields=[F("name", "Supplier name", req=True, flag="title"),
                F("category", "What they supply", req=True),
                F("contact", "Contact person / phone"),
                F("score", "Evaluation score (0-100)", "num", req=True),
                F("evaluated_on", "Evaluated on", "date", req=True),
                F("criteria", "Basis of evaluation (quality, delivery, price, service)", "area"),
                F("owner", "Evaluated by", "user", flag="owner"),
                F("reeval", "Re-evaluate by", "date", req=True, flag="due")]),
    "traceability": dict(
        title="Product Traceability", icon="🧵", clause="8.5.2", group="Operation", prefix="TRC",
        about="Link each product batch / serial number to its material, process and customer, so a recall is possible.",
        view=SUP, edit=SUP, scoped=True, closed=("Dispatched", "Recalled"), statuses=["In Stock", "Dispatched", "Recalled"],
        fields=[F("product", "Product", req=True, flag="title"),
                F("serial", "Batch / serial number", req=True),
                F("department", "Made in", "dept", flag="dept"),
                F("made_on", "Date made", "date", req=True),
                F("material", "Material lots used"),
                F("supplier", "Material supplier"),
                F("sop", "SOP(s) followed"),
                F("customer", "Customer / invoice"),
                F("dispatch_date", "Dispatch date", "date"),
                F("notes", "Notes", "area")]),
    "order_review": dict(
        title="Order / Contract Review", icon="📝", clause="8.2.3", group="Operation", prefix="ORD",
        about="Review of customer requirements before accepting an order: can we deliver what is asked, on time?",
        view=SUP, edit=SUP, scoped=False, closed=("Delivered", "Rejected"), statuses=["Pending Review", "Accepted", "Rejected", "Delivered"],
        fields=[F("order_no", "Order / enquiry number", req=True, flag="title"),
                F("customer", "Customer", req=True),
                F("product", "Product / quantity", req=True),
                F("requirements", "Customer requirements and specifications", "area", req=True),
                F("capable", "Can we meet it?", "select", req=True, opts=["Yes", "Yes, with conditions", "No"]),
                F("conditions", "Conditions / differences from the order", "area"),
                F("reviewer", "Reviewed by", "user", req=True, flag="owner"),
                F("delivery", "Promised delivery date", "date", req=True, flag="due")]),
    "design_change": dict(
        title="Design & Development Changes", icon="📐", clause="8.3.6", group="Operation", prefix="DSN",
        about="Changes to product design or specification: reason, verification, validation and approval.",
        view=SUP, edit=DH, scoped=False, closed=("Implemented", "Rejected"),
        statuses=["Requested", "Under Review", "Approved", "Implemented", "Rejected"],
        fields=[F("product", "Product / drawing", req=True, flag="title"),
                F("change", "Change requested", "area", req=True),
                F("reason", "Reason", "area", req=True),
                F("requested_by", "Requested by", "user", req=True, flag="owner"),
                F("verification", "Verification done (checked against design inputs)", "area"),
                F("validation", "Validation done (trial / test)", "area"),
                F("effect", "Effect on parts already delivered", "area"),
                F("target_date", "Implement by", "date", flag="due")]),
}
GROUP_ORDER = ["Leadership & planning", "Support", "Operation", "Monitor & review"]


# ------------------------------------------------------------------ helpers

def _cfg(reg):
    c = REGISTERS.get(reg)
    if not c:
        abort(404)
    return c


def can_view(cfg, u=None):
    u = u or g.user
    return cfg["view"] is None or u["role"] in cfg["view"]


def can_edit(cfg, rec=None, u=None):
    u = u or g.user
    if u["role"] not in cfg["edit"]:
        return False
    if rec is not None and cfg["scoped"] and u["role"] not in TOP:
        return rec["department_id"] is not None and rec["department_id"] == u["department_id"]
    return True


def _visible(cfg, rec):
    u = g.user
    if not can_view(cfg):
        return False
    if cfg["scoped"] and not is_privileged(u) and rec["department_id"] is not None:
        return rec["department_id"] == u["department_id"]
    return True


def _compute(reg, data):
    """Derived fields. Raises ValueError with a message for impossible values."""
    if reg == "risks":
        lk, im = int(data["likelihood"]), int(data["impact"])
        data["score"] = lk * im
        data["level"] = "High" if lk * im >= 13 else "Medium" if lk * im >= 6 else "Low"
    if reg == "calibration":
        d = datetime.strptime(data["last_cal"], "%Y-%m-%d") + timedelta(days=int(data["interval_days"]))
        data["next_due"] = d.strftime("%Y-%m-%d")
    return data


def _toint(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return -1


def _numeric_limits(reg, key):
    return {("risks", "likelihood"): (1, 5), ("risks", "impact"): (1, 5), ("skills", "level"): (0, 4),
            ("suppliers", "score"): (0, 100), ("calibration", "interval_days"): (1, 3650)}.get((reg, key), (0, 10 ** 9))


def parse_form(db, reg, cfg, old=None, form=None):
    """Validate the posted form (or a dict, for CSV import). Returns (data, status, error)."""
    f = form if form is not None else request.form
    data, err = {}, None
    users = {r["id"] for r in db.execute("SELECT id FROM users WHERE is_active=1")}
    depts = {r["id"] for r in db.execute("SELECT id FROM departments WHERE is_active=1")}
    for fld in cfg["fields"]:
        k, t = fld["key"], fld["type"]
        if t == "computed":
            continue
        v = (f.get(k) or "").strip()
        if not v:
            if fld["req"]:
                err = f"'{fld['label']}' is required."
                break
            data[k] = ""
            continue
        if t == "date":
            try:
                datetime.strptime(v, "%Y-%m-%d")
            except ValueError:
                err = f"'{fld['label']}' is not a valid date."
                break
        elif t == "select" and v not in fld["opts"]:
            err = f"'{fld['label']}': choose one of the listed values."
            break
        elif t == "num":
            try:
                n = int(v)
            except ValueError:
                err = f"'{fld['label']}' must be a whole number."
                break
            lo, hi = _numeric_limits(reg, k)
            if not lo <= n <= hi:
                err = f"'{fld['label']}' must be between {lo} and {hi}."
                break
            v = str(n)
        elif t == "user" and _toint(v) not in users:
            err = f"'{fld['label']}': choose a person from the list."
            break
        elif t == "dept" and _toint(v) not in depts:
            err = f"'{fld['label']}': choose a department from the list."
            break
        data[k] = v
    status = f.get("status") or (old["status"] if old else cfg["statuses"][0])
    if not err and status not in cfg["statuses"]:
        err = "Choose a valid status."
    if not err:
        # cross-field rules
        if reg == "maintenance" and data.get("done_date") and data["done_date"] > today_ist():
            err = "'Done on' cannot be in the future."
        if reg == "maintenance" and status == "Done" and not data.get("done_date"):
            err = "Enter the 'Done on' date when the status is Done."
        if reg == "calibration" and data.get("last_cal") and data["last_cal"] > today_ist():
            err = "'Last calibrated on' cannot be in the future."
        if reg == "traceability" and data.get("dispatch_date") and data.get("made_on") and data["dispatch_date"] < data["made_on"]:
            err = "Dispatch date cannot be before the date made."
        if reg == "traceability" and status == "Dispatched" and not data.get("dispatch_date"):
            err = "Enter the dispatch date when the status is Dispatched."
        if reg == "skills" and data.get("next_due") and data.get("assessed_on") and data["next_due"] < data["assessed_on"]:
            err = "'Re-assess by' cannot be before the assessment date."
        if reg == "suppliers" and status == "Approved" and int(data["score"]) < 50:
            err = "A supplier with an evaluation score below 50 cannot be 'Approved' (use Conditional or Not Approved)."
        if reg == "order_review" and status == "Accepted" and data.get("capable") == "No":
            err = "An order we cannot meet cannot be 'Accepted'. Reject it or record the conditions."
        if reg == "order_review" and status == "Accepted" and data.get("capable") == "Yes, with conditions" and not data.get("conditions"):
            err = "Write the conditions before accepting."
        if reg == "mgmt_review" and status in ("Held", "Closed") and not (data.get("out_improve") or data.get("out_changes") or data.get("out_resources") or data.get("actions")):
            err = "A review that was held must record decisions or actions."
        if reg == "design_change" and status in ("Approved", "Implemented") and not (data.get("verification") and data.get("validation")):
            err = "Record verification and validation before approving a design change."
        if reg == "risks" and status == "Closed" and not data.get("treatment"):
            err = "Record the action taken before closing a risk."
    if not err:
        try:
            data = _compute(reg, data)
        except (ValueError, KeyError):
            err = "Check the dates and numbers."
    return data, status, err


def _flags(cfg, data):
    out = dict(title=None, owner=None, dept=None, due=None)
    for fld in cfg["fields"]:
        if fld["flag"] and data.get(fld["key"]):
            v = data[fld["key"]]
            out[fld["flag"]] = int(v) if fld["flag"] in ("owner", "dept") else v
    if not out["title"]:
        out["title"] = "-"
    return out


def _record(db, reg, rid):
    r = db.execute("SELECT * FROM reg_records WHERE id=? AND reg=?", (rid, reg)).fetchone()
    if not r:
        abort(404)
    return r


def _rec_overdue(cfg, r):
    return bool(r["due_date"]) and r["due_date"] < today_ist() and r["status"] not in cfg["closed"]


def _hydrate(db, cfg, r):
    data = json.loads(r["data"] or "{}")
    shown = []
    users = {u["id"]: u["full_name"] for u in db.execute("SELECT id, full_name FROM users")}
    depts = {d["id"]: d for d in db.execute("SELECT * FROM departments")}
    for fld in cfg["fields"]:
        v = data.get(fld["key"], "")
        if fld["type"] == "user" and v:
            v = users.get(int(v), "-")
        elif fld["type"] == "dept" and v:
            d = depts.get(int(v))
            v = (d["name_mr"] if g.get("lang_is_mr") and d and d["name_mr"] else d["name"]) if d else "-"
        shown.append((fld, v))
    return data, shown


# ------------------------------------------------------------------ hub, list, export

@bp.route("/qms")
def hub():
    db = get_db()
    today = today_ist()
    groups = {}
    for key, cfg in REGISTERS.items():
        if not can_view(cfg):
            continue
        row = db.execute("SELECT COUNT(*) AS n, SUM(status NOT IN (%s)) AS open_n, "
                         "SUM(due_date IS NOT NULL AND due_date<? AND status NOT IN (%s)) AS late FROM reg_records WHERE reg=?"
                         % (",".join("?" * len(cfg["closed"])), ",".join("?" * len(cfg["closed"]))),
                         tuple(cfg["closed"]) + (today,) + tuple(cfg["closed"]) + (key,)).fetchone()
        groups.setdefault(cfg["group"], []).append((key, cfg, row["n"] or 0, row["open_n"] or 0, row["late"] or 0))
    return render_template("qms_hub.html", groups=[(g_, groups[g_]) for g_ in GROUP_ORDER if g_ in groups])


def _list_query(db, reg, cfg):
    sql, args = "SELECT r.*, u.full_name AS owner_name, d.name AS dname, d.name_mr AS dname_mr FROM reg_records r " \
                "LEFT JOIN users u ON u.id=r.owner_id LEFT JOIN departments d ON d.id=r.department_id WHERE r.reg=?", [reg]
    if cfg["scoped"] and not is_privileged(g.user):
        sql += " AND (r.department_id=? OR r.department_id IS NULL)"
        args.append(g.user["department_id"] or -1)
    return sql, args


@bp.route("/r/<reg>")
def index(reg):
    cfg = _cfg(reg)
    if not can_view(cfg):
        abort(403)
    db = get_db()
    status = request.args.get("status", "open")
    q = (request.args.get("q") or "").strip()
    sql, args = _list_query(db, reg, cfg)
    ph = ",".join("?" * len(cfg["closed"]))
    if status == "open":
        sql += f" AND r.status NOT IN ({ph})"
        args += list(cfg["closed"])
    elif status == "late":
        sql += f" AND r.status NOT IN ({ph}) AND r.due_date<?"
        args += list(cfg["closed"]) + [today_ist()]
    elif status in cfg["statuses"]:
        sql += " AND r.status=?"
        args.append(status)
    if q:
        sql += " AND (r.title LIKE ? OR r.rec_no LIKE ? OR r.data LIKE ?)"
        args += [f"%{q}%"] * 3
    rows = db.execute(sql + " ORDER BY (r.due_date IS NULL), r.due_date, r.id DESC LIMIT 400", args).fetchall()
    return render_template("reg_list.html", reg=reg, cfg=cfg, rows=rows, status=status, q=q, today=today_ist(),
                           can_edit=can_edit(cfg), overdue=lambda r: _rec_overdue(cfg, r))


@bp.route("/r/<reg>/export.xlsx")
def export(reg):
    cfg = _cfg(reg)
    if not can_view(cfg) or not can("export"):
        abort(403)
    db = get_db()
    sql, args = _list_query(db, reg, cfg)
    rows = []
    for r in db.execute(sql + " ORDER BY r.id", args):
        data, shown = _hydrate(db, cfg, r)
        rows.append([r["rec_no"], r["status"], r["due_date"]] + [v for _f, v in shown])
    audit(db, "export", "register:" + reg, None, f"{len(rows)} rows")
    db.commit()
    return xlsx_response(["No", "Status", "Due"] + [f["label"] for f in cfg["fields"]], rows, cfg["title"], f"{reg}.xlsx")


# ------------------------------------------------------------------ record pages

def _form_context(db, cfg, rec=None, data=None):
    depts = db.execute("SELECT * FROM departments WHERE is_active=1 ORDER BY sort_order,name").fetchall()
    if cfg["scoped"] and not is_privileged(g.user):
        depts = [d for d in depts if d["id"] == g.user["department_id"]]
    users = db.execute("SELECT id, full_name, emp_code FROM users WHERE is_active=1 ORDER BY full_name").fetchall()
    return dict(depts=depts, users=users, data=data or {}, rec=rec)


def _prefill(db, reg):
    if reg != "mgmt_review":
        return {}
    import m_kpi
    k = m_kpi.snapshot(db, 180)
    return {
        "customer": f"Complaints received: {k['complaints_total']} (open now: {k['complaints_open']}); average days to close: {k['complaint_days']}.",
        "objectives_perf": f"Objectives: {k['obj_achieved']} achieved, {k['obj_at_risk']} at risk or missed, of {k['obj_total']}.",
        "process_perf": f"SOP checklist compliance: {k['compliance']}%. NCR raised: {k['ncr_total']} (open {k['ncr_open']}). "
                        f"CAPA open: {k['capa_open']}, overdue: {k['capa_overdue']}, closed: {k['capa_closed']}.",
        "audit_results": f"SOP audits completed: {k['audits_done']}, average score {k['audit_avg']}%.",
        "suppliers": f"Suppliers: {k['sup_approved']} approved, {k['sup_other']} conditional / pending / not approved.",
        "risk_effect": f"Risks open: {k['risk_open']} (high: {k['risk_high']}).",
        "resources": f"Instruments with calibration overdue: {k['cal_overdue']}. Maintenance overdue: {k['mnt_overdue']}.",
        "prev_actions": f"Improvement suggestions: {k['sug_total']} received, {k['sug_done']} implemented.",
    }


def _save(db, reg, cfg, data, status, rec=None, attach=True):
    fl = _flags(cfg, data)
    u = g.user
    ts = now_ist()
    aname = astored = None
    if attach:
        try:
            aname, astored = save_optional_attachment()
        except ValueError as e:
            return None, str(e)
    if rec is None:
        no = next_no(db, "reg_records", "rec_no", cfg["prefix"])
        cur = db.execute("INSERT INTO reg_records(reg,rec_no,title,status,owner_id,department_id,due_date,data,attachment_name,"
                         "attachment_stored_name,created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (reg, no, fl["title"], status, fl["owner"], fl["dept"], fl["due"], json.dumps(data), aname, astored, u["id"], ts, ts))
        rid = cur.lastrowid
        add_event(db, reg, rid, f"Record created ({status})")
        audit(db, "register_created", "register:" + reg, rid, f"{no}: {fl['title'][:100]}")
    else:
        rid = rec["id"]
        old = json.loads(rec["data"] or "{}")
        changed = [f["label"] for f in cfg["fields"] if str(old.get(f["key"], "")) != str(data.get(f["key"], ""))]
        if status != rec["status"]:
            changed.insert(0, f"Status {rec['status']} -> {status}")
        db.execute("UPDATE reg_records SET title=?, status=?, owner_id=?, department_id=?, due_date=?, data=?, updated_at=?"
                   + (", attachment_name=?, attachment_stored_name=?" if astored else "") + " WHERE id=?",
                   (fl["title"], status, fl["owner"], fl["dept"], fl["due"], json.dumps(data), ts)
                   + ((aname, astored) if astored else ()) + (rid,))
        add_event(db, reg, rid, "Updated: " + (", ".join(changed) if changed else "no field changed") + (" (new attachment)" if astored else ""))
        audit(db, "register_updated", "register:" + reg, rid, rec["rec_no"])
        if status != rec["status"] and status in cfg["closed"]:
            audit(db, "register_closed", "register:" + reg, rid, f"{rec['rec_no']} -> {status}")
    if fl["owner"] and fl["owner"] != u["id"] and rec is None:
        notify(db, [fl["owner"]], "approval", f"{cfg['title']}: assigned to you - {fl['title'][:60]}", url_for("reg.view", reg=reg, rid=rid))
    return rid, None


@bp.route("/r/<reg>/new", methods=["GET", "POST"])
def new(reg):
    cfg = _cfg(reg)
    if not can_view(cfg) or not can_edit(cfg):
        abort(403)
    db = get_db()
    data = _prefill(db, reg)
    if request.method == "POST":
        data, status, err = parse_form(db, reg, cfg)
        if not err and cfg["scoped"] and not is_privileged(g.user):
            d = _flags(cfg, data)["dept"]
            if d is not None and d != g.user["department_id"]:
                err = "You can only add records for your own department."
        if not err:
            rid, err = _save(db, reg, cfg, data, status)
        if err:
            db.rollback()
            flash(err, "error")
        else:
            db.commit()
            flash("Saved.", "ok")
            return redirect(url_for("reg.view", reg=reg, rid=rid))
    return render_template("reg_form.html", reg=reg, cfg=cfg, **_form_context(db, cfg, None, data), status=cfg["statuses"][0], today=today_ist())


@bp.route("/r/<reg>/<int:rid>")
def view(reg, rid):
    cfg = _cfg(reg)
    db = get_db()
    r = _record(db, reg, rid)
    if not _visible(cfg, r):
        abort(403)
    g.lang_is_mr = False
    from flask import session
    g.lang_is_mr = session.get("lang") == "mr"
    data, shown = _hydrate(db, cfg, r)
    return render_template("reg_view.html", reg=reg, cfg=cfg, r=r, shown=shown, evs=events(db, reg, rid),
                           can_edit=can_edit(cfg, r), overdue=_rec_overdue(cfg, r))


@bp.route("/r/<reg>/<int:rid>/file")
def file(reg, rid):
    cfg = _cfg(reg)
    r = _record(get_db(), reg, rid)
    if not _visible(cfg, r) or not r["attachment_stored_name"]:
        abort(404)
    return send_attachment(r["attachment_stored_name"])


@bp.route("/r/<reg>/<int:rid>/edit", methods=["GET", "POST"])
def edit(reg, rid):
    cfg = _cfg(reg)
    db = get_db()
    r = _record(db, reg, rid)
    if not _visible(cfg, r) or not can_edit(cfg, r):
        abort(403)
    data = json.loads(r["data"] or "{}")
    status = r["status"]
    if request.method == "POST":
        data, status, err = parse_form(db, reg, cfg, r)
        if not err and cfg["scoped"] and not is_privileged(g.user):
            d = _flags(cfg, data)["dept"]
            if d is not None and d != g.user["department_id"]:
                err = "You can only keep records for your own department."
        if not err:
            _, err = _save(db, reg, cfg, data, status, r)
        if err:
            db.rollback()
            flash(err, "error")
        else:
            db.commit()
            flash("Saved.", "ok")
            return redirect(url_for("reg.view", reg=reg, rid=rid))
    return render_template("reg_form.html", reg=reg, cfg=cfg, **_form_context(db, cfg, r, data), status=status, today=today_ist())


# ------------------------------------------------------------------ reminders

def send_due_reminders(db, today):
    """Owner + QMS manager are reminded 14, 7, 3, 1 and 0 days before the due date, and every day when overdue."""
    soon = {(datetime.strptime(today, "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d"): n for n in (14, 7, 3, 1, 0)}
    qms = users_with_roles(db, ["qms_manager"])
    for key, cfg in REGISTERS.items():
        ph = ",".join("?" * len(cfg["closed"]))
        for r in db.execute(f"SELECT * FROM reg_records WHERE reg=? AND due_date IS NOT NULL AND status NOT IN ({ph}) AND due_date<=?",
                            (key,) + tuple(cfg["closed"]) + ((datetime.strptime(today, '%Y-%m-%d') + timedelta(days=14)).strftime('%Y-%m-%d'),)):
            if r["due_date"] < today:
                msg = f"OVERDUE - {cfg['title']}: {r['title'][:50]} (due {r['due_date']})"
            elif r["due_date"] in soon:
                msg = f"Due in {soon[r['due_date']]} day(s) - {cfg['title']}: {r['title'][:50]}"
            else:
                continue
            who = set(qms)
            if r["owner_id"]:
                who.add(r["owner_id"])
            if r["department_id"]:
                who |= set(users_with_roles(db, ["dept_head"], r["department_id"]))
            notify(db, who, "compliance", msg, f"/r/{key}/{r['id']}")


@bp.route("/guide")
def guide():
    return render_template("guide.html")

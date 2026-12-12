# SHREE SOP – Standardization & Continuous Improvement System
*Standardize Every Process. Improve Every Day.*

Web application for Shree Hospital Equipment, Ichalkaranji. Python + Flask + SQLite, no other services needed.
Works on phones (bottom navigation, large buttons) and desktops (sidebar). English and Marathi (मराठी) toggle on every screen.

## Run it

```bash
pip install flask openpyxl        # Python 3.10+
python app.py                     # http://127.0.0.1:5000
```

* **First run** creates the 15 departments and one Super Admin. The one-time password is printed in the terminal and saved in
  `instance/FIRST_RUN_CREDENTIALS.txt`. Login ID `ADMIN`. You must change the password at first login; then delete that file.
* **Try it with sample data (optional):** `python seed_demo.py` adds one user per role (password `Demo@1234`) and two sample Active SOPs
  (one in Marathi). Deactivate those users before real use.
* **Make it reachable from factory phones:** `SOP_HOST=0.0.0.0 python app.py` on the office PC/server, then open `http://<PC-IP>:5000`.
  For real use put it behind HTTPS (e.g. `waitress` or `gunicorn` + nginx/Caddy) and set `SOP_HTTPS=1`.
* **Backup:** copy the `instance/` folder (database + uploaded photos/videos + secret key). That is everything.
* **Tests:** `python tests.py` (13 end-to-end tests of logins, permissions, SOP workflow, versioning, audit trail).

## What works today (Phase 1 – complete)

| Area | Details |
|---|---|
| Login & roles | Individual login per employee (Login ID = employee code). Roles: Super Admin, Management, Department Head, Supervisor, Employee. Forced password change at first login, 5-wrong-attempt lockout (15 min), CSRF protection, 12-hour sessions. |
| Departments | All 15 pre-loaded with Marathi names. Super Admin can add / edit / remove (departments in use are deactivated, never lose history). |
| SOP creation | Every field in the brief: title, auto number (SOP-LSR-001), department, process, purpose, scope, responsibility, tools, steps (with CRITICAL and PHOTO-proof flags), quality checkpoints, safety, expected output, common mistakes, verification checklist, photos / videos / documents (all optional: an SOP can have a video, a photo, a document, or none; set `SOP_REQUIRE_VIDEO=1` if you ever want a video to be compulsory), created / approved by, dates, revision number. Optional understanding quiz. |
| Approval workflow | Draft → Under Review → Approved → Active → Obsolete. Author cannot approve own SOP (except Super Admin). Reviewer can return with a note. **Employees only ever see the Active revision.** |
| Library & search | Search by SOP number, title, process, purpose **and step text**; filter by department / status. Print or "Save as PDF" view (works for Marathi). Export register to Excel. |
| Employee acknowledgement | Per-revision "Read & Understood" with confirm tick; quiz (pass mark 70 %, attempts logged). Employee-wise training records, per-department completion bars, Excel export. |
| Version control | New revision copies the Active one; what / why is mandatory; system lists which sections changed; approval required; activating retires the old revision (kept for audit, hidden from workers); affected staff notified; "important revision" forces re-acknowledgement. |
| Assignments | Department staff are assigned automatically; Department Head can add people from other departments. |
| Notifications | In-app (bell icon) for assignments, revisions, approvals, returns, withdrawals. |
| Audit trail | Append-only log (database triggers block edit/delete) of logins, SOP lifecycle, acknowledgements, user and department changes, exports. |

## Version 2.0 – ISO 9001 support (Stage A)

| Area | Details |
|---|---|
| Daily checklists | Tick "Daily checklist" on an SOP revision. Employees start today's checklist from **Checklists**; supervisors/heads can assign one to a person for a date. Each step: Completed / Not Completed (remark compulsory) / Not Applicable (remark compulsory). Photo-proof steps need a photo. Time and person are stamped by the server. |
| Supervisor verification | Critical steps (Completed or N/A) must be verified by a supervisor / department head of that department, never the person who did the work. Rejection (reason compulsory) returns the checklist to the employee and records a deviation. |
| Compliance dashboard | Verified-correct steps ÷ applicable steps, by department, SOP and employee, 7/30/90 days, Excel export. |
| Deviations | Created automatically from "Not Completed", rejected verification and audit findings; anyone can also report one. Closed by supervisor / head / QMS with a closure note. |
| SOP audits | Plan an audit of an SOP in a department, auditor goes step by step (Conforming / Non-conforming / Observation / N/A). Score and deviations are generated. The auditor should not belong to the audited department (warning). |
| ISO 9001 map | 2015 clause list (2026 edition notes flagged "verify against the published standard"). QMS Manager / Management / Admin tag SOPs to clauses; coverage page and Excel export for auditors. |
| QMS Manager role | New role: sees everything, reviews/activates SOPs, runs audits, tags clauses; cannot manage users. |
| Reminders | Once a day (on the first login of the day): checklist not started, open checklists from earlier days, verification pending, acknowledgements pending 3+ days, audits due. |

## Version 3.2 – comments and the Help board

* **Comments** appear at the bottom of an SOP revision, NCR, CAPA, suggestion, complaint and every register record. Anyone who may open the record can write a comment (optionally with a photo or document). The record's owner and earlier commenters get a bell notification. Comments cannot be edited or deleted, and each one is written to the Audit Trail.
* **Help board** (menu: *Help board*): any user posts a problem or question with an optional photo and related SOP. It is visible to the poster's department, QMS and management; tick *Share with all departments* to open it to everybody. The department head, supervisors and QMS manager are notified. Answers come as comments; the poster, the department head, QMS, management or Super Admin marks it **Solved** with a short solution (a solved thread is closed for new comments until reopened). Solutions are searchable.
* Database: two new tables (schema version 4). Upgrade as usual: copy the files over, keep `instance`; the app backs up and upgrades the database itself ("upgraded database from version 3 to 4").
* Tests: `python tests_v6.py`.

## Version 3.1 – CSV import

* **Where:** Quality System → *CSV import*, or the **⬆ CSV** button on a register page, the Users page and the SOP library.
* **What can be imported:** the 17 quality registers (calibration, maintenance, suppliers, risks, skills, controlled documents ...), users, and SOPs as **Drafts only**.
* **How:** download the template, fill it in Excel, save as *CSV UTF-8* (comma or semicolon both work, dates DD-MM-YYYY or YYYY-MM-DD), upload. The whole file is checked first; the same rules as the normal forms apply (for example no Approved supplier below 50 points). Nothing is saved unless **every** row is correct. Identical records are refused so a file cannot be imported twice by mistake.
* **Users:** a one-time password is created for each user and shown once on the result page (print it). Super Admin users cannot be imported.
* **SOPs:** imported as Draft revision 1; they still go through review, approval and activation. Steps go one per line in the cell (or separated by `|`); critical and photo steps are given as step numbers such as `1,3`. Videos and photos are added later on the SOP page.
* **Not importable on purpose:** checklists, verifications, audits, NCR, CAPA and acknowledgements, because the server stamps who did what and when.
* Every import is written to the Audit Trail. Limit: 500 rows / 1 MB per file. No database change: upgrade by copying the files over and keeping `instance`.
* Tests: `python tests_v5.py`.

## Version 3.0 – complete quality system (Stages B to F)

Open **Quality System** in the menu for the hub: every ISO 9001 area, its records and what is overdue. **How it works** (in the hub) explains the cycle in English and Marathi for each role.

| Area (ISO 9001) | What it does |
|---|---|
| **NCR** (10.2) | Raised by hand, from a deviation or audit finding, or from a complaint. Severity Minor / Major / Critical. Containment (immediate action) is compulsory before closing. Major and Critical need a closed CAPA first; Critical can only be closed by QMS / Management / Admin. |
| **CAPA** (10.2) | Open → In Progress → Pending Verification → Effectiveness Check → Closed. Needs root cause, action plan, owner and target date. The person who did the work cannot verify it. Effectiveness is checked by a QMS / Management user only after the waiting period (default 60 days). If not effective the CAPA reopens with a new date (cycle 2, 3 ...). |
| **Improvement suggestions** (10.3) | Anyone can submit (problem, today's method, idea, benefit, saving, photo). Department head / QMS / Management approve, reject, or ask for changes (reason compulsory); nobody reviews their own suggestion. Approved ones are marked Implemented with a note. History per SOP. |
| **Complaints** (8.2.1, 9.1.2) | Received → Under Investigation → Responded → Closed. The reply needs an investigation first and a valid date. Can raise an NCR; the complaint cannot be closed while that NCR is open. |
| **KPI dashboard** (9.1) | Live figures from all modules for 30 / 90 / 180 / 365 days, with Excel export. |
| **Management review** (9.3) | The form is pre-filled with live figures (complaints, NCR, CAPA, audits, compliance, objectives, suppliers, risks, calibration). A review marked Held must record decisions or actions. |
| **Registers** (4 to 8) | Quality policy, quality objectives, context and interested parties, process register, controlled documents, risks and opportunities (score = likelihood x impact), change management, calibration of instruments (next due date calculated), equipment maintenance, skill matrix, knowledge base, suppliers, product traceability, order / contract review, design change, internal audit programme. Every register has search, overdue filter, history, optional attachment and Excel export. Records are never deleted: set a closed status (Retired, Obsolete ...). |
| **Reminders** | Daily: overdue CAPA, CAPA waiting for verification or effectiveness check, suggestions unreviewed for 7 days, complaints open 7+ days, and every register item due in 14 / 7 / 3 / 1 / 0 days or overdue (owner, department head, QMS manager). |

Everything these registers ask for is only a *starting design*: field names, severity wording and the 60-day check can be changed in `m_capa.py` and `m_registers.py` (each register is one small definition near the top of that file).

### Upgrading from version 1.x or 2.x (keeps all your data)

1. Stop the app (Ctrl+C).
2. Copy the new files over the old ones. **Do not touch the `instance/` folder.**
3. Start it again (`python app.py`). The app detects the old database, makes an automatic copy in `instance/backups/`, then upgrades it. You will see a line such as "upgraded database from version 2 to 3".
4. Log in as Admin; create users for the new roles if needed (QMS Manager).

Tests: `python tests.py`, `python tests_v2.py`, `python tests_v3.py`, `python tests_v4.py`.

## Who can do what

| | Super Admin | Management | Dept Head | Supervisor | Employee |
|---|:-:|:-:|:-:|:-:|:-:|
| Users & departments | ✔ | | | | |
| Create / edit SOP drafts | ✔ | | own dept | | |
| Approve SOP | ✔ | ✔ | | | |
| Activate / withdraw | ✔ | ✔ | own dept | | |
| See all departments & statuses | ✔ | ✔ | | | |
| Training records & exports | ✔ | ✔ | own dept | own dept | own only (My SOPs) |
| Audit trail | ✔ | ✔ | | | |

*QMS Manager (new): same as Management for viewing, review, audits and ISO tagging; no user administration.*

| Read Active SOPs, acknowledge, quiz | ✔ | ✔ | ✔ | ✔ | ✔ (own dept or assigned) |

## Good to know

* Videos: mp4 / webm / mov, up to 300 MB per upload (phone videos play in the SOP page). A new revision automatically carries over the previous revision's videos; replace them if the process changed. The two demo SOPs from `seed_demo.py` have no video because they are loaded directly as Active.
* If a submit is refused (for example no video), the form is redisplayed and the chosen files must be selected again.

* SOP text is shown in whatever language the author typed; the menus and labels switch between English and Marathi.
* The PDF route is the browser's *Print → Save as PDF* from the SOP's print page, because that renders Devanagari correctly.
* Notifications are in-app only. SMS / WhatsApp / email reminders need a provider and a scheduler (planned with Phase 3).
* SQLite is fine for a factory of this size (dozens of simultaneous users). If you later grow beyond that, the schema moves to PostgreSQL easily.

## Files

`app.py` core routes and SOP workflow · `core.py` permissions and helpers · `migrations.py` + `migrations/` safe database upgrades · `schema.sql` database design ·
`m_checklist.py` checklists · `m_compliance.py` compliance and deviations · `m_audit.py` SOP audits · `m_iso.py` ISO clause map ·
`m_capa.py` NCR and CAPA · `m_improve.py` suggestions · `m_complaints.py` complaints · `m_registers.py` all other registers and the guide · `m_kpi.py` KPI dashboard ·
`m_jobs.py` daily reminders · `m_common.py` shared helpers · `i18n.py` Marathi text · `templates/`, `static/` interface · `seed_demo.py` sample data · `tests*.py` automated tests
#   s h r e e s o p  
 
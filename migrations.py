"""Database versioning and safe upgrades.

* A brand-new database is created from schema.sql (always the newest layout).
* An existing database is upgraded step by step (1 -> 2 -> 3 ...). Before the first step a
  full copy of the database is saved in  instance/backups/  so nothing can be lost.
* The version number is stored inside the database file (PRAGMA user_version).
  Version 1 = the original Phase 1 release (it has user_version 0 because it predates this system).
"""
import os
import sqlite3
from datetime import datetime

LATEST = 4

# (code, title, edition, note for ISO 9001:2026, verify flag)
# Clause numbers/titles follow ISO 9001:2015. Notes about 2026 come from certification-body summaries
# of the published revision and are flagged "verify" so they can be checked against your own copy.
ISO_CLAUSES = [
    ("4", "Context of the organization", "both", None, 0),
    ("4.1", "Understanding the organization and its context", "both",
     "2026: climate change relevance is added (2024 climate amendment integrated).", 1),
    ("4.2", "Understanding the needs and expectations of interested parties", "both",
     "2026: climate change relevance is added (2024 climate amendment integrated).", 1),
    ("4.3", "Determining the scope of the quality management system", "both", None, 0),
    ("4.4", "Quality management system and its processes", "both", None, 0),
    ("5", "Leadership", "both", None, 0),
    ("5.1", "Leadership and commitment", "both", None, 0),
    ("5.1.1", "General (leadership and commitment)", "both",
     "2026: new entry on promoting quality culture and ethical behaviour.", 1),
    ("5.1.2", "Customer focus", "both", None, 0),
    ("5.2", "Quality policy", "both", None, 0),
    ("5.3", "Organizational roles, responsibilities and authorities", "both", None, 0),
    ("6", "Planning", "both", None, 0),
    ("6.1", "Actions to address risks and opportunities", "both",
     "2026: risks and opportunities are separated more clearly (new sub-clauses 6.1.1 to 6.1.3).", 1),
    ("6.1.1-6.1.3", "Risks and opportunities - sub-clauses added in 2026 (confirm titles in your copy)", "2026", None, 1),
    ("6.2", "Quality objectives and planning to achieve them", "both", None, 0),
    ("6.3", "Planning of changes", "both", "2026: requirements for managing changes to the QMS are reinforced.", 1),
    ("7", "Support", "both", None, 0),
    ("7.1", "Resources", "both", None, 0),
    ("7.1.1", "Resources - general", "both", None, 0),
    ("7.1.2", "People", "both", None, 0),
    ("7.1.3", "Infrastructure", "both", None, 0),
    ("7.1.4", "Environment for the operation of processes", "both", "2026: related reference to quality culture / ethics.", 1),
    ("7.1.5", "Monitoring and measuring resources (calibration)", "both", None, 0),
    ("7.1.6", "Organizational knowledge", "both", None, 0),
    ("7.2", "Competence", "both", None, 0),
    ("7.3", "Awareness", "both", "2026: related reference to quality culture / ethics.", 1),
    ("7.4", "Communication", "both", None, 0),
    ("7.5", "Documented information", "both", None, 0),
    ("7.5.1", "Documented information - general", "both", None, 0),
    ("7.5.2", "Creating and updating", "both", None, 0),
    ("7.5.3", "Control of documented information", "both", None, 0),
    ("8", "Operation", "both", None, 0),
    ("8.1", "Operational planning and control", "both", None, 0),
    ("8.2", "Requirements for products and services", "both", None, 0),
    ("8.2.1", "Customer communication", "both", None, 0),
    ("8.2.2", "Determining the requirements for products and services", "both", None, 0),
    ("8.2.3", "Review of the requirements for products and services", "both", None, 0),
    ("8.2.4", "Changes to requirements for products and services", "both", None, 0),
    ("8.3", "Design and development of products and services", "both", None, 0),
    ("8.3.1", "Design and development - general", "both", None, 0),
    ("8.3.2", "Design and development planning", "both", None, 0),
    ("8.3.3", "Design and development inputs", "both", None, 0),
    ("8.3.4", "Design and development controls", "both", None, 0),
    ("8.3.5", "Design and development outputs", "both", None, 0),
    ("8.3.6", "Design and development changes", "both", None, 0),
    ("8.4", "Control of externally provided processes, products and services", "both", None, 0),
    ("8.4.1", "External providers - general", "both", None, 0),
    ("8.4.2", "Type and extent of control", "both", None, 0),
    ("8.4.3", "Information for external providers", "both", None, 0),
    ("8.5", "Production and service provision", "both", None, 0),
    ("8.5.1", "Control of production and service provision", "both", None, 0),
    ("8.5.2", "Identification and traceability", "both", None, 0),
    ("8.5.3", "Property belonging to customers or external providers", "both", None, 0),
    ("8.5.4", "Preservation", "both", None, 0),
    ("8.5.5", "Post-delivery activities", "both", None, 0),
    ("8.5.6", "Control of changes (production and service)", "both", None, 0),
    ("8.6", "Release of products and services", "both", None, 0),
    ("8.7", "Control of nonconforming outputs", "both", None, 0),
    ("9", "Performance evaluation", "both", None, 0),
    ("9.1", "Monitoring, measurement, analysis and evaluation", "both", None, 0),
    ("9.1.1", "Monitoring and measurement - general", "both", None, 0),
    ("9.1.2", "Customer satisfaction", "both", None, 0),
    ("9.1.3", "Analysis and evaluation", "both", None, 0),
    ("9.2", "Internal audit", "both", None, 0),
    ("9.3", "Management review", "both", None, 0),
    ("10", "Improvement", "both", None, 0),
    ("10.1", "Improvement - general / continual improvement", "both",
     "2026: new clause 10.1 on continual improvement consolidates 2015 clauses 10.1 and 10.3.", 1),
    ("10.2", "Nonconformity and corrective action", "both", None, 0),
    ("10.3", "Continual improvement", "2015", "2026: merged into clause 10.1.", 1),
]


def seed_iso_clauses(con):
    for i, (code, title, edition, note, verify) in enumerate(ISO_CLAUSES, 1):
        con.execute("INSERT OR IGNORE INTO iso_clauses(code,title,edition,note_2026,verify,sort_order) "
                    "VALUES (?,?,?,?,?,?)", (code, title, edition, note, verify, i))
    con.commit()


def _table_exists(con, name):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def backup_database(db_path, label):
    folder = os.path.join(os.path.dirname(db_path), "backups")
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, f"{label}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


# ---------------------------------------------------------------- 1 -> 2

USERS_V2 = """
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE users_new (
    id                   INTEGER PRIMARY KEY,
    emp_code             TEXT NOT NULL UNIQUE,
    full_name            TEXT NOT NULL,
    phone                TEXT,
    email                TEXT,
    role                 TEXT NOT NULL CHECK (role IN
                         ('super_admin','management','qms_manager','dept_head','supervisor','employee')),
    department_id        INTEGER REFERENCES departments(id),
    designation          TEXT,
    password_hash        TEXT NOT NULL,
    must_change_password INTEGER NOT NULL DEFAULT 1,
    is_active            INTEGER NOT NULL DEFAULT 1,
    lang                 TEXT NOT NULL DEFAULT 'en',
    failed_attempts      INTEGER NOT NULL DEFAULT 0,
    locked_until         TEXT,
    last_login           TEXT,
    created_at           TEXT NOT NULL
);
INSERT INTO users_new (id,emp_code,full_name,phone,email,role,department_id,designation,password_hash,
                       must_change_password,is_active,lang,failed_attempts,locked_until,last_login,created_at)
SELECT id,emp_code,full_name,phone,email,role,department_id,designation,password_hash,
       must_change_password,is_active,lang,failed_attempts,locked_until,last_login,created_at FROM users;
DROP TABLE users;
ALTER TABLE users_new RENAME TO users;
COMMIT;
PRAGMA foreign_keys = ON;
"""


def migrate_2(con, here):
    # Phase 2 tables were never used in version 1; refuse to drop them if someone put data in them.
    for t in ("checklist_runs", "checklist_entries", "audits"):
        if _table_exists(con, t) and con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]:
            raise RuntimeError(f"Table {t} already contains data; automatic upgrade stopped.")
    con.executescript(USERS_V2)
    if con.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("Foreign key check failed after rebuilding users.")
    cols = [r[1] for r in con.execute("PRAGMA table_info(sop_revisions)")]
    if "daily_checklist" not in cols:
        con.execute("ALTER TABLE sop_revisions ADD COLUMN daily_checklist INTEGER NOT NULL DEFAULT 0")
    for t in ("checklist_entries", "checklist_runs", "audits"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    with open(os.path.join(here, "migrations", "v2_tables.sql"), encoding="utf-8") as fh:
        con.executescript(fh.read())
    seed_iso_clauses(con)
    con.commit()


def migrate_3(con, here):
    # suggestions and capa existed as unused placeholders; only replace them if empty
    for t in ("suggestions", "capa"):
        if _table_exists(con, t) and con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]:
            raise RuntimeError(f"Table {t} already contains data; automatic upgrade stopped.")
    con.execute("PRAGMA foreign_keys = OFF")
    for t in ("suggestions", "capa"):
        con.execute(f"DROP TABLE IF EXISTS {t}")
    with open(os.path.join(here, "migrations", "v3_tables.sql"), encoding="utf-8") as fh:
        con.executescript(fh.read())
    con.execute("PRAGMA foreign_keys = ON")
    if con.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("Foreign key check failed after upgrade to version 3.")
    con.commit()


def migrate_4(con, here):
    with open(os.path.join(here, "migrations", "v4_tables.sql"), encoding="utf-8") as fh:
        con.executescript(fh.read())
    con.commit()


MIGRATIONS = {2: migrate_2, 3: migrate_3, 4: migrate_4}


def ensure_schema(db_path, schema_path):
    """Create or upgrade the database. Returns a short message describing what happened."""
    here = os.path.dirname(os.path.abspath(schema_path))
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        if not _table_exists(con, "users"):                       # brand-new installation
            with open(schema_path, encoding="utf-8") as fh:
                con.executescript(fh.read())
            seed_iso_clauses(con)
            con.execute(f"PRAGMA user_version = {LATEST}")
            con.commit()
            return f"new database (version {LATEST})"
        ver = con.execute("PRAGMA user_version").fetchone()[0] or 1
        if ver > LATEST:
            raise RuntimeError(f"This database is version {ver} but the application only knows version {LATEST}. "
                               "Install the newer application files.")
        if ver == LATEST:
            return f"database up to date (version {LATEST})"
        con.close()
        saved = backup_database(db_path, f"before-upgrade-v{ver}-to-v{LATEST}")
        con = sqlite3.connect(db_path)
        con.row_factory = sqlite3.Row
        for v in range(ver + 1, LATEST + 1):
            try:
                MIGRATIONS[v](con, here)
            except Exception as exc:
                try:
                    con.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise RuntimeError(f"Upgrade to version {v} failed: {exc}. A full copy of your database made just before "
                                   f"the upgrade is at: {saved} - restore it (rename to shree_sop.db) if needed") from exc
            con.execute(f"PRAGMA user_version = {v}")
            con.commit()
        return f"upgraded database from version {ver} to {LATEST} (backup: {saved})"
    finally:
        con.close()

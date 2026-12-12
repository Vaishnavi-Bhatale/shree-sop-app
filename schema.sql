-- SHREE SOP - Standardization & Continuous Improvement System
-- Database schema (SQLite). All timestamps are stored as IST: 'YYYY-MM-DD HH:MM:SS'.
-- Phase 1 tables are in use by the application today.
-- Phase 2 / Phase 3 tables are created now so the data model is complete and stable.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- CORE (Phase 1)

CREATE TABLE IF NOT EXISTS departments (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,          -- short code used in SOP numbers, e.g. LSR
    name        TEXT NOT NULL UNIQUE,
    name_mr     TEXT,                          -- Marathi display name
    is_active   INTEGER NOT NULL DEFAULT 1,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id                   INTEGER PRIMARY KEY,
    emp_code             TEXT NOT NULL UNIQUE,  -- login ID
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

-- One row per SOP (the "header"). Content lives in sop_revisions.
CREATE TABLE IF NOT EXISTS sops (
    id                  INTEGER PRIMARY KEY,
    sop_no              TEXT NOT NULL UNIQUE,   -- e.g. SOP-LSR-001
    department_id       INTEGER NOT NULL REFERENCES departments(id),
    created_by          INTEGER NOT NULL REFERENCES users(id),
    created_at          TEXT NOT NULL,
    active_revision_id  INTEGER                 -- the only revision usable as working instruction
);

-- Every change to an SOP is a new revision; old ones are never deleted (audit).
CREATE TABLE IF NOT EXISTS sop_revisions (
    id                      INTEGER PRIMARY KEY,
    sop_id                  INTEGER NOT NULL REFERENCES sops(id),
    rev_no                  INTEGER NOT NULL,
    title                   TEXT NOT NULL,
    process_name            TEXT NOT NULL,
    purpose                 TEXT NOT NULL,
    scope                   TEXT NOT NULL,
    responsibility          TEXT NOT NULL,
    tools_materials         TEXT,
    quality_checkpoints     TEXT,
    safety_precautions      TEXT,
    expected_output         TEXT,
    common_mistakes         TEXT,
    verification_checklist  TEXT,
    status                  TEXT NOT NULL DEFAULT 'Draft' CHECK (status IN
                            ('Draft','Under Review','Approved','Active','Obsolete')),
    change_summary          TEXT,               -- what changed (author)
    change_reason           TEXT,               -- why it changed (author)
    auto_changes            TEXT,               -- sections changed vs previous revision (system)
    requires_ack            INTEGER NOT NULL DEFAULT 1,  -- important revision: employees must acknowledge
    daily_checklist         INTEGER NOT NULL DEFAULT 0,  -- 1 = department must complete this SOP's checklist daily
    created_by              INTEGER NOT NULL REFERENCES users(id),
    created_at              TEXT NOT NULL,
    updated_by              INTEGER REFERENCES users(id),
    updated_at              TEXT NOT NULL,
    submitted_at            TEXT,
    reviewed_by             INTEGER REFERENCES users(id),
    reviewed_at             TEXT,
    review_note             TEXT,
    approved_by             INTEGER REFERENCES users(id),
    approved_at             TEXT,
    effective_date          TEXT,
    obsolete_at             TEXT,
    obsolete_reason         TEXT,
    UNIQUE (sop_id, rev_no)
);

-- Step-by-step instructions. These become the daily checklist in Phase 2.
CREATE TABLE IF NOT EXISTS sop_steps (
    id              INTEGER PRIMARY KEY,
    revision_id     INTEGER NOT NULL REFERENCES sop_revisions(id) ON DELETE CASCADE,
    step_no         INTEGER NOT NULL,
    instruction     TEXT NOT NULL,
    is_critical     INTEGER NOT NULL DEFAULT 0,   -- needs supervisor verification
    photo_required  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sop_attachments (
    id             INTEGER PRIMARY KEY,
    revision_id    INTEGER NOT NULL REFERENCES sop_revisions(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('photo','video','document')),
    original_name  TEXT NOT NULL,
    stored_name    TEXT NOT NULL,
    uploaded_by    INTEGER REFERENCES users(id),
    uploaded_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS quiz_questions (
    id           INTEGER PRIMARY KEY,
    revision_id  INTEGER NOT NULL REFERENCES sop_revisions(id) ON DELETE CASCADE,
    q_no         INTEGER NOT NULL,
    question     TEXT NOT NULL,
    opt_a        TEXT NOT NULL,
    opt_b        TEXT NOT NULL,
    opt_c        TEXT,
    opt_d        TEXT,
    correct      INTEGER NOT NULL CHECK (correct BETWEEN 0 AND 3)
);

-- Extra people (outside the SOP's department) who must follow an SOP.
CREATE TABLE IF NOT EXISTS sop_assignments (
    id           INTEGER PRIMARY KEY,
    sop_id       INTEGER NOT NULL REFERENCES sops(id),
    user_id      INTEGER NOT NULL REFERENCES users(id),
    assigned_by  INTEGER REFERENCES users(id),
    assigned_at  TEXT NOT NULL,
    UNIQUE (sop_id, user_id)
);

-- Employee-wise read / understood / training record, per revision.
CREATE TABLE IF NOT EXISTS acknowledgements (
    id            INTEGER PRIMARY KEY,
    revision_id   INTEGER NOT NULL REFERENCES sop_revisions(id),
    user_id       INTEGER NOT NULL REFERENCES users(id),
    status        TEXT NOT NULL DEFAULT 'Pending' CHECK (status IN ('Pending','Completed','Superseded')),
    assigned_at   TEXT NOT NULL,
    opened_at     TEXT,
    completed_at  TEXT,
    quiz_score    INTEGER,
    quiz_total    INTEGER,
    quiz_passed   INTEGER,
    UNIQUE (revision_id, user_id)
);

CREATE TABLE IF NOT EXISTS quiz_attempts (
    id            INTEGER PRIMARY KEY,
    revision_id   INTEGER NOT NULL REFERENCES sop_revisions(id),
    user_id       INTEGER NOT NULL REFERENCES users(id),
    score         INTEGER NOT NULL,
    total         INTEGER NOT NULL,
    passed        INTEGER NOT NULL,
    attempted_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    link        TEXT,
    is_read     INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, is_read);

-- Append-only audit trail of important activity (enforced by triggers below).
CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    user_id    INTEGER,
    user_name  TEXT,
    action     TEXT NOT NULL,
    entity     TEXT,
    entity_id  INTEGER,
    details    TEXT,
    ip         TEXT
);
CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

CREATE INDEX IF NOT EXISTS idx_rev_sop    ON sop_revisions(sop_id, status);
CREATE INDEX IF NOT EXISTS idx_ack_user   ON acknowledgements(user_id, status);
CREATE INDEX IF NOT EXISTS idx_steps_rev  ON sop_steps(revision_id);

-- ---------------------------------------------------------------- PHASE 2 (in use from version 2)

-- One checklist = one person doing one SOP on one date.
-- Status: Open -> Submitted (waiting for supervisor) -> Verified (closed) ; Returned = supervisor rejected a step.
CREATE TABLE IF NOT EXISTS checklist_runs (
    id                INTEGER PRIMARY KEY,
    sop_id            INTEGER NOT NULL REFERENCES sops(id),
    revision_id       INTEGER NOT NULL REFERENCES sop_revisions(id),
    user_id           INTEGER NOT NULL REFERENCES users(id),      -- who performs the work
    assigned_by       INTEGER REFERENCES users(id),               -- NULL = started by the employee
    verified_by       INTEGER REFERENCES users(id),
    run_date          TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'Open'
                      CHECK (status IN ('Open','Submitted','Verified','Returned')),
    compliance_pct    REAL,                                        -- set on submit / verification
    created_at        TEXT NOT NULL,
    submitted_at      TEXT,
    verified_at       TEXT,
    UNIQUE (revision_id, user_id, run_date)
);
CREATE INDEX IF NOT EXISTS idx_runs_date ON checklist_runs(run_date, status);

CREATE TABLE IF NOT EXISTS checklist_entries (
    id                INTEGER PRIMARY KEY,
    run_id            INTEGER NOT NULL REFERENCES checklist_runs(id) ON DELETE CASCADE,
    step_id           INTEGER NOT NULL REFERENCES sop_steps(id),
    result            TEXT CHECK (result IN ('Completed','Not Completed','Not Applicable')),
    remarks           TEXT,
    photo_stored_name TEXT,
    marked_by         INTEGER REFERENCES users(id),
    marked_at         TEXT,                                        -- set by the server, never by the user
    verify_result     TEXT CHECK (verify_result IN ('Verified','Rejected')),
    verified_by       INTEGER REFERENCES users(id),                -- mandatory for critical steps
    verified_at       TEXT,
    verify_remarks    TEXT,
    UNIQUE (run_id, step_id)
);

-- Process deviations: raised automatically (step not done, supervisor rejection, audit finding) or manually.
-- Phase B CAPA links to these.
CREATE TABLE IF NOT EXISTS deviations (
    id            INTEGER PRIMARY KEY,
    source        TEXT NOT NULL CHECK (source IN ('Checklist','Verification','Audit','Manual')),
    sop_id        INTEGER REFERENCES sops(id),
    revision_id   INTEGER REFERENCES sop_revisions(id),
    step_id       INTEGER REFERENCES sop_steps(id),
    run_id        INTEGER REFERENCES checklist_runs(id),
    audit_id      INTEGER,
    department_id INTEGER REFERENCES departments(id),
    reported_by   INTEGER REFERENCES users(id),
    description   TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'Open' CHECK (status IN ('Open','In CAPA','Closed')),
    capa_id       INTEGER,
    created_at    TEXT NOT NULL,
    closed_at     TEXT,
    closed_by     INTEGER REFERENCES users(id),
    closure_note  TEXT
);
CREATE INDEX IF NOT EXISTS idx_dev_sop ON deviations(sop_id, step_id, created_at);

CREATE TABLE IF NOT EXISTS audits (
    id             INTEGER PRIMARY KEY,
    department_id  INTEGER NOT NULL REFERENCES departments(id),
    sop_id         INTEGER REFERENCES sops(id),
    revision_id    INTEGER REFERENCES sop_revisions(id),
    auditor_id     INTEGER NOT NULL REFERENCES users(id),
    planned_by     INTEGER REFERENCES users(id),
    audit_date     TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'Planned' CHECK (status IN ('Planned','Completed')),
    score_percent  REAL,
    observations   TEXT,
    created_at     TEXT NOT NULL,
    completed_at   TEXT
);

CREATE TABLE IF NOT EXISTS audit_items (
    id        INTEGER PRIMARY KEY,
    audit_id  INTEGER NOT NULL REFERENCES audits(id) ON DELETE CASCADE,
    step_id   INTEGER NOT NULL REFERENCES sop_steps(id),
    result    TEXT CHECK (result IN ('Conforming','Non-conforming','Observation','Not Applicable')),
    remarks   TEXT,
    UNIQUE (audit_id, step_id)
);

-- ---------------------------------------------------------------- ISO 9001 MAPPING (version 2)

CREATE TABLE IF NOT EXISTS iso_clauses (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,         -- e.g. 7.5.2
    title       TEXT NOT NULL,
    edition     TEXT NOT NULL DEFAULT 'both', -- both | 2015 | 2026
    note_2026   TEXT,                         -- what changes in ISO 9001:2026 (from certification-body summaries)
    verify      INTEGER NOT NULL DEFAULT 0,   -- 1 = check against your own copy of the standard
    sort_order  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sop_clauses (
    sop_id     INTEGER NOT NULL REFERENCES sops(id) ON DELETE CASCADE,
    clause_id  INTEGER NOT NULL REFERENCES iso_clauses(id),
    PRIMARY KEY (sop_id, clause_id)
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT
);

-- ---------------------------------------------------------------- PHASE 3 (tables ready)

-- Version 3 (Stage B): non-conformance reports, CAPA, improvement suggestions, customer complaints, record history.

CREATE TABLE IF NOT EXISTS ncr (
    id              INTEGER PRIMARY KEY,
    ncr_no          TEXT NOT NULL UNIQUE,
    source          TEXT NOT NULL CHECK (source IN ('Deviation','Audit','Complaint','Manual')),
    deviation_id    INTEGER REFERENCES deviations(id),
    complaint_id    INTEGER REFERENCES complaints(id),
    sop_id          INTEGER REFERENCES sops(id),
    department_id   INTEGER REFERENCES departments(id),
    raised_by       INTEGER NOT NULL REFERENCES users(id),
    title           TEXT NOT NULL,
    description     TEXT NOT NULL,
    severity        TEXT NOT NULL DEFAULT 'Minor' CHECK (severity IN ('Minor','Major','Critical')),
    containment     TEXT,
    containment_by  INTEGER REFERENCES users(id),
    containment_at  TEXT,
    status          TEXT NOT NULL DEFAULT 'Open' CHECK (status IN ('Open','In CAPA','Closed')),
    closure_note    TEXT,
    closed_by       INTEGER REFERENCES users(id),
    closed_at       TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ncr_status ON ncr(status, department_id);

CREATE TABLE IF NOT EXISTS capa (
    id                   INTEGER PRIMARY KEY,
    capa_no              TEXT NOT NULL UNIQUE,
    ncr_id               INTEGER REFERENCES ncr(id),
    complaint_id         INTEGER REFERENCES complaints(id),
    sop_id               INTEGER REFERENCES sops(id),
    department_id        INTEGER REFERENCES departments(id),
    capa_type            TEXT NOT NULL DEFAULT 'Corrective' CHECK (capa_type IN ('Corrective','Preventive')),
    problem              TEXT NOT NULL,
    root_cause           TEXT,
    immediate_action     TEXT,
    action_plan          TEXT,
    responsible_user_id  INTEGER NOT NULL REFERENCES users(id),
    target_date          TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'Open' CHECK (status IN
                         ('Open','In Progress','Pending Verification','Effectiveness Check','Closed')),
    cycle                INTEGER NOT NULL DEFAULT 1,
    completion_note      TEXT,
    completed_at         TEXT,
    verified_by          INTEGER REFERENCES users(id),
    verified_at          TEXT,
    verify_note          TEXT,
    effectiveness_due    TEXT,
    effectiveness_result TEXT CHECK (effectiveness_result IN ('Effective','Not Effective')),
    effectiveness_note   TEXT,
    effectiveness_by     INTEGER REFERENCES users(id),
    effectiveness_at     TEXT,
    closed_at            TEXT,
    created_by           INTEGER NOT NULL REFERENCES users(id),
    created_at           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capa_status ON capa(status, target_date);

CREATE TABLE IF NOT EXISTS suggestions (
    id                     INTEGER PRIMARY KEY,
    sug_no                 TEXT NOT NULL UNIQUE,
    submitted_by           INTEGER NOT NULL REFERENCES users(id),
    department_id          INTEGER REFERENCES departments(id),
    sop_id                 INTEGER REFERENCES sops(id),
    existing_problem       TEXT NOT NULL,
    current_process        TEXT,
    suggested_improvement  TEXT NOT NULL,
    expected_benefit       TEXT,
    estimated_saving       TEXT,
    attachment_name        TEXT,
    attachment_stored_name TEXT,
    status                 TEXT NOT NULL DEFAULT 'Submitted' CHECK (status IN
                           ('Submitted','Approved','Rejected','Modification Requested','Implemented')),
    reviewed_by            INTEGER REFERENCES users(id),
    reviewed_at            TEXT,
    review_note            TEXT,
    implemented_by         INTEGER REFERENCES users(id),
    implemented_at         TEXT,
    implemented_note       TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sug_status ON suggestions(status, department_id);

CREATE TABLE IF NOT EXISTS complaints (
    id                INTEGER PRIMARY KEY,
    complaint_no      TEXT NOT NULL UNIQUE,
    received_date     TEXT NOT NULL,
    customer_name     TEXT NOT NULL,
    contact           TEXT,
    product           TEXT,
    reference_no      TEXT,
    description       TEXT NOT NULL,
    severity          TEXT NOT NULL DEFAULT 'Minor' CHECK (severity IN ('Minor','Major','Critical')),
    department_id     INTEGER REFERENCES departments(id),
    logged_by         INTEGER NOT NULL REFERENCES users(id),
    attachment_name   TEXT,
    attachment_stored_name TEXT,
    status            TEXT NOT NULL DEFAULT 'Received' CHECK (status IN ('Received','Under Investigation','Responded','Closed')),
    investigation     TEXT,
    investigated_by   INTEGER REFERENCES users(id),
    response_text     TEXT,
    response_date     TEXT,
    responded_by      INTEGER REFERENCES users(id),
    closure_note      TEXT,
    closed_by         INTEGER REFERENCES users(id),
    closed_at         TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cpl_status ON complaints(status, department_id);

-- one history line per action on any record (NCR, CAPA, suggestion, complaint)
CREATE TABLE IF NOT EXISTS record_events (
    id         INTEGER PRIMARY KEY,
    entity     TEXT NOT NULL,
    entity_id  INTEGER NOT NULL,
    ts         TEXT NOT NULL,
    user_id    INTEGER REFERENCES users(id),
    user_name  TEXT,
    text       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events ON record_events(entity, entity_id);

-- Generic quality registers (stage C-F): one table, fields kept as JSON, definitions live in m_registers.py
CREATE TABLE IF NOT EXISTS reg_records (
    id            INTEGER PRIMARY KEY,
    reg           TEXT NOT NULL,
    rec_no        TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    status        TEXT NOT NULL,
    owner_id      INTEGER REFERENCES users(id),
    department_id INTEGER REFERENCES departments(id),
    due_date      TEXT,
    data          TEXT NOT NULL DEFAULT '{}',
    attachment_name        TEXT,
    attachment_stored_name TEXT,
    created_by    INTEGER NOT NULL REFERENCES users(id),
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reg ON reg_records(reg, status, due_date);

-- Version 4: comments on records and the help board
CREATE TABLE IF NOT EXISTS comments (
    id            INTEGER PRIMARY KEY,
    entity        TEXT NOT NULL,
    entity_id     INTEGER NOT NULL,
    user_id       INTEGER NOT NULL REFERENCES users(id),
    user_name     TEXT NOT NULL,
    body          TEXT NOT NULL,
    attachment_name        TEXT,
    attachment_stored_name TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments ON comments(entity, entity_id);

CREATE TABLE IF NOT EXISTS help_threads (
    id            INTEGER PRIMARY KEY,
    thread_no     TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    department_id INTEGER REFERENCES departments(id),
    sop_id        INTEGER REFERENCES sops(id),
    is_public     INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'Open',
    created_by    INTEGER NOT NULL REFERENCES users(id),
    created_at    TEXT NOT NULL,
    solution      TEXT,
    solved_by     INTEGER REFERENCES users(id),
    solved_at     TEXT,
    attachment_name        TEXT,
    attachment_stored_name TEXT
);
CREATE INDEX IF NOT EXISTS idx_help ON help_threads(status, department_id);

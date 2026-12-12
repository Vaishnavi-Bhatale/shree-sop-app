-- Frozen SQL for the upgrade 1 -> 2 (do not edit after release)
PRAGMA foreign_keys = ON;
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


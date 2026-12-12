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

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

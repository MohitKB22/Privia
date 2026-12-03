-- Notebooks: sources the user adds, the chunks they are split into, a hybrid
-- index over those chunks, and the grounded conversation and generated
-- documents that cite them. Every table carries notebook_id, and every query
-- in NotebookRepository filters on it, so one notebook can never read
-- another's sources.

CREATE TABLE notebooks (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    description     TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE notebook_sources (
    id                  TEXT PRIMARY KEY,
    notebook_id         TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL,
    title               TEXT NOT NULL,
    -- Where it came from (file name, allowed path or URL). Never the content.
    origin              TEXT NOT NULL DEFAULT '',
    media_type          TEXT NOT NULL DEFAULT '',
    characters          INTEGER NOT NULL DEFAULT 0,
    pages               INTEGER,
    chunk_count         INTEGER NOT NULL DEFAULT 0,
    sha256              TEXT NOT NULL,
    injection_score     INTEGER NOT NULL DEFAULT 0,
    injection_flags_json TEXT NOT NULL DEFAULT '[]',
    created_at          TEXT NOT NULL
);

CREATE INDEX idx_notebook_sources_notebook ON notebook_sources(notebook_id, created_at);
CREATE UNIQUE INDEX idx_notebook_sources_unique ON notebook_sources(notebook_id, sha256);

CREATE TABLE notebook_chunks (
    id              TEXT PRIMARY KEY,
    notebook_id     TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    source_id       TEXT NOT NULL REFERENCES notebook_sources(id) ON DELETE CASCADE,
    ordinal         INTEGER NOT NULL,
    text            TEXT NOT NULL,
    heading         TEXT NOT NULL DEFAULT '',
    page            INTEGER,
    char_start      INTEGER NOT NULL,
    char_end        INTEGER NOT NULL
);

CREATE INDEX idx_notebook_chunks_source ON notebook_chunks(source_id, ordinal);
CREATE INDEX idx_notebook_chunks_notebook ON notebook_chunks(notebook_id);

CREATE VIRTUAL TABLE notebook_chunks_fts USING fts5(
    text, heading, content='notebook_chunks', content_rowid='rowid'
);

CREATE TRIGGER notebook_chunks_ai AFTER INSERT ON notebook_chunks BEGIN
    INSERT INTO notebook_chunks_fts(rowid, text, heading)
        VALUES (new.rowid, new.text, new.heading);
END;

CREATE TRIGGER notebook_chunks_ad AFTER DELETE ON notebook_chunks BEGIN
    INSERT INTO notebook_chunks_fts(notebook_chunks_fts, rowid, text, heading)
        VALUES ('delete', old.rowid, old.text, old.heading);
END;

CREATE TABLE notebook_chunk_vectors (
    chunk_id        TEXT PRIMARY KEY REFERENCES notebook_chunks(id) ON DELETE CASCADE,
    notebook_id     TEXT NOT NULL,
    model           TEXT NOT NULL,
    dim             INTEGER NOT NULL,
    vector_blob     BLOB NOT NULL
);

CREATE INDEX idx_notebook_vectors_notebook ON notebook_chunk_vectors(notebook_id, model);

CREATE TABLE notebook_messages (
    id                  TEXT PRIMARY KEY,
    notebook_id         TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    role                TEXT NOT NULL,
    content             TEXT NOT NULL,
    citations_json      TEXT NOT NULL DEFAULT '[]',
    grounded            INTEGER NOT NULL DEFAULT 1,
    processing_location TEXT NOT NULL DEFAULT 'local',
    model_used          TEXT,
    created_at          TEXT NOT NULL
);

CREATE INDEX idx_notebook_messages_notebook ON notebook_messages(notebook_id, created_at);

CREATE TABLE notebook_artifacts (
    id                  TEXT PRIMARY KEY,
    notebook_id         TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL,
    title               TEXT NOT NULL,
    content             TEXT NOT NULL,
    citations_json      TEXT NOT NULL DEFAULT '[]',
    source_ids_json     TEXT NOT NULL DEFAULT '[]',
    processing_location TEXT NOT NULL DEFAULT 'local',
    model_used          TEXT,
    created_at          TEXT NOT NULL
);

CREATE INDEX idx_notebook_artifacts_notebook ON notebook_artifacts(notebook_id, created_at);

CREATE TABLE IF NOT EXISTS trainer_state (
    singleton boolean PRIMARY KEY CHECK (singleton), revision bigint NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    id text PRIMARY KEY, ordinal bigint GENERATED ALWAYS AS IDENTITY,
    payload json NOT NULL, name text NOT NULL, terms text[] NOT NULL,
    custom boolean NOT NULL, removed boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL, model_key text
);
CREATE INDEX IF NOT EXISTS profiles_visible ON profiles (ordinal) WHERE enabled AND NOT removed;
CREATE INDEX IF NOT EXISTS profiles_model ON profiles (model_key, ordinal) WHERE enabled AND NOT removed;
CREATE INDEX IF NOT EXISTS profiles_name ON profiles (name) WHERE enabled AND NOT removed;
CREATE TABLE IF NOT EXISTS templates (
    id text PRIMARY KEY, ordinal integer NOT NULL, name text NOT NULL,
    payload json NOT NULL, terms text[] NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id text PRIMARY KEY, ordinal bigint GENERATED ALWAYS AS IDENTITY,
    payload json NOT NULL, profile text NOT NULL, active boolean NOT NULL,
    archived boolean NOT NULL, terms text[] NOT NULL, model_key text
);
CREATE INDEX IF NOT EXISTS runs_active ON runs (profile) WHERE active;
CREATE INDEX IF NOT EXISTS runs_by_archive ON runs (archived, ordinal DESC);
CREATE INDEX IF NOT EXISTS runs_by_model ON runs (model_key, ordinal DESC);
CREATE TABLE IF NOT EXISTS outputs (
    run_id text REFERENCES runs ON DELETE CASCADE, path_key text, PRIMARY KEY(run_id, path_key)
);
CREATE INDEX IF NOT EXISTS outputs_model ON outputs(path_key, run_id);
CREATE TABLE IF NOT EXISTS assets (
    id text PRIMARY KEY, ordinal bigint GENERATED ALWAYS AS IDENTITY,
    payload json NOT NULL, kind text NOT NULL, name text NOT NULL, terms text[] NOT NULL,
    format text NOT NULL, available boolean NOT NULL, path_key text NOT NULL, path_term text NOT NULL,
    UNIQUE (kind, path_key)
);
CREATE INDEX IF NOT EXISTS assets_page ON assets (kind, ordinal);
CREATE INDEX IF NOT EXISTS assets_picker ON assets (format, ordinal) WHERE available AND kind='model';
CREATE TABLE IF NOT EXISTS run_summary (
    run_id text PRIMARY KEY REFERENCES runs ON DELETE CASCADE,
    stamp text NOT NULL, payload json NOT NULL
);
CREATE TABLE IF NOT EXISTS run_details (
    run_id text REFERENCES runs ON DELETE CASCADE, kind text, ordinal integer,
    id text NOT NULL, terms text[] NOT NULL, payload json NOT NULL,
    PRIMARY KEY(run_id, kind, ordinal)
);

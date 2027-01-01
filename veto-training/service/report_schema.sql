CREATE TABLE IF NOT EXISTS report_directory (
    singleton boolean PRIMARY KEY CHECK (singleton), stamp text NOT NULL
);
CREATE TABLE IF NOT EXISTS report_files (
    filename text PRIMARY KEY,
    stamp text NOT NULL,
    modified bigint NOT NULL,
    archive boolean NOT NULL,
    historical boolean NOT NULL,
    report_id text,
    state text NOT NULL,
    meta text NOT NULL,
    menu_name text,
    model text,
    menu_search text[] NOT NULL,
    row_count integer NOT NULL
);
DROP INDEX IF EXISTS report_files_order;
CREATE INDEX IF NOT EXISTS report_files_seek ON report_files ((NOT archive) DESC, modified DESC, filename DESC);
CREATE INDEX IF NOT EXISTS report_files_identity ON report_files (report_id);

CREATE TABLE IF NOT EXISTS report_cases (
    filename text NOT NULL REFERENCES report_files (filename) ON DELETE CASCADE,
    number integer NOT NULL,
    counts jsonb NOT NULL,
    compared boolean NOT NULL,
    matched boolean NOT NULL,
    automatic_passed boolean NOT NULL,
    unmet text[] NOT NULL,
    hit integer NOT NULL,
    expected integer NOT NULL,
    calls integer NOT NULL,
    extra integer NOT NULL,
    invalid integer NOT NULL,
    duplicate integer NOT NULL,
    completed boolean NOT NULL,
    evidence_offset bigint,
    evidence_size integer,
    evidence_sha text,
    PRIMARY KEY (filename, number)
);
CREATE TABLE IF NOT EXISTS report_review_import (
    singleton boolean PRIMARY KEY CHECK (singleton),
    stamp text NOT NULL,
    frozen jsonb,
    outcomes boolean[]
);
CREATE TABLE IF NOT EXISTS report_reviews (
    report_id text NOT NULL,
    number integer NOT NULL,
    revision integer NOT NULL,
    disposition text NOT NULL CHECK (disposition IN ('auto', 'pass', 'fail')),
    decision jsonb NOT NULL,
    PRIMARY KEY (report_id, number, revision)
);

-- Store bounded groups of row identities, never input text or model output.
CREATE TABLE IF NOT EXISTS report_blocks (
    filename text REFERENCES report_files ON DELETE CASCADE,
    block integer,
    matched integer NOT NULL, compared integer NOT NULL,
    hit bigint NOT NULL, calls bigint NOT NULL, expected bigint NOT NULL,
    passed integer NOT NULL, automatic_passed integer NOT NULL,
    overridden integer NOT NULL, different_verdict boolean NOT NULL,
    failed integer[], missed integer[], extra integer[],
    invalid integer[], duplicate integer[], incomplete integer[],
    PRIMARY KEY (filename, block)
);
-- Keep only the last requested comparison per report.
CREATE TABLE IF NOT EXISTS report_changes (
    filename text REFERENCES report_files ON DELETE CASCADE,
    baseline text NOT NULL REFERENCES report_files ON DELETE CASCADE,
    block integer, gained integer[], lost integer[], different_targets boolean NOT NULL,
    PRIMARY KEY (filename, block)
);
CREATE INDEX IF NOT EXISTS report_changes_base ON report_changes (baseline);

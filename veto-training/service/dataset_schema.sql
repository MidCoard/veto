CREATE TABLE IF NOT EXISTS managed_datasets (
    id text PRIMARY KEY,
    name text NOT NULL,
    search_text text NOT NULL,
    sort_key text COLLATE "C" NOT NULL,
    format text NOT NULL,
    revision bigint NOT NULL,
    archived boolean NOT NULL,
    counts jsonb NOT NULL,
    disabled bigint NOT NULL,
    manifest_digest text NOT NULL
);

CREATE INDEX IF NOT EXISTS managed_dataset_menu
    ON managed_datasets (archived, sort_key, id);
CREATE INDEX IF NOT EXISTS managed_dataset_default
    ON managed_datasets (archived, format, id);

CREATE TABLE IF NOT EXISTS managed_snapshots (
    dataset text NOT NULL REFERENCES managed_datasets(id) ON DELETE CASCADE,
    snapshot text NOT NULL,
    stamp text NOT NULL,
    PRIMARY KEY (dataset, snapshot)
);

CREATE TABLE IF NOT EXISTS managed_files (
    dataset text NOT NULL REFERENCES managed_datasets(id) ON DELETE CASCADE,
    id text NOT NULL,
    ordinal integer NOT NULL,
    filename text NOT NULL,
    name text NOT NULL,
    search_text text NOT NULL,
    split text NOT NULL,
    enabled boolean NOT NULL,
    records integer NOT NULL,
    bytes bigint NOT NULL,
    PRIMARY KEY (dataset, id)
);

CREATE INDEX IF NOT EXISTS managed_file_page
    ON managed_files (dataset, ordinal, id);
CREATE INDEX IF NOT EXISTS managed_file_split_page
    ON managed_files (dataset, split, ordinal, id);

CREATE TABLE IF NOT EXISTS managed_offsets (
    dataset text NOT NULL,
    file_id text NOT NULL,
    offsets bytea NOT NULL,
    PRIMARY KEY (dataset, file_id),
    FOREIGN KEY (dataset, file_id) REFERENCES managed_files(dataset, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS managed_file_tools (
    dataset text NOT NULL,
    file_id text NOT NULL,
    name text NOT NULL,
    count bigint NOT NULL,
    PRIMARY KEY (dataset, file_id, name),
    FOREIGN KEY (dataset, file_id) REFERENCES managed_files(dataset, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS managed_tools (
    dataset text NOT NULL REFERENCES managed_datasets(id) ON DELETE CASCADE,
    name text NOT NULL,
    search_text text COLLATE "C" NOT NULL,
    signature text NOT NULL,
    definition text NOT NULL,
    count bigint NOT NULL,
    PRIMARY KEY (dataset, name),
    UNIQUE (dataset, signature)
);

CREATE INDEX IF NOT EXISTS managed_tool_page
    ON managed_tools (dataset, search_text, name COLLATE "C");

CREATE TABLE IF NOT EXISTS reference_dataset_menu (
    id text PRIMARY KEY,
    name text NOT NULL,
    search_text text NOT NULL,
    sort_key text COLLATE "C" NOT NULL,
    format text NOT NULL,
    revision bigint NOT NULL,
    counts jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS reference_dataset_version (
    active boolean PRIMARY KEY CHECK (active),
    digest text NOT NULL
);

CREATE TABLE IF NOT EXISTS reference_sources (
    path text PRIMARY KEY, version text NOT NULL
);
CREATE TABLE IF NOT EXISTS reference_rows (
    path text REFERENCES reference_sources ON DELETE CASCADE,
    number integer, start_byte integer NOT NULL, length integer NOT NULL, sha bytea NOT NULL,
    PRIMARY KEY(path, number)
);

CREATE TABLE IF NOT EXISTS managed_ranges (
    dataset text REFERENCES managed_datasets ON DELETE CASCADE,
    split text, last_row bigint, block integer NOT NULL,
    records bigint NOT NULL, split_bytes bigint NOT NULL,
    PRIMARY KEY (dataset, split, last_row)
);

ALTER TABLE managed_datasets ADD COLUMN IF NOT EXISTS tool_references bigint;
UPDATE managed_datasets AS d SET tool_references = (
    SELECT coalesce(sum(count), 0) FROM managed_tools WHERE dataset = d.id
) WHERE tool_references IS NULL;

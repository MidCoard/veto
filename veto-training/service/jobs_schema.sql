CREATE TABLE IF NOT EXISTS job_migrations (
    name text PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS download_jobs (
    position bigint GENERATED ALWAYS AS IDENTITY,
    payload jsonb NOT NULL,
    id text GENERATED ALWAYS AS (payload->>'id') STORED PRIMARY KEY,
    repo text GENERATED ALWAYS AS (payload->>'repo') STORED NOT NULL,
    requested_revision text GENERATED ALWAYS AS (payload->>'requestedRevision') STORED NOT NULL,
    status text GENERATED ALWAYS AS (payload->>'status') STORED NOT NULL,
    archived boolean GENERATED ALWAYS AS (COALESCE((payload->>'archived')::boolean, false)) STORED,
    registered boolean GENERATED ALWAYS AS (COALESCE((payload->>'registered')::boolean, false)) STORED,
    path_key text NOT NULL,
    search_text text[] NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS download_jobs_source ON download_jobs (repo, requested_revision) WHERE NOT archived;
CREATE UNIQUE INDEX IF NOT EXISTS download_jobs_active ON download_jobs ((true)) WHERE status IN ('discovering', 'downloading');
CREATE INDEX IF NOT EXISTS download_jobs_path ON download_jobs (path_key);
CREATE INDEX IF NOT EXISTS download_jobs_pending_registration ON download_jobs (position)
    WHERE NOT archived AND status = 'completed' AND NOT registered;
CREATE INDEX IF NOT EXISTS download_jobs_menu ON download_jobs (position)
    WHERE NOT archived AND status NOT IN ('discovering', 'downloading') AND NOT (status = 'completed' AND registered);

CREATE TABLE IF NOT EXISTS evaluation_plans (
    position bigint GENERATED ALWAYS AS IDENTITY,
    payload json NOT NULL,
    id text GENERATED ALWAYS AS (payload->>'id') STORED PRIMARY KEY,
    name text COLLATE "C" GENERATED ALWAYS AS (payload->>'name') STORED NOT NULL UNIQUE,
    dataset text GENERATED ALWAYS AS (payload->>'dataset') STORED NOT NULL,
    revision bigint GENERATED ALWAYS AS ((payload->>'revision')::bigint) STORED NOT NULL,
    search_text text[] NOT NULL
);
CREATE INDEX IF NOT EXISTS evaluation_plans_dataset ON evaluation_plans (dataset);
CREATE INDEX IF NOT EXISTS evaluation_plans_position ON evaluation_plans (position DESC);

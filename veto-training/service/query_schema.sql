-- GIN indexes literal characters and overlapping pairs, including punctuation and
-- one- or two-character queries. The final per-field check enforces adjacency.
CREATE OR REPLACE FUNCTION search_grams(parts text[]) RETURNS text[]
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE COST 500
AS $$
    SELECT ARRAY(
        SELECT unnest(ARRAY[substr(part, i, 1), substr(part, i, 2)])
        FROM unnest(parts) AS part
        CROSS JOIN LATERAL generate_series(1, char_length(part)) AS i
    )
$$;

CREATE INDEX IF NOT EXISTS profiles_search ON profiles USING gin (search_grams(terms)) WHERE enabled AND NOT removed;
CREATE INDEX IF NOT EXISTS templates_search ON templates USING gin (search_grams(terms));
CREATE INDEX IF NOT EXISTS runs_search ON runs USING gin (search_grams(terms));
CREATE INDEX IF NOT EXISTS run_details_search ON run_details USING gin (search_grams(terms));
CREATE INDEX IF NOT EXISTS assets_search ON assets USING gin (search_grams(terms));
CREATE INDEX IF NOT EXISTS assets_name ON assets (name) WHERE kind = 'model';
CREATE INDEX IF NOT EXISTS managed_files_search ON managed_files USING gin (search_grams(ARRAY[search_text, id]));
CREATE INDEX IF NOT EXISTS managed_tools_search ON managed_tools USING gin (search_grams(ARRAY[search_text]));
CREATE INDEX IF NOT EXISTS managed_datasets_search ON managed_datasets USING gin (search_grams(ARRAY[search_text, id]));
CREATE INDEX IF NOT EXISTS managed_datasets_name ON managed_datasets (archived, name);
CREATE INDEX IF NOT EXISTS reference_menu_search ON reference_dataset_menu USING gin (search_grams(ARRAY[search_text, id]));
CREATE INDEX IF NOT EXISTS reference_menu_order ON reference_dataset_menu (sort_key, id);
CREATE INDEX IF NOT EXISTS reference_menu_name ON reference_dataset_menu (name);
CREATE INDEX IF NOT EXISTS download_jobs_search ON download_jobs USING gin (search_grams(search_text));
CREATE INDEX IF NOT EXISTS evaluation_plans_search ON evaluation_plans USING gin (search_grams(search_text));
CREATE INDEX IF NOT EXISTS report_files_search ON report_files USING gin (search_grams(menu_search)) WHERE state = 'completed';
DROP INDEX IF EXISTS completed_reports;
CREATE INDEX IF NOT EXISTS completed_report_seek
    ON report_files ((NOT archive) DESC, modified DESC, filename DESC) WHERE state = 'completed';
CREATE TABLE IF NOT EXISTS page_versions (
    collection text PRIMARY KEY, version text NOT NULL
);
CREATE INDEX IF NOT EXISTS managed_file_count ON managed_files (dataset);
CREATE INDEX IF NOT EXISTS managed_menu_default ON managed_datasets
    ((counts = '{"train":0,"validation":0,"test":0}'::jsonb), sort_key, id) WHERE NOT archived;
CREATE INDEX IF NOT EXISTS reference_menu_default ON reference_dataset_menu
    ((counts = '{"train":0,"validation":0,"test":0}'::jsonb), sort_key, id);

CREATE TABLE web_rag_evaluations (
    id text PRIMARY KEY CHECK (id ~ '^[a-f0-9]{32}$'),
    profile text NOT NULL,
    settings_revision bigint NOT NULL CHECK (settings_revision BETWEEN 0 AND 9007199254740991),
    snapshot_id text NOT NULL CHECK (snapshot_id <> ''),
    cases jsonb NOT NULL CHECK (jsonb_typeof(cases) = 'array'),
    ran_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX web_rag_evaluations_recent ON web_rag_evaluations (ran_at DESC, id DESC);

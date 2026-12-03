CREATE TABLE web_rag_settings (
    revision bigint PRIMARY KEY CHECK (revision BETWEEN 1 AND 9007199254740991),
    retrieval_k smallint NOT NULL CHECK (retrieval_k BETWEEN 1 AND 12),
    min_cosine double precision NOT NULL CHECK (min_cosine BETWEEN 0 AND 1),
    temperature double precision CHECK (temperature BETWEEN 0 AND 1),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text NOT NULL DEFAULT 'admin' CHECK (updated_by = 'admin')
);

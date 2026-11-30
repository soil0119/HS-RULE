-- 공식 규정 원천 DB (#18). 색인(hs_reg_*)과 독립이며 서로 외래 키로 참조하지 않는다.
-- 색인은 이 원천(또는 발행 스냅샷)의 투영이고, 원문 표시·목록은 이 테이블에서 한다.

CREATE TABLE IF NOT EXISTS src_regulations (
    regulation_id text PRIMARY KEY CHECK (regulation_id ~ '^[1-9][0-9]{0,9}$'),
    code text NOT NULL,
    title text NOT NULL CHECK (title <> ''),
    department text NOT NULL,
    path text[] NOT NULL,
    former_names text[] NOT NULL,
    visibility text NOT NULL CHECK (visibility IN ('public', 'private')),
    -- in_force: 시행 중 개정이 있다. abolition_scheduled: 폐지 개정이 공포됐지만 시행 전이다.
    -- abolished: 폐지 시행일이 지났다(이전 개정 본문은 지우지 않고 이력으로 남는다).
    status text NOT NULL CHECK (status IN ('in_force', 'abolition_scheduled', 'abolished')),
    latest_history integer NOT NULL CHECK (latest_history > 0),
    first_seen_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL CHECK (last_seen_at >= first_seen_at),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS src_revisions (
    revision_id text PRIMARY KEY,
    regulation_id text NOT NULL REFERENCES src_regulations (regulation_id) ON DELETE RESTRICT,
    history integer NOT NULL CHECK (history > 0),
    kind text NOT NULL,
    effective_date date NOT NULL,
    promulgation_date date,
    official_url text NOT NULL CHECK (official_url LIKE 'https://rule.hansung.ac.kr/%'),
    -- current: 오늘 시행 중(규정마다 최대 하나). upcoming: 시행 전(메타만).
    -- superseded: 이전 개정. abolition: 폐지 기록(본문 없음).
    status text NOT NULL CHECK (status IN ('current', 'upcoming', 'superseded', 'abolition')),
    -- 본문은 시행 중으로 수집한 개정에만 있다. 예정·폐지 기록·본문 없이 지나간 개정은 NULL이다.
    text text,
    content_hash text CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    history_notes jsonb NOT NULL DEFAULT '[]',
    warnings jsonb NOT NULL DEFAULT '[]',
    fetched_at timestamptz,
    first_seen_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (regulation_id, history),
    CHECK (revision_id = regulation_id || ':' || history),
    CHECK ((text IS NULL) = (content_hash IS NULL)),
    CHECK ((text IS NULL) = (fetched_at IS NULL)),
    CHECK (status <> 'current' OR text IS NOT NULL),
    CHECK (status NOT IN ('upcoming', 'abolition') OR text IS NULL)
);

CREATE UNIQUE INDEX IF NOT EXISTS src_revisions_one_current
    ON src_revisions (regulation_id) WHERE status = 'current';

-- 조문·부칙. 사이트 조문 ID는 개정마다 새로 매겨지므로(2026-11-30 확인) 개정을 넘는 키는
-- (regulation_id, label)이다. site_article_id는 그 개정 안의 참조용이며 부칙은 빈 문자열이다.
CREATE TABLE IF NOT EXISTS src_articles (
    revision_id text NOT NULL REFERENCES src_revisions (revision_id) ON DELETE CASCADE,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    label text NOT NULL CHECK (label <> ''),
    site_article_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('article', 'addendum')),
    heading text NOT NULL,
    chapter text NOT NULL,
    -- text의 파이썬 str 인덱스(코드 포인트). text[start_offset:end_offset]이 이 조문이다.
    start_offset integer NOT NULL CHECK (start_offset >= 0),
    end_offset integer NOT NULL CHECK (end_offset > start_offset),
    deleted boolean NOT NULL,
    PRIMARY KEY (revision_id, ordinal),
    UNIQUE (revision_id, label)
);

CREATE INDEX IF NOT EXISTS src_articles_label ON src_articles (label);

CREATE TABLE IF NOT EXISTS src_attachments (
    revision_id text NOT NULL REFERENCES src_revisions (revision_id) ON DELETE CASCADE,
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    name text NOT NULL CHECK (name <> ''),
    -- 링크를 하나로 특정하지 못한 첨부는 빈 문자열이다(#64).
    file_id text NOT NULL CHECK (file_id ~ '^[0-9]*$'),
    PRIMARY KEY (revision_id, ordinal)
);

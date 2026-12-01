-- 스냅샷 반영 기록과 목록 포함 여부 (#19).
-- 조회 API가 "지금 보여 주는 목록이 완전한 최신 수집인지"와 "목록에서 사라진 규정"을 응답에서 밝힐 수 있게 한다.

CREATE TABLE IF NOT EXISTS src_snapshots (
    run_id text PRIMARY KEY CHECK (run_id <> ''),
    generated_at timestamptz NOT NULL,
    today date NOT NULL,
    complete boolean NOT NULL,
    incomplete_reasons jsonb NOT NULL DEFAULT '[]',
    counts jsonb NOT NULL DEFAULT '{}',
    failures jsonb NOT NULL DEFAULT '[]',
    held jsonb NOT NULL DEFAULT '[]',
    regulation_count integer NOT NULL CHECK (regulation_count >= 0),
    saved_at timestamptz NOT NULL DEFAULT now(),
    CHECK (NOT complete OR incomplete_reasons = '[]'::jsonb)
);

CREATE INDEX IF NOT EXISTS src_snapshots_generated ON src_snapshots (generated_at DESC);

-- 마지막으로 반영한 전체 스냅샷(일부 수집 제외)에 이 규정이 실렸는지. 실패해서 직전 항목을 옮겨 실은 규정도
-- 실린 것으로 본다. 이 값이 최신 반영 스냅샷과 다르면 목록에서 사라진 규정이다(원천 행은 지우지 않는다).
ALTER TABLE src_regulations ADD COLUMN IF NOT EXISTS listed_run_id text REFERENCES src_snapshots (run_id);

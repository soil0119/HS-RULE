-- 색인 실행의 정상 종료 여부를 따로 남긴다(#56).
-- status: running(시작했고 아직 마감 기록이 없음) | succeeded(끝까지 갔고 실패 없음)
--         | partial(끝까지 갔지만 일부 규정 실패) | aborted(사전검증·정리·삭제 등에서 중단)
-- completed는 끝까지 갔는지만 뜻한다. ok는 이전과 같이 completed AND 실패 없음이다.
ALTER TABLE hs_reg_index_runs ADD COLUMN IF NOT EXISTS status text;
ALTER TABLE hs_reg_index_runs ADD COLUMN IF NOT EXISTS completed boolean;
UPDATE hs_reg_index_runs SET status = CASE
        WHEN finished_at IS NULL THEN 'running'
        WHEN ok THEN 'succeeded'
        WHEN report ? 'aborted' THEN 'aborted'
        ELSE 'partial' END,
    completed = (finished_at IS NOT NULL AND NOT (report ? 'aborted'))
WHERE status IS NULL;
ALTER TABLE hs_reg_index_runs ALTER COLUMN status SET DEFAULT 'running';
DO $$ BEGIN
    ALTER TABLE hs_reg_index_runs ADD CONSTRAINT hs_reg_index_runs_status
        CHECK (status IN ('running', 'succeeded', 'partial', 'aborted'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- 임베딩 모델 버전(#24·#25). 모델 이름만으로는 같은 이름의 다른 가중치·토크나이저를 구분하지 못한다.
-- {"model", "revision"(고정한 커밋 또는 null), "tokenizer_sha256", "dim"}. 이전 색인은 NULL(알 수 없음)이다.
ALTER TABLE hs_reg_index_meta ADD COLUMN IF NOT EXISTS embedding_version jsonb;
ALTER TABLE hs_reg_revisions ADD COLUMN IF NOT EXISTS embedding_version jsonb;
ALTER TABLE hs_reg_index_runs ADD COLUMN IF NOT EXISTS embedding_version jsonb;

-- 조 교차 참조의 대상(#57). refs(현재 규정 안에서 확장할 조)와 따로, 다른 내부 규정·외부 법률·부칙·미확정
-- 참조를 [{"article", "target", "name", "regulation_id"}]로 남긴다. 이 값으로는 근거를 확장하지 않는다.
-- regulation_id는 색인 시점의 스냅샷 제목 목록으로 찾은 값이며, 찾지 못하면 null이다.
ALTER TABLE hs_reg_chunks ADD COLUMN IF NOT EXISTS ref_targets jsonb NOT NULL DEFAULT '[]'::jsonb;

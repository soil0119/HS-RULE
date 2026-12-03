-- 업로드 PDF(규정집 등)도 같은 색인에서 검색한다(#28). PDF 청크는 문서·실제 페이지로 인용한다.
-- source_kind: official_html(공식 규정, 페이지 없음) | pdf(업로드 문서, page_start/page_end 필수)
-- PDF는 regulation_id = 'pdf-<문서 ID>', revision_id = 'pdf-<문서 ID>:<내용 해시 앞 12자>'로 둔다.
ALTER TABLE hs_reg_chunks ADD COLUMN IF NOT EXISTS source_kind text NOT NULL DEFAULT 'official_html';
ALTER TABLE hs_reg_chunks ADD COLUMN IF NOT EXISTS page_start integer;
ALTER TABLE hs_reg_chunks ADD COLUMN IF NOT EXISTS page_end integer;
DO $$ BEGIN
    ALTER TABLE hs_reg_chunks ADD CONSTRAINT hs_reg_chunks_source_kind CHECK (
        (source_kind = 'official_html' AND page_start IS NULL AND page_end IS NULL)
        OR (source_kind = 'pdf' AND page_start IS NOT NULL AND page_end IS NOT NULL
            AND page_start BETWEEN 1 AND 1000 AND page_end BETWEEN page_start AND 1000));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

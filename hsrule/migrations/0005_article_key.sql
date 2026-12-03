-- 개정을 넘어 같은 조문을 잇는 키는 (regulation_id, article_id)다(#60·#68).
-- article_id는 원천 DB src_articles.label과 같은 조문 라벨(제3조의2, 부칙(2016.2.3.공포), 부칙#1, 제9조#2)이고,
-- 부칙 안의 조는 '<부칙 라벨>제N조'로 적는다(서버 #66이 원천 조문 범위로 확인한다).
-- 0004의 source_article_id(사이트 조문 ID)는 2026-11-30 실제 HTML에서 개정마다 새로 매겨짐이 확인됐다.
-- 그 개정 안에서만 의미가 있고 빈 문자열일 수 있으므로 개정 간 키로 쓰지 않는다. 0004 파일은 적용 이력의
-- 체크섬 때문에 고치지 않는다.
CREATE INDEX IF NOT EXISTS hs_reg_chunks_article_key ON hs_reg_chunks (regulation_id, article_id, revision_id);

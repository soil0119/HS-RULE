# RAG 쪽 통합 계약 (#68)

상태: **확정**(2026-12-03). 원천 DB·발행·API(@neicebee, #17·#18·#19·#66·#67)가 들어온 뒤 제안 항목을 코드와 맞춰 정했다. 이 문서는 RAG 담당(@sumiiniee)이 코드로 보장하는 것을 적고, 정한 항목과 근거는 [확정한 항목](#확정한-항목)에 있다. 같은 표본이 수집기부터 HTTP까지 같은 조문으로 이어지는지는 `tests/test_contract_sample.py`가 확인한다([동일 표본 계약 검사](#동일-표본-계약-검사)).

## 책임

| 영역 | 담당 | 위치 |
|---|---|---|
| 공식 사이트 수집·검증·스냅샷 발행, 원천 DB(규정·개정·조문 원문, 시행·예정·폐지 상태), 목록·원문 API, 웹 출처 직렬화 | @neicebee | `hsrule_crawler/`, #17·#18·#19·#66·#67 |
| 청킹·임베딩·벡터 색인(`hs_reg_revisions`, `hs_reg_chunks`, `hs_reg_index_meta`, `hs_reg_index_runs`, `hs_reg_migrations`), 검색·답변·충돌 분석, 평가 | @sumiiniee | `hsrule/`, `hsrule/migrations/` |

색인은 원천의 **투영**이다. 정답은 원천 DB(또는 발행된 스냅샷)이고 색인은 언제든 다시 만들 수 있다. 색인 테이블은 원천 테이블을 외래 키로 참조하지 않고, 원문 표시·목록은 웹 API가 원천 DB에서 한다. 같은 원문을 두 곳에 두는 것은 검색용 사본(청크)뿐이다.

## 스냅샷 입력 (수집기 → 색인기)

파일 형식(`python -m hsrule.official_indexer <snapshot.json>`):

```json
{"schema_version": 1, "complete": true, "failures": [], "generated_at": "2026-11-27T00:00:00+00:00",
 "regulations": [{"regulation_id": "20", "revision_id": "20:1717", "title": "한성대학교 학칙",
                  "official_url": "https://rule.hansung.ac.kr/...", "text": "…", "articles": [...]}]}
```

| 항목 | 지금 보장하는 것 |
|---|---|
| 필수 필드 | `regulation_id`, `revision_id`, `title`, `official_url`, `text`. 선택: `articles`, `abolished`, `visibility`(public/private, 기본 public) |
| ID | `regulation_id` = 사이트 SEQ(문자열), `revision_id` = `SEQ:SEQ_HISTORY`, 조문 ID = 사이트 조문 ID(`articles[].id`). 부칙 안 조는 `<부칙 ID>#<라벨>` |
| 본문·해시 | 수집기의 `text`가 기준 본문이다(줄 형식은 `docs/official-crawler.md`). 색인 변경 감지는 `sha256(text)`, `articles`가 있으면 `sha256(text + DOM 구성)` |
| DOM 범위 | `articles[].start/end`는 `text`의 파이썬 문자 위치(코드 포인트)다. 겹치지 않고 순서대로이며 heading으로 시작해야 한다. 어기면 그 규정만 색인 거부(#60) |
| 상태 | `text`는 오늘 시행 중인 개정만 담는다. `upcoming`·`scheduled_abolition`은 색인하지 않는다. `abolished: true`면 그 규정을 색인에서 지운다. DOM `deleted`와 본문 삭제 표시는 검색 제외 |
| 완전성 | `schema_version: 1`, `complete: true`, `failures`가 빈 스냅샷만 "목록 전체"로 본다. 그때만 스냅샷에 없는 규정을 색인에서 지운다. 그래도 현재 색인의 20%(최소 3건)를 넘게 지워야 하면 지우지 않고 `removal_skipped`에 후보를 남긴다. 이전 형식(버전 없음)·부분 수집은 누락 삭제를 하지 않는다 |
| 재시작 | 같은 스냅샷을 다시 실행하면 바뀐 규정만 다시 임베딩한다. 중단된 실행은 `hs_reg_index_runs`에 `ok=false`와 `aborted`로 남는다(#56) |

## 출처·충돌 분석 출력 (어댑터 → 웹 API)

고정 예시: `tests/fixtures/contracts/rag_answer_official_html.json`, `tests/fixtures/contracts/rag_conflict_result.json`. 어댑터 출력의 키나 형식이 바뀌면 `tests/test_contract_examples.py`가 실패한다.

- 답변: `{answer, found, sources, followups}`. 출처 항목은 `{label, chunk_id, regulation_id, revision_id, title, article_id, url, source_kind: "official_html", source_start, source_end, source_sha256, score}`이고 **페이지가 없다**. `source_sha256`은 모델에 전달한 발췌의 UTF-8 SHA-256이다. 웹 API는 원천의 같은 문자 범위와 대조해 같은 개정의 오래된 색인도 거른다. `score`는 벡터 코사인 유사도이며 없으면 null이다(RRF 점수를 유사도로 쓰지 않는다).
- `chunk_id`(`개정:순번`)는 그 개정을 색인한 결과 안에서만 쓰는 값이라 저장·링크 키로 쓰지 않는다. 개정이 바뀌어도 같은 조문을 잇는 키는 `(regulation_id, article_id)`다. `article_id`는 원천 `src_articles.label`과 같은 라벨이고, 부칙 안 조는 `<부칙 라벨>제N조`다. 사이트 조문 ID(`source_article_id`)는 개정마다 새로 매겨지므로 그 개정 안에서만 쓴다(#60, `docs/rag-index-db.md` 조문 키 정책).
- 보조 PDF 문서의 출처는 기존 페이지 기반 형식을 유지하고 `source_kind`로 구분한다. 웹 API는 두 형식을 모두 받고, 공식 출처는 원천 DB(#18)로 확인한다(#66, `docs/api-contract.md`).
- 충돌 분석: `{summary, conflicts[].evidence, scope, recommendations(문자열), recommendation_details}`. 지적과 권고의 근거의 `source_start`, `source_end`, `source_sha256`을 질의와 같은 방식으로 확인한다. 웹 API는 확인한 원천 발췌를 표시한다. 잘림, 시간 중단, 미검토 문단, 후보가 없는 문단 또는 제외된 지적이 있으면 웹 응답의 `scope.complete`를 `false`로 계산한다. #67·#70, `docs/api-contract.md`.
- 오류: `RagError.code`(`rag_backend_error`, `rag_invalid_response`)는 502, `reason`(timeout·rate_limit·provider·json)은 로그·진단용 내부 값이다.

## 확정한 항목

| # | 항목 | 결정 | 근거 |
|---|---|---|---|
| 1 | 조문 ID | 원천 DB는 사이트 조문 ID를 저장하되 키로 쓰지 않는다. 한 개정 안의 키는 라벨(`UNIQUE (revision_id, label)`), 개정 간 키는 `(regulation_id, label)`이다. 색인 `article_id`는 같은 라벨이다 | 2026-11-30 실제 HTML에서 개정 사이 사이트 ID가 하나도 겹치지 않음(#18 문서). `tests/test_article_keys.py`가 학칙 1453·1647·최신으로 재확인 |
| 2 | 스냅샷 완전성 | #17 발행본에 `schema_version: 1`·`complete`·`failures`·`incomplete_reasons`·`held`가 있다. 색인기는 `complete: true`이고 `failures`가 빈 스냅샷만 누락 규정을 지운다. 옮겨 실은 항목(`carried_over`)은 바뀌지 않았으면 다시 임베딩하지 않는다 | `docs/official-harvest.md`, `hsrule/official_indexer.py` |
| 3 | 시행 예정 개정 | 색인하지 않는다. 원천 DB의 `upcoming`은 본문이 없다 | `docs/official-source-db.md` 상태 표 |
| 4 | 출처 형식 | 서버가 출처의 `revision_id`·`article_id`(라벨)·`source_start/end`·`source_sha256`으로 원천 DB를 확인한다. `source_article_id`는 출처에 넣지 않는다 | #66·#67(PR #101·#116) |
| 5 | 오프셋 단위 | 서버 응답의 `start`/`end`는 개정 본문의 파이썬 문자 위치(코드 포인트)다. 조문 원문은 `api_url`로 조회한다. 조문 밖 문맥까지 포함한 발췌는 `revision_api_url`의 개정 본문을 `Array.from`으로 나눈 뒤 `[start,end)` 범위를 읽는다 | `docs/api-contract.md`, #69·#70에 인계 |
| 6 | 폐기 | 새 개정이 현재가 되면 이전 개정 청크는 검색에서 빠지고 직전 1개만 남는다. 원천이 새 개정으로 바뀌었는데 색인을 아직 갱신하지 않았으면 이전 개정 인용은 502다. 원천 저장(`store save`) 직후 색인을 갱신한다 | #66 운영 순서. `test_contract_sample`이 재현 |

## 동일 표본 계약 검사

`tests/test_contract_sample.py`(격리 PostgreSQL 필요)는 학칙 1647 HTML 한 표본을 다섯 단계에 차례로 통과시킨다.

1. 수집기 파서(`hsrule_crawler.parser`) → 2. 원천 DB 저장(`SourceStore.save_item`) → 3. 색인(`index_regulation`) → 4. 실제 `HybridRetriever`와 `RegulationAdapter` → 5. 웹 API(`/query`, `/conflict/`, `/official/...`)

- 한국어 질문과 영어 후속 질문에서 출처가 같은 개정·라벨(`20:1647`, `제9조`)이고, 원문 범위가 원천 조문 범위 안에 있으며, `api_url`이 같은 라벨을 돌려준다.
- 어댑터 출력과 HTTP 응답의 키 구조를 공유 예시(`rag_answer_official_html.json`, `official_query.json`, `conflict_response.json`)와 비교한다. 질의 표본은 조문 안만 인용하므로 `revision_api_url`이 생략된다.
- 충돌 분석 근거도 한국어·영어에서 같은 조문이고, 권고 문자열의 근거 표기가 언어에 맞다.
- 원천만 새 개정으로 바뀌고 색인이 이전 개정이면 질의가 502로 거부된다.

모델과 임베딩은 대역이다. 프론트(#69)의 공식 출처 표시, 실제 전체 수집본, 실제 모델 답변 품질은 이 검사 범위가 아니다.

## 관리자 검색·답변 설정 (#75)

관리자 화면의 검색 프리셋은 근거 수와 최소 코사인을 함께 바꾼다. **저장 및 적용**은 `PUT /admin/rag-settings?apply_now=true`로 현재 설정 버전과 변경값을 제출한다. 서버는 기존 임베딩 모델과 색인을 재사용해 어댑터를 구성하고, 저장에 성공하면 단일 운영 API 프로세스의 다음 요청부터 적용한다. 매개변수 없이 저장한 값은 다음 시작 시 읽는다.

| 항목 | 위치 | 형식·범위 | 기본값 | 바꾸면 | 비고 |
|---|---|---|---|---|---|
| 근거 수 k | 관리자 설정 | 정수 1~12 | 6 | 저장 및 적용 | 재색인 불필요 |
| 검색별 후보 수 | `HybridRetriever(candidates)` | 정수 1~50 | 20 | 코드 변경 | 재색인 불필요 |
| 조항/키워드/벡터 가중치 | `HybridRetriever(weights)` | 0 이상 실수 | 3 / 1 / 1 | 코드 변경 | RRF 순위 결합 가중치. 유사도가 아니다 |
| 벡터 단독 후보 최소 코사인 | 관리자 설정 | 0~1 | 0.25 | 저장 및 적용 | 키워드·조항 일치 후보에는 적용하지 않는다 |
| 답변 다양성 | 관리자 고급 설정 | 0~1 | 0.0 | 저장 및 적용 | 제공자가 온도를 지원할 때 조정 |
| 문맥 상한 / 이력 비율 | `MAX_CONTEXT_TOKENS` / `HISTORY_SHARE` | 정수 / 0~1 | 2048 / 0.5 | 코드 변경 | 토큰 수는 임베딩 토크나이저 기준 추정 |
| 로컬 질의 시간 / 충돌 분석 시간 | `MAX_TOTAL_SECONDS` | 초 | 120 / 300 | 코드 변경 | 재시도 포함. HTTP 시간 예산은 [API 계약](api-contract.md#질의-분석-및-내보내기) 참고 |
| LLM 제공자·모델 | `LLM_PROVIDER`, `GEMINI_MODEL`·`GROQ_MODEL` | 지원 모델 ID | 없음(필수) | 서버 재시작 | 키는 화면·URL·로그에 노출하지 않는다 |
| 청크 길이 / 겹침 | 색인 `max_tokens` / `overlap_tokens` | 토큰 | 128 / 16 | **재색인 필요** | 관리자 화면에서 바꾸지 않기를 권한다 |
| 임베딩 모델 | `LocalEmbeddings` | 384차원 모델 | paraphrase-multilingual-MiniLM-L12-v2 | **새 색인 필요** | 다른 모델 벡터를 한 색인에 섞을 수 없다 |

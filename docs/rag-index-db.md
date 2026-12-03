# 공식 규정 색인 DB (#24)

## 스키마와 일관성 제약

| 대상 | 규칙 |
|---|---|
| 벡터 차원 | `vector(384)` 고정. `vector_literal`이 384차원·유한값·영벡터 아님을 저장 전에 거부한다. |
| 모델·토크나이저 버전 | 색인 전체가 한 설정만 쓴다. `hs_reg_index_meta`에 `embedding_model`·`embedding_dim`·`chunk_params`·`embedding_version`을 한 행으로 두고, 다른 설정으로 저장하면 `IndexConsistencyError`다. 바꾸려면 `--rebuild`로 전체를 다시 만든다. `embedding_version`(0006, #24)은 `{model, revision, tokenizer_sha256, dim}`이다. `revision`은 `EMBEDDING_MODEL_REVISION`(Hugging Face 커밋·태그)으로 고정한 값이고, 고정하지 않으면 null이며 그때는 토크나이저 어휘 해시로 같은 이름의 다른 토크나이저를 구분한다. 개정 행에도 같은 값을 남기고, 중복 색인 판정(`unchanged`)도 이 값까지 비교한다(#25). 0006 이전 색인(값 없음)은 다음 저장 때 채운다. |
| 청크 ID | `<revision_id>:<ordinal>`. `(revision_id, ordinal)`에 UNIQUE, `ordinal >= 0`, `source_end > source_start`. |
| 원문 FK | `hs_reg_chunks.revision_id → hs_reg_revisions.revision_id ON DELETE CASCADE`. 개정을 지우면 청크가 함께 지워진다. |
| 개정 혼합 | `hs_reg_revisions_one_current`(부분 UNIQUE)로 규정마다 현재 개정은 최대 하나다. |
| 공개 범위·검색 대상 | `hs_reg_chunks.visibility`·`searchable`은 소속 개정의 `visibility`·`is_current` 복사본이며, 승격·강등·공개 범위 변경과 같은 트랜잭션에서 갱신한다. |

## 권한 필터와 실행 계획

벡터 검색은 필터와 거리 정렬을 모두 `hs_reg_chunks` 한 테이블에서 처리한다. 이렇게 하지 않으면 `hs_reg_revisions`와 조인한 뒤 정렬하게 되어 pgvector가 벡터 인덱스를 쓰지 못하고, 전체 청크를 읽은 뒤 LIMIT을 적용한다.

- 부분 인덱스: `hnsw (embedding vector_cosine_ops) WHERE searchable AND NOT deleted`. 키워드용 trigram 인덱스도 같은 조건의 부분 인덱스이며 `search_text`에 걸려 있다.
- `search_text`는 `content`를 NFKC 정규화하고 소문자로 만든 검색 전용 열이다. 공식 HTML 표의 `A⁺`나 전각 숫자(`９５`)가 질의의 `A+`·`95`와 맞도록 색인 시점에 한 번만 변환한다. 인용과 원문 오프셋은 항상 `content` 기준이다.
- `ORDER BY`에는 거리 식만 둔다. `, c.id` 같은 2차 정렬 키를 붙이면 인덱스가 정렬을 제공하지 못한다. 동순위 결정은 결합 단계(`fuse`)에서 한다.
- 권한·개정·삭제 조건은 인덱스 스캔 단계의 조건이므로 LIMIT 이전에 적용된다. `tests/test_official_repository.py`의 `test_scope_filter_is_applied_before_the_limit`가 비공개·구개정·삭제 청크가 질의와 가장 가까워도 결과에 들어오지 않음을 확인하고, `test_vector_order_by_uses_the_partial_hnsw_index`가 `EXPLAIN`으로 인덱스 선택을 확인한다.
- HNSW는 후필터 방식이므로 걸러지는 행이 많으면 결과 수가 `LIMIT`보다 적을 수 있다. 검색 시 `hnsw.ef_search = 200`을 세션에 설정한다.

## 조 교차 참조의 대상 (#57)

청크의 `refs`에는 **현재 규정 안에서 근거로 덧붙일 조**만 남고(검색의 참조 확장이 쓴다), 그 밖의 참조는 `ref_targets`(0007)에 대상과 함께 남는다. `ref_targets`로는 근거를 확장하지 않는다.

| 대상(`target`) | 예 | 처리 |
|---|---|---|
| `self` | `제5조에 따른다`, `이 규정 제3조`, `본 학칙 제8조`, 현재 규정 이름(띄어 써도) | `refs`에 넣고 같은 개정에서 확장 |
| `internal` | 시행세칙의 `학칙 제37조`, `「학사운영규정」 제5조`, `장학 규정 제4조` | `ref_targets`. 스냅샷 제목·옛 이름 목록(`title_catalog`)으로 찾은 `regulation_id`를 남긴다(이름이 겹치거나 못 찾으면 null) |
| `external` | `「고등교육법 시행령」 제2조`, `같은 법 제11조`(앞에서 말한 법률 이름으로 채움) | `ref_targets`. 법률 이름만 남긴다(사이트 원문에 참조 링크가 없다) |
| `addendum` | `부칙 제2조`, `부칙(2016.2.3공포) 제1조` | `ref_targets`. 어느 부칙인지 본문만으로 정해지지 않아 확장하지 않는다 |
| `unresolved` | `규정 제9조`처럼 어느 규정인지 모름 | `ref_targets`. 확장하지 않는다 |

`학칙 제37조제2항 및 제38조`처럼 이어지는 참조는 앞 대상을 따른다. 자기 조항과 부칙 자기 머리글(`부칙#1제1조`의 `제1조`)은 참조가 아니다. 대상 ID는 색인 시점의 스냅샷 목록 기준이며, 본문이 같으면 다시 계산하지 않는다(규정 이름이 바뀌면 `--rebuild` 또는 강제 재색인). 공식 사이트 원문 HTML에는 조 참조 링크가 없어(조문 연혁·인쇄·첨부 링크만 있음) 원천 링크는 대상 이름과 규정 ID로 대신한다. 실제 fixture 회귀: 연계전공 시행세칙의 `학칙 제37조`(→ 학칙 ID), 정관 제124조의 `「부패방지 및 국민권익위원회의 설치와 운영에 관한 법률」 제2조·제8조`(외부).

## 색인 실행 기록 (#56)

`hs_reg_index_runs`의 `status`(0006)는 `running`(마감 기록 없음: 실행 중이거나 강제 종료) · `succeeded`(끝까지, 실패 없음) · `partial`(끝까지, 일부 규정 실패) · `aborted`(사전검증·정리·누락 삭제·중단) 중 하나다. `completed`는 끝까지 갔는지, `ok`는 이전과 같이 끝까지 갔고 실패가 없는지다. 임베딩 사전검증도 실행 기록 안에서 하므로 사전검증이 실패하면 `aborted`(`report.aborted.stage = "preflight"`)가 남고, `last_run()`이 직전 성공을 보여 주지 않는다. 직전 성공은 `last_successful_run()`으로 따로 본다.

```sh
python -m hsrule.official_indexer --status     # 마지막 실행 상태·실패 규정·남은 개정·사전검증 결과·모델 버전. 다시 실행할 것이 있으면 종료 코드 1
python -m hsrule.official_indexer latest.json  # 같은 스냅샷으로 다시 실행하면 바뀐 규정만 다시 색인하며 이어진다
```

`pending_revisions`는 그 실행의 스냅샷 개정 중 아직 현재 개정으로 색인되지 않은 것(실패·중단으로 남은 것, 폐지 제외)이다. 사전검증 결과(`preflight`: 모델·리비전·토크나이저 해시·최대 입력 토큰·차원·미지 토큰 비율·한국어 유사/무관 코사인)는 실행 보고에 남으므로, 실제 모델로 한 번 색인하면 `--status`로 실제 수치를 확인할 수 있다.

## migration

`hsrule/migrations/*.sql`을 번호순으로 적용하고 `hs_reg_migrations`에 이름과 체크섬을 남긴다.

- 추가만 한다. 적용된 파일을 고치면 체크섬 불일치로 거부되므로 새 번호를 추가한다.
- 러너가 `DROP TABLE/COLUMN`, `TRUNCATE`, `DELETE FROM`을 발견하면 적용을 거부한다. 색인을 비우는 일은 `python -m hsrule.official_repository --rebuild`로만 한다.
- `initialize()`는 여러 번 실행해도 안전하고, 적용할 것이 없으면 빈 목록을 반환한다.

## 수집기 DOM 조문 범위 (#60)

수집 스냅샷 항목에 `articles`(사이트 조문 ID·kind·label·heading·start·end·deleted, PR #47 형식)가 있으면 청커는 정규식으로 조항을 다시 나누지 않고 그 범위를 쓴다. 없으면(학칙 발췌본, 이전 형식) 기존 줄 정규식으로 나눈다.

- 범위는 겹치지 않고 순서대로이며 `text[start:end]`가 heading으로 시작해야 한다. 어긋나면 그 규정만 색인을 거부한다(`failed`에 기록, 다른 규정은 계속).
- 입력 검사는 원천 DB 저장 규칙(`hsrule_crawler.store.validate_item`)과 맞춘다. 한 개정 안에서 라벨이 겹치면 거부한다(`duplicate_label`과 같다). `kind`가 `addendum`이면 라벨이 `부칙`으로 시작하고 `article`이면 아니어야 한다. `deleted`는 true/false만 받는다(`"false"` 문자열을 참으로 읽지 않는다). 사이트 조문 ID는 빈 문자열을 허용한다(수집기는 부칙 본문 블록이 없으면 빈 ID를 낸다). 값이 있으면 그 개정 안에서 중복되면 안 된다.
- 첫 조문 앞(규정명·연혁)은 `preamble`, 조문 사이의 장·절·관 제목은 다음 조문 청크 앞부분, 마지막 뒤의 `[별표/서식 파일]`은 `attachments`다. 원문 전체가 빠짐없이 청크에 들어가는지 `verify_chunks`가 확인한다.
- 부칙 범위 안의 `제N조`는 `부칙(…)제N조`로 따로 나눈다. DOM이 삭제로 표시한 조문(범위형 삭제 포함)은 검색에서 제외한다.
- `hs_reg_chunks.source_article_id`(0004)에 사이트 조문 ID를 저장한다. 부칙 안 조는 `<부칙 ID>#<라벨>`이고, 부칙 ID가 비었으면 빈 문자열이다. **이 값은 그 개정 안에서만 쓴다**(아래 키 정책).
- 본문이 같아도 조문 ID·범위·삭제 표시가 바뀌면 변경으로 보고 다시 색인한다(`text_hash`에 DOM 구성을 포함).

### 조문 키와 청크 ID 정책 (#60·#68 확정)

2026-11-30 원천 DB 확인(`official-source-db.md` 조문 키)에서 사이트 조문 ID가 개정마다 새로 매겨짐이 드러나, 0004 주석의 가정(`(regulation_id, source_article_id)`가 개정 간 키)을 다음으로 바꾼다. 0004 파일은 체크섬 때문에 고치지 않고 0005에 정정 주석과 조회 인덱스를 둔다.

| 값 | 범위 | 쓰는 곳 |
|---|---|---|
| `(regulation_id, article_id)` | **개정을 넘는 조문 키.** `article_id`는 원천 `src_articles.label`과 같은 라벨(`제3조의2`, `제9조#2`, `부칙(2016.2.3.공포)`, `부칙#1`)이고 부칙 안 조는 `<부칙 라벨>제N조`다 | 이전 개정 인용을 현재 개정의 같은 조문으로 안내(`OfficialRepository.article_chunks`), 평가셋 정답 |
| `(revision_id, article_id, source_start, source_end)` | 그 개정의 인용. 오프셋은 개정 본문의 파이썬 문자 위치 | 답변 출처. 서버(#66)가 원천 DB로 확인한다 |
| `source_article_id` | 그 개정 안에서만. 빈 값일 수 있다 | 진단·원천 대조 |
| `chunk_id`(`개정:순번`) | 그 개정을 색인한 결과 안에서만. 앞쪽 연혁 줄이 늘면 순번이 밀린다 | 한 응답 안의 근거 식별. 저장·링크 키로 쓰지 않는다 |

**본칙·부칙 구분.** 본칙 조는 `제N조`, 부칙은 `부칙(공포일)` 또는 날짜 없는 `부칙#N`, 부칙 안 조는 `부칙(…)제N조`다. 같은 조 번호가 다시 나오면 수집기가 `제9조#2`처럼 구분한다. `kind`와 라벨 접두어가 어긋나면 색인하지 않는다.

**폐기.** 새 개정이 현재가 되면 이전 개정의 청크는 검색 대상에서 빠지고(`searchable=false`), `prune_revisions`가 직전 개정 1개만 남긴다. 이전 개정을 인용한 답변은 서버가 502로 거부한다(#66). 대화 기록·내보낸 보고서의 이전 인용은 `(regulation_id, article_id)`로 현재 개정의 같은 조문을 찾고, 그 개정에 같은 라벨이 없으면(삭제·번호 변경) 자동으로 잇지 않는다.

**회귀.** `tests/test_article_keys.py`가 실제 학칙 HTML(1453·1647·최신)로 확인한다: 개정 사이 사이트 ID는 하나도 겹치지 않고 라벨은 유지됨, 같은 라벨의 원문이 같음, 연혁 줄 추가로 오프셋·순번이 밀려도 (개정, 라벨, 인용 원문)이 같음, 삭제 조문(제17조)과 표가 있는 조문(제5조의4)이 조문 범위 안에 남음, 빈 사이트 ID 허용, 라벨 중복 거부, `제9조#2` 보존, 색인에서 현재·이전 개정의 같은 조문 조회와 공개 범위. SEQ 104(본문 줄 `제16조 2` 오분할)·SEQ 18(범위형 삭제·관 제목)은 `tests/test_dom_chunking.py`의 합성 본문으로 확인한다(해당 원본 HTML은 저장소에 없다).

## 로컬 개발 환경 (DB만)

앱은 Docker로 만들지 않는다. PostgreSQL+pgvector만 띄운다.

```sh
echo "POSTGRES_PASSWORD=$(python -c 'import secrets;print(secrets.token_hex(16))')" >> .env
docker compose up -d db
export DATABASE_URL="postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:5432/hansungrules"
python -m hsrule.official_repository --init
HSRULE_TEST_DATABASE_URL="$DATABASE_URL" python -m unittest discover -s tests -t .
```

`compose.yaml`의 `db`는 `pgvector/pgvector:pg16`이며 `vector`·`pg_trgm` 확장은 migration이 만든다. 포트는 `127.0.0.1:5432`로만 노출된다.

## 웹 문서 스키마와 중복 저장 책임

| 저장소 | 소유 | 내용 |
|---|---|---|
| `web_documents`, `web_document_pages` (#7·#18, @neicebee) | 백엔드 | 업로드 PDF 원본·페이지 텍스트·메타데이터. 원본 파일의 단일 출처다. |
| `hs_reg_revisions`, `hs_reg_chunks` (#9, @sumiiniee) | RAG | 크롤링으로 검증된 공식 규정의 개정·조항 청크와 벡터. |
| `hs_documents`, `hs_chunks` (PR#2 초안) | — | PDF 초안 테이블. 공식 입력원으로 쓰지 않으며 이 색인과 독립이다. |

- 규정 본문은 색인 쪽에 청크 단위로만 중복 저장한다. 원문 전체 보관과 제공은 백엔드 책임이고, 색인은 `official_url`과 원문 오프셋(`source_start`/`source_end`)만 들고 있어 원문을 다시 만들지 않는다.
- 공개 범위의 단일 출처는 크롤링 스냅샷이다. 색인은 스냅샷의 `visibility`를 복사하며, 백엔드에서 범위가 바뀌면 `set_visibility`나 재색인으로 반영한다.
- 두 저장소는 같은 PostgreSQL 인스턴스를 쓰되 테이블 접두사(`web_`, `hs_reg_`)로 분리한다. 서로의 테이블을 직접 읽거나 쓰지 않는다.

## PR#2 인수와 실제 검증의 구분

PR#2의 `hs_documents`/`hs_chunks` 스키마와 `vector_candidates`는 코드만 인수했고 이 색인에 쓰지 않는다. 실제 임베딩 모델 검증 범위는 `docs/rag-evaluation.md`에 있다.

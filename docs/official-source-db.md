# 공식 규정 원천 DB (#18)

수집기([official-crawler.md](official-crawler.md))가 낸 항목을 저장하는 **원천** 테이블이다. 정답은 이 원천(또는 #17이 발행할 스냅샷)이고, RAG 색인(`hs_reg_*`, [rag-index-db.md](rag-index-db.md))은 언제든 다시 만들 수 있는 투영이다. 두 쪽은 서로 외래 키로 참조하지 않는다. 책임 구분은 [rag-contract.md](rag-contract.md)를 따른다.

> **적용 범위.** 로컬 Docker의 PostgreSQL 16.16에서만 실행했다. 운영 DB에는 적용하지 않았다. [검증](#검증)과 [미검증 범위](#미검증-범위) 참고.

## 저장소 지도

| 테이블 | 담당 | 입력 | 단위 | 수명주기 |
|---|---|---|---|---|
| `src_regulations`·`src_revisions`·`src_articles`·`src_attachments` | 수집·원천(@neicebee) | 공식 사이트 HTML(크롤링) | 규정 → 개정 → 조문(페이지 없음) | 지우지 않는다. 개정 교체·폐지는 상태로 남긴다 |
| `web_documents`·`web_document_pages` + `UPLOAD_DIR` | 웹(@neicebee) | 관리자가 올린 보조 PDF | 문서 → 페이지 | 관리자 삭제. [document-store-ops.md](document-store-ops.md) |
| `hs_reg_*` | RAG(@sumiiniee) | 원천의 스냅샷 | 개정 → 청크·벡터 | 다시 만들 수 있는 투영 |
| `hs_documents`·`hs_chunks` | 레거시(PR #2 초안) | `build_db.py`의 PDF | 문서 → 페이지 청크 | 아래 참고 |

**출처 타입.** 공식 규정은 `official_html`(조문 범위 `start`/`end`, 페이지 없음), 업로드 PDF는 `pdf`(페이지 범위)다. 질의 출처는 원천 DB의 현재 시행 개정·조문 라벨·범위·공개 범위로 확인한다(#66, `docs/api-contract.md`).

**레거시 PDF 초안(`hs_documents`·`hs_chunks`).** `build_db.py`와 `hsrule/repository.py`가 `hsrule/schema.sql`로 만드는 테이블이다. 업로드 PDF 원본을 `web_documents`와 별도로 한 벌 더 저장하므로 역할이 겹친다. 웹 API와 공식 색인은 이 테이블을 쓰지 않는다(`rag-index-db.md`). 이번 변경은 이 테이블을 **지우거나 바꾸지 않는다.** 정리 경로는 다음과 같다.
1. 운영 DB에 행이 있는지 확인한다(`SELECT count(*) FROM hs_documents`).
2. 행이 있으면 필요한 PDF를 웹 업로드(`web_documents`)로 옮긴다.
3. `build_db.py` 사용을 중단한다(PM 결정).
4. 백업을 확인한 뒤 DBA가 수동으로 정리한다. migration에는 넣지 않는다.

## 테이블

| 테이블 | 키 | 주요 열 |
|---|---|---|
| `src_regulations` | `regulation_id`(사이트 SEQ) | `code`, `title`, `department`, `path`, `former_names`, `visibility`, `status`, `latest_history`, `first_seen_at`, `last_seen_at` |
| `src_revisions` | `revision_id` = `SEQ:SEQ_HISTORY` (`UNIQUE (regulation_id, history)`) | `kind`, `effective_date`(시행일), `promulgation_date`(공포일), `official_url`, `status`, `text`, `content_hash`, `history_notes`, `warnings`, `fetched_at` |
| `src_articles` | `(revision_id, ordinal)`, `UNIQUE (revision_id, label)` | `label`, `site_article_id`, `kind`(article/addendum), `heading`, `chapter`, `start_offset`, `end_offset`, `deleted` |
| `src_attachments` | `(revision_id, ordinal)` | `name`, `file_id`(특정하지 못하면 빈 문자열, #64) |

- **조문 키.** 사이트 조문 ID는 개정마다 새로 매겨진다. 2026-11-30에 실제 HTML로 확인했다. 학칙 1453/1647/1717, SEQ 197의 310/928에서 개정 사이에 겹치는 ID가 하나도 없었다. 라벨(`제3조의3`, `부칙(2026.4.21.공포)`, 날짜 없는 부칙은 `부칙#N`)은 개정이 바뀌어도 유지됐고, 한 개정 안에서 유일했다. 그래서 개정을 넘어 같은 조문을 잇는 키는 `(regulation_id, label)`이다. `site_article_id`는 그 개정 안에서만 의미가 있다. 한 개정에 같은 라벨이 둘이면 그 규정의 저장을 거부한다(`duplicate_label`).
- **오프셋.** `text[start_offset:end_offset]`이 그 조문이다. 단위는 파이썬 `str` 인덱스(코드 포인트)다.
- **본문 해시.** `content_hash = sha256(text의 UTF-8)`이다. 수집기의 `content_hash`와 같은 값이고, 저장할 때 다시 계산해 맞는지 확인한다.

### 상태

| 대상 | 값 | 뜻 |
|---|---|---|
| 규정 | `in_force` | 시행 중 개정이 있다 |
| | `abolition_scheduled` | 폐지 개정이 공포됐지만 시행 전이다. 직전 개정이 `current`다 |
| | `abolished` | 폐지 시행일이 지났다. `current` 개정이 없다 |
| 개정 | `current` | 오늘 시행 중이다. 본문이 있고, 규정마다 최대 하나다(부분 유일 인덱스) |
| | `upcoming` | 시행 전이다. 날짜 등 메타만 있고 본문은 없다(시행 예정 개정은 색인하지 않는다는 #68 합의) |
| | `superseded` | 이전 개정이다. 시행 중일 때 받은 본문은 그대로 남는다. 본문 없이 지나간 예정 개정은 `text`가 NULL이다 |
| | `abolition` | 폐지 기록이다. 본문이 없다(사이트에서 직전 개정과 같다) |

DB 제약으로 막는 것은 다음과 같다.
- `current`인데 본문이 없는 경우
- `upcoming`·`abolition`인데 본문이 있는 경우
- 본문·해시·수집 시각 중 일부만 있는 경우
- `revision_id`와 차수가 다른 경우
- `https://rule.hansung.ac.kr/` 밖의 원문 URL
- 조문 범위가 거꾸로이거나 빈 경우
- 개정이 남아 있는 규정을 삭제하는 경우(`ON DELETE RESTRICT`)

## 저장 규칙 (`hsrule_crawler.store`)

```sh
python -m hsrule_crawler.store --database-url "$OWNER_URL" init                 # migration 적용
python -m hsrule_crawler.store --database-url "$OWNER_URL" save items.jsonl     # 항목마다 한 트랜잭션
```

`save`는 세 가지 입력 형식을 받는다.
- 스냅샷(`{"regulations": [...]}`)
- JSON 배열
- JSONL

`error` 항목(수집 실패)은 건너뛴다. 하나라도 거부되면 종료 코드는 1이다.

- **한 항목 = 한 트랜잭션.** 중간에 실패하면 그 규정은 아무것도 바뀌지 않는다. 같은 규정을 동시에 저장하면 규정 ID별 advisory lock으로 차례로 처리한다.
- **멱등.** 같은 항목을 다시 저장하면 `result: "unchanged"`이고, 어떤 행도 바뀌지 않는다(`updated_at` 포함).
- **비파괴.** 새 개정이 시행되면 이전 `current`는 `superseded`가 되고 본문은 남는다. 폐지돼도 개정·조문은 지우지 않는다. 예정 개정이 시행되면 메타 행에 본문을 채운다.
- **폐지 예정.** 이때 수집기 항목에는 폐지 기록이 `upcoming`과 `scheduled_abolition` 양쪽에 들어 있다. 저장은 폐지 기록(`abolition`)을 우선한다.

| 거부 코드 | 조건 |
|---|---|
| `invalid_item` | 필수 필드 없음, ID·URL·해시 불일치, 시간대 없는 `fetched_at`, 범위가 겹치거나 본문을 벗어난 조문, 본문 있는 폐지 항목 등 |
| `duplicate_label` | 한 개정 안에 같은 라벨이 둘 |
| `stale_item` | 저장된 것보다 먼저 수집한 항목(`fetched_at`), 최신 개정 번호가 줄어든 항목, 저장된 시행 개정보다 앞선 개정을 시행 중이라고 하는 항목. 늦게 끝난 수집이 새 상태를 되돌리지 않게 한다 |
| `content_changed` | 이미 본문이 있는 개정의 본문 해시가 다름. 덮어쓰지 않는다. 파서 규칙을 바꿔 다시 해석했을 때처럼 의도한 경우에만 `--replace-content`로 교체한다(그 개정의 조문·첨부를 다시 넣는다) |

**스냅샷과의 관계(#17).** `save`는 입력에 없는 규정을 건드리지 않는다. 실패해서 직전 발행본에서 옮겨 실은 항목(`carried_over`)도 저장하지 않는다. 목록에서 사라진 규정은 스냅샷 `changes`에 `missing_from_catalog`로 남고, 원천 행은 지우지 않는다. 마지막 확인 시각은 `last_seen_at`에 남는다. 조회 API(#19)는 `listed_run_id`로 마지막 반영 스냅샷에 실린 규정만 목록에 보인다(아래 migration 0002). 자세한 내용은 [official-harvest.md](official-harvest.md)에 있다.

## migration·권한·복원

- 파일은 `hsrule_crawler/migrations/NNNN_*.sql`이다. #24의 비파괴 러너(`hsrule.migrations`)가 적용하고, 이력은 `src_migrations`에 남는다(`hs_reg_migrations`·`web_migrations`와 따로). 여러 프로세스가 동시에 실행해도 advisory lock으로 한 번만 적용된다.
- **웹 앱 계정 권한(#19)**: `python -m hsrule_crawler.store --database-url "$OWNER_URL" grant-read hsrule_app`. `src_*` 5개 테이블에 `SELECT`만 준다. 쓰기는 수집 작업(소유자 계정)만 한다. 권한을 주기 전에는 조회 API가 503 `official_unavailable`을 낸다.
- **`0002_snapshot_listing.sql`(#19)**: 스냅샷 반영 기록 `src_snapshots`와 `src_regulations.listed_run_id`를 추가한다.
  - `save`에 발행 스냅샷 파일(`latest.json`)을 주면, 항목을 모두 저장한 뒤 그 스냅샷을 반영했다고 기록한다. 옮겨 실은 항목을 포함해 스냅샷에 실린 규정에는 그 `run_id`를 표시한다.
  - 저장에 실패한 항목이 하나라도 있으면 반영하지 않는다(`not_recorded`). 조회 API는 직전 반영을 계속 기준으로 쓴다.
  - 일부 수집(`subset`), 이미 반영한 것보다 앞선 스냅샷(`stale_snapshot`), 원천에 없는 규정이 실린 스냅샷(`snapshot_not_saved`)은 거부한다.
  - 조회 API는 마지막 반영 스냅샷에 실린 규정만 목록에 보이고, 그 스냅샷의 `complete`·`incomplete_reasons`를 응답에 싣는다. 목록에서 사라진 규정은 `listed:false`로 남는다.
- **백업·복원**은 `pg_dump`로 한다. #21의 `hsrule_web.backup`은 웹 문서 전용이고 `src_*`를 포함하지 않는다.

```sh
pg_dump "$OWNER_URL" -Fc -t 'src_*' -f official_source.dump        # src_migrations 포함
pg_restore -d "$EMPTY_DB_URL" --exit-on-error --single-transaction official_source.dump
```

  복원은 빈 DB(또는 `src_*`가 없는 DB)에만 한다. 대상에 테이블이 있으면 `--exit-on-error --single-transaction`이 오류를 내고 전체를 되돌린다.

## 검증

2026-11-30, 로컬 Docker `pgvector/pgvector:pg16`(PostgreSQL 16.16), 운영과 분리된 DB에서 실행했다.

**자동 테스트** (`tests/test_official_source_store.py`, 19개)
- DB 없이 도는 항목 검증 5개:
  - ID·URL·해시 불일치
  - 범위 겹침
  - 라벨 중복
  - 입력 형식 3종
- 격리 PostgreSQL에서 도는 14개. 실행 방법: `HSRULE_TEST_DATABASE_URL=… python -m unittest tests.test_official_source_store`
  - migration 멱등, 다른 이력 테이블과 분리
  - 기존 웹 DB에 적용해도 `web_documents` 행·이력 보존
  - 동시 `init` 4개 중 1개만 적용
  - 재저장 시 행 불변
  - 실제 HTML fixture(학칙 1453→1647)로 개정 교체: 이전 본문 보존, 사이트 ID 변경, 라벨 일치
  - 예정 → 시행 시 본문 채움, 본문 없이 지나간 예정은 `superseded`
  - 폐지 예정 → 폐지 전환
  - `stale_item`·`content_changed`는 거부되고 행이 바뀌지 않음
  - 중간 실패 시 전체 롤백
  - DB 제약 7종
  - 같은 규정 동시 저장 4개를 직렬화

**변형 확인.** 아래 방어 코드를 하나씩 빼면 위 테스트가 실패하는 것을 확인했다.
- 규정 잠금
- `fetched_at` 역행 거부
- 시행 개정 역행 거부
- 본문 덮어쓰기 거부
- 폐지 기록 우선
- 지나간 예정 개정 처리
- 메타 변경 감지

**실제 데이터 리허설** (2026-11-30에 다시 수집한 표본 23건. 253은 의도한 `title_mismatch`라 22건 저장)

| 단계 | 결과 |
|---|---|
| `init` 2회 | 첫 회 `0001_official_source.sql` 적용, 두 번째는 적용 없음 |
| `save` 1회 | 22건 `changed`(시행 중 17, 폐지 5). 개정 22행(`current` 17은 본문 있음, `abolition` 5는 본문 없음), 조문 468 + 부칙 379(삭제 조문 18), 첨부 30 |
| `save` 2회 | 22건 모두 `unchanged` |
| DB 안 무결성 | `sha256(text)` ≠ `content_hash`인 개정 0건. `substr(text, start+1, end-start)`가 `heading`으로 시작하지 않는 조문 0건. PostgreSQL `substr`도 코드 포인트 단위라 파이썬 오프셋과 맞는다 |
| `pg_dump -t 'src_*'` → 빈 DB에 `pg_restore` | 성공. 5개 테이블(이력 포함) 내용 해시가 원본과 같음. 복원본에 `init`은 적용할 것 없음, `save`는 22건 `unchanged` |
| `src_*`가 있는 DB에 복원 | `relation "src_articles" already exists`로 실패. 단일 트랜잭션이라 기존 행(1건) 그대로 |

전체 테스트: 369개 중 오류 1개(`test_ask_rag`의 Gemini 테스트)뿐이다. 이 1개는 로컬 환경에 `langchain-google-genai`가 설치되지 않아서 난 것이고, 이번 변경과 무관하다.

## 미검증 범위

- 운영 DB, 운영과 같은 권한 구성
- 전체 323개 규정. 저장은 표본 23건으로 확인했고, 전체 수집은 #17이다
- 웹 API에서 원천을 조회하는 경로(#19)와 색인기가 원천에서 스냅샷을 만드는 경로(#17)

# 공식 규정 전체 수집·스냅샷 발행 (#17)

`hsrule_crawler.harvest`는 공식 목록 전체를 받아서 변경을 감지하고, 검증한 스냅샷을 발행한다. 규정 하나를 받고 해석하는 방법은 [official-crawler.md](official-crawler.md), 원천 DB 저장은 [official-source-db.md](official-source-db.md), 색인기 쪽 계약은 [rag-contract.md](rag-contract.md)에 있다. **이 도구는 청킹·임베딩·색인을 하지 않는다.** 발행한 스냅샷 파일이 색인기와의 호출 계약이다.

## 실행

```sh
S=/srv/hsrule-harvest      # 작업 폴더. 실행 기록과 발행본이 남는다.
python -m hsrule_crawler.harvest --state-dir $S run --max-seconds 1800   # 시작 또는 이어 받기. 끝나면 발행
python -m hsrule_crawler.harvest --state-dir $S status                    # 이어 받을 실행과 마지막 발행 요약
python -m hsrule_crawler.harvest --state-dir $S publish [--allow-partial] # 수집만 한 실행(--no-publish)을 발행
# 인계: 색인(@sumiiniee)과 원천 DB 저장
python -m hsrule.official_indexer $S/latest.json
python -m hsrule_crawler.store --database-url "$OWNER_URL" save $S/latest.json
```

| `run` 옵션 | 기본값 | 뜻 |
|---|---|---|
| `--max-seconds` | 없음 | 이번 실행의 수집 시간 제한. 넘으면 멈추고 종료 코드 2를 낸다. 같은 명령을 다시 실행하면 이어 받는다 |
| `--retries` | 2 | 일시적 실패(연결·시간 초과, 429, 5xx)의 재시도 횟수. 대기는 5초, 10초, … |
| `--min-interval` | 1.0 | 요청 사이 최소 간격(초) |
| `--only SEQ…` | 전체 | 일부만 수집한다. 결과는 `complete: false`이고 기준선(`latest.json`)을 바꾸지 않는다 |
| `--restart` | — | 새 목록으로 실행을 시작한다. 새 실행이 만들어지면 이전 실행은 이력으로만 남는다. 목록 요청이 실패하면 기존 실행을 이어 받을 수 있다 |

종료 코드는 다음과 같다.
- **0**: 완전한 스냅샷을 발행했다.
- **1**: 발행은 했지만 완전하지 않다(실패가 있음).
- **2**: 수집이 끝나지 않았거나 실행할 수 없다.

**재개.**
- `runs/<run_id>/results.jsonl`에 규정마다 결과를 한 줄씩 붙이고, 줄마다 fsync한다.
- 다시 실행하면 성공한 규정은 건너뛰고, 실패했거나 아직 받지 않은 규정만 받는다.
- 강제 종료로 마지막 줄이 한글 문자 중간에서 잘려도 앞선 성공 기록은 보존한다. `status`는 파일을 읽기만 하고, `run`이 잘린 마지막 기록을 제거한 뒤 해당 규정을 다시 받는다.
- 실행의 기준일(`today`)이 바뀌었는데 수집할 항목이 남았다면 `--restart`로 새 목록을 받는다. 실행별 스냅샷까지 쓴 뒤 발행만 중단됐다면 날짜가 바뀌어도 `publish` 또는 `run`으로 마칠 수 있다.
- 같은 작업 폴더에서 `run`과 `publish`는 한 번에 하나만 실행된다. 이미 실행 중이면 두 번째 명령은 종료 코드 2를 반환한다. 진행 상황은 `status`로 확인한다.

## 실패 처리

| 종류 | 재시도 | 처리 |
|---|---|---|
| 목록(`lawTree.do`)을 받지 못함·해석 실패 | — | 실행을 만들지 않는다. 아무것도 발행하지 않는다 |
| `fetch_retryable`: 연결·시간 초과, 429, 5xx | `--retries`회 | 재시도 후에도 실패하면 기록한다. 다음 실행에서 다시 받는다 |
| `fetch_failed`: 그 밖의 HTTP 오류, 인증서 오류 | 안 함 | 기록 |
| 페이지 검증 실패(`title_mismatch`, `revision_mismatch`, `error_page` 등, [official-crawler.md](official-crawler.md)) | 안 함(다시 받아도 같다) | 기록 |
| `invalid_item`·`duplicate_label`: 원천 DB 저장 규칙(`store.validate_item`) 위반 | 안 함 | 기록. 발행하지 않는다 |
| `not_attempted` | — | `--allow-partial`로 끝나지 않은 실행을 발행할 때 남은 규정 |

**부분 실패는 전체 완료가 아니다.**
- 실패한 규정은 `failures`에 남고, 스냅샷은 `complete: false`가 된다.
- 직전 발행본에 그 규정의 정상 항목이 있으면 그 항목을 그대로 싣고 `carried_over: true`를 붙인다.
- 그래서 색인기는 그 규정을 누락으로 보지 않는다. 원천 DB 저장(`store save`)은 옮겨 실은 항목을 건너뛴다.

**보류(`holds.json`).** 사이트 자체의 오류처럼 운영자가 원인을 확인한 실패는 보류할 수 있다. 예를 들어 SEQ 253은 목록과 본문의 명칭이 다르다.
- 보류한 실패는 `failures` 대신 `held`에 남는다. 항목은 위와 같이 직전 발행본에서 옮겨 싣는다.
- **보류가 완전성을 지키는 것은 옮겨 실을 항목이 있을 때뿐이다.** 직전 발행본에 그 규정이 없으면 스냅샷은 `complete: false`가 되고, `incomplete_reasons`에 `held_without_previous`가 남는다. 첫 운영이나 작업 폴더 유실처럼 직전 발행본이 없는 경우가 여기에 해당한다. 이런 스냅샷을 complete로 내면 그 규정이 "목록 전체"에서 빠진 것이 되어, 색인기가 기존 색인을 지운다. PR #97 리뷰에서 이 문제를 지적받아 고쳤다. 그 규정이 한 번이라도 정상 수집되면, 다음부터는 옮겨 실어서 complete가 될 수 있다.
- SEQ와 사유 코드가 모두 같을 때만 보류된다.
- 사유(`reason`)는 필수이고, 기한(`until`)이 지나면 다시 실패로 센다.

```json
[{"seq": 253, "code": "title_mismatch", "reason": "목록 '연구원', 본문 '연구기관'. 사이트 정정 대기(담당 확인 2026-11-30)", "until": "2026-12-31"}]
```

## 스냅샷

`snapshots/<run_id>.json`과 `latest.json`(마지막 전체 발행본 사본)이다. 발행 순서는 다음과 같다.
1. 직전 발행본과 변경 내역을 비교하고 검증한 결과를 `snapshots/<run_id>.json`에 저장한다.
2. 전체 수집이면 그 사본으로 `latest.json`을 교체한다. 일부 수집(`--only`)은 이 단계를 건너뛴다.
3. 마지막으로 `run.json`에 발행 완료를 기록한다.

각 파일은 같은 폴더의 임시 파일에 쓴 뒤 fsync와 `os.replace`로 교체한다. 2단계 직후 중단되면 조회자는 이미 새 `latest.json`을 볼 수 있다. 이때 `publish`를 다시 실행하면 실행별 스냅샷에 기록된 변경 목록과 생성 시각을 그대로 사용해 발행을 마친다.

```json
{"schema_version": 1, "complete": true, "failures": [], "generated_at": "…", "run_id": "…", "today": "2026-11-30",
 "started_at": "…", "subset": false, "finished": true, "incomplete_reasons": [],
 "counts": {"catalog_total": 323, "catalog_skipped": 0, "targets": 323, "published": 323, "succeeded": 322,
            "failed": 0, "held": 1, "carried_over": 1, "new": 0, "revised": 2, "content_changed": 0, "abolished": 0},
 "held": [{"regulation_id": "253", "code": "title_mismatch", "carried_over": true, "…": "…"}], "catalog_skipped": [],
 "changes": [{"regulation_id": "20", "change": "revised", "revision_id": "20:1717"}],
 "regulations": [{"regulation_id": "20", "…": "official-crawler.md의 항목"}]}
```

- **`complete`가 true가 되는 조건**: 아래 다섯 가지가 모두 맞을 때뿐이다. 하나라도 어긋나면 `incomplete_reasons`에 그 사유(`unfinished`, `subset`, `failures`, `catalog_skipped`, `held_without_previous`)가 남는다.
  - 끝까지 수집했다.
  - 일부 수집(`--only`)이 아니다.
  - 보류하지 않은 실패가 없다.
  - 목록에서 해석하지 못한 항목이 없다.
  - 보류한 규정은 모두 옮겨 실었다.
- **색인기의 삭제 조건**: 색인기(`read_snapshot`)는 `complete`가 true이고 `failures`가 비어 있을 때만 스냅샷에 없는 규정을 지운다. 그때도 20%가 넘게 지워야 하면 지우지 않는다.
- **마지막 방어선**: `complete` 스냅샷에는 목록의 모든 규정이 들어 있어야 한다. 하나라도 빠졌으면 발행을 거부한다.
- **발행 전 검사**: `regulation_id` 중복, 모든 항목의 `validate_item`(ID·URL·해시·조문 범위), 실패와 `complete`의 모순, 실패한 규정에 새 항목이 섞였는지를 본다.
- **변경 감지(`changes`)**: 직전 발행본과 SEQ·개정·내용 해시로 비교한다.

| 값 | 조건 |
|---|---|
| `new` | 직전 발행본에 없음, 또는 폐지였다가 다시 시행 중으로 나옴 |
| `revised` | `revision_id`가 바뀜(새 개정 시행) |
| `content_changed` | 같은 개정인데 `content_hash`가 바뀜(사이트 본문 수정이나 파서 변경). 원천 DB는 이 경우 `--replace-content` 없이는 덮어쓰지 않는다 |
| `abolished` | 폐지 시행일이 지남 |
| `missing_from_catalog` | 직전 발행본에 있었지만 목록에서 사라짐. 원천 DB 행은 지우지 않고 `last_seen_at`에 마지막 확인 시각이 남는다 |

## 검증

**오프라인** (`tests/test_harvest.py`. 목록은 실제 HTML fixture, 규정 수집은 대역 함수)
- 완전한 발행과 색인기 `read_snapshot` 호환
- 변경 감지 5종, 목록에서 사라진 규정
- 실패 시 옮겨 싣기와 `complete: false`, 첫 실행 실패
- 보류와 기한, 보류 파일 형식
- 일시적 실패는 재시도·백오프, 영구 실패는 재시도하지 않음
- 잘못된 항목은 발행하지 않음, 목록 실패 시 아무것도 만들지 않음
- 시간 제한 → 재개(성공한 규정은 다시 받지 않음), 끝나지 않은 실행의 발행 거부와 `--allow-partial`
- 보류한 규정을 옮겨 실을 직전 항목이 없으면 complete가 아님. 실제 색인기 `sync_snapshot`의 삭제 판단으로, 기존 색인이 지워지지 않는 것을 확인했다(PR #97 리뷰 재현).
  - 실제 색인 DB(PostgreSQL 16.16 + pgvector, `OfficialRepository`, 대역 임베딩)에서도 같은 시나리오를 돌렸다. 정상 수집본으로 18·20·54를 색인한 뒤, 새 작업 폴더에서 20을 보류하고 수집했다.
    - 수정 전(`ec6848c`): `complete: true`로 발행되고 색인기가 20을 지웠다(`removed: ['20']`).
    - 수정 후: `complete: false`로 발행되고 20은 `removal_skipped`(`partial_snapshot`) 후보로만 남았다. 색인은 그대로다.
- 보류 항목을 옮겨 실은 complete 스냅샷에서는 목록에서 실제로 사라진 규정만 색인에서 지워짐. complete 스냅샷에 목록 규정이 빠지면 발행 거부.
- 잘린 체크포인트 줄. 이 테스트로 잘린 줄 뒤에 새 기록이 붙어 두 줄이 함께 깨지는 버그를 찾아 고쳤다.
- 이전 실패의 재시도, 일부 수집이 기준선을 바꾸지 않음
- 재시작 후 이전 실행 재개 방지, 동시 쓰기 거부, UTF-8 마지막 기록 복구
- 스냅샷 저장 전 쓰기 실패 시 이전 발행본 유지, 저장 후에는 최초 변경 목록을 보존해 발행 재개, 이전 실행 재발행 시 최신본 유지
- `regulation_id` 중복 및 다른 실행의 스냅샷 거부
- `FetchError` 재시도 분류(503·429·연결·시간 초과는 재시도, 404·인증서 오류는 재시도 안 함)

위 방어 코드 11곳(PR #97 리뷰 수정 2곳 포함)을 하나씩 빼면 각각 테스트가 실패하는 것을 확인했다.

**실제 공개 사이트** (2026-11-30, 요청 간격 1초)

| 실행 | 결과 |
|---|---|
| 1차 `run --max-seconds 90` | 48건에서 멈춤(종료 코드 2). `status`로 이어 받을 실행 확인 |
| 같은 명령으로 이어 받기 | 나머지 275건만 받고 발행. 목록 323, 성공 309, **실패 14**, `complete: false`(종료 코드 1). 실패 내용은 아래 표 |
| 수집기 수정과 보류 4건 등록 후 2차 전체 실행 | 성공 319, 실패 0, 보류 4. 직전 발행본 대비 `new` 10건(1차 실패분), 나머지 변경 없음. 시행 중 285, 폐지 34. 당시 코드는 `complete: true`로 발행했지만, 보류 4건은 1차에도 실패해서 옮겨 실은 항목이 없었다. 수정한 코드로 같은 실행 기록을 다시 판정하면 **`complete: false`**(`held_without_previous`)다. 보류 4건이 한 번 정상 수집되기 전까지는 색인기가 누락 삭제를 하지 않는다 |

1차 실패 14건과 처리:

| 원인 | 건수 | 처리 |
|---|---|---|
| 가운뎃점 종류·`.`·띄어쓰기만 다른 제목 (45, 285, 313, 109, 114, 169, 170) | 7 | 수집기가 이 차이를 무시하도록 고침([official-crawler.md](official-crawler.md)) |
| 원문에 같은 조 번호가 두 번 나옴 (82, 85, 319) | 3 | 두 번째부터 `#2` 라벨과 경고 |
| 이름이 실제로 다름 (253 연구원↔연구기관, 288 `(ICC)`, 333 본문 제목 잘림) | 3 | 실패로 두고 보류 |
| 최신 개정 1724의 시행일이 사이트에 비어 있음 (318) | 1 | 실패로 두고 보류. 부칙상 2027-03-01 시행이라 공포일로 대신했다면 시행 전 개정을 색인했을 것이다 |

2차 발행본(`latest.json`)으로 확인한 것:
- 원천 DB에 `store save`로 저장: 319건 `changed`, 다시 저장하면 319건 `unchanged`
- 저장한 조문 7,491개 모두 `substr(text, start+1, end-start)`가 `heading`으로 시작함
- 색인기 `read_snapshot`: 319건을 읽음. 당시 `complete: True`였고, 위 수정 뒤에는 `False`
- 청커 `validate_dom_articles`: 시행 중 285건 모두 통과

색인 자체는 실행하지 않았다. 색인은 @sumiiniee 담당이다.

## 미검증 범위

- 사이트가 장시간 느리거나 429를 반복하는 상황. 재시도 분류와 백오프는 오프라인 대역으로만 확인했다.
- 주기 실행(cron 등) 구성과 운영 서버의 작업 폴더 권한. 배포 구성(#93)에 넣는 것은 별도 작업이다.
- 발행본으로 실제 색인을 만드는 단계(@sumiiniee 담당). 이 PR은 `read_snapshot`이 형식을 받아들이는 것까지만 확인했다.

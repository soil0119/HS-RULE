# 규정 웹 API 계약

## 실행과 설정

Python 3.11에서 웹 의존성을 설치합니다. PostgreSQL에는 기존 테이블과 독립된 `web_documents`와 `web_document_pages`를 초기화합니다. `python -m hsrule_web.documents`는 versioned migration을 적용하며 같은 설정으로 다시 실행할 수 있습니다. 앱 전용 최소 권한 계정, 저장소 점검, 백업·복원은 [문서 저장소 운영](document-store-ops.md)을 따릅니다.

```sh
python -m pip install -r requirements-web.txt
cp .env.example .env
python -m hsrule_web.documents
uvicorn server:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

| 설정 | 값 |
|---|---|
| `DATABASE_URL` | 일반 PostgreSQL 연결 문자열. 초기화와 보관 API에 필요합니다. |
| `UPLOAD_DIR` | PDF 원본 디렉터리. 기본값은 저장소의 `uploads/`입니다. 여러 워커에서 같은 DB를 사용하면 같은 영속 파일 디렉터리를 사용합니다. |
| `ADMIN_ID`, `ADMIN_PW`, `SECRET_KEY` | 관리자 ID와 비밀번호는 각각 최대 256자, 1,024자입니다. 미설정·예시 자격 증명·길이 초과 시 로그인은 503입니다. `SECRET_KEY`에는 최소 32자의 무작위 문자열을 설정합니다. |
| `PUBLIC_ORIGIN` | 기본값 `https://hs.officeworkkt.com`. 허용 Host는 지정된 출처의 호스트, `localhost`, `127.0.0.1`입니다. CORS는 이 출처와 루프백 개발 출처를 허용합니다. |
| `LLM_PROVIDER`, `GROQ_API_KEY`·`GROQ_MODEL` 또는 `GEMINI_API_KEY`·`GEMINI_MODEL`, 선택 `RAG_RETRIEVAL_K`·`RAG_PROMPT_VERSION` | RAG 어댑터 설정(`hsrule/rag_config.py`). 기본 실행에서 `DATABASE_URL`과 함께 있고 RAG 패키지(`requirements.txt`)가 설치돼 있으면 실제 어댑터를 연결합니다. 없으면 앱은 그대로 시작하고 `/query`·`/conflict/`는 503 `rag_not_connected`입니다. 원인은 서버 로그에 경고로 남고 키 값은 남지 않습니다. |

`create_app(settings=None, document_store=None, rag_backend=None, official_source=None)`는 설정을 읽고 의존성을 보관합니다. `DATABASE_URL`이 있으면 공식 규정 원천 DB 조회(`hsrule_web.official.OfficialSource`)도 같은 DB로 만듭니다. `settings` 없이 부르는 기본 실행(`server:app`, `uvicorn server:create_app --factory`)은 `rag_backend`를 넘기지 않았으면 `server.rag_backend_from_env`에서 환경 설정과 저장된 관리자 설정을 읽고 실제 `RegulationAdapter`를 만듭니다. 색인 DB 연결에는 원천 DB 조회와 같은 시간 제한(연결 3초, 잠금 대기 2초, 쿼리 5초)을 붙입니다. 임베딩 모델은 첫 질문 때 불러옵니다. `settings`를 넘기면(테스트) 어댑터를 자동으로 만들지 않고 넘긴 `rag_backend`만 씁니다. 마이그레이션은 초기화 명령으로 적용합니다. 관리자 RAG 설정의 첫 조회는 기본 실행 시점에 수행합니다. 테스트에서 `Settings(allowed_hosts=("testserver",))`로 명시적 Host를 허용할 수 있습니다.

`GET /`, `GET /login-page`, `GET /upload`, `GET /HSU_logo.png`는 의존성 없이 서빙합니다. `GET /health/live`는 `{"ok":true}`를 반환합니다. `GET /health`는 관리자 설정, 문서 저장소 스키마·디렉터리, 주입된 RAG 어댑터가 모두 준비됐을 때 200입니다. 원천 DB가 설정돼 있으면 원천 DB를 읽을 수 있고 RAG 색인(`hs_reg_*`)에 현재 개정 청크가 있어야 합니다(색인 전·읽기 권한 없음·잠금 2초 초과는 준비 안 됨). 모델은 호출하지 않으므로 키·한도 문제는 질의 오류 코드로 드러납니다. 준비되지 않았으면 503 `not_ready`입니다.

## 인증과 오류

`POST /login`에 `{"username":"...","password":"..."}`를 보냅니다. 성공 응답은 `{"success":true,"token":"..."}`입니다. 관리자 경로에서는 `Authorization: Bearer <token>`을 보냅니다. HS256 토큰의 발급자는 `hsrule-web`, 대상은 `hsrule-admin`, 주체는 설정한 관리자 ID입니다. 만료는 발급 12시간 후입니다.

로그인 시도는 1분에 연결 피어당 5회, 워커 전체 120회로 제한합니다. POST·PUT·DELETE 및 문서 조회·관리자 설정 조회·준비 상태 요청은 응답 전송 완료까지 워커당 동시에 8개를 처리합니다. 제한 응답은 429와 `Retry-After`를 포함합니다. 이 한도는 워커별 메모리에 있습니다. 위 실행 명령은 프록시 헤더 해석을 꺼 연결 피어를 기준으로 삼으므로 프록시를 통하면 피어 한도를 다른 사용자와 공유할 수 있습니다.

API 오류 응답에는 문자열 `detail`, 안정적인 `code`, `request_id`가 있습니다. `X-Request-ID` 응답 헤더에도 같은 ID가 전달됩니다. 대표 코드는 `invalid_input`(422), `authentication_required`·`invalid_token`(401), `document_not_found`(404), `duplicate_document`(409), `request_too_large`·`file_too_large`(413), `rag_not_connected`(503), `rag_invalid_response`·`rag_backend_error`(502), `rag_timeout`(504), `rag_rate_limited`(503, `Retry-After`)입니다. RAG 오류는 어댑터 예외의 원인(`RagError.reason`)으로 나눕니다. 제한 시간 초과는 `rag_timeout`, 모델 호출 한도는 `rag_rate_limited`, 모델 출력 형식 오류·권한 범위 위반은 `rag_invalid_response`, 그 밖의 검색·모델·DB 실패는 `rag_backend_error`입니다. 근거를 찾지 못한 질문은 오류가 아니라 200 `found=false`이며 모델을 부르지 않습니다. 모델 제공자의 대기 시간이 있으면 `Retry-After`에 초 단위로 전달합니다. 대기 시간이 없는 경우 기본값은 30초입니다. 로그에는 예외 종류·원인과 호출 한도 오류의 문의 번호·대기 시간을 남깁니다. 클라이언트는 `code`와 `Retry-After`로 오류 안내와 재시도 시점을 표시합니다.

## 관리자 RAG 설정 (#75)

`GET /admin/rag-settings`와 `PUT /admin/rag-settings`는 관리자 Bearer 토큰을 요구합니다. 두 응답의 형식은 같습니다. 아래는 첫 저장 직후의 예입니다.

```json
{
  "revision": 1,
  "effective_revision": 0,
  "effective": {"retrieval_k": 6, "min_cosine": 0.25, "temperature": 0.0},
  "saved": {"retrieval_k": 8, "min_cosine": 0.42, "temperature": 0.3},
  "pending": true,
  "capabilities": {"temperature": true},
  "updated_at": "2026-12-04T00:00:00Z",
  "updated_by": "admin"
}
```

- `revision`은 최신 저장 버전입니다. 저장 이력이 없으면 `revision: 0`, `saved: null`, `updated_at: null`, `updated_by: null`을 반환합니다.
- `effective_revision`과 `effective`는 응답하는 프로세스가 시작할 때 실제로 연결한 설정입니다. `pending`은 저장 버전과 적용 버전이 다를 때 `true`입니다. 모든 워커의 적용값을 맞추려면 다음 배포 또는 재시작 때 모든 워커를 갱신합니다.
- 저장은 `{"revision": 0, "retrieval_k": 8, "min_cosine": 0.42, "temperature": 0.3}` 형식으로 요청합니다. 조회한 `revision`을 보내야 하며, 다른 요청이 먼저 저장하면 `409 rag_settings_conflict`를 반환합니다. 최신 값을 다시 조회한 뒤 변경을 검토합니다.
- `retrieval_k`는 질의 근거 수 1–12의 정수입니다. `min_cosine`은 벡터 검색만으로 찾은 후보에 적용하는 0–1의 임계값입니다. `capabilities.temperature`가 참이면 `temperature`에 0–1을 보낼 수 있습니다. 값이 생략되거나 `null`이면 기본 온도를 사용합니다. 온도를 직접 넘기지 않는 모델(예를 들어 Gemini 3 계열)은 `temperature: null`로 표시하며 숫자 저장을 거부합니다. 제공자나 모델이 바뀌면 새 연결의 기능 범위에 맞춰 다시 적용합니다.
- 마이그레이션이나 DB 권한이 준비되지 않으면 설정 경로는 `503 rag_settings_unavailable`을 반환합니다. 현재 앱에 어댑터가 연결되지 않았으면 `503 rag_not_connected`입니다. 시작 시 DB 설정을 읽지 못하면 앱은 환경 설정을 사용하며, 읽지 못한 버전을 적용한 것으로 표시하지 않습니다.
- PostgreSQL은 버전별 변경값과 저장 시각, 관리자 역할을 기록합니다. 응답에는 실제 관리자 계정명이나 제공자 키가 포함되지 않습니다. 이전 값으로 되돌릴 때는 현재 버전에서 이전 값으로 새 변경을 저장합니다.
- 관리자 `GET /admin/rag-settings/history`는 `{items,next_before}`를 반환합니다. `items`는 버전·저장 시각·역할·설정값을 담은 최신순 최대 10개입니다. 다음 페이지는 `?before=<next_before>`를 사용하고, 마지막 페이지와 빈 이력의 `next_before`는 `null`입니다. 관리자 화면에서 이전 값을 불러와 확인한 뒤 저장하면 새 버전이 만들어지고, 변경 내역은 보존됩니다.

## 관리자 공식 규정 수집 작업 (#75)

`GET /admin/collection/jobs`와 본문 없는 `POST /admin/collection/jobs`는 관리자 Bearer 토큰을 요구합니다. GET은 작업자의 최근 응답 여부와 가장 최근 작업을 반환합니다. POST는 고정된 전체 수집 작업 한 건을 접수하고 같은 응답 형식으로 202를 반환합니다.

| 필드·상태 | 의미 |
|---|---|
| `worker_online`, `latest` | 30초 이내 작업자 신호 여부와 최근 작업 객체. 실행 이력이 없으면 `latest: null`입니다. |
| `latest.id`, `latest.status` | 작업 ID와 `queued`, `running`, `succeeded`, `partial`, `failed` 중 하나입니다. `succeeded`와 `partial`은 검토용 후보 저장 결과입니다. |
| `requested_at`, `started_at`, `finished_at` | 작업 시각입니다. 이후 단계의 시각은 해당 단계에 도달할 때까지 `null`입니다. |
| `run_id`, `targets`, `succeeded`, `failed`, `error` | 후보 저장 후 수집 실행 번호와 대상·성공·실패 건수를 반환합니다. 작업 자체의 실패 사유는 `interrupted`, `timeout`, `collection_failed` 중 하나입니다. |

활성 작업이 있으면 `409 collection_job_in_progress`, 작업자가 연결되지 않았으면 `503 collection_worker_offline`, 작업 상태 저장소 장애는 `503 collection_status_unavailable`입니다. `GET /rules`의 반영된 스냅샷과 `GET /health`의 검색 준비 상태는 별도로 조회합니다. [수집 작업자 운영](admin-deployment.md#공식-규정-수집-작업자)

## 관리자 공식 규정 검색 점검 (#75)

관리자 Bearer 토큰으로 `GET /admin/rag-evaluations`에서 최근 결과를 조회합니다. 실행 이력이 없으면 `null`입니다. 본문 없는 `POST /admin/rag-evaluations`는 고정 공개 학칙·수강신청 세칙 3개 질문을 현재 검색 설정과 공식 규정 색인으로 점검합니다. 답변 모델 호출이나 색인 쓰기는 수행하지 않습니다.

성공 응답은 201이며 `{id,profile,settings_revision,snapshot_id,index_run_id,cases,ran_at}`를 반환합니다. `settings_revision`은 재시작으로 적용된 버전입니다. 각 사례에는 `id, regulation_id, article, rank, elapsed_ms`가 있으며, 비교 조문이 검색되지 않았으면 `rank`는 `null`입니다. 동시에 한 실행만 허용하고 직전 결과 저장 이후 30초 동안 재실행을 제한합니다. 공개 최신 개정과 성공 색인의 개정 목록이 일치할 때 실행하며, 실행 중 스냅샷 또는 색인 실행이 바뀌면 409를 반환합니다. 범위를 확장한 실모델 평가는 기존 평가 도구와 #11을 사용합니다.

## 문서 보관과 원본 열기

| 요청 | 권한 | 성공 응답 |
|---|---|---|
| `GET /rules` | 공개 | `{chapters:[{chapter,rules}],total,official,uploads}`. 공식 규정은 편(`제2편 학칙` 등)별 장에, 공개 업로드 PDF는 마지막 `업로드 규정` 장에 모입니다. 항목의 `kind`가 `official`/`pdf`로 둘을 구분합니다. 형식은 아래 [공식 규정 조회](#공식-규정-조회-19)를 참고하세요. PDF 항목은 문서 메타데이터와 `name`·`url`·`code`·`dept`·`uploaded`이고, `name`은 제목, `url`은 원본 경로입니다. |
| `GET /uploaded-rules` | 관리자 | `{rules:[문서 메타데이터]}`. 공개·비공개 문서를 포함합니다. |
| `POST /upload-regulation` | 관리자 | multipart `file` 및 선택 `title`, `visibility`. 성공 시 201 `{success:true,document}`. |
| `DELETE /uploaded-rules/{document_id}` | 관리자 | `{success:true,document_id}`. |
| `GET /documents/{document_id}` | 공개 또는 관리자 | 문서 메타데이터. 비공개는 관리자 토큰이 필요합니다. |
| `GET /documents/{document_id}/file` | 공개 또는 관리자 | PDF inline 및 바이트 범위 요청. 비공개는 토큰을 붙인 fetch로 읽을 수 있습니다. |

문서 메타데이터는 `id`, `title`, `filename`, `visibility`, `content_hash`(SHA-256), `page_count`, `warnings`, `status:"stored"`, `index_status`입니다. 색인의 현재 공개 범위·개정과 검색 가능 여부가 맞으면 `indexed`, 색인은 조회할 수 있지만 해당 PDF가 준비되지 않았으면 `pending`, 색인을 확인할 수 없으면 `not_connected`입니다. `pending` 응답은 색인 작업이 실행 중임을 보장하지 않습니다. `id`는 서버가 생성한 32자리 소문자 16진 UUID입니다. 제목은 기본 파일명에서 확장자를 뺀 값이고, 공개 범위는 기본 `private`입니다. `visibility=public`은 공개 목록과 원본 접근을 허용합니다. 제목과 파일명은 표시용 원문으로, 브라우저에서 텍스트로 표시합니다.

PDF 한 파일당 최대 20 MiB·1,000페이지이며, 같은 SHA-256의 파일은 409입니다. 손상되거나 모든 페이지에서 추출 가능한 텍스트가 없으면 422입니다. 일부 빈 페이지의 번호와 빈 텍스트는 그대로 저장되며 `warnings`에 페이지 안내가 포함됩니다. 원본은 `UPLOAD_DIR/<id>.pdf`에 기록합니다. DB를 백업할 때 원본 디렉터리도 같은 시점에 보관합니다. 저장·삭제·복구는 같은 쓰기 PostgreSQL에 연결해 문서별 세션 잠금으로 조정합니다. 커밋 후 연결이 끊기면 확정된 DB 상태를 확인할 때까지 원본을 보존합니다. 삭제 도중 중단된 원본은 `.<id>.pdf.deleting`에 남을 수 있으며, 해당 ID의 DB 행이 있으면 원래 이름으로 복구할 수 있습니다.

## 공식 규정 조회 (#19)

공식 규정은 수집기(#16·#17)가 원천 DB(`src_*`, [official-source-db.md](official-source-db.md))에 저장한 것을 **읽기만** 합니다. 출처 단위는 규정 → 개정 → 조문(라벨)·문자 범위이고 **페이지가 없습니다**. 업로드 PDF(문서 → 페이지)와 형식이 다릅니다. 모든 경로는 공개이고, 관리자 토큰이 있으면 비공개 규정도 보입니다.

| 요청 | 성공 응답 |
|---|---|
| `GET /official/regulations?status=listed\|abolished\|all` | `{snapshot,regulations:[규정 요약],total}`. 기본 `listed`는 마지막 반영 스냅샷에 실린 시행 중·폐지 예정 규정입니다. `all`은 폐지 규정과 목록에서 사라진 규정(`listed:false`)도 포함합니다 |
| `GET /official/regulations/{regulation_id}` | 규정 요약 + `snapshot`, `revisions:[개정 메타]`(최신순) |
| `GET /official/regulations/{regulation_id}/current` | 현재 시행 개정의 원문(아래 개정 원문) |
| `GET /official/regulations/{regulation_id}/revisions/{history}` | 해당 개정의 원문. 본문을 수집한 개정(`has_text:true`)만 가능합니다 |
| `GET /official/regulations/{regulation_id}/revisions/{history}/articles/{label}` | `{snapshot,regulation_id,title,revision,article,text}`. `text`는 개정 본문의 `[start:end]`입니다. `label`은 경로 한 칸으로 URL 인코딩합니다(`제9조#2` → `%EC%A0%9C9%EC%A1%B0%232`). 응답의 `api_url`을 그대로 쓰면 됩니다 |

- **ID**:
  - `regulation_id`는 사이트 SEQ(숫자 문자열, 앞자리 0 없음)이고, `history`는 사이트 SEQ_HISTORY(양의 정수)입니다. 형식이 틀리면 422입니다.
  - `revision_id`는 `"<regulation_id>:<history>"`입니다.
  - 조문은 개정 안에서 유일한 `label`로 찾습니다. 같은 조문을 개정을 넘어 잇는 키는 `(regulation_id, label)`입니다(#68). `site_article_id`는 그 개정 안에서만 의미가 있습니다.
- **URL은 서버가 만듭니다.**
  - `official_url`은 항상 `https://rule.hansung.ac.kr/lmxsrv/law/lawFullView.do?SEQ=…&SEQ_HISTORY=…`입니다.
  - `api_url`은 이 API의 상대 경로입니다.
  - DB의 문자열을 링크로 그대로 내보내지 않습니다.
- **신선도(`snapshot`)**: 조회 결과의 기준인 마지막 반영 스냅샷입니다(#17).
  - `complete:false`면 실패나 보류가 있어서 일부 규정이 직전 수집본이거나 빠졌을 수 있습니다. 사유는 `incomplete_reasons`에 있습니다.
  - 반영한 스냅샷이 없으면 `null`이고, 이때 `listed`도 `null`입니다(알 수 없음). 화면은 이 경우 "최신 여부 확인 불가"로 표시하세요.
- **상태**:
  - 규정 `status`는 `in_force`, `abolition_scheduled`, `abolished`입니다.
  - 개정 `status`는 `current`, `upcoming`(시행 예정. 메타만 있음), `superseded`(이전 개정), `abolition`(폐지 기록)입니다.
- **조문 범위**: `start`·`end`는 파이썬 문자(코드 포인트) 위치입니다. JavaScript에서는 `Array.from(text).slice(start, end).join("")`으로 자릅니다. 조문 API의 `text`를 쓰면 직접 자를 필요가 없습니다.
- **오류**:
  - 404 `official_regulation_not_found`: 없거나 비공개
  - 404 `official_revision_not_found`
  - 404 `official_revision_text_not_found`: 메타만 있는 예정·폐지 기록 등
  - 404 `official_article_not_found`
  - 503 `official_unavailable`: 원천 DB 연결·초기화·권한 문제
  - 503 `official_not_configured`: `DATABASE_URL` 없음
  - `GET /rules`는 한쪽 저장소만 고장 나면 실패하지 않습니다.
    - 공식 저장소를 쓸 수 없으면 업로드 PDF만 내고 `official.available:false`로 알립니다.
    - 업로드 PDF 저장소를 쓸 수 없으면 공식 목록만 내고 `uploads.available:false`로 알립니다.
    - 둘 다 쓸 수 없으면 PDF 저장소의 오류를 그대로 냅니다.
- **시간 제한·동시 처리**:
  - 공식 조회는 잠금 대기 2초, 쿼리 5초, 연결 3초를 넘으면 503 `official_unavailable`을 냅니다. 마이그레이션·백업 복원 중 테이블이 잠겨도 요청이 무한정 기다리지 않습니다.
  - 이 제한은 `DATABASE_URL`의 기존 `options` 뒤에 덧붙입니다.
  - `/official/…`도 문서 조회처럼 워커당 동시 8개 제한을 함께 쓰고, 넘으면 429와 `Retry-After`를 냅니다.
  - 2026-12-01 오류 점검에서, 제한이 없을 때 잠긴 DB를 기다리는 요청 50개가 서버 전체(`/health/live` 포함)를 멈추게 하는 것을 재현하고 고쳤습니다.
- **응답 예시**: `tests/fixtures/contracts/official_rules.json`, `official_regulation.json`, `official_revision.json`, `official_article.json`. 2026-11-30 실제 전체 수집 결과를 줄였습니다. API 응답의 키 구조가 예시와 달라지면 `tests/test_official_api.py`가 실패합니다.

### 출처 타입 구분

| | 공식 규정(`official_html`) | 업로드 PDF(`pdf`) |
|---|---|---|
| 목록 항목 `kind` | `official` | `pdf` |
| 식별 | `regulation_id`, `revision_id`, 조문 `label` | `document_id`(32자 16진) |
| 위치 | 문자 범위 `start`·`end`(코드 포인트) | `page_start`·`page_end`(1부터) |
| 원문 링크 | `official_url`(공식 사이트), `api_url`(이 API) | `/documents/{id}/file#page=N` |

질의 응답(`POST /query`)과 내보내기의 출처도 이 두 형식을 `kind`로 구분합니다(#66, 아래 "질의, 분석 및 내보내기").

## 질의, 분석 및 내보내기

- `POST /query`는 `{question,messages?,language?}`를 받습니다. 질문은 최대 2,000자입니다. `messages`에는 이번 요청 이전의 `{role:"user"|"assistant",content}`를 시간순으로 최대 12개, 각각 최대 4,000자 보냅니다. `language`는 `ko` 또는 `en`이며 기본은 `ko`입니다.
  - API는 요청을 받은 뒤 **105초**를 본문 수신·질문 재작성·검색·모델 호출 및 재시도·출처 검증에 공유합니다. 마감에는 `504 rag_timeout`과 요청 ID를 반환합니다. 브라우저 대기는 **120초**, 운영 Nginx 읽기·쓰기 제한은 **125초**입니다. 질문 화면은 시간 초과를 한·영으로 표시하고 같은 질문을 다시 보낼 수 있습니다.
  - 마감 또는 연결 종료가 감지되면 새 검색·모델 호출을 중단하고 현재 모델 HTTP 연결과 재시도 대기를 취소합니다. 진행 중인 동기 DB 질의나 임베딩은 해당 작업을 마친 뒤 처리 슬롯을 반환합니다. 로컬 질의 체인의 기본 상한은 120초입니다.
- 질의 성공 응답은 `{answer,sources,found,followups,dept?,dept_phone?}`입니다. 출처는 `kind`로 두 형식을 구분하고, 어댑터가 낸 순서를 유지합니다. 응답 예시: `tests/fixtures/contracts/official_query.json`.
  - **공식 규정** `kind:"official_html"`: `{regulation_id,revision_id,history,title,article?,start,end,effective_date,url,api_url,revision_api_url?,chunk_id?,score?}`. `start`·`end`는 개정 본문의 문자(코드 포인트) 위치이고, `article`은 원천 DB 조문 라벨입니다. `url`은 공식 사이트 원문입니다. `api_url`은 조문 조회 경로입니다. 머리말·별표처럼 조문 라벨이 없는 인용에서는 `api_url`이 개정 본문을 가리킵니다.
  - 조문과 장 제목처럼 조문 경계 밖 문맥을 함께 인용하면 `revision_api_url`도 제공합니다. 전체 발췌가 필요하면 해당 개정 응답의 `text`에서 `[start,end)`를 읽습니다. 조문 응답의 `text`만 사용하면 앞뒤 문맥이 빠질 수 있습니다. 제목과 링크는 서버가 원천 DB로 만듭니다.
  - **업로드 PDF** `kind:"pdf"`: `{document_id,page_start,page_end,title,url,chunk_id?,score?}`. 페이지는 1부터 시작합니다. 서버가 공개 저장 PDF와 페이지 범위를 확인하고 제목과 `/documents/{id}/file#page=N`을 생성합니다.
  - 공식 출처는 원천 DB 기준으로 확인합니다. 그 규정의 **현재 시행 개정**이어야 하고(이전·예정·없는 개정 거부), 폐지되지 않은 **공개** 규정이어야 합니다. 문자 범위는 본문 안이어야 하고, 조문 라벨이 있으면 그 조문 구간(앞뒤 조문 사이)을 벗어나면 안 됩니다. 원천 DB에 없는 조문 라벨이나, 조문과 겹치는데 조문 밖이라고 한 범위도 거부합니다. 색인 라벨 `<부칙 라벨>제N조`(부칙 안의 조)는 그 부칙으로 확인합니다.
  - 허용되지 않는 출처가 하나라도 있거나, 근거를 찾았다고 반환했지만 출처가 비어 있으면 전체 응답을 502 `rag_invalid_response`로 거부합니다.
  - 출처 확인에 필요한 저장소만 씁니다. 공식 출처가 있는데 원천 DB가 설정되지 않았으면 503 `official_not_configured`, 연결할 수 없으면 503 `official_unavailable`입니다. PDF 출처만 있는 답변은 원천 DB 없이도 동작합니다.
  - 색인은 원천 DB에 저장한 것과 같은 스냅샷으로 만듭니다. 원천 저장 직후 색인을 갱신합니다. 갱신 전 답변에서 이전 개정을 인용하거나, 같은 개정의 검색 발췌가 현재 원문 범위와 달라졌으면 502를 반환합니다.
- `POST /conflict/`는 관리자 전용 multipart `file` 및 선택 `language`를 받습니다. PDF·DOCX·TXT·JSON, 최대 20 MiB, 추출 텍스트 최대 100,000자입니다. `language`는 질의와 같습니다. 어댑터가 없으면 파일 텍스트 추출 전에 503입니다. 원천 DB가 없으면 모델을 부르기 전에 503 `official_not_configured`입니다. 응답 예시: `tests/fixtures/contracts/conflict_response.json`.
  - 결과: `{filename,summary,conflicts,recommendations,recommendation_details,scope}`(#67).
  - 충돌 항목: `{regulation,article,issue,severity,evidence}`. 심각도는 `높음`·`보통`·`낮음` 또는 `high`·`medium`·`low`입니다.
  - 근거 `evidence`: `{regulation_id,revision_id,history,title,article,url,api_url,revision_api_url,start,end,chunk_id?,regulation_excerpt}`. 충돌 항목에는 `document_passage`(`P1`…)와 `document_excerpt`도 있습니다. 조문 밖 문맥까지 사용하면 `revision_api_url`로 개정 본문을 열어 `[start,end)`를 읽을 수 있습니다. 해당 경로가 필요 없는 경우는 `null`입니다.
  - 근거는 질의와 같은 규칙으로 현재 시행 개정, 조문 라벨, 문자 범위와 발췌의 SHA-256을 원천 DB와 대조합니다. 관리자 분석은 비공개 규정도 허용합니다. 오래된 발췌 등 검증 실패가 하나라도 있으면 `502 rag_invalid_response`를 반환합니다. 서버가 공식 원문 링크와 최대 300자의 규정 발췌(잘리면 `…` 추가)를 원천 DB로 만듭니다.
  - 권고: `recommendation_details`는 `{text,regulation,article,evidence}` 최대 10개입니다. `recommendations`는 기존 화면용 문자열로, 서버가 details로 `- 권고 (근거: 규정 조문)`(영어는 `basis`) 줄을 만듭니다.
  - `summary`도 서버가 처리 범위와 확인한 지적(원천 DB 제목)으로 만듭니다. 문구는 어댑터 요약(`hsrule/conflict.py`)과 같고, 다르면 `tests/test_official_api.py`의 `ConflictSummaryTests`가 실패합니다.
  - 처리 범위 `scope`: `{characters_total,characters_analyzed,passages_total,passages_analyzed,passages_without_candidates,batches_total,batches_analyzed,truncated,stopped_for_time,stopped_for_rate_limit,dropped_findings,excluded_findings,dropped_recommendations,limits,complete}`. 수가 서로 모순되면(분석 > 전체 등) 502입니다.
  - 분량·시간·모델 호출 한도로 중단됐거나 미검토 문단, 규정 후보가 없는 문단, 검증에서 제외된 지적이 있으면 `scope.complete=false`입니다. 충돌 0건이라도 미완료 상태를 표시합니다. `dropped_findings`와 `dropped_recommendations`에는 제외된 지적과 권고의 수가 각각 들어갑니다.
  - `excluded_findings`는 제외된 지적 중 최대 50건의 `{document_passage,reason}`입니다. 문서에서 문단이 확인되면 `P6`처럼 표시하고, 문단 미확인은 `null`입니다. 사유는 `unknown_passage`, `invalid_severity`, `unmatched_regulation`, `procedure_not_excluded` 중 하나입니다. 기존 어댑터가 사유를 제공하지 않으면 빈 배열을 반환합니다. 관리자 화면은 규정과 비교한 문단 수(`passages_analyzed - passages_without_candidates`)와 제외된 지적 수를 따로 표시합니다.
  - 공개 HTTP 분석의 검색·모델 호출은 요청이 접수된 뒤 105초까지의 시간을 파일 읽기·텍스트 추출과 공유합니다. 추출 전후 또는 PDF 페이지 사이에서 시간이 지났으면 `504 rag_timeout`을 반환합니다. 검색·모델 실행 중 마감에 도달하면 끝난 배치의 결과와 `scope.stopped_for_time=true`를 반환합니다. 한 페이지의 동기 파싱은 끝날 때까지 진행합니다. 로컬 분석기의 기본 상한은 300초입니다. [Cloudflare 연결 제한](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)
  - 완료 배치 이후 모델 호출 한도에 도달하면 검증된 지적·권고와 `scope.stopped_for_rate_limit=true`를 담은 부분 결과를 반환합니다. 모델 검토를 마친 배치가 없으면 `503 rag_rate_limited`를 반환합니다.
  - 어댑터 출력에 `scope`·근거가 없거나 형식이 맞지 않으면 502입니다.
- `POST /export/pdf`, `POST /export/docx`는 `{content,title?,question?,sources?}`를 받아 파일을 반환합니다. `sources`에는 질의 응답의 출처 객체를 그대로 보냅니다(`kind`가 없으면 PDF 형식으로 봅니다). 공식 규정 출처는 `제목 조문 (공식 규정, 시행 날짜) 공식 원문 주소`로 적고, `url`·`api_url`·선택 필드 `revision_api_url`이 서버가 만드는 값과 다르면 422입니다. PDF는 환경에서 나눔고딕·맑은 고딕·AppleGothic을 찾으면 해당 폰트를 포함합니다. 폰트가 없으면 PDF 뷰어의 한국어 CID 폰트 지원이 필요합니다. PDF 이모지와 특수 문자는 폰트 범위에 따르며 DOCX 글꼴 표시는 클라이언트 환경에 따릅니다.

## RAG 연결 계약

서비스 엔트리포인트는 설정과 저장소를 공유한 뒤 동기식 어댑터를 주입합니다. 기본 실행은 위 `create_app` 설명처럼 환경 설정으로 실제 어댑터를 만들고, 아래 예시는 직접 주입하는 경우입니다. 어댑터가 응답 언어를 선택하고, 웹 API는 `language`를 검증하여 전달합니다. 공개 질의는 항상 `include_private=False`, 관리자 분석은 `True`입니다. 어댑터도 이 범위를 적용해 본문과 출처가 모두 같은 권한 범위를 사용하도록 합니다.

```python
from hsrule_web.documents import DocumentStore
from hsrule_web.settings import Settings
from server import create_app

settings = Settings.from_env()
store = DocumentStore(settings.database_url, settings.upload_dir)
from hsrule.adapter import create_backend_from_env
from hsrule_web.official import session_dsn

app = create_app(settings, document_store=store,
                 rag_backend=create_backend_from_env(session_dsn(settings.database_url)))
```

`hsrule_web.contracts.RagBackend` 인터페이스는 다음 두 메서드를 사용합니다.

```python
def answer(
    question: str, messages: list[dict[str, str]], include_private: bool = False,
    *, language: Literal["ko", "en"] = "ko",
) -> dict: ...

def analyze_conflict(
    text: str, filename: str, include_private: bool = True,
    *, language: Literal["ko", "en"] = "ko",
) -> dict: ...
```

`answer`는 `answer`, `sources`, `found`, `followups` 및 선택 `dept`, `dept_phone`을 반환합니다. PDF 출처는 `document_id`, `page_start`, `page_end`를 사용합니다. 공식 출처는 `source_kind:"official_html"`, `regulation_id`, `revision_id`, `article_id`, `source_start`, `source_end`, `source_sha256`을 사용합니다. `source_sha256`은 모델에 전달한 발췌의 UTF-8 SHA-256이며, 서버는 원천 DB의 같은 문자 범위와 대조합니다. 두 출처 모두 선택 `chunk_id`, `score`를 지원합니다.

`analyze_conflict`는 `summary`, `conflicts`, `recommendation_details`, `scope`를 반환합니다. 지적과 권고의 공식 근거에도 `source_start`, `source_end`, `source_sha256`이 필요합니다. 검증용 해시는 어댑터와 서버 사이에서 사용합니다. API가 원본의 표시 파일명을 채우며, 색인 생성·상태 관리는 어댑터가 담당합니다.

| 저장소 메서드 | 계약 |
|---|---|
| `initialize() -> None` | 원본 디렉터리와 PostgreSQL 일반 테이블을 생성합니다. |
| `health() -> bool` | 테이블 접근 및 원본 디렉터리를 확인합니다. |
| `list(*, include_private=False) -> list[DocumentMetadata]` | 업로드 규정 메타데이터 목록입니다. |
| `get(id, *, include_private=False, include_pages=False) -> SourceDocument \| None` | `metadata`와 `pages`가 있습니다. 페이지를 요청하면 `{page_number,text}`가 번호순으로 반환됩니다. |
| `save(data: bytes, filename: str, *, title=None, visibility="private") -> DocumentMetadata` | PDF 원본과 메타데이터 및 페이지를 보관합니다. |
| `delete(id) -> bool` | 문서와 페이지를 삭제합니다. 문서가 없으면 `False`입니다. |
| `file_path(id) -> Path` | 인증을 거친 요청에서 사용할 내부 파일 경로입니다. |

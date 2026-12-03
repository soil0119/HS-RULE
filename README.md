# HS-RULE | 2026 AI서비스엔지니어링 팀 프로젝트

HS-RULE은 한성대학교 학생과 교직원이 여러 규정에 흩어진 적용 조건을 찾고, 답변에 인용된 조항과 시행 개정을 직접 확인할 수 있게 돕는 서비스입니다. 학생은 한국어와 영어로 규정을 질문할 수 있고, 교직원은 검토할 PDF를 올려 관련 규정과 충돌할 수 있는 부분을 확인할 수 있습니다.

공개 서비스는 **[hs.officeworkkit.com](https://hs.officeworkkit.com)** 에서 제공됩니다.

## 팀원과 담당

| 팀원 | 담당 범위 | 관련 이슈 |
|---|---|---|
| [@soil0119](https://github.com/soil0119) | 프로젝트 총괄, 초기 저장소·API 기반, 통합 검토, CI·도메인·배포 | [프로젝트 #3](https://github.com/soil0119/HS-RULE/issues/3), [운영 #8](https://github.com/soil0119/HS-RULE/issues/8) |
| [@neicebee](https://github.com/neicebee) | 공식 규정 크롤링, 백엔드 API, 원천 PostgreSQL·마이그레이션·복구, 실제 RAG/API 통합 | [백엔드 #7](https://github.com/soil0119/HS-RULE/issues/7), [원천 DB #18](https://github.com/soil0119/HS-RULE/issues/18), [앱 연결 #20](https://github.com/soil0119/HS-RULE/issues/20) |
| [@sumiiniee](https://github.com/sumiiniee) | 전처리·청킹·임베딩·pgvector 검색, LangChain·조항 인용·충돌 분석, 평가 | [검색 #9](https://github.com/soil0119/HS-RULE/issues/9), [RAG #10](https://github.com/soil0119/HS-RULE/issues/10), [평가 #11](https://github.com/soil0119/HS-RULE/issues/11) |
| [@IVEhades](https://github.com/IVEhades) | 데스크톱·모바일·한영 UI, 공식 조항 근거·부분 분석·내보내기 화면 연동 | [프론트엔드 #6](https://github.com/soil0119/HS-RULE/issues/6), [PC·모바일 검증 #13](https://github.com/soil0119/HS-RULE/issues/13), [API 연동 #15](https://github.com/soil0119/HS-RULE/issues/15) |

이 표는 팀의 담당 범위입니다. 항목별 구현과 검증 기록은 연결된 이슈와 PR에서 확인할 수 있습니다.

## 규정 수집부터 답변까지

1. 공식 규정관리시스템의 공개 목록에서 시행 개정을 찾습니다. DOM에서 조문·부칙·표를 읽고 원문 URL과 조문 범위, 첨부 메타데이터를 보존한 스냅샷을 발행합니다. [공식 수집기](docs/official-crawler.md) · [전체 수집과 재개](docs/official-harvest.md)
2. 원천 PostgreSQL에 규정·개정·조문을 저장합니다. API는 마지막 반영 스냅샷의 목록과 조문을 제공하고 답변에 인용된 개정·조문을 확인합니다. [원천 DB](docs/official-source-db.md) · [API 계약](docs/api-contract.md)
3. 같은 스냅샷의 시행 중 본문을 조·표·부칙 단위로 청킹하고 로컬 임베딩을 pgvector에 저장합니다. 검색은 조항 번호, 한국어 키워드, 벡터 유사도를 결합합니다. [색인 DB](docs/rag-index-db.md) · [검색](docs/rag-retrieval.md)
4. LangChain이 검색 근거와 대화 이력을 Groq 또는 Gemini에 전달합니다. 웹 API는 공식 조항의 개정·원문 링크를 반환하며, 충돌 분석에는 검토 범위와 인용 근거를 포함합니다. 화면에서의 인용·내보내기와 부분 검토 표시는 통합 검증에서 추적합니다. [RAG 연결](docs/api-contract.md#rag-연결-계약) · [평가](docs/rag-evaluation.md)

관리자가 올린 **보조 PDF**는 공개 범위를 지정해 문서 보관소에 저장합니다. RAG에 반영한 PDF는 실제 페이지를 인용하고, 비공개 PDF는 공개 질문에서 제외됩니다. 업로드·삭제 뒤에는 별도 색인 동기화가 필요합니다. 분석용으로 제출하는 PDF는 해당 요청의 검토 대상입니다. [문서 보관](docs/document-store-ops.md) · [PDF 색인 동기화](docs/rag-pdf.md)

## 공개 운영과 저장소 상태

| 범위 | 확인 내용 |
|---|---|
| 공개 운영 | 2026-12-04 운영 기록에서 공개 UI, 공식 목록·조문, 상태 점검, 관리자 로그인과 문서 관리를 확인했습니다. 실제 Groq 한국어 질문과 영어 후속 질문의 학칙 제9조 인용, 인증된 테스트 PDF 충돌 분석도 확인했습니다. 초기 확인은 `1a5b471`에서 진행했고, `4244e84`로 갱신한 공개 환경에서 Groq 응답과 PDF 분석을 재검증했습니다. [운영 #8](https://github.com/soil0119/HS-RULE/issues/8) · [통합 검증 #32](https://github.com/soil0119/HS-RULE/issues/32) |
| 저장소 | `develop`에는 [관리자 서버 #98](https://github.com/soil0119/HS-RULE/pull/98), [수집·복구 #97](https://github.com/soil0119/HS-RULE/pull/97)·[#99](https://github.com/soil0119/HS-RULE/pull/99), [원천 조회 #100](https://github.com/soil0119/HS-RULE/pull/100), [공식 인용 #101](https://github.com/soil0119/HS-RULE/pull/101), [기본 앱의 RAG 주입 #118](https://github.com/soil0119/HS-RULE/pull/118)이 병합됐습니다. `main`은 운영·백업 기준으로 별도 관리합니다. |
| 검토 중인 PR | [규정명과 조문 번호 검색 #121](https://github.com/soil0119/HS-RULE/pull/121)과 [자동 회귀 검사 #122](https://github.com/soil0119/HS-RULE/pull/122)가 `develop` 반영을 기다리고 있습니다. |
| 후속 통합 | 서버에 적용한 이미지와 실행 설정을 저장소에서 재현하는 작업 [#120](https://github.com/soil0119/HS-RULE/issues/120), 긴 분석 시간 제한 [#119](https://github.com/soil0119/HS-RULE/issues/119), PC·모바일 한영 종단 검증 [#32](https://github.com/soil0119/HS-RULE/issues/32)를 추적합니다. |

공개 환경에는 `PUBLIC_ORIGIN=https://hs.officeworkkit.com`을 설정합니다. FastAPI는 이 출처의 호스트와 루프백 개발 주소를 허용합니다. [정적 UI 배포 이력](docs/deployment.md) · [공개 관리자 서버 배포](docs/admin-deployment.md)

## 로컬 실행

저장소 루트에서 Python 3.11 가상환경을 만듭니다. 아래 셸 명령은 macOS·Linux 기준입니다. Windows PowerShell에서는 활성화 명령에 `.venv\Scripts\Activate.ps1`을 사용합니다.

```sh
python3.11 -m venv .venv
source .venv/bin/activate
```

### 웹 화면만 확인

공개 UI 소스는 Python 정적 서버에서 미리 볼 수 있습니다. 브라우저에서 [로컬 UI](http://127.0.0.1:8080)를 엽니다.

```sh
python -m http.server 8080 --bind 127.0.0.1 --directory design/hs-rule-ui
```

FastAPI 화면과 `/health/live`만 확인할 때는 웹 의존성을 설치합니다. 웹 의존성 수정이 반영되기 전에도 앱을 시작할 수 있도록 공식 출처 파서가 사용하는 라이브러리 버전을 명시합니다. [웹 의존성 수정 #122](https://github.com/soil0119/HS-RULE/pull/122)

```sh
python -m pip install -r requirements-web.txt 'requests==2.34.2' 'beautifulsoup4==4.15.0'
uvicorn server:create_app --factory --host 127.0.0.1 --port 8000
```

[로컬 FastAPI](http://127.0.0.1:8000)는 저장소 루트의 HTML을 제공합니다. 화면과 앱은 DB나 LLM API 키 없이 시작합니다. 공식 원문 조회는 원천 DB 설정이 필요하고, 질문·충돌 분석은 RAG 연결 설정이 없으면 `503 rag_not_connected`를 반환합니다.

### DB와 실제 RAG 연결

새 로컬 설정은 [`.env.example`](.env.example)을 `.env`로 복사해 작성합니다. 아래 작업은 개발 전용 DB와 검토한 공식 스냅샷으로 실행합니다.

| 설정 | 용도 |
|---|---|
| `POSTGRES_PASSWORD`, `DATABASE_URL` | 로컬 Compose DB 비밀번호와 연결 문자열. 예시는 `postgresql://postgres:<URL 인코딩한 비밀번호>@127.0.0.1:5432/hansungrules`입니다. |
| `ADMIN_ID`, `ADMIN_PW`, `SECRET_KEY` | 관리자 로그인과 문서 관리에 필요합니다. `SECRET_KEY`에는 32자 이상의 임의 값을 사용합니다. |
| `UPLOAD_DIR`, `PUBLIC_ORIGIN` | PDF 원본 디렉터리와 서비스 출처입니다. 로컬에서는 기본 업로드 폴더와 루프백 주소를 사용할 수 있습니다. |
| `LLM_PROVIDER` 및 해당 키·모델 이름 | 실제 답변·충돌 분석에는 `groq`(기본값)의 `GROQ_API_KEY`·`GROQ_MODEL` 또는 `gemini`의 `GEMINI_API_KEY`·`GEMINI_MODEL`이 필요합니다. 수집·DB 초기화·색인은 LLM API 키 없이 실행합니다. |

실제 키는 로컬 설정이나 배포 환경에 보관합니다. 다음 명령을 실행하기 전에 같은 개발 DB의 연결 문자열을 셸의 `DATABASE_URL`에도 설정하고, `SNAPSHOT`에 [수집 절차](docs/official-harvest.md)로 발행한 `latest.json` 경로를 지정합니다.

```sh
python -m pip install -r requirements-web.txt -r requirements.txt
docker compose up -d --wait db
python -m hsrule_web.documents
python -m hsrule_crawler.store --database-url "$DATABASE_URL" init
python -m hsrule_crawler.store --database-url "$DATABASE_URL" save "$SNAPSHOT"
python -m hsrule.official_indexer "$SNAPSHOT"
uvicorn server:create_app --factory --host 127.0.0.1 --port 8000
```

처음 색인할 때 로컬 임베딩 모델(`paraphrase-multilingual-MiniLM-L12-v2`)을 내려받습니다. `/health/live`는 프로세스 생존 시 200을 반환합니다. `/health`는 관리자 설정, RAG 어댑터, 문서 저장소, 원천 DB 읽기 권한과 현재 개정 색인이 준비되면 200을 반환하고 나머지 경우에는 503을 반환합니다. 실제 모델 호출은 [로컬 RAG 시연 절차](docs/rag-local-demo.md)로 따로 확인합니다.

`crawler.py`·`update_crawler.py`의 브라우저 쿠키 수집, `hansung_rules.json`, `build_db.py`의 PDF 색인은 레거시 경로입니다. 현재 공식 규정 개발과 서비스 시작에는 위의 공개 수집기·원천 DB·공식 색인 절차를 사용합니다.

## 기술 스택과 저장소

Python 3.11·FastAPI, PostgreSQL 16·pgvector, Sentence Transformers·LangChain, HTML·CSS·JavaScript, Docker Compose·Cloudflare를 사용합니다.

| 경로 | 역할 |
|---|---|
| [`design/hs-rule-ui/`](design/hs-rule-ui) | 데스크톱·모바일 한영 UI와 모의 DOM/API 검사 |
| [`server.py`](server.py), [`hsrule_web/`](hsrule_web), [`routers/`](routers) | 웹 API, 관리자 인증·문서 보관, 공식 조문 조회, 분석·내보내기 |
| [`hsrule_crawler/`](hsrule_crawler) | 공개 목록·조문 수집, 스냅샷 발행, 원천 DB 저장과 마이그레이션 |
| [`hsrule/`](hsrule) | 청킹·임베딩·검색·인용 검증·LangChain 답변/분석 |
| [`tests/`](tests), [`eval/`](eval), [`scripts/`](scripts) | 회귀 검사, 평가 데이터, 수동 시연·운영 점검 |

## 검증과 협업

전체 Python 회귀 검사는 위 DB/RAG 의존성을 설치한 뒤 실행합니다. 실제 저장소·pgvector 검사를 포함하려면 **일회용 DB**를 만들고 `HSRULE_TEST_DATABASE_URL`과 `HSRULE_WEB_TEST_DSN`을 그 연결 문자열로 설정합니다. `HSRULE_TEST_PGVECTOR=1`은 별도 Docker DB를 시작하는 레거시 저장소 검사를 활성화합니다. DB 조건을 빼면 해당 검사를 건너뜁니다.

```sh
git ls-files -z -- '*.py' | xargs -0 python -m py_compile
python -m unittest discover -s tests -v
node design/hs-rule-ui/qa/verify.cjs
```

회귀 검사는 실제 DB와 모델 대역을 사용합니다. 운영 모델·브라우저 검증은 [통합 검증 #32](https://github.com/soil0119/HS-RULE/issues/32)에서 추적합니다.

작업은 담당 이슈에 기록하고 기능·문서 단위 PR을 `develop`로 보냅니다. PR에 관련 이슈와 실제 검증 결과, 남은 검증을 적습니다. 팀의 재검토 목록은 [#48](https://github.com/soil0119/HS-RULE/issues/48), 공통 수집·색인·인용 계약은 [#68](https://github.com/soil0119/HS-RULE/issues/68)과 [저장소 문서](docs/rag-contract.md)에서 확인할 수 있습니다.

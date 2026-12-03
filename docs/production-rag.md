# 운영 RAG 배포

[공개 관리자 배포](admin-deployment.md)의 기본 Compose 뒤에 `compose.production.rag.yaml`을 적용한다. `api-rag`는 공식 원천 조회, 수집·색인 도구, Groq·Gemini 어댑터를 포함한다. Nginx는 `/official/regulations`의 목록, 상세, 현재 개정, 지정 개정과 조문 경로를 API로 전달한다. 웹 전용 구성은 기존 Compose 파일로 기동한다.

## 이미지와 실행 설정

`api-rag` 빌드에는 PyPI, PyTorch CPU 휠 저장소, Hugging Face 접근이 필요하다. 이미지에는 `torch==2.15.0+cpu`와 `paraphrase-multilingual-MiniLM-L12-v2`의 고정 리비전 `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`를 넣고 CPU에서 384차원 임베딩을 실행한다. API는 시작할 때 같은 모델을 메모리에 올려 한 번 실행한다. 실행 중 임베딩은 이미지에 들어 있는 파일을 읽으며 Hugging Face는 오프라인 모드다. API와 색인 작업은 같은 태그의 이미지를 사용한다. [PyTorch CPU 휠](https://download.pytorch.org/whl/cpu/torch/), [모델 리비전](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/tree/e8f8c211226b894fcb81acc59f3b34ba3efd5f42)

`deploy/rag-provider.env.example`을 저장소 밖으로 복사해 사용할 제공자의 모델명과 키를 채운다. 운영 Linux 호스트에서 파일 소유자는 `65532:65532`, 모드는 `0400`으로 설정하고 상위 디렉터리의 접근을 제한한다. `/srv/hsrule-private/rag-provider.env` 외의 위치를 쓰면 기존 private Compose env에 절대 경로 `HSRULE_RAG_PROVIDER_FILE`을 넣는다. API만 파일을 읽기 전용으로 마운트한다. 키 교체 후 API를 재생성하고 `/health`와 질문을 확인한다.

| 역할 | 접속과 권한 |
|---|---|
| `api` | 관리자·앱 DB 설정과 제공자 파일을 받는다. `hsrule_web`으로 공식 원천 5개 테이블과 `hs_reg_revisions`·`hs_reg_chunks`에 `SELECT`만 부여받는다. 기존 관리자 PDF 행 권한도 사용한다. |
| `bootstrap`, `rag-ops` | DB 소유자 접속은 일회성 `setup` 작업에서 사용한다. `rag-ops`는 내부 `data` 네트워크에서 원천·색인 migration과 배치를 실행한다. |
| `pdf-sync` | 선택 프로필에서 같은 CPU 임베딩 이미지와 기존 `DB_ADMIN_URL`로 PDF를 동기화한다. 내부 `data` 네트워크에서만 동작한다. |
| `harvest` | 공식 공개 사이트에 접속한다. DB 자격증명과 제공자 파일을 받지 않는다. 수집 체크포인트와 스냅샷은 호스트의 작업 폴더에 쓴다. |

아래 명령은 저장소 루트에서 실행한다. 환경마다 다른 DB·업로드 볼륨을 사용하고, 기본 Compose의 고정 서브넷 때문에 후보 환경은 별도 Docker 호스트 또는 별도 Docker 엔진에서 띄운다. 태그는 소스 커밋에 대응하는 새 값으로 정하고 이전 릴리스의 소스, 이미지 ID/태그, 모델 리비전, 적용한 스냅샷 ID를 보존한다.

```sh
ENV_FILE=/srv/hsrule-private/production.env
dc_rag() { docker compose --env-file "$ENV_FILE" -f compose.production.yaml -f compose.production.rag.yaml "$@"; }

dc_rag config --quiet
dc_rag build api web
dc_rag up -d --wait --no-build db
dc_rag --profile setup run --rm --pull never bootstrap
dc_rag --profile setup run --rm --pull never rag-ops python deploy/rag_setup.py
```

초기화는 기존 웹 문서와 업로드를 보존한다. 원천과 색인은 각자 migration 이력을 가지고 적용한 파일을 다시 실행하지 않는다. 같은 초기화를 재시도해도 기존 계정 비밀번호와 데이터는 유지된다. 웹 프로세스는 시작할 때 migration을 실행하지 않는다.

## 보조 PDF 색인

위 초기화가 끝난 환경에서 선택 프로필을 시작한다. 첫 회차는 기존 보조 PDF도 처리한다. 같은 API 이미지의 내장 CPU 임베딩 모델을 사용하며 DB에 저장된 페이지 텍스트를 처리한다. 업로드·삭제 API는 기존 앱 DB 권한을 사용한다.

```sh
dc_rag --profile pdf-sync up -d --no-build --pull never pdf-sync
dc_rag --profile pdf-sync logs --tail 50 pdf-sync
```

한 번만 실행하려면 `dc_rag --profile pdf-sync run --rm --pull never pdf-sync python -m hsrule.pdf_index --sync`를 사용한다. 정기 작업이 실행 중이면 다음 회차에서 처리하거나 작업을 잠시 멈춘 뒤 실행한다. `failed`와 `busy`는 동기화 로그에 표시된다. 원천·색인 백업을 복원하거나 모델 구성을 변경할 때는 API와 함께 PDF 동기화 작업도 중지한다. [보조 PDF의 색인 범위](rag-pdf.md)

## 원천 갱신과 색인

1. 작업 폴더를 준비하고 수집한다. 수집 상태와 실패를 검토하고, 배치에는 `latest.json`을 가리키는 가변 경로 대신 승인한 실행별 스냅샷을 고정한다. 일부를 넘겨받은 발행본은 `complete: false`의 원인을 확인한 뒤 사용한다. 전체 없이 시험한 `subset` 발행본은 운영 반영에서 제외한다. [공식 수집 운영](official-harvest.md)

   ```sh
   STATE=/srv/hsrule-private/harvest
   sudo install -d -m 0700 -o 65532 -g 65532 "$STATE"
   dc_rag --profile harvest run --rm --pull never -v "$STATE:/state" harvest \
     python -m hsrule_crawler.harvest --state-dir /state run
   dc_rag --profile harvest run --rm --pull never -v "$STATE:/state" harvest
   ```

2. 후보 DB에서 색인과 검증을 먼저 수행한다. 기존 환경의 DB에 직접 갱신하는 경우 작업 전에 아래 절차로 백업하고 API·web을 중지한다. 원천과 색인은 별도 트랜잭션이며 중간 상태에서 새 원천과 직전 색인의 인용이 어긋날 수 있다. 다른 수집 반영·색인 배치와 겹치지 않게 운영한다.

3. 같은 파일을 원천 DB에 반영한 후 색인한다. 명령은 앞 단계가 성공할 때만 이어서 실행한다. `SNAPSHOT`은 검토한 `snapshots/<run_id>.json`의 호스트 절대 경로로 지정한다.

   ```sh
   SNAPSHOT="$STATE/snapshots/<run_id>.json"
   dc_rag --profile setup run --rm --pull never -v "$SNAPSHOT:/snapshot.json:ro" rag-ops \
     python -c 'import os; from hsrule_crawler.store import main; raise SystemExit(main(["--database-url", os.environ["DATABASE_URL"], "save", "/snapshot.json"]))' &&
   dc_rag --profile setup run --rm --pull never -v "$SNAPSHOT:/snapshot.json:ro" rag-ops \
     python -m hsrule.official_indexer /snapshot.json &&
   dc_rag --profile setup run --rm --pull never rag-ops
   ```

4. `--status`의 `status=succeeded`, `failed=[]`, `pending_revisions=[]`와 색인 출력의 `removal_skipped`를 확인한다. 이번 발행의 시행 중 공개 개정에 검색 가능한 청크가 빠졌는지 DB에서도 확인한다. 아래 결과가 0이어야 한다. 스냅샷의 실제 목록과 비교해 빈 목록·예상 밖 삭제도 확인한다.

   ```sh
   dc_rag exec -T db psql -U postgres -d hansungrules -v ON_ERROR_STOP=1 <<'SQL'
   SELECT count(*) AS missing_current_index
   FROM src_regulations g JOIN src_revisions s USING (regulation_id)
   WHERE g.visibility = 'public' AND s.status = 'current'
     AND g.listed_run_id = (SELECT run_id FROM src_snapshots ORDER BY generated_at DESC LIMIT 1)
     AND NOT EXISTS (
       SELECT 1 FROM hs_reg_revisions r JOIN hs_reg_chunks c USING (revision_id)
       WHERE r.revision_id = s.revision_id AND r.is_current AND r.visibility = 'public'
         AND c.source_kind = 'official_html' AND c.searchable
     );
   SQL
   ```

수집·저장은 [수집기와 원천 DB](official-source-db.md)의 재시도 규칙을 따른다. 원천은 구개정과 본문을 보존한다. 색인은 규정마다 현행과 직전 개정 하나를 보관한다. 공식 스냅샷 반영에서 업로드 PDF 색인을 보존하며, 누락된 공식 규정의 삭제는 완전한 스냅샷의 제거 조건을 따를 때만 수행한다. 실패나 강제 종료가 발생하면 실행 기록을 확인한 뒤 같은 스냅샷·이미지로 다시 실행한다. 모델·토크나이저·청킹 설정이 기존 `hs_reg_index_meta`와 다르면 별도 후보 DB에서 공식 스냅샷으로 색인을 재생성하고 필요한 PDF 색인도 복원한다. 운영 색인의 `--rebuild`나 원천의 `--replace-content`를 기동 절차에 포함하지 않는다. [색인 보존 규칙](rag-index-db.md)

## 후보 확인과 전환

```sh
dc_rag up -d --wait --no-build api web
curl --fail --silent http://127.0.0.1:18081/health/live
curl --fail --silent http://127.0.0.1:18081/health
curl --fail --silent 'http://127.0.0.1:18081/official/regulations?status=listed'
dc_rag exec -T api python -m hsrule_web.storage_check --verify-hash
```

| 확인 | 판정 기준 |
|---|---|
| 기동·메모리 | 대상 Linux ARM64에서 `docker stats --no-stream`과 API의 `/sys/fs/cgroup/memory.peak`를 확인한다. 현재 API·색인 작업의 `2g` 한도에서 기동·질문·충돌 분석·색인에 OOM이 없어야 한다. API는 임베딩 준비 뒤 생존 점검에 응답한다. |
| 원천·인용 | 공식 목록, 개정, 조문을 Nginx를 통해 조회한다. 실제 제공자로 학칙 조항을 질문하고 응답의 `official_html` 인용이 같은 개정·조문·발췌문으로 이어지는지 확인한다. `404`가 예상되는 미허용 경로도 점검한다. |
| 관리자 PDF | 관리자 로그인 후 개인정보 없는 텍스트 PDF로 `/conflict/`를 실행하고 반환된 분석 범위와 인용 원문을 확인한다. 미인증 요청은 거부되어야 한다. 테스트 계정과 파일은 후보 환경을 사용한다. |
| DB 권한 | `hsrule_web`의 원천·색인 `SELECT`는 성공하고 쓰기·스키마 생성은 거부되어야 한다. 웹 업로드·목록·원문 해시는 기존 배포와 비교한다. |

Compose의 상태 점검은 `/health/live`를 사용한다. `/health`는 앱과 저장소 및 현재 색인 준비 여부를 확인하고 제공자 호출은 하지 않으므로 실제 질문을 별도로 검증한다. 후보를 통과한 소스·모델·스냅샷과 같은 입력으로 운영을 갱신한 뒤 공개 HTTPS에서도 같은 점검을 반복한다. [공개 호스트 연결](admin-deployment.md#공개-호스트-연결)

## 백업과 롤백

API와 web을 중지하고 원천·색인 쓰기도 끝낸 상태에서 DB 전체와 업로드 볼륨을 같은 시점에 백업한다. 아래의 `BACKUP`은 이미 준비한 소유자 전용 백업 폴더의 새 릴리스 하위 경로다. 스냅샷 원본 및 검증 결과도 함께 보존한다. DB·업로드에는 비공개 데이터가 포함될 수 있다.

```sh
umask 077
mkdir "$BACKUP"
dc_rag exec -T db pg_dump -U postgres -Fc hansungrules > "$BACKUP/database.dump" &&
dc_rag --profile setup run --rm -T --pull never bootstrap tar -C /data/uploads -cf - . > "$BACKUP/uploads.tar" &&
dc_rag exec -T db pg_restore -l < "$BACKUP/database.dump" > /dev/null &&
tar -tf "$BACKUP/uploads.tar" > /dev/null
```

- **이미지만 복원**하려면 이전 릴리스의 Compose 파일, 이미지 태그와 비밀 설정을 사용한다. DB 스키마 및 원천·색인과 이전 모델이 호환되는 경우 `up -d --wait --no-build api web`으로 복원한다. 대상 태그를 확인하고 `--no-build`로 이전 이미지 ID를 유지한다.
- **데이터도 복원**해야 한다면 기존 볼륨을 보존한 상태에서 새 이름의 빈 `pgdata`·`uploads` 볼륨으로 교체한다. 빈 DB에 `dc_rag exec -T db pg_restore -U postgres -d hansungrules --exit-on-error --single-transaction --no-owner --no-acl < "$BACKUP/database.dump"`를 실행한다. 빈 업로드 볼륨에 `dc_rag --profile setup run --rm -T --pull never bootstrap tar -C /data/uploads -xf - < "$BACKUP/uploads.tar"`로 원본을 복원한 뒤 호환되는 릴리스의 `bootstrap`과 `rag_setup.py`로 역할 권한을 부여한다. 기동 후 문서 해시와 공식 원문·인용을 확인한다. 이전 파일을 다시 수집 원천에 넣는 방식으로 롤백하면 시각 역행 방지 규칙에 걸릴 수 있다.

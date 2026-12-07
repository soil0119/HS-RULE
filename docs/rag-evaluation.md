# RAG 평가 (#11)

## 구성

- 검색·답변 평가셋 `eval/regulation_eval.jsonl`은 52건(조정용 `tune` 25, 최종 확인용 `holdout` 27)이다. 정확 조항, 짧은 질문, 부정확한 규정명, 동의어, 표, 교차 참조, 부칙, 입학년도별 경과조치, 조건 되묻기, 후속 질문, 영어 질문, 근거 없음, 삭제 조항 회귀를 다룬다. 학칙 발췌본만 색인하면 학칙 밖 문항을 검증할 수 없으므로 전체 스냅샷으로 평가한다.
- 충돌 분석 평가셋 `eval/conflict_cases.jsonl`은 7건이다. 한국어·영어 충돌과 규정 준수, 무관 문서, 긴 문서가 포함된다. 후보 재현율은 분석과 같은 공식 조문 검색 경로에서 규정 ID와 조항을 대조한다. `candidate_matches_by_passage`에서 어느 문단의 검색으로 예상 조항 청크가 나왔는지 확인한다. 지적과 권고에는 조항·규정 ID·개정 ID·원문 URL·청크 ID를 남긴다. 권고가 없는 사례는 근거 있는 권고 비율의 분모에서 제외한다.
- 충돌 품질에는 예상 근거 검출률, 준수·무관 사례 오탐률, 요약 언어 일치, 처리 범위, 근거 있는 권고 비율이 포함된다. `comparison_coverage`는 완료된 사례들의 전체 문단 중 실제 비교 후보가 있었던 처리 문단의 비율이다. 후보 검색 오류는 `candidate_errors`, 분석 오류는 `errors`에서 확인한다. 결과에 충돌 평가셋과 분석 코드의 SHA-256도 남긴다.
- 정답 대조(#11): 답할 수 있는 사례는 모두 `expected_regulation_id`를 가진다. 인용 출처마다 규정 ID가 정답 규정인지(`regulation_match_rate`), 개정이 평가 말뭉치에 실린 **그 규정의 개정**과 정확히 같은지(`revision_match_rate`, 이전에는 말뭉치의 아무 개정이면 통과), URL이 그 개정의 공식 URL과 정확히 같은지(`url_match_rate`, 이전에는 `http`로 시작하면 통과)를 잰다. 검색 단계의 `url_ok`도 정확 일치다. 임베딩 모델 버전(`versions.embedding_version`: 모델·리비전·토크나이저 해시)을 함께 남긴다.
- 실행기: `scripts/run_rag_eval.py --mode standin|real`. 결과는 `eval/results/<시각>-<모드>.json`에 쌓인다.
- 기록 항목: Recall@1/3/5, MRR(결합·키워드 단독·벡터 단독), 삭제 조항 회귀, 검색 지연 p50/p95, 검색 상한(`retrieval_limits`), 회귀 점검(`regressions`), 충돌 분석 후보 재현율. `real` 모드는 추가로 인용 조항·청크·개정·URL 일치, 무근거 답변률, 올바른 거절률, 답변 지연, 오류 수, 충돌 지적과 정답 비교, 권고의 근거 유무를 기록한다.
- 회귀 점검(`regressions`)은 모델 없이 결정적으로 돌아가며 공개/비공개 누출, 새 개정 제공과 구개정 차단, 삭제 조항 제외, 색인 실패 거부, 후보에 없는 인용 거부를 확인한다.
- `standin` 모드는 측정할 수 없는 사례(후속 질문·영어 질의)를 `skipped`에 사유와 함께 남기고 지표에서 제외한다. 실패로 기록하지 않는다.
- 버전 기록: git 커밋, 코퍼스·평가셋 SHA-256, 평가한 분할(`eval_split`), 임베딩 모델, 토크나이저, 청킹 설정, 프롬프트 코드 SHA-256, LLM 제공자·모델 ID.
- 분할(#77): 설정을 조정하며 볼 때는 `--split tune`만 쓰고, 최종 판정은 `--split holdout`으로 한 번 확인한다. 결과의 `retrieval.by_split`, `answers.by_split`로 두 묶음을 나눠 보고, `retrieval.by_type`과 `retrieval.misses`(정답이 5위 안에 없던 사례와 대신 나온 상위 조항)로 실패를 분류한다.
- `required_articles`가 있는 사례의 검색 순위는 필요한 조항이 모두 나온 순위다. 예: 2014학번 졸업학점 질문은 본칙 제34조만 찾으면 실패이고 부칙 경과조치까지 찾아야 성공이다.
- 조건 되묻기·수치 근거(#78): `expected_clarification`이 true인 사례에서 되물은 비율(`answers.summary.clarification.asked_when_needed`), false인 사례에서 불필요하게 되물은 비율(`unnecessary_rate`), 근거를 찾은 답변 중 수치 검사 통과 비율과 고쳐 쓰기 수(`grounding`)를 기록한다. 답변 결과에 해당 필드가 없는 버전이면 측정하지 않음(None)으로 남는다.
- 후속 질문 사례의 `search_query`는 올바른 재작성이 낼 기준 검색 질의다. 검색 단독 지표(`scripts/tune_retrieval.py`)만 쓰고, 답변 평가는 실제 재작성을 거친다.
- `expected_articles`는 인용으로 허용하는 조항 목록이고, 선택 항목 `required_articles`는 반드시 함께 인용해야 하는 조항이다. 허용 목록 밖 조항을 인용하면 인용 일치가 아니다. 사례 하나의 모델 오류·시간 초과는 그 사례의 `error`와 `seconds`로 남고 나머지 사례는 계속 평가한다. 요약의 `denominators`와 `errors`로 집계 분모를 확인한다.
- 프롬프트 버전(#78): `--prompt-version`으로 고르고 `versions.prompt_version`에 남는다. 답변은 웹 API와 같은 `RegulationAdapter` 경로(`answer_details`)로 평가한다. `--judge`를 주면 근거를 찾은 답변의 의미 충실도(주장 지지율·예외 누락)를 같은 모델로 심사하고(사례당 호출 1회 추가), 언어 일관성(`language_consistency_rate`)은 항상 기록한다. 두 결과의 전후 비교는 `scripts/compare_eval.py`(`docs/rag-prompts.md`).
- 부분 결과(#58): 답변·충돌 사례 하나의 시간 초과·잘못된 JSON은 그 사례의 `error`(`timeout`·`json`)로 남고 다음 사례를 계속한다. 충돌 평가 단계 전체가 예상 밖 오류로 멈춰도 결과 파일은 저장되고 `errors`(단계)와 `not_measured.conflict_quality`(사유)가 남는다. `tests/test_eval_partial_results.py`가 real 모드 실행기를 대역 모델로 돌려 분모·오류 사유·보존을 확인한다.
- 수치는 실행기가 계산한 값만 결과 파일에 적고, 이 문서에는 옮기지 않는다. 측정하지 못한 항목은 결과의 `not_measured`에 사유와 함께 남는다.

## 실제 검증과 대역 검증의 구분

| 항목 | 상태 |
|---|---|
| PostgreSQL 16 + pgvector 스키마·색인·검색·권한/개정/삭제 필터 | 실제 PostgreSQL에서 테스트 통과(`HSRULE_TEST_DATABASE_URL`) |
| 청킹 전문 보존(누락·잘림·한도 초과) | 학칙 발췌 fixture 및 285개 개정의 별도 색인으로 비교한 기록은 [검색 튜닝 결과](rag-tuning.md#결과-기록표) 참고 |
| 임베딩 | `standin`은 문자 2-gram 해시를 쓴다. 실제 MiniLM과 다국어 e5-small 검색 비교 및 검증 입력은 [검색 튜닝 결과](rag-tuning.md#결과-기록표)에 있다. |
| 답변·인용·충돌 분석 | 실제 Groq 답변 비교는 [프롬프트 평가](rag-prompts.md#검증-범위)에 있다. 대역 테스트에서는 계약과 검증 로직을 점검한다. |
| `standin` 평가 결과 | 파이프라인 점검용이며 모델 품질 주장이 아님 |
| 공식 크롤링 스냅샷(#16/#17) | `--snapshot`으로 전체 스냅샷을 입력한다. `HSRULE_EVAL_SNAPSHOT`으로 정답을 검증할 수 있다. |

PDF 초안 PR#2의 합성 입력 테스트는 이 평가의 완료 근거가 아니다.

## 실제 평가 실행

```sh
docker compose up -d db
export DATABASE_URL=postgresql://postgres:$POSTGRES_PASSWORD@127.0.0.1:5432/hansungrules
export GEMINI_API_KEY=... GEMINI_MODEL=<현재 지원 모델>   # Groq는 LLM_PROVIDER=groq GROQ_API_KEY GROQ_MODEL
python scripts/run_rag_eval.py --mode real --snapshot snapshot.json
```

`.env`가 있으면 아직 없는 환경변수만 채운다(`--env-file`로 바꿀 수 있음). 무료 API는 분당 토큰 한도가 있어 사례가 몰리면 한도 초과 오류가 품질 대신 집계된다. Groq 무료(gpt-oss-120b 분당 8K 토큰)라면 사례 사이를 띄우고, 긴 문서가 들어가는 충돌 분석 모델 평가는 따로 돌린다.

```sh
python scripts/run_rag_eval.py --mode real --pause 20 --skip-conflicts
```

답변 요약에는 인용 일치·올바른 거절·무근거 답변·지연과 함께 모델 호출·토큰 합계(`usage`)가 나온다.

실행기는 색인을 비우고 다시 만든다. 일회용 DB에서 실행하고 키는 환경변수로 주입한다.

## 운영 규정 323건의 실제 모델 평가

운영 `11c2097`의 색인을 읽기 전용으로 사용했다. 스냅샷 `20261204T064347827482Z`의 현행 289개 개정은 원천 본문 해시와 색인 개정 ID·공식 URL을 각각 대조했다. 나머지 34건은 폐지 상태로 보존했다. 임베딩은 운영 MiniLM과 같은 모델·리비전·토크나이저, 검색과 모델 온도는 운영 설정 리비전 3을 적용했다.

### 운영 GPT-OSS 120B

- 합성 충돌 평가에서 한국어 일반 조기졸업 안내에 미래플러스대학 소속 학생의 예외를 적용하는 오탐을 재현했다. 검출·오탐·요약 언어와 문단 처리 지표는 실행 결과에 기록했다.
- 원본 시연 PDF의 모든 문단을 분석하고 학칙 제33조·제32조·제34조·제40조의 예상 충돌을 찾았다. 확인한 조문 링크를 결과에 남겼다.
- 질의 평가는 Groq 일일 토큰 한도(200,000토큰)로 HTTP 429가 반환돼 중단했다. 한도에 걸린 사례는 답변 채점 분모에 넣지 않았다. [실행 결과](../eval/results/20261207-11c2097-groq-120b.json)

### 조기졸업 적용 범위 재검증

같은 운영 색인과 GPT-OSS 120B에서 일반 조기졸업 정상 사례의 지적이 2건에서 0건으로 줄었다. 기존 5학기 위반은 학칙 제40조를 인용해 검출했다. GPT-OSS 20B 참고 실행에서는 예상 위반 4/4를 검출하고 대조 사례 3건에서 오탐이 없었다.

`develop`의 #152 검색을 포함한 120B 52문항 답변 재시도는 첫 문항에서 Groq 일일 토큰 한도에 도달했다. [적용 범위 수정과 재시도 기록](../eval/results/20261207-dfe2849-conflict-scope.json)

## 학칙 밖 규정 문항 (2026-12-03 전체 수집 스냅샷 기준)

- 학칙(20)만 있던 평가셋에 수강신청 세칙(112)·학생생활관규정(167)·학생상벌 시행세칙(157)·장학금규정(166)·학사운영규정(104)·교환학생제 시행세칙(117) 문항 12개를 holdout으로 추가했다. 정답 조문 라벨은 스냅샷 본문의 조문 제목에서 확인했고, `HSRULE_EVAL_SNAPSHOT=<스냅샷>`을 주면 `tests/test_eval_set.py`가 규정 ID와 라벨 존재를 검사한다(없으면 건너뜀).
- `wrong-name-early-grad`는 학칙 제40조와 학사운영규정 제30조의2를 모두 허용한다. 영어 충돌 사례 `conflict-early-grad-en`에는 학칙 제6조도 허용한다. 기본 수업연한 8학기를 1년까지 단축할 수 있다는 제6조 문구로 5학기 허용의 충돌을 직접 확인할 수 있다. 이전 조항 기준으로 낸 점수와 직접 비교할 때는 같은 허용 목록으로 다시 채점한다.

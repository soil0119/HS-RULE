# RAG 로컬 질문 도구 (#76)

웹 API(#20·#66)가 연결되기 전에도 우리 RAG·LangChain 코드를 실제 임베딩·실제 모델로 시험하는 방법이다. 질문을 입력하면 실제 DB 검색 → 모델 답변 → 근거 조항·공식 URL, 추가 질문, 수치 근거 검사, 모델 호출 수·토큰·지연을 한 번에 보여 준다. 웹 화면 시험은 #80의 Playground가 #20·#66 이후 맡는다.

**경로.** 질문은 웹 API가 주입받는 것과 같은 `RegulationAdapter`(`create_regulation_adapter`)를 거친다(#49·#76). 화면에 `경로 RegulationAdapter`로 표시된다. 웹 응답 계약에는 `answer·sources·found·followups`만 있으므로, 도구는 같은 경로의 전체 결과(`answer_details`: 추가 질문·수치 검사·호출 수 포함)를 보여 준다.

## 준비 (Windows Git Bash 기준)

```sh
# 1) 일회용 DB. .env에 POSTGRES_PASSWORD를 넣고 실행한다. 운영 DB는 쓰지 않는다.
docker compose up -d --wait db

# 2) 패키지(langchain-google-genai 포함)
python -m pip install -r requirements.txt

# 3) 설정: 저장소 최상위 .env에 아래 줄을 넣는다(.env는 .gitignore에 있어 커밋되지 않는다).
#    키는 .env에만 두고 코드·커밋·채팅·로그에 넣지 않는다. 도구가 .env를 자동으로 읽는다.
#    POSTGRES_PASSWORD=<기존 값>
#    DATABASE_URL=postgresql://postgres:<POSTGRES_PASSWORD>@127.0.0.1:5432/hansungrules
#    LLM_PROVIDER=gemini
#    GEMINI_API_KEY=<AI Studio 키>
#    GEMINI_MODEL=gemini-3.5-flash
```

- AI Studio가 새로 발급하는 `AQ.`로 시작하는 키도 그대로 쓴다. 키는 `x-goog-api-key` 헤더로 Gemini API에 보낸다.
- `GOOGLE_GENAI_USE_VERTEXAI`가 켜져 있으면 키가 Vertex AI로 가서 거부되므로, 도구가 시작하지 않고 알린다.
- 모델 ID는 AI Studio에서 무료 티어로 표시되는지 확인한다. Groq를 쓰려면 `LLM_PROVIDER=groq GROQ_API_KEY=… GROQ_MODEL=…`.

## 실행

```sh
python scripts/ask_rag.py --ping                                    # 키·모델 연결만 확인(호출 1회)
python scripts/ask_rag.py --index --log eval/results/demo.jsonl     # 색인 + 대화형 질문
python scripts/ask_rag.py -q "졸업하려면 몇 학점 필요해요?"          # 한 번만
python scripts/ask_rag.py --language en -q "What does Article 34 say?"
python scripts/ask_rag.py --index --script eval/demo_script.txt --log eval/results/demo.jsonl   # 시연 대본 전체
```

- 첫 실행은 임베딩 모델(`paraphrase-multilingual-MiniLM-L12-v2`)을 내려받는다. `--index`나 `--check-embeddings`를 주면 입력 길이·384차원·한국어 구분 사전검증 결과를 먼저 출력하고, 통과하지 못하면 멈춘다.
- `--snapshot`이 없으면 학칙 발췌본(표본)만 색인하며 출력에 그렇게 표시한다. 수집 스냅샷(#17)이 생기면 `--snapshot 파일`로 바꾼다. 다시 실행해도 바뀐 규정만 다시 임베딩한다.
- DB 비밀번호에 `@ / : #` 같은 문자가 있으면 `DATABASE_URL`에 그대로 넣을 수 없다. 아래처럼 인코딩해서 넣는다.
  `python -c "import dotenv,urllib.parse as u;v=dotenv.dotenv_values('.env');open('.env','a',encoding='utf-8').write('\nDATABASE_URL=postgresql://postgres:%s@127.0.0.1:5432/hansungrules\n'%u.quote(v['POSTGRES_PASSWORD'],safe=''))"`
- 같은 DB로 테스트를 돌린 적이 있으면 대역 임베딩 색인이 남아 `색인 설정 불일치`가 난다. 일회용 DB라면 `--rebuild`로 RAG 색인(`hs_reg_*`)만 비우고 다시 만든다.
- provider 오류는 `오류(provider, HTTP 상태, 코드)`로 나온다. Groq 무료 한도는 분당 토큰도 있어서, 짧은 시간에 질문이 몰리면 `rate_limit`이 날 수 있다. 1분 뒤 다시 질문한다.
- 대화 명령: `/new` 새 대화, `/en`·`/ko` 답변 언어, `/private` 비공개 규정 포함 전환, `/quit` 종료.
- 시작할 때 작은 호출 1회로 키·모델을 확인하고, 실패하면 DB·임베딩을 건드리기 전에 원인(401·403 키, 404 모델, 429 한도, 시간 초과)을 알려 준다. `--no-ping`으로 끌 수 있다.
- 오류는 원인별로 나온다: `timeout`(시간 초과), `rate_limit`(무료 한도 초과 429·Groq 413), `provider`(키·모델 ID·네트워크), `json`(형식). Groq gpt-oss가 가끔 내는 `HTTP 400 output_parse_failed`(출력 해석 실패)는 temperature를 바꿔 자동으로 다시 시도하고, 계속 실패하면 `json`으로 나온다. 원인을 보려면 `--debug`로 실행하면 Groq가 돌려준 모델 원출력 앞부분이 화면에 나온다(로그 파일에는 남지 않음). 키·모델 설정 누락은 시작할 때 바로 알린다.

## 시연 순서 (#76 완료 기준)

`eval/demo_script.txt`가 아래 장면을 한 번에 실행한다(`--script`). 대본 질문은 화면에 `질문> …`으로 먼저 나온다.

1. 첫 질문 → 후속 질문 2회: 졸업학점 → `2015학년도에 입학했으면요?`(부칙 경과조치) → 학기당 최대 학점
2. 한영 전환: `/en` 조기졸업 요건 → `/ko` 학석사연계과정생
3. 근거 없음: 기숙사 식당 메뉴 가격 → 거절
4. 조건 부족 → 추가 질문 → 조건 반영: `/new` 졸업학점 → `저는 2014학번이에요`

`--log` 파일에 질문마다 한 줄씩 남는다.

| 필드 | 내용 |
|---|---|
| `question`·`language`·`history_turns` | 질문, 답변 언어, 그때까지의 대화 턴 수 |
| `result` | 답변·출처(개정·조문·원문 범위·공식 URL)·추가 질문·수치 검사·호출 수/토큰 |
| `seconds` / `error` | 지연, 실패 시 원인(timeout·rate_limit·provider·json) |
| `path`·`provider`·`model`·`temperature` | `RegulationAdapter`와 모델 설정 |
| `embedding_model`·`preflight` | 임베딩 모델과 사전검증 결과(입력 길이·한국어 유사/무관 코사인) |
| `corpus`·`revisions`·`revision_count` | 표본/스냅샷 구분과 색인된 현재 개정 ID |
| `config` | k·이력 수·검색 후보/가중치/최소 코사인·문맥/시간 상한 |
| `commit` | 실행한 커밋 |

키·DB 비밀번호는 기록에 남지 않는다(`tests/test_ask_rag.py`가 확인). 이 파일을 #76에 첨부하면 실제 연결 기록이 된다. 무료 한도는 질문 수가 아니라 호출 수 기준이다. 질문 하나에 보통 1회, 후속 질문은 재작성 1회 추가, 형식·수치 고쳐 쓰기나 429·5xx 재시도가 있으면 더 늘어난다.


## 실제 연결 확인 (2026-12-04)

운영과 같은 공식 규정 285개 개정과 MiniLM 색인을 읽는 별도 후보 컨테이너에서 Groq `openai/gpt-oss-120b`와 웹의 `RegulationAdapter`를 사용했다.

| 장면 | 실제 결과 |
|---|---|
| 학칙 제9조의 학년 구성 | 한국어로 2학기라는 답변과 현재 개정 `20:1717` 제9조 원문 |
| `When does the second semester begin?` 후속 | 영어로 9월 1일이라는 답변과 같은 조문 |
| 학생 식당의 메뉴 가격 | 답변 보류, 인용 없음 |
| 관리자 보조 PDF에 ‘학년을 3학기로 나눈다’ 입력 | 충돌 1건, 제9조 원문, 검토 완료 |

호출 수·토큰, 조건부 질문 및 부칙 실패는 [같은 색인의 프롬프트 비교](rag-prompts.md#검증-범위)에 기록했다.

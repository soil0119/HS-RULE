# 답변 프롬프트 버전과 근거 충실도 (#78)

## 버전

문구는 `hsrule/prompts.py`의 `VERSIONS`에 있다. 버전 이름은 만든 날짜다.

| 버전 | 내용 | 상태 |
|---|---|---|
| `2026-11-27` | 근거만 사용, 조항 표기, 본칙/부칙 조건별 설명, 과거 입학년도 단정 금지, 근거 속 지시 무시 | **기본값**. 2026-11-27 실제 기준선(Groq `openai/gpt-oss-120b`, #78 댓글)의 버전 |
| `2026-12-03` | 위 문구 + 4가지 지시(아래) | 비교 대상. 통과 기준을 넘으면 기본값으로 바꾼다 |

`2026-12-03`이 더한 지시와 겨냥한 실패(실제 기준선):

1. 질문이 다른 규정 이름을 말해도 근거가 답하면 근거로 답하고 실제 규정 이름을 밝힌다 → `wrong-name-early-grad`(검색은 1위였는데 거절)
2. 시행일·적용 시점 질문은 그 내용을 정한 부칙 조항을 함께 인용한다 → `addendum-effective-2016`
3. 근거의 단서·예외(다만, 단, ~에도 불구하고)를 원칙과 함께 적는다 → 의미 충실도
4. 근거끼리 다르면 한쪽을 고르지 말고 두 조항을 밝히고 담당 부서 확인을 안내한다 → 상충 근거

**고르는 법.** 서버·로컬 도구는 환경변수 `RAG_PROMPT_VERSION`(서버 재시작), 평가는 `run_rag_eval.py --prompt-version`. 기록에는 `prompt_version`이 남는다(로컬 도구 `config.prompt_version`, 평가 `versions.prompt_version`).

**되돌리는 법.** `RAG_PROMPT_VERSION`을 이전 이름으로 둔다. 지난 버전 문구는 지우지 않고, 결과를 남긴 버전의 문구는 고치지 않는다(고치면 새 버전을 더한다). `tests/test_answer_faithfulness.py`가 버전 선택과 되돌리기를 확인한다.

## 근거 충실도 검사

| 단계 | 언제 | 무엇을 | 결과 |
|---|---|---|---|
| 수치 검사 | 모든 답변(서비스 경로) | 답변의 수치가 인용 근거·사용자 조건에 있는가 | `grounding.unsupported` |
| 조 번호 검사(이번 추가) | 모든 답변(서비스 경로) | 답변이 말한 `제N조`·`Article N`이 인용 조항·인용 근거 본문·사용자 질문에 있는가. `부칙(…)제2조` 인용은 `제2조`로도 인정 | `grounding.unsupported_articles` |
| 고쳐 쓰기 | 위 검사가 실패하면 한 번 | 근거에 있는 수치·조항만 쓰거나 빼라고 다시 요청 | `grounding.repaired` |
| 사용자 안내 | 고쳐도 실패하면 | 답변 끝에 "일부 수치·조항(…)은 인용 조항에서 확인되지 않았습니다. 담당 부서 확인" | 답변 본문 |
| 의미 충실도 심사 | 평가 전용(`run_rag_eval.py --judge`) | 심사 모델이 답변을 주장 단위로 나눠 지지/부분/미지지 판정, 빠뜨린 단서·예외 | `answers.summary.faithfulness` |
| 언어 일관성 | 평가 | 요청 언어로 답했는가(괄호 안 원문 표기는 세지 않음) | `language_consistency_rate` |

심사는 사례당 모델 호출이 1회 늘어난다. 심사 모델도 틀릴 수 있으므로 사례별 `faithfulness.details`를 표본 검수한다.

## 전후 비교 (같은 데이터·모델·검색 설정)

```sh
python scripts/run_rag_eval.py --mode real --pause 20 --skip-conflicts --judge --prompt-version 2026-11-27
python scripts/run_rag_eval.py --mode real --pause 20 --skip-conflicts --judge --prompt-version 2026-12-03
python scripts/compare_eval.py eval/results/<전>.json eval/results/<후>.json --out eval/results/prompt-compare.md
```

`compare_eval.py`는 코퍼스·평가셋·분할·임베딩·모델이 같은지 먼저 보고, 다르면 판정하지 않는다. 같으면 인용 일치·올바른 거절·무근거 답변·수치/조항 근거·주장 지지율·예외 누락·되묻기·언어 일관성·지연·호출 수·오류 수를 표로 내고 `docs/rag-tuning.md` 통과 기준으로 pass/fail을 적는다. 사례별로 바뀐 항목도 나열한다. 통과하면 `DEFAULT_VERSION`을 바꾸는 커밋에 비교 표를 함께 남긴다.

팀원이 직접 재현할 장면(첫 질문→후속, 조건 부족→추가 질문→조건 반영, 근거 없음, 한영 전환)은 `eval/demo_script.txt`를 `scripts/ask_rag.py --script`로 돌린다(`docs/rag-local-demo.md`).

## 관리자 화면 인계 (#75 @IVEhades, 설정 API @neicebee)

| 항목 | 값 | 형식·범위 | 반영 | 비고 |
|---|---|---|---|---|
| 프롬프트 버전 | `RAG_PROMPT_VERSION` | `hsrule.prompts.VERSIONS`의 이름 중 하나(목록 고정) | 서버 재시작 | 자유 입력이 아니라 선택. 문구 편집은 화면에서 하지 않는다(버전 기록이 깨진다) |
| temperature | `RagSettings.temperature` | 0.0 고정 권장 | 서버 재시작 | 형식 실패 재시도 때만 내부에서 0.7로 바꾼다 |
| 근거 수 k | `RAG_RETRIEVAL_K` | 1~12 | 서버 재시작 | `docs/rag-contract.md` 설정 표 |

시험 payload: `{"question": "한성대 학사운영규정에 조기졸업 요건이 어떻게 되어 있나요?", "language": "ko", "messages": []}`(규정명 불일치), `{"question": "졸업학점 130학점 규정은 언제부터 시행됐나요?", "language": "ko", "messages": []}`(시행일 부칙).

## 검증 범위

프롬프트 선택·되돌리기, 조 번호 검사·고쳐 쓰기·사용자 안내, 심사 결과 집계·실패 기록, 언어 판정, 비교 표·판정은 대역 모델 테스트로 확인했다. **실제 모델에서 `2026-12-03`이 나아지는지는 아직 측정하지 않았다**(위 비교 명령으로 측정한다).

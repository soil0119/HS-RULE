"""공식 규정 RAG 로컬 질문 도구 (#76).

웹 API 없이 일회용 DB의 실제 검색 + 실제 임베딩 + API 모델로 질문하고, 답변·근거 조항·추가 질문·수치 검사·
호출 수·토큰·지연을 바로 확인한다. 기록(--log)은 실제 연결 결과를 남기는 용도다.

    .env(저장소 최상위, 커밋되지 않음)에 DATABASE_URL·GEMINI_API_KEY·GEMINI_MODEL을 적거나 export한다.
    python scripts/ask_rag.py --ping             # 키·모델 연결만 확인
    python scripts/ask_rag.py --index            # 학칙 발췌본을 색인하고 대화형으로 질문
    python scripts/ask_rag.py -q "졸업학점은?"   # 한 번만 질문
    python scripts/ask_rag.py --script eval/demo_script.txt --log demo.jsonl   # 시연 대본을 차례로 질문

질문은 웹 API와 같은 RegulationAdapter(create_regulation_adapter)를 거친다(#49·#76).
대화 명령: /new(새 대화) /en /ko(답변 언어) /private(비공개 포함 전환) /quit
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_REGULATION = {"regulation_id": "20", "revision_id": "20:1623", "title": "한성대학교 학칙",
                      "official_url": "https://rule.hansung.ac.kr/lmxsrv/law/lawFullContent.do?SEQ=20&SEQ_HISTORY=1623"}
# 오류 메시지(무엇이 실패했는지)에 덧붙이는 조치 안내. 한도·시간 초과 메시지는 그 자체로 조치를 담고 있다.
REASONS = {
    "provider": "키·모델 ID·네트워크를 확인하세요.",
    "json": "같은 질문을 한 번 더 해 보세요.",
}


def load_regulations(snapshot: str | None) -> list[dict]:
    """스냅샷(JSON {"regulations": [...]} 또는 JSONL)이 없으면 학칙 발췌본 하나를 쓴다(표본 데이터임을 출력에 표시)."""
    if not snapshot:
        text = (ROOT / "tests/fixtures/hansung_rules_excerpt.txt").read_text(encoding="utf-8")
        return [dict(DEFAULT_REGULATION, text=text)]
    raw = Path(snapshot).read_text(encoding="utf-8")
    if raw.lstrip().startswith("{") and '"regulations"' in raw[:2000]:
        return json.loads(raw)["regulations"]
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def format_result(result: dict, seconds: float) -> str:
    lines = [result["answer"], ""]
    if result.get("found"):
        for source in result["sources"]:
            lines.append(f"  [{source['label']}] {source.get('title', '')} {source['article_id']} "
                         f"(개정 {source['revision_id']}) {source.get('url', '')}")
    else:
        lines.append(f"  근거를 찾지 못함 ({result.get('reason', 'model')})")
    clarification = result.get("clarification") or {}
    if clarification.get("needed"):
        lines.append(f"  추가 질문 필요: {', '.join(clarification['missing']) or '조건'}")
    grounding = result.get("grounding") or {}
    if grounding and not grounding.get("verified", True):
        lines.append(f"  수치 확인 안 됨: {', '.join(grounding['unsupported'])}")
    elif grounding.get("repaired"):
        lines.append("  수치 불일치를 한 번 고쳐 씀")
    usage = result.get("usage") or {}
    lines.append(f"  {seconds:.2f}초 · 모델 호출 {usage.get('calls', 0)}회(재시도 {usage.get('retries', 0)}) · "
                 f"토큰 입력 {usage.get('input_tokens', 0)} / 출력 {usage.get('output_tokens', 0)}")
    if result.get("followups"):
        lines.append("  이어서 물어볼 만한 것: " + " / ".join(result["followups"]))
    return "\n".join(lines)


def read_script(path) -> list[str]:
    """시연 대본: 한 줄에 질문 하나 또는 대화 명령. 빈 줄과 '#'으로 시작하는 줄은 건너뛴다."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def run_session(answerer, questions, out, *, language="ko", include_private=False, log=None, meta=None,
                debug=False, echo=False):
    """질문을 차례로 처리한다. 대화 이력을 이어 가며, 오류가 나도 다음 질문을 계속 받는다.

    answerer가 RegulationAdapter면 웹 API와 같은 경로의 전체 결과(answer_details)를 쓴다.
    echo이면 대본 질문을 화면에 먼저 보인다.
    """
    from hsrule.answering import RagError

    ask = getattr(answerer, "answer_details", None) or answerer.answer
    history = []
    for raw in questions:
        question = raw.strip()
        if not question:
            continue
        if echo:
            print(f"질문> {question}", file=out)
        if question == "/quit":
            break
        if question == "/new":
            history = []
            print("새 대화를 시작합니다.", file=out)
            continue
        if question in ("/en", "/ko"):
            language = question[1:]
            print(f"답변 언어: {language}", file=out)
            continue
        if question == "/private":
            include_private = not include_private
            print(f"비공개 규정 포함: {include_private}", file=out)
            continue
        started = time.perf_counter()
        record = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "question": question,
                  "language": language, "include_private": include_private, "history_turns": len(history) // 2,
                  **(meta or {})}
        try:
            result = ask(question, list(history), include_private=include_private, language=language)
        except RagError as exc:
            from hsrule.chains import provider_detail

            seconds = time.perf_counter() - started
            detail = provider_detail(exc.__cause__) if exc.__cause__ is not None else ""
            hint = REASONS.get(exc.reason, "")
            print(f"오류({exc.reason}{f', {detail}' if detail else ''}): {exc}{f' {hint}' if hint else ''}", file=out)
            if debug and exc.__cause__ is not None:
                from hsrule.chains import failed_generation

                excerpt = failed_generation(exc.__cause__)
                if excerpt:
                    print(f"  [debug] 모델 원출력 앞부분: {excerpt!r}", file=out)
            record.update(error={"code": exc.code, "reason": exc.reason, "detail": detail}, seconds=round(seconds, 3))
        except ValueError as exc:
            print(f"입력 오류: {exc}", file=out)
            continue
        else:
            seconds = time.perf_counter() - started
            print(format_result(result, seconds), file=out)
            history += [{"role": "user", "content": question}, {"role": "assistant", "content": result["answer"]}]
            record.update(result=result, seconds=round(seconds, 3))
        print("", file=out)
        if log:
            with open(log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return history


def load_env_file(path) -> list[str]:
    """.env를 읽어 아직 없는 환경변수만 채운다(이미 export한 값이 우선). 값은 출력하지 않고 키 이름만 돌려준다."""
    path = Path(path)
    if not path.is_file():
        return []
    from dotenv import dotenv_values

    loaded = []
    for key, value in dotenv_values(path).items():
        if value is not None and value != "" and not os.environ.get(key):
            os.environ[key] = value
            loaded.append(key)
    return loaded


def ping(llm, provider: str = "gemini") -> tuple[bool, str]:
    """작은 요청 하나로 키·모델·네트워크를 확인한다. 예외 본문은 출력하지 않는다(키·원문이 섞일 수 있음)."""
    from hsrule.chains import _status_code, is_rate_limited, is_timeout_error

    prefix = provider.upper()
    console = "Groq 콘솔(console.groq.com)" if provider == "groq" else "AI Studio"
    try:
        (llm.bind(timeout=30) if hasattr(llm, "bind") else llm).invoke("Reply with OK.")
        return True, "모델 연결 정상"
    except Exception as exc:
        status = _status_code(exc)
        if is_rate_limited(exc):
            return False, f"호출 한도 초과({status or 429}). 잠시 뒤 다시 시도하거나 {console}에서 한도를 확인하세요."
        if is_timeout_error(exc):
            return False, "시간 초과. 네트워크(방화벽·프록시)를 확인하세요."
        if status in (401, 403):
            return False, (f"키 인증 실패({status}). {prefix}_API_KEY 값(앞뒤 공백·따옴표 없이)과 "
                           f"{console}에서 키가 활성인지 확인하세요.")
        if status == 404:
            return False, f"모델을 찾을 수 없습니다(404). {prefix}_MODEL이 {console} 모델 목록에 있는 ID인지 확인하세요."
        if status == 400:
            return False, f"요청 거부(400). {console}에서 발급한 키인지, {prefix}_MODEL이 맞는지 확인하세요."
        return False, f"모델 호출 실패({type(exc).__name__}{f', HTTP {status}' if status else ''})."


def db_hint(url: str, exc) -> str:
    """연결 실패 원인 안내. 비밀번호는 출력하지 않는다."""
    from urllib.parse import urlsplit

    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    text = str(exc).lower()
    if host == "postgres" or "translate host name" in text:
        return ("주소의 호스트가 잘못 읽혔습니다. 로컬 Docker DB는 127.0.0.1이고, 비밀번호에 @ / : # 같은 문자가 있으면 "
                "DATABASE_URL에서 URL 인코딩해야 합니다(docs/rag-local-demo.md).")
    if "password authentication failed" in text:
        return "비밀번호가 맞지 않습니다. .env의 POSTGRES_PASSWORD와 DATABASE_URL의 비밀번호를 확인하세요."
    if "connection refused" in text or "could not connect" in text:
        return "DB가 꺼져 있습니다. docker compose up -d --wait db 로 켜세요."
    if "does not exist" in text:
        return "DB 이름이 없습니다. DATABASE_URL 끝의 DB 이름(hansungrules)을 확인하세요."
    return f"({type(exc).__name__}) DATABASE_URL과 DB 상태를 확인하세요."


def _quiet_tokenizer_warnings() -> None:
    """긴 본문 길이를 셀 때 나오는 토크나이저 경고를 끈다. 청크 길이는 verify_chunks가 따로 검사한다."""
    try:
        from transformers.utils import logging as transformers_logging

        transformers_logging.set_verbosity_error()
    except ImportError:
        pass


def _commit() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="공식 규정 RAG 로컬 질문 도구 (#76)")
    parser.add_argument("-q", "--question", help="한 번만 질문하고 끝낸다")
    parser.add_argument("--script", help="한 줄에 질문 하나인 대본 파일을 차례로 질문한다(대화 이력 유지)")
    parser.add_argument("--language", choices=("ko", "en"), default="ko")
    parser.add_argument("--private", action="store_true", help="비공개 규정도 검색한다")
    parser.add_argument("--index", action="store_true", help="질문 전에 규정을 색인한다(바뀐 규정만 다시 임베딩)")
    parser.add_argument("--snapshot", help="색인할 수집 스냅샷. 없으면 학칙 발췌본(표본)")
    parser.add_argument("--check-embeddings", action="store_true", help="임베딩 모델 길이·차원·한국어 사전검증")
    parser.add_argument("--log", help="질문·답변 기록을 JSONL로 덧붙일 파일")
    parser.add_argument("--ping", action="store_true", help="키·모델 연결만 확인하고 끝낸다")
    parser.add_argument("--no-ping", action="store_true", help="시작할 때 연결 확인 호출을 하지 않는다")
    parser.add_argument("--env-file", default=str(ROOT / ".env"), help="읽을 .env 파일(기본: 저장소 최상위)")
    parser.add_argument("--debug", action="store_true",
                        help="모델 출력 해석 실패 때 Groq가 돌려준 모델 원출력 앞부분을 화면에 보인다(로그에는 남기지 않음)")
    parser.add_argument("--rebuild", action="store_true",
                        help="RAG 색인(hs_reg_*)을 비우고 다시 색인한다. 웹 문서 테이블은 건드리지 않는다")
    args = parser.parse_args(argv)

    from hsrule.rag_config import RagConfigError, RagSettings, create_llm

    loaded = load_env_file(args.env_file)
    if loaded:
        print(f".env에서 읽은 설정: {', '.join(sorted(loaded))}")
    try:
        settings = RagSettings.from_env()
    except RagConfigError as exc:
        print(f"모델 설정 오류: {exc}", file=sys.stderr)
        return 2
    llm = create_llm(settings)
    if args.ping or not args.no_ping:
        ok, message = ping(llm, settings.provider)
        print(f"{settings.provider}/{settings.model}: {message}")
        if args.ping or not ok:
            return 0 if ok else 3

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        print("DATABASE_URL이 없습니다. 일회용 PostgreSQL(pgvector) 주소를 지정하세요. 운영 DB는 쓰지 마세요.",
              file=sys.stderr)
        return 2

    from hsrule.adapter import create_regulation_adapter
    from hsrule.embeddings import LocalEmbeddings
    from hsrule.official_indexer import index_regulation, validate_embeddings
    from hsrule.official_repository import OfficialRepository
    import psycopg2

    from hsrule.official_repository import IndexConsistencyError

    _quiet_tokenizer_warnings()
    embeddings = LocalEmbeddings()
    preflight = None
    if args.check_embeddings or args.index or args.rebuild:
        preflight = validate_embeddings(embeddings)
        print("임베딩 사전검증:", json.dumps(preflight, ensure_ascii=False))
    repository = OfficialRepository(url)
    try:
        repository.initialize()
    except psycopg2.OperationalError as exc:
        print("DB에 연결하지 못했습니다. " + db_hint(url, exc), file=sys.stderr)
        return 4
    corpus = "스냅샷 " + args.snapshot if args.snapshot else "학칙 발췌본(표본, 실제 전체 규정 아님)"
    if args.rebuild:
        repository.rebuild()
        print("RAG 색인을 비웠습니다(hs_reg_*). 다시 색인합니다.")
    if args.index or args.rebuild:
        from hsrule.official_chunking import title_catalog

        regulations = load_regulations(args.snapshot)
        catalog = title_catalog(regulations)  # 다른 규정을 가리키는 참조의 대상 ID(#57)
        for regulation in regulations:
            try:
                result = index_regulation(regulation, repository, embeddings, catalog=catalog)
            except IndexConsistencyError as exc:
                print(f"색인 설정 불일치: {exc}\n이 DB에 다른 모델·설정으로 만든 색인이 있습니다. "
                      "일회용 DB라면 --rebuild로 다시 만드세요.", file=sys.stderr)
                return 5
            print(f"색인 {regulation.get('regulation_id')} {regulation.get('title', '')}: {result['status']}")
    answerer = create_regulation_adapter(repository, embeddings=embeddings, settings=settings, llm=llm)
    revisions = sorted(row["revision_id"] for row in repository.list_revisions() if row["is_current"])
    meta = {"path": "RegulationAdapter", "provider": settings.provider, "model": settings.model,
            "temperature": settings.temperature, "embedding_model": embeddings.model_name, "corpus": corpus,
            "revisions": revisions[:20], "revision_count": len(revisions), "config": answerer.describe(),
            "preflight": preflight, "commit": _commit()}
    print(f"모델 {settings.provider}/{settings.model} · 임베딩 {embeddings.model_name} · 데이터 {corpus} "
          f"(현재 개정 {len(revisions)}개) · 경로 RegulationAdapter(웹 API와 같은 어댑터)")
    if args.question or args.script:
        questions = [args.question] if args.question else read_script(args.script)
        run_session(answerer, questions, sys.stdout, language=args.language, include_private=args.private,
                    log=args.log, meta=meta, debug=args.debug, echo=bool(args.script))
        return 0
    print("질문을 입력하세요. /new 새 대화, /en·/ko 언어, /private 비공개 포함, /quit 종료")

    def prompts():
        while True:
            try:
                yield input("질문> ")
            except EOFError:
                return

    run_session(answerer, prompts(), sys.stdout, language=args.language, include_private=args.private,
                log=args.log, meta=meta, debug=args.debug)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

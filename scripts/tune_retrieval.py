"""검색 설정 비교 실험 (#77). 모델 호출 없이 검색만 돌리므로 무료 한도를 쓰지 않는다.

    python scripts/tune_retrieval.py --embeddings real --split tune                      # 기준선 + 한 요인씩 바꾼 비교
    python scripts/tune_retrieval.py --embeddings real --split holdout --only baseline,addenda_on   # 최종 판정
    python scripts/tune_retrieval.py --embeddings real --snapshot latest.json --chunking 128:16,192:24
    python scripts/tune_retrieval.py --embeddings real --models paraphrase-multilingual-MiniLM-L12-v2,intfloat/multilingual-e5-small

설계: 기준선(k=6·후보 20·가중치 3/1/1·벡터 단독 cosine 0.25·부칙 연결 꺼짐·청크 128/16)에서 **한 번에 한 요인만**
바꾼 설정을 같은 데이터·평가셋으로 잰다(one-factor-at-a-time). 청킹이나 임베딩 모델이 바뀌면 일회용 DB의 색인을
다시 만든다(서로 다른 모델 벡터를 섞지 않는다). 판정은 docs/rag-tuning.md의 통과 기준(튜닝 전 확정)을 따른다.

주의: 실행할 때마다 RAG 색인(hs_reg_*)을 비우고 다시 만든다. 일회용 DB에서만 실행한다.
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.run_rag_eval import (DEFAULT_REGULATION, KS, case_rank, case_targets, hit_key,  # noqa: E402
                                  load_env_file, percentile, retrieval_metrics)
from hsrule.official_indexer import IndexingError, embedding_version, validate_embeddings  # noqa: E402

BASELINE = {"k": 6, "candidates": 20, "weights": {"article": 3.0, "keyword": 1.0, "vector": 1.0},
            "min_cosine": 0.25, "expand_addenda": False, "expand_references": True}
# 한 요인씩 바꾼 비교 설정. 이름은 결과표에 그대로 쓴다.
VARIANTS = {
    "baseline": {},
    "k_4": {"k": 4}, "k_8": {"k": 8},
    "candidates_10": {"candidates": 10}, "candidates_40": {"candidates": 40},
    "weights_vector_2": {"weights": {"article": 3.0, "keyword": 1.0, "vector": 2.0}},
    "weights_keyword_2": {"weights": {"article": 3.0, "keyword": 2.0, "vector": 1.0}},
    "weights_article_1": {"weights": {"article": 1.0, "keyword": 1.0, "vector": 1.0}},
    "min_cosine_0.20": {"min_cosine": 0.20}, "min_cosine_0.30": {"min_cosine": 0.30},
    "min_cosine_0.35": {"min_cosine": 0.35},
    "addenda_on": {"expand_addenda": True},
    "references_off": {"expand_references": False},
}
QUERY_EXPANSIONS = {
    "expand_early_graduation": (r"\b(?:graduate\s+early|early\s+graduation)\b", "조기졸업"),
    "expand_grade_scale": (r"(?:평점.*(?:몇\s*점|성적|등급)|(?:몇\s*점|성적|등급).*평점)", "성적분류 성적등급"),
    "expand_admission_capacity": (r"입학\s*정원", "학부 학과 모집단위"),
}
DEFAULT_CHUNKING = (128, 16)


# ---- 판정(docs/rag-tuning.md "통과 기준"과 같은 규칙) ----
CRITERIA = {
    "recall_at_5_drop": 0.0,          # holdout Recall@5가 기준선보다 낮아지면 안 된다
    "min_gain": 0.01,                 # MRR 또는 Recall@1 중 하나가 이만큼 이상 올라야 개선이다
    "false_match_rise": 0.0,          # 근거 없음 사례의 잘못된 매칭 비율이 오르면 안 된다
    "latency_p95_ratio": 1.5,         # 검색 지연 p95가 기준선의 1.5배를 넘으면 안 된다
    "latency_p95_cap_seconds": 0.5,   # …또는 0.5초를 넘으면 안 된다(둘 중 큰 쪽이 상한)
}


def judge(baseline: dict, candidate: dict, criteria: dict = CRITERIA) -> dict:
    """후보 설정을 기준선과 비교해 판정한다. 반환: {verdict: improved|no_change|regressed, reasons: [...]}"""
    reasons, regressed = [], False
    b, c = baseline["metrics"], candidate["metrics"]
    if c["recall"]["@5"] is None or b["recall"]["@5"] is None:
        return {"verdict": "not_measured", "reasons": ["정답이 있는 사례가 없음"]}
    if c["recall"]["@5"] < b["recall"]["@5"] - criteria["recall_at_5_drop"] - 1e-9:
        regressed = True
        reasons.append(f"Recall@5 {b['recall']['@5']:.3f}→{c['recall']['@5']:.3f}")
    if b["false_match_rate"] is not None and c["false_match_rate"] is not None and \
            c["false_match_rate"] > b["false_match_rate"] + criteria["false_match_rise"] + 1e-9:
        regressed = True
        reasons.append(f"근거 없음 잘못된 매칭 {b['false_match_rate']:.3f}→{c['false_match_rate']:.3f}")
    if c["deleted_regressions"]:
        regressed = True
        reasons.append(f"삭제 조항이 검색됨: {', '.join(c['deleted_regressions'])}")
    cap = max(criteria["latency_p95_cap_seconds"], (b["latency"]["p95"] or 0) * criteria["latency_p95_ratio"])
    if (c["latency"]["p95"] or 0) > cap:
        regressed = True
        reasons.append(f"검색 지연 p95 {c['latency']['p95']:.3f}s > 상한 {cap:.3f}s")
    gain = max(c["mrr"] - b["mrr"], c["recall"]["@1"] - b["recall"]["@1"])
    if regressed:
        return {"verdict": "regressed", "reasons": reasons}
    if gain >= criteria["min_gain"]:
        return {"verdict": "improved", "reasons": [f"MRR {b['mrr']:.3f}→{c['mrr']:.3f}, "
                                                   f"R@1 {b['recall']['@1']:.3f}→{c['recall']['@1']:.3f}"]}
    return {"verdict": "no_change", "reasons": [f"MRR·R@1 변화 {gain:+.3f} < {criteria['min_gain']}"]}


def search_query(case: dict) -> str | None:
    """검색에 쓸 질의. 후속 질문은 이력 없이는 의미가 없으므로 사례에 적힌 재작성 질의(search_query)만 쓴다."""
    if case.get("history"):
        return case.get("search_query")
    return case["question"]


def measure(retriever, cases, *, query_expansion: tuple[str, str] | None = None) -> dict:
    """검색 지표: Recall@1/3/5·MRR(정답 있는 사례), 근거 없음의 잘못된 매칭·누락, 삭제 조항, 지연."""
    rows, misses, false_matches, unanswerable, deleted, latencies, skipped = [], [], 0, 0, [], [], []
    expanded = []
    for case in cases:
        query = search_query(case)
        if not query:
            skipped.append({"id": case["id"], "reason": "후속 질문에 search_query가 없음"})
            continue
        started = time.perf_counter()
        if query_expansion and re.search(query_expansion[0], query, re.I):
            query = f"{query} {query_expansion[1]}"
            expanded.append(case["id"])
        hits = retriever.search(query)
        latencies.append(time.perf_counter() - started)
        targets = case_targets(case)
        ids = [hit_key(targets, hit["regulation_id"], hit["article_id"]) for hit in hits]
        if targets["absent"] and set(ids) & set(targets["absent"]):
            deleted.append(case["id"])
        expected = targets["expected"] or None
        if expected:
            rank = case_rank(ids, expected, targets["required"])
            rows.append({"id": case["id"], "type": case["type"], "split": case.get("split"), "rank": rank})
            if not rank or rank > max(KS):
                misses.append({"id": case["id"], "type": case["type"], "top": ids[:3]})
        elif case.get("expected_found") is False:
            unanswerable += 1
            if hits:  # 근거가 없어야 하는 질문에 검색 후보가 남으면 모델이 근거 있다고 답할 위험이 있다
                false_matches += 1
    metrics = retrieval_metrics(rows)
    return {"cases": metrics["cases"], "recall": metrics["recall"] or {f"@{k}": None for k in KS},
            "mrr": metrics["mrr"], "by_type": {t: retrieval_metrics([r for r in rows if r["type"] == t])
                                              for t in sorted({r["type"] for r in rows})},
            "false_match_rate": (false_matches / unanswerable) if unanswerable else None,
            "unanswerable_cases": unanswerable, "deleted_regressions": deleted, "misses": misses,
            "skipped": skipped, "expanded_cases": expanded, "per_case": rows,
            "latency": {"p50": percentile(latencies, .5), "p95": percentile(latencies, .95),
                        "mean": statistics.fmean(latencies) if latencies else None}}


def build_index(repository, regulations, embeddings, chunking) -> dict:
    from hsrule.official_chunking import title_catalog
    from hsrule.official_indexer import index_regulation

    repository.initialize()
    repository.rebuild()
    started, failed = time.perf_counter(), []
    catalog = title_catalog(regulations)
    for regulation in regulations:
        try:
            index_regulation(regulation, repository, embeddings, max_tokens=chunking[0],
                             overlap_tokens=chunking[1], catalog=catalog)
        except Exception as exc:  # 한 규정의 실패가 실험 전체를 막지 않는다. 실패 수는 결과에 남는다.
            failed.append({"regulation_id": regulation.get("regulation_id"), "error": type(exc).__name__})
    with repository.cursor() as cursor:
        cursor.execute("SELECT count(*) AS n FROM hs_reg_chunks WHERE searchable")
        chunks = cursor.fetchone()["n"]
    return {"seconds": round(time.perf_counter() - started, 2), "searchable_chunks": chunks, "failed": failed}


def run(args) -> dict:
    from hsrule.official_repository import OfficialRepository
    from hsrule.official_retrieval import HybridRetriever

    regulations = load_regulations(args.snapshot, args.corpus)
    cases = [json.loads(line) for line in Path(args.eval).read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.split != "all":
        cases = [case for case in cases if case.get("split") == args.split]
    if args.language != "all":
        cases = [case for case in cases if case.get("language", "ko") == args.language]
    variants = VARIANTS | {name: {"query_expansion": expansion} for name, expansion in QUERY_EXPANSIONS.items()}
    names = [name for name in variants if name in args.only.split(",")] if args.only else list(VARIANTS)
    if not names:
        raise IndexingError("선택한 검색 실험이 없습니다.")
    chunkings = [tuple(int(x) for x in item.split(":")) for item in args.chunking.split(",")]
    models = args.models.split(",") if args.models else [None]
    repository = OfficialRepository(args.database_url)
    corpus_text = "".join(r["text"] for r in regulations)
    experiments = []
    for model_name in models:
        embeddings = make_embeddings(args.embeddings, model_name, corpus_text)
        if args.embeddings == "real":
            validate_embeddings(embeddings, max(size for size, _ in chunkings))
        for chunking in chunkings:
            index = build_index(repository, regulations, embeddings, chunking)
            if index["failed"]:
                raise IndexingError(f"{embeddings.model_name} {chunking}: {len(index['failed'])}개 규정의 색인에 실패했습니다.")
            group = f"{embeddings.model_name}·{chunking[0]}/{chunking[1]}"
            for name in names if (model_name, chunking) == (models[0], chunkings[0]) else ["baseline"]:
                config = {**BASELINE, **variants[name]}
                retriever = HybridRetriever(repository, embeddings, **{key: config[key] for key in (
                    "k", "candidates", "weights", "min_cosine", "expand_addenda", "expand_references")})
                metrics = measure(retriever, cases, query_expansion=config.get("query_expansion"))
                label = name if (model_name, chunking) == (models[0], chunkings[0]) else f"{group}"
                experiments.append({"name": label, "group": group, "config": config,
                                    "chunking": {"max_tokens": chunking[0], "overlap_tokens": chunking[1]},
                                    "embedding_model": embeddings.model_name, "embedding_version": embedding_version(embeddings),
                                    "index": index, "metrics": metrics})
    baseline = experiments[0]
    for experiment in experiments[1:]:
        experiment["judgement"] = judge(baseline, experiment)
    baseline["judgement"] = {"verdict": "baseline", "reasons": []}
    return {
        "kind": "retrieval_tuning", "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "claim": ("대역 임베딩 결과는 파이프라인 점검이며 튜닝 판정에 쓰지 않는다." if args.embeddings == "standin"
                  else "실제 임베딩 검색 결과(모델 답변 없음)."),
        "versions": {"git_commit": git_commit(), "eval_split": args.split, "eval_language": args.language,
                     "eval_set_sha256": hashlib.sha256(Path(args.eval).read_bytes()).hexdigest(),
                     "eval_cases": len(cases), "corpus_sha256": hashlib.sha256(corpus_text.encode()).hexdigest(),
                     "corpus_revisions": len(regulations), "corpus": args.snapshot or "학칙 발췌본(표본)",
                     "embeddings": args.embeddings, "criteria": CRITERIA},
        "experiments": experiments,
    }


def make_embeddings(kind: str, model_name: str | None, corpus_text: str):
    if kind == "standin":
        from tests.fakes import FakeEmbeddings

        return FakeEmbeddings(corpus_text)
    from hsrule.embeddings import DEFAULT_MODEL, LocalEmbeddings

    return LocalEmbeddings(model_name or DEFAULT_MODEL)


def load_regulations(snapshot: str | None, corpus: str) -> list[dict]:
    if snapshot:
        payload = json.loads(Path(snapshot).read_text(encoding="utf-8"))
        return [r for r in payload["regulations"] if r.get("text") and not r.get("abolished")]
    return [dict(DEFAULT_REGULATION, text=Path(corpus).read_text(encoding="utf-8"))]


def git_commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
    except Exception:
        return None


def to_markdown(result: dict) -> str:
    """결과표. 수치는 실행기가 계산한 값만 쓴다."""
    def fmt(value):
        return "-" if value is None else f"{value:.3f}"

    versions = result["versions"]
    lines = [f"# 검색 설정 비교 ({result['run_at']})", "",
             f"- 커밋 `{versions['git_commit']}` · 평가셋 {versions['eval_cases']}건({versions['eval_split']}, "
             f"{versions['eval_language']}) sha256 `{versions['eval_set_sha256'][:12]}` · 데이터 {versions['corpus']} "
             f"({versions['corpus_revisions']}개 개정) · 임베딩 {versions['embeddings']}",
             f"- {result['claim']}", "",
             "| 실험 | 바꾼 설정 | 임베딩·청크 | Recall@1/3/5 | MRR | 근거 없음 잘못된 매칭 | 삭제 회귀 | 지연 p95(s) | 판정 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for item in result["experiments"]:
        m = item["metrics"]
        changed = VARIANTS.get(item["name"], {"group": item["group"]})
        if item["name"] in QUERY_EXPANSIONS:
            changed = {"query_expansion": QUERY_EXPANSIONS[item["name"]], "expanded_cases": len(m["expanded_cases"])}
        recall = "/".join(fmt(m["recall"][f"@{k}"]) for k in KS)
        verdict = item["judgement"]["verdict"]
        reasons = "; ".join(item["judgement"]["reasons"])
        lines.append(f"| {item['name']} | `{json.dumps(changed, ensure_ascii=False)}` | {item['group']} | {recall} | "
                     f"{fmt(m['mrr'])} | {fmt(m['false_match_rate'])} | {len(m['deleted_regressions'])} | "
                     f"{fmt(m['latency']['p95'])} | {verdict}{f' ({reasons})' if reasons else ''} |")
    misses = result["experiments"][0]["metrics"]["misses"]
    if misses:
        lines += ["", "기준선에서 정답이 5위 안에 없던 사례: " +
                  ", ".join(f"{m['id']}({m['type']}, 상위 {m['top']})" for m in misses)]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="검색 설정 비교 실험 (#77)")
    parser.add_argument("--embeddings", choices=("standin", "real"), default="real")
    parser.add_argument("--models", help="비교할 임베딩 모델(쉼표 구분, 384차원). 기본은 MiniLM 하나")
    parser.add_argument("--chunking", default=f"{DEFAULT_CHUNKING[0]}:{DEFAULT_CHUNKING[1]}",
                        help="청크 토큰:겹침 목록(쉼표 구분). 바꿀 때마다 색인을 다시 만든다")
    parser.add_argument("--only", help="실행할 설정 이름(쉼표 구분). 질의 확장 실험은 이 옵션으로 선택")
    parser.add_argument("--snapshot")
    parser.add_argument("--corpus", default=str(ROOT / "tests/fixtures/hansung_rules_excerpt.txt"))
    parser.add_argument("--eval", default=str(ROOT / "eval/regulation_eval.jsonl"))
    parser.add_argument("--split", choices=("all", "tune", "holdout"), default="tune")
    parser.add_argument("--language", choices=("all", "ko", "en"), default="all")
    parser.add_argument("--out", default=str(ROOT / "eval/results"))
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    args = parser.parse_args(argv)
    load_env_file(args.env_file)
    args.database_url = os.environ.get("DATABASE_URL", "").strip()
    if not args.database_url:
        print("DATABASE_URL(일회용 PostgreSQL)이 필요합니다. 실험은 색인을 비우고 다시 만듭니다.", file=sys.stderr)
        return 2
    try:
        result = run(args)
    except IndexingError as error:
        print(f"검색 실험을 중단했습니다. {error}", file=sys.stderr)
        return 2
    Path(args.out).mkdir(parents=True, exist_ok=True)
    stem = Path(args.out) / f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-tune-{args.split}"
    stem.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    stem.with_suffix(".md").write_text(to_markdown(result), encoding="utf-8")
    print(to_markdown(result))
    print("저장:", stem.with_suffix(".json"), stem.with_suffix(".md"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

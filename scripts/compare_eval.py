"""두 평가 결과(run_rag_eval.py real)의 전후 비교 (#78).

    python scripts/compare_eval.py eval/results/<전>.json eval/results/<후>.json [--out 비교.md]

같은 데이터·평가셋·모델·검색 설정에서 프롬프트(또는 체인)만 바꾼 두 결과를 비교한다. 조건이 다르면
경고를 맨 위에 적고 판정하지 않는다. 판정 규칙은 docs/rag-tuning.md "통과 기준"의 답변(#78) 항목과 같다.
수치는 두 결과 파일에서 읽은 값만 쓴다.
"""
import argparse
import json
import sys
from pathlib import Path

SAME = ("corpus_sha256", "eval_set_sha256", "eval_split", "embedding_model", "llm_provider", "llm_model")
# (이름, 결과 경로, 높을수록 좋은가)
METRICS = (
    ("인용 일치율", ("citation_match_rate",), True),
    ("올바른 거절률", ("correct_refusal_rate",), True),
    ("무근거 답변률", ("unsupported_answer_rate",), False),
    ("수치·조항 근거 통과율", ("grounding", "verified_rate"), True),
    ("주장 지지율(심사)", ("faithfulness", "claim_support_rate"), True),
    ("예외 누락 사례 비율(심사)", ("faithfulness", "cases_with_omitted_exceptions"), False),
    ("되묻기: 필요할 때", ("clarification", "asked_when_needed"), True),
    ("되묻기: 불필요", ("clarification", "unnecessary_rate"), False),
    ("언어 일관성", ("language_consistency_rate",), True),
    ("답변 지연 p95(s)", ("latency_seconds", "p95"), False),
    ("질문당 호출 수", ("usage", "calls_per_case"), False),
    ("오류 사례 수", ("errors",), False),
)
TOLERANCE = 1e-9


def dig(value, path):
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def judge(before: dict, after: dict) -> dict:
    """#78 통과 기준. 반환: {verdict: pass|fail|not_comparable, reasons}"""
    a, b = before["answers"]["summary"], after["answers"]["summary"]
    reasons = []

    def worse(path, higher_is_better):
        old, new = dig(a, path), dig(b, path)
        if old is None or new is None:
            return False
        return new < old - TOLERANCE if higher_is_better else new > old + TOLERANCE

    for name, path, higher in METRICS:
        if path[0] not in {"latency_seconds", "usage"} and worse(path, higher):
            reasons.append(f"{name} 악화 {dig(a, path)} → {dig(b, path)}")
    judgments = [
        {case["id"]: case["faithfulness"] for case in result["answers"]["cases"]
         if case.get("faithfulness") is not None}
        for result in (before, after)
    ]
    if judgments[0].keys() != judgments[1].keys() or any(
        not result.get("claims") or result.get("error") for batch in judgments for result in batch.values()
    ):
        reasons.append("같은 문항의 의미 심사 결과가 필요합니다.")
    old_p95, new_p95 = dig(a, ("latency_seconds", "p95")), dig(b, ("latency_seconds", "p95"))
    if old_p95 and new_p95 and new_p95 > old_p95 * 1.5:
        reasons.append(f"답변 지연 p95 {old_p95} → {new_p95}(1.5배 초과)")
    calls = dig(b, ("usage", "calls_per_case"))
    if calls is not None and calls > 1.5:
        reasons.append(f"질문당 호출 수 {calls} > 1.5")
    if not after.get("regressions", {}).get("all_passed", False):
        reasons.append("회귀 점검(regressions) 실패")
    return {"verdict": "fail" if reasons else "pass", "reasons": reasons}


def case_changes(before: dict, after: dict) -> list[str]:
    old = {row["id"]: row for row in before["answers"]["cases"]}
    lines = []
    for row in after["answers"]["cases"]:
        prev = old.get(row["id"])
        if not prev:
            continue
        changes = []
        for key, label in (("found", "근거"), ("citation_match", "인용 일치"), ("clarification_asked", "되묻기"),
                           ("grounding_verified", "수치·조항"), ("language_ok", "언어")):
            if prev.get(key) != row.get(key):
                changes.append(f"{label} {prev.get(key)}→{row.get(key)}")
        if (prev.get("error") is None) != (row.get("error") is None):
            changes.append(f"오류 {prev.get('error')}→{row.get('error')}")
        if changes:
            lines.append(f"- `{row['id']}`({row['type']}): " + ", ".join(changes) + f" · 인용 {row['cited']}")
    return lines


def compare(before: dict, after: dict) -> str:
    vb, va = before["versions"], after["versions"]
    differs = [key for key in SAME if vb.get(key) != va.get(key)]
    lines = ["# 답변 평가 전후 비교", "",
             f"- 전: 프롬프트 `{vb.get('prompt_version')}` · 커밋 `{vb.get('git_commit')}` · {before.get('run_at')}",
             f"- 후: 프롬프트 `{va.get('prompt_version')}` · 커밋 `{va.get('git_commit')}` · {after.get('run_at')}",
             f"- 공통: 모델 {va.get('llm_provider')}/{va.get('llm_model')} · 임베딩 {va.get('embedding_model')} · "
             f"평가셋 {va.get('eval_cases')}건({va.get('eval_split')})"]
    if not before.get("answers") or not after.get("answers"):
        return "\n".join(lines + ["", "답변 평가가 없는 결과입니다(standin 또는 중단). 비교하지 않습니다."]) + "\n"
    if differs:
        lines += ["", f"**경고: 비교 조건이 다릅니다({', '.join(differs)}). 판정하지 않습니다.**"]
    lines += ["", "| 지표 | 전 | 후 | 변화 |", "|---|---|---|---|"]
    for name, path, higher in METRICS:
        old, new = dig(before["answers"]["summary"], path), dig(after["answers"]["summary"], path)
        delta = "-" if old is None or new is None else f"{new - old:+.3f}"
        fmt = lambda v: "-" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))
        lines.append(f"| {name} | {fmt(old)} | {fmt(new)} | {delta} |")
    if not differs:
        result = judge(before, after)
        lines += ["", f"**판정: {result['verdict']}**" + (" — " + "; ".join(result["reasons"]) if result["reasons"] else "")]
    changes = case_changes(before, after)
    lines += ["", "## 사례별 변화", ""] + (changes or ["- 없음"])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="두 평가 결과의 전후 비교 (#78)")
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    before, after = (json.loads(Path(path).read_text(encoding="utf-8")) for path in (args.before, args.after))
    report = compare(before, after)
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

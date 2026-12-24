"""Run the benchmark questions and record what was retrieved, generated and unsupported.

    python -m evaluation.run_evaluation                    full run, needs GEMINI_API_KEY
    python -m evaluation.run_evaluation --retrieval-only   no key needed, makes no API calls

The checks are automatic and narrow (see README). `human_verdict` is left empty for a reviewer,
and no overall accuracy score is calculated.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from src.config import load_settings
from src.data_loader import load_dataset
from src.pipeline import answer_question
from src.response import to_markdown

HERE = Path(__file__).parent


def load_benchmark() -> list[dict]:
    return json.loads((HERE / "benchmark.json").read_text(encoding="utf-8"))


def evaluate_case(case: dict, ds, settings) -> dict:
    # The earlier turn is needed only for its scope, so it runs without calling Gemini.
    previous = answer_question(case["follows"], ds, replace(settings, api_key="")) if case.get("follows") else None
    outcome = answer_question(case["question"], ds, settings, previous)
    retrieved = [e.id for e in outcome.context.evidence]
    expected = case["expected_evidence"]
    result = {
        "id": case["id"], "question": case["question"], "follows": case.get("follows"), "mode": outcome.mode, "model": outcome.model,
        "retrieved_evidence": retrieved,
        "missing_evidence": [i for i in expected if i not in retrieved],
        "wrongly_retrieved": [i for i in case.get("forbidden_evidence", []) if i in retrieved],
        "expected_evidence_found": f"{sum(i in retrieved for i in expected)}/{len(expected)}",
        "unavailable_sources": outcome.context.unavailable,
        "retrieval_latency_s": round(outcome.retrieval_s, 3),
        "error": outcome.error, "response": None, "total_latency_s": None,
        "evidence_check_passed": None, "unsupported_or_incorrect": None, "missing_claims": None,
        "human_verdict": "", "human_notes": "",
    }
    if outcome.mode == "gemini":
        response = to_markdown(outcome.analysis)
        result.update(
            response=response, total_latency_s=round(outcome.total_s, 2),
            evidence_check_passed=outcome.validation.passed,
            unsupported_or_incorrect=outcome.validation.problems(),
            missing_claims=[label for label, pattern in case["required_facts"].items()
                            if not re.search(pattern, response, re.I)])
    return result


def write_report(results: list[dict], model: str | None, path: Path) -> None:
    lines = ["# Evaluation results", "", f"Run: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC  ",
             f"Requested model: {model or 'none (retrieval only, no answers were generated)'}", "",
             "Automatic checks only. This is not an accuracy score.", "",
             "| ID | Question | Expected evidence found | Evidence check | Missing claims | Model | Latency |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        if r["mode"] == "gemini":
            check = "no issues" if r["evidence_check_passed"] else f"{len(r['unsupported_or_incorrect'])} to review"
            claims, latency = ", ".join(r["missing_claims"]) or "none", f"{r['total_latency_s']:.1f} s"
        else:
            check = claims = "error" if r["error"] else "not run"
            latency = f"{r['retrieval_latency_s']:.3f} s (retrieval)"
        lines.append(f"| {r['id']} | {r['question']} | {r['expected_evidence_found']} | {check} | {claims} | {r['model'] or 'none'} | {latency} |")
    for r in results:
        lines += ["", f"## {r['id']}: {r['question']}", ""]
        if r["follows"]:
            lines.append(f"Asked as a follow-up to: {r['follows']}\n")
        lines.append(f"**Retrieved:** {', '.join(r['retrieved_evidence']) or 'nothing'}")
        for label, key in (("Expected but not retrieved", "missing_evidence"), ("Should not have been retrieved", "wrongly_retrieved"),
                           ("Unavailable sources", "unavailable_sources"), ("To verify", "unsupported_or_incorrect")):
            if r[key]:
                lines.append(f"\n**{label}:** {'; '.join(r[key])}")
        if r["error"]:
            lines.append(f"\n**Error:** {r['error']}")
        if r["response"]:
            lines += ["", re.sub(r"^### ", "#### ", r["response"], flags=re.M), "", "**Human verdict:** _to be completed_"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--retrieval-only", action="store_true", help="check retrieval without calling Gemini")
    parser.add_argument("--delay", type=float, default=0, help="seconds between Gemini calls, for low rate limits")
    parser.add_argument("--only", nargs="*", help="run only these ids, e.g. Q01 Q09")
    args = parser.parse_args()

    settings = load_settings()
    if args.retrieval_only:
        settings = replace(settings, api_key="")
    elif not settings.api_key:
        print("GEMINI_API_KEY is not set. Set it, or use --retrieval-only.", file=sys.stderr)
        return 2
    ds = load_dataset(settings.data_dir)
    cases = [c for c in load_benchmark() if not args.only or c["id"] in args.only]
    results = []
    for number, case in enumerate(cases):
        if number and settings.api_key:
            time.sleep(args.delay)
        result = evaluate_case(case, ds, settings)
        results.append(result)
        print(f"{result['id']}  evidence {result['expected_evidence_found']}  {result['mode']}"
              + (f"  {result['model']}  {result['total_latency_s']} s" if result["total_latency_s"] else "")
              + (f"  ERROR: {result['error']}" if result["error"] else ""))

    out = HERE / "results"
    out.mkdir(exist_ok=True)
    stem = "retrieval_only" if args.retrieval_only else f"run_{datetime.now():%Y%m%d_%H%M%S}_{settings.model}"
    model = None if args.retrieval_only else settings.model
    (out / f"{stem}.json").write_text(json.dumps({"model": model, "results": results}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    write_report(results, model, out / f"{stem}.md")
    print(f"Wrote {out / stem}.json and .md")
    failed = any(r["missing_evidence"] or r["wrongly_retrieved"] or r["error"] for r in results)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

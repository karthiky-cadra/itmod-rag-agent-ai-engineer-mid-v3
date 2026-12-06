"""Evaluation harness: runs eval/cases.json against the agent (in-process, or a running service
with --url) and scores routing, status, content and citations per case.

    python eval/run_eval.py                       # in-process, writes eval/results.json + RESULTS.md
    python eval/run_eval.py --url http://localhost:8000
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def check(case: dict, r: dict) -> dict:
    cites = " | ".join(r["citations"])
    checks = {
        "intent": r["intent"] == case["intent"],
        "status": r["status"] == case["status"],
        "content": all(s in r["answer"] for s in case.get("must_include", []))
        and not any(s in r["answer"] for s in case.get("must_not_include", [])),
        "citations": all(s in cites for s in case.get("citations_include", []))
        and not any(s in cites for s in case.get("citations_exclude", []))
        and (r["status"] != "OK" or bool(r["citations"])),
    }
    return {"id": case["id"], "pass": all(checks.values()), **checks,
            "got": {"intent": r["intent"], "status": r["status"], "citations": r["citations"],
                    "confidence": r["confidence"]}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url")
    args = ap.parse_args()
    cases = json.loads((ROOT / "eval" / "cases.json").read_text())
    if args.url:
        import httpx

        def ask(q: str) -> dict:
            return httpx.post(f"{args.url}/ask", json={"question": q}, timeout=30).json()
        mode = f"service {args.url}"
    else:
        from src.agent import Agent

        def ask(q: str) -> dict:  # fresh agent per case: actions must not leak between cases
            agent = Agent(ROOT / "data")
            return agent.ask(q)[0].model_dump()
        mode = f"in-process ({Agent(ROOT / 'data').llm.name})"

    rows, latencies = [], []
    for case in cases:
        t0 = time.perf_counter()
        resp = ask(case["question"])
        latencies.append((time.perf_counter() - t0) * 1000)
        rows.append(check(case, resp))
    n = len(rows)
    summary = {"mode": mode, "cases": n,
               "passed": sum(r["pass"] for r in rows),
               **{f"{k}_accuracy": round(sum(r[k] for r in rows) / n, 3)
                  for k in ("intent", "status", "content", "citations")},
               "misroutes": [r["id"] for r in rows if not r["intent"]],
               "latency_ms_p50": round(statistics.median(latencies), 1),
               "latency_ms_max": round(max(latencies), 1)}
    out = {"summary": summary, "results": rows}
    if not args.url:
        (ROOT / "eval" / "results.json").write_text(json.dumps(out, indent=2) + "\n")
        lines = ["# Eval results", "", f"Mode: {mode}. {summary['passed']}/{n} cases pass.", "",
                 "| metric | value |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in summary.items() if k not in ("mode", "cases")]
        lines += ["", "| case | intent | status | content | citations | got status |",
                  "|---|---|---|---|---|---|"]
        lines += [f"| {r['id']} | {'ok' if r['intent'] else 'FAIL'} | "
                  f"{'ok' if r['status'] else 'FAIL'} | {'ok' if r['content'] else 'FAIL'} | "
                  f"{'ok' if r['citations'] else 'FAIL'} | {r['got']['status']} |" for r in rows]
        (ROOT / "eval" / "RESULTS.md").write_text("\n".join(lines) + "\n")
    print(json.dumps(summary, indent=2))
    sys.exit(0 if summary["passed"] == n else 1)


if __name__ == "__main__":
    main()

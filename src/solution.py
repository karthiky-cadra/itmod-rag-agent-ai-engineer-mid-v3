"""Command-line entry point.

    python -m src.solution serve                 # run the API on :8000
    python -m src.solution ask "question ..."    # one request, prints the /ask JSON
    python -m src.solution report                # data-quality figures used in ARTEFACT.md
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DATA_DIR = Path(os.getenv("NMA_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))


def report() -> dict:
    from .data import Registers

    reg = Registers(DATA_DIR)
    hr = reg.open_blockers(workload="HR-Payroll", wave=3)
    return {"hr_payroll_wave3_open_blockers": [b["ticket_id"] for b in hr],
            "dq_fixes_ranked": reg.dq_fixes(), "wave2": reg.wave_summary(2), "ledger": reg.dq}


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "serve":
        import uvicorn

        uvicorn.run("src.app:app", host=os.getenv("HOST", "127.0.0.1"),
                    port=int(os.getenv("PORT", "8000")))
    elif cmd == "ask":
        from .agent import Agent

        resp, trace = Agent(DATA_DIR).ask(" ".join(sys.argv[2:]))
        print(json.dumps(resp.model_dump(), indent=2))
        print(f"trace: {trace['trace_id']} ({trace['total_ms']} ms)", file=sys.stderr)
    elif cmd == "report":
        print(json.dumps(report(), indent=2))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()

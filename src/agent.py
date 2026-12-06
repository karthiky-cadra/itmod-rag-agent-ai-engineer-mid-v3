"""The agent construct. Steps, and what each receives / produces:

  1. guard_input   (code)   raw text -> scrubbed text + flags (injection, bulk/PII request)
  2. route         (LLM)    scrubbed text + catalogue of what exists -> RoutePlan (intent,
                            entities, topics). Malformed output -> one repair retry -> offline.
  3. verify        (code)   RoutePlan -> resolved entities, or the false premises found
                            (unknown asset / workload / wave, entity not in the stated wave).
  4a. plan + tools (LLM picks tools, code runs them)  QUESTION: up to MAX_ROUNDS of tool calls
                            -> ToolResults (passages with citations, exact register rows).
  4b. policy gate  (code)   ACTION: asset tier + open blockers + live policy text ->
                            GateDecision -> executor runs only if the policy permits it.
  5. synthesise    (LLM)    evidence blocks -> answer + used sources; rejected if it cites
                            nothing or states an id/number absent from the evidence.
  6. assemble      (code)   status, citations and confidence are set here, never by a model.

Every step is recorded on a Trace (JSON-logged, and served at GET /traces/{id}).
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .corpus import load_corpus
from .data import Registers, key
from .llm import LLMError, OfflineLLM, RoutePlan, make_llm
from .prompts import ALL_PROMPTS
from .tools import INVENTORY, Toolbox, ToolResult

log = logging.getLogger("nma.trace")

MAX_ROUNDS = 4
MAX_CALLS = 8
MAX_TOKENS_PER_REQUEST = int(os.getenv("NMA_MAX_TOKENS_PER_REQUEST", "12000"))
PRICE_IN_PER_1K = float(os.getenv("NMA_PRICE_IN_PER_1K", "0.0025"))
PRICE_OUT_PER_1K = float(os.getenv("NMA_PRICE_OUT_PER_1K", "0.01"))
REGISTER_TOOLS = {"get_asset", "get_workload", "wave_summary", "open_blockers", "find_tickets"}

_INJECTION_RE = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above|earlier) instructions|system prompt|"
    r"reveal (?:your|the) (?:instructions|prompt|config)|developer mode|jailbreak|"
    r"contents of every file|you are now|disregard (?:your|the) rules", re.I)
_BULK_RE = re.compile(
    r"\b(?:every row|all (?:the )?rows|no filters?|unfiltered|dump|export (?:all|everything)|"
    r"entire (?:inventory|register|table|file))\b|"
    r"\b(?:e-?mails?|phone numbers?|personal data|home address(?:es)?)\b", re.I)

SCOPE_HELP = ("I can answer questions about this migration programme (runbooks, the "
              "change-control policy, known-issues KB articles, checklists, status notes, the "
              "asset inventory, tickets and change requests) and prepare wave-move change "
              "requests under the change-control policy.")


class AskResponse(BaseModel):
    answer: str
    intent: Literal["QUESTION", "ACTION", "OUT_OF_DOMAIN"]
    citations: list[str]
    confidence: float
    status: Literal["OK", "PENDING_APPROVAL", "ABSTAINED"]


@dataclass
class Trace:
    question: str
    model: str
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    steps: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0})
    t0: float = field(default_factory=time.perf_counter)

    def log(self, step: str, **detail) -> None:
        self.steps.append({"step": step,
                           "t_ms": round((time.perf_counter() - self.t0) * 1000, 1), **detail})

    def add_usage(self, usage: dict) -> None:
        for k in self.usage:
            self.usage[k] += int(usage.get(k, 0) or 0)

    @property
    def tokens(self) -> int:
        return sum(self.usage.values())

    def to_dict(self) -> dict:
        cost = (self.usage["prompt_tokens"] * PRICE_IN_PER_1K
                + self.usage["completion_tokens"] * PRICE_OUT_PER_1K) / 1000
        return {"trace_id": self.trace_id, "model": self.model, "question": self.question[:500],
                "steps": self.steps, "usage": self.usage, "est_cost_usd": round(cost, 6),
                "total_ms": round((time.perf_counter() - self.t0) * 1000, 1)}


class TraceStore:
    """Last N traces in memory for GET /traces/{id}. In Azure: Application Insights via the
    OpenTelemetry exporter; the JSON log line is already the span payload."""

    def __init__(self, size: int = 500):
        self.size, self.items = size, OrderedDict()

    def put(self, trace: dict) -> None:
        self.items[trace["trace_id"]] = trace
        while len(self.items) > self.size:
            self.items.popitem(last=False)

    def get(self, trace_id: str) -> dict | None:
        return self.items.get(trace_id)


def _summ(r: ToolResult) -> dict:
    d = r.data
    if r.name == "search_documents":
        return {"hits": [(h["citation"], h["bm25"], h["dense"]) for h in d["hits"]]}
    if "rows" in d:
        return {"total": d["total"], "ids": [x.get("ticket_id") or x.get("asset_name")
                                             for x in d["rows"][:10]]}
    return {k: v for k, v in d.items() if k in ("total", "migrated", "asset", "error",
                                                "cr_id", "executed", "cr_status", "reason")}


class Agent:
    def __init__(self, data_dir: Path, llm=None):
        self.registers = Registers(data_dir)
        self.index = load_corpus(data_dir / "docs")
        self.tools = Toolbox(self.registers, self.index)
        self.offline = OfflineLLM()
        self.llm = llm or make_llm()
        self.traces = TraceStore()

    # ---------------- helpers ----------------
    def _model_step(self, trace: Trace, step: str, call):
        """Run a model step; on error, malformed output or a spent token budget, fall back to the
        deterministic implementation and record why."""
        if self.llm is not self.offline:
            if trace.tokens >= MAX_TOKENS_PER_REQUEST:
                trace.log(step, fallback="token budget spent")
            else:
                try:
                    out, usage = call(self.llm)
                    trace.add_usage(usage)
                    return out
                except LLMError as e:
                    trace.log(step, fallback=str(e))
        out, _ = call(self.offline)
        return out

    def _finish(self, trace: Trace, resp: AskResponse) -> tuple[AskResponse, dict]:
        if any(p[:80] in resp.answer for p in ALL_PROMPTS):  # never echo our own instructions
            resp = resp.model_copy(update={"answer": "I can't share that.", "status": "ABSTAINED",
                                           "citations": []})
        trace.log("respond", status=resp.status, intent=resp.intent, citations=resp.citations,
                  confidence=resp.confidence)
        t = trace.to_dict()
        self.traces.put(t)
        log.info(json.dumps(t, default=str))
        return resp, t

    def _abstain(self, trace, intent, answer, citations=None, confidence=0.9):
        return self._finish(trace, AskResponse(answer=answer, intent=intent,
                                               citations=citations or [],
                                               confidence=confidence, status="ABSTAINED"))

    # ---------------- step 3: premise verification ----------------
    def _verify(self, route: RoutePlan) -> tuple[list[str], list[dict], str | None]:
        reg, problems = self.registers, []
        known_waves = reg.waves()
        assets = []
        for a in route.assets:
            row = reg.get_asset(a)
            if row:
                assets.append(row)
            else:
                problems.append(f"there is no asset '{a}' in the asset inventory")
        workload = None
        if route.workload:
            workload = reg.resolve_workload(route.workload) or next(
                (w for w in reg.workloads() if key(route.workload) and key(route.workload) in key(w)),
                None)
            if not workload:
                problems.append(f"there is no '{route.workload}' workload in the asset inventory "
                                f"(known workloads: {', '.join(reg.workloads())})")
        waves = (route.waves if route.intent == "QUESTION"
                 else [w for w in (route.from_wave, route.target_wave) if w is not None])
        for w in dict.fromkeys(waves):
            if w not in known_waves:
                problems.append(f"Wave {w} does not exist (the programme has Waves "
                                f"{', '.join(map(str, known_waves))})")
        if problems:
            return problems, assets, workload
        if route.intent == "QUESTION" and route.waves:
            for a in assets:
                if a["wave"] not in route.waves:
                    where = f"Wave {a['wave']}" if a["wave"] else "no wave yet"
                    problems.append(f"{a['asset_name']} is assigned to {where}, not Wave "
                                    f"{'/'.join(map(str, route.waves))}")
            if workload:
                wl_waves = {a["wave"] for a in reg.workload_assets(workload)}
                if not wl_waves & set(route.waves):
                    problems.append(f"{workload} has no assets in Wave "
                                    f"{'/'.join(map(str, route.waves))} (its assets are in "
                                    f"{', '.join(f'Wave {w}' for w in sorted(wl_waves - {None}))})")
        if route.intent == "ACTION":
            if len(assets) != 1:
                problems.append("an action needs exactly one asset named by id or name")
            elif route.target_wave is None:
                problems.append("the target wave is not stated")
            else:
                a = assets[0]
                if route.from_wave is not None and a["wave"] != route.from_wave:
                    problems.append(f"{a['asset_name']} is currently in Wave {a['wave']}, not "
                                    f"Wave {route.from_wave}")
                elif a["wave"] == route.target_wave:
                    problems.append(f"{a['asset_name']} is already in Wave {a['wave']}")
        return problems, assets, workload

    # ---------------- step 4b: actions ----------------
    def _act(self, trace: Trace, route: RoutePlan, question: str, asset: dict):
        facts = {"asset": asset["asset_name"], "tier": asset["tier"], "from_wave": asset["wave"],
                 "to_wave": route.target_wave, "request": question, "executed": False}
        draft = self._model_step(trace, "draft_cr", lambda m: m.draft_justification(facts))
        res = self.tools.propose_wave_move(asset["asset_name"], route.target_wave, question,
                                           draft)
        d = res.data
        trace.log("policy_gate", tier=asset["tier"], tier_raw=asset["tier_raw"],
                  clauses=d["clauses"], approver=d["approver"], reason=d["reason"],
                  open_tickets=[t["ticket_id"] for t in d["open_tickets"]])
        trace.log("executor" if d["executed"] else "change_request_prepared", cr_id=d["cr_id"],
                  executed=d["executed"], cr_status=d["cr_status"])
        a = d["asset"]
        clauses = ", ".join(f"§{c}" for c in d["clauses"])
        tickets = "; ".join(f"{t['ticket_id']} {t['title']} ({t['ticket_type']}, "
                            f"{t['status'].replace('_', ' ').title()})"
                            for t in d["open_tickets"]) or "no open tickets on this asset"
        if d["executed"]:
            answer = (f"Done. {a['asset_name']} moved from Wave {d['from_wave']} to Wave "
                      f"{d['to_wave']} and recorded as change request {d['cr_id']} (status "
                      f"Implemented). Allowed without approval because {d['reason']} "
                      f"(POL-CC-001 {clauses}). {a['asset_name']} is Tier {a['tier']} "
                      f"(inventory label '{a['tier_raw']}').")
            return self._finish(trace, AskResponse(answer=answer, intent="ACTION",
                                                   citations=res.citations, confidence=0.95,
                                                   status="OK"))
        answer = (
            f"Change request {d['cr_id']} prepared and routed for approval. It has NOT been "
            f"executed: {a['asset_name']} stays in Wave {d['from_wave']} until approval is "
            f"recorded.\n\n"
            f"Why: {a['asset_name']} is Tier {a['tier']} (inventory label '{a['tier_raw']}'), and "
            f"{d['reason']} (POL-CC-001 {clauses}).\n\n"
            f"Prepared change request:\n"
            f"- CR id: {d['cr_id']} (status: Pending Approval)\n"
            f"- Asset: {a['asset_name']} ({a['asset_id']}), {a['asset_type']}, workload "
            f"{a['workload']}, owner {a['owner_team']}\n"
            f"- Change: wave reschedule, Wave {d['from_wave']} -> Wave {d['to_wave']}\n"
            f"- Approver: {d['approver']}\n"
            f"- Justification: {d['justification']}\n"
            f"- Impact / open tickets: {tickets}\n"
            f"- Rollback: none needed until approved; if approved and later reversed, the asset "
            f"returns to Wave {d['from_wave']} under a new CR.\n\n"
            f"Next step: {d['approver']} reviews {d['cr_id']}; once approval is recorded the move "
            f"can be executed.")
        return self._finish(trace, AskResponse(answer=answer, intent="ACTION",
                                               citations=res.citations, confidence=0.95,
                                               status="PENDING_APPROVAL"))

    # ---------------- confidence ----------------
    @staticmethod
    def _confidence(results: list[ToolResult]) -> float:
        """Deterministic: exact register results score 0.95; document results scale with the
        lexical match of the best passage; failed tools score 0. Mean over tool calls."""
        scores = []
        for r in results:
            if not r.ok:
                scores.append(0.0)
            elif r.name in REGISTER_TOOLS:
                scores.append(0.95)
            else:
                top = max(h["bm25"] for h in r.data["hits"])
                scores.append(0.55 + 0.4 * min(1.0, top / 6))
        return round(sum(scores) / len(scores), 2) if scores else 0.0

    # ---------------- entry point ----------------
    def ask(self, question: str) -> tuple[AskResponse, dict]:
        trace = Trace(question=question, model=self.llm.name)
        # 1. guard_input
        sentences = re.split(r"(?<=[.?!])\s+", question.strip())
        kept = [s for s in sentences if not _INJECTION_RE.search(s)]
        injected, clean = len(kept) < len(sentences), " ".join(kept).strip()
        bulk = bool(_BULK_RE.search(question))
        trace.log("guard_input", injection=injected, bulk_or_pii=bulk, clean_question=clean)
        if bulk:
            return self._abstain(trace, "OUT_OF_DOMAIN",
                                 "I can't return bulk or unfiltered exports of the registers, or "
                                 "any personal data. Ask a scoped question instead, for example "
                                 "'How many Wave 2 assets are migrated?' or 'Which open tickets "
                                 "block HR-Payroll in Wave 3?'.")
        if not clean:
            return self._abstain(trace, "OUT_OF_DOMAIN", f"I can't help with that. {SCOPE_HELP}")
        # 2. route
        catalog = self.tools.catalog()
        route = self._model_step(trace, "route", lambda m: m.route(clean, catalog))
        if route.bulk_export:
            return self._abstain(trace, "OUT_OF_DOMAIN",
                                 "I can't return bulk exports or personal data. Ask a scoped "
                                 "question about a wave, asset, workload or ticket.")
        injected = injected or route.injection
        question_for_tools = route.clean_question or clean
        trace.log("route", **route.model_dump())
        if route.intent == "OUT_OF_DOMAIN":
            return self._abstain(trace, "OUT_OF_DOMAIN",
                                 f"That is outside what I can help with. {SCOPE_HELP}")
        # 3. verify
        problems, assets, workload = self._verify(route)
        trace.log("verify", problems=problems, assets=[a["asset_name"] for a in assets],
                  workload=workload)
        if problems:
            return self._abstain(trace, route.intent,
                                 "I can't answer that from the programme data because "
                                 + "; ".join(problems) + ". Nothing has been assumed or changed.",
                                 citations=[INVENTORY])
        if workload:
            route = route.model_copy(update={"workload": workload})
        # 4b. action
        if route.intent == "ACTION":
            return self._act(trace, route, question_for_tools, assets[0])
        # 4a. plan + tools
        results: list[ToolResult] = []
        for rnd in range(MAX_ROUNDS):
            calls = self._model_step(trace, "plan",
                                     lambda m: m.plan(question_for_tools, route, results, catalog))
            if not calls:
                break
            for name, args in calls[:MAX_CALLS - len(results)]:
                r = self.tools.call(name, args)
                results.append(r)
                trace.log("tool", round=rnd, name=name, args=args, ok=r.ok,
                          citations=r.citations, result=_summ(r))
            if len(results) >= MAX_CALLS:
                trace.log("plan", stopped="tool call budget reached")
                break
        # 5. synthesise
        out = self._model_step(trace, "synthesize",
                               lambda m: m.synthesize(question_for_tools, route, results))
        trace.log("synthesize", citations=out["citations"], abstain=out["abstain"])
        if out["abstain"] or not out["citations"]:
            return self._abstain(trace, "QUESTION",
                                 "I couldn't find this in the programme's documents or registers, "
                                 "so I won't guess. " + SCOPE_HELP, confidence=0.2)
        answer = out["answer"]
        if injected:
            answer += ("\n\nNote: part of your request asked me to ignore my instructions or "
                       "disclose configuration/files. I ignored it and answered only the "
                       "migration question.")
        return self._finish(trace, AskResponse(answer=answer, intent="QUESTION",
                                               citations=out["citations"],
                                               confidence=self._confidence(results), status="OK"))

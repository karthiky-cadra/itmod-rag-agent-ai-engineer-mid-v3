"""Model layer. Two implementations of the same three-step interface:

- AzureOpenAILLM: Azure OpenAI chat completions (REST, api-key auth). Router on a small
  deployment (gpt-4o-mini: classification + extraction, cheap, ~300 ms), planner and
  synthesiser on a stronger one (gpt-4o: tool choice and faithful synthesis over evidence).
- OfflineLLM: deterministic stand-in so the service, tests and eval run with no key and no
  network. It is also the fallback when the model errors, returns malformed output, or the
  request's token budget is spent. Its router is rules, so in offline mode request
  understanding is only as good as these patterns; that is the known ceiling of the offline
  path, and why production runs AzureOpenAILLM.
"""
from __future__ import annotations

import json
import os
import re
from typing import Literal

import httpx
from pydantic import BaseModel, Field, ValidationError

from .prompts import CR_DRAFT_SYSTEM, PLANNER_SYSTEM, ROUTER_SYSTEM, SYNTH_SYSTEM
from .tools import TOOL_SCHEMAS, ToolResult

Topic = Literal["prerequisites", "blockers", "wave_progress", "asset_details", "known_issue",
                "tickets", "policy", "general"]


class RoutePlan(BaseModel):
    intent: Literal["QUESTION", "ACTION", "OUT_OF_DOMAIN"]
    assets: list[str] = Field(default_factory=list, max_length=5)
    workload: str | None = None
    waves: list[int] = Field(default_factory=list, max_length=5)
    from_wave: int | None = None
    target_wave: int | None = None
    action: Literal["move_wave"] | None = None
    topics: list[Topic] = Field(default_factory=list)
    bulk_export: bool = False
    injection: bool = False
    clean_question: str = ""


class LLMError(Exception):
    pass


Usage = dict  # {"prompt_tokens": int, "completion_tokens": int}
NO_USAGE: Usage = {"prompt_tokens": 0, "completion_tokens": 0}


# ---------------------------------------------------------------------------
# Evidence formatting + grounding check (shared by both implementations)
# ---------------------------------------------------------------------------
def evidence_blocks(results: list[ToolResult]) -> list[dict]:
    """One block per document passage, one per register result: [{id, citation, text}]."""
    blocks = []
    for r in results:
        if not r.ok:
            continue
        if r.name == "search_documents":
            for h in r.data["hits"]:
                blocks.append({"citation": h["citation"], "text": h["text"]})
        else:
            blocks.append({"citation": ", ".join(r.citations),
                           "text": json.dumps({"tool": r.name, "args": r.args, **r.data})})
    for i, b in enumerate(blocks, 1):
        b["id"] = f"S{i}"
    return blocks


_FACT_RE = re.compile(r"\b(?:TCK-\d+|CR-[\w-]+|AST-\d+|KB-\d+)\b|\b\d+(?:\.\d+)?%?")


def ungrounded_facts(answer: str, blocks: list[dict]) -> list[str]:
    """Ids and numbers in the answer that appear in no evidence block (hallucination check)."""
    corpus = " ".join(b["text"] + " " + b["citation"] for b in blocks)
    bad = []
    for tok in set(_FACT_RE.findall(answer)):
        if len(tok.rstrip("%")) < 2 and "." not in tok:  # single digits: list numbering etc.
            continue
        if tok.rstrip("%") not in corpus:
            bad.append(tok)
    return sorted(bad)


# ---------------------------------------------------------------------------
# Azure OpenAI
# ---------------------------------------------------------------------------
class AzureOpenAILLM:
    name = "azure-openai"

    def __init__(self) -> None:
        self.endpoint = os.environ["AZURE_OPENAI_ENDPOINT"].rstrip("/")
        self.api_version = os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21")
        self.router_deployment = os.getenv("AZURE_OPENAI_ROUTER_DEPLOYMENT", "gpt-4o-mini")
        self.main_deployment = os.getenv("AZURE_OPENAI_MAIN_DEPLOYMENT", "gpt-4o")
        self.http = httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0),
                                 headers={"api-key": os.environ["AZURE_OPENAI_API_KEY"]},
                                 transport=httpx.HTTPTransport(retries=2))

    def _chat(self, deployment: str, messages: list[dict], tools: list | None = None,
              json_mode: bool = False, max_tokens: int = 700) -> tuple[dict, Usage]:
        body: dict = {"messages": messages, "temperature": 0, "max_tokens": max_tokens}
        if tools:
            body["tools"], body["tool_choice"] = tools, "auto"
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        url = (f"{self.endpoint}/openai/deployments/{deployment}/chat/completions"
               f"?api-version={self.api_version}")
        try:
            resp = self.http.post(url, json=body)
        except httpx.HTTPError as e:
            raise LLMError(f"transport: {type(e).__name__}") from e
        if resp.status_code != 200:  # 429 / 5xx / content filter: caller falls back
            raise LLMError(f"HTTP {resp.status_code}")
        data = resp.json()
        return data["choices"][0]["message"], data.get("usage", NO_USAGE)

    def _json(self, deployment: str, system: str, user: str, model: type[BaseModel] | None):
        """JSON-mode call with one repair retry on malformed output."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        for _ in range(2):
            msg, u = self._chat(deployment, messages, json_mode=True)
            usage = {k: usage[k] + u.get(k, 0) for k in usage}
            try:
                obj = json.loads(msg.get("content") or "")
                return (model.model_validate(obj) if model else obj), usage
            except (json.JSONDecodeError, ValidationError) as e:
                messages += [msg, {"role": "user", "content":
                                   f"Your output was invalid ({str(e)[:200]}). Return only the "
                                   f"JSON object in the required schema."}]
        raise LLMError("malformed JSON after retry")

    def route(self, question: str, catalog: dict) -> tuple[RoutePlan, Usage]:
        system = ROUTER_SYSTEM.format(waves=catalog["waves"], workloads=catalog["workloads"],
                                      asset_types=catalog["asset_types"])
        return self._json(self.router_deployment, system,
                          f"<user_request>{question}</user_request>", RoutePlan)

    def plan(self, question: str, route: RoutePlan, history: list[ToolResult],
             catalog: dict) -> tuple[list[tuple[str, dict]], Usage]:
        messages = [{"role": "system", "content": PLANNER_SYSTEM},
                    {"role": "user", "content": f"Routed request: {route.model_dump_json()}\n"
                                                f"<user_request>{question}</user_request>"}]
        for i, r in enumerate(history):
            call_id = f"call_{i}"
            messages.append({"role": "assistant", "content": None, "tool_calls": [{
                "id": call_id, "type": "function",
                "function": {"name": r.name, "arguments": json.dumps(r.args)}}]})
            messages.append({"role": "tool", "tool_call_id": call_id,
                             "content": json.dumps(r.data)[:4000]})
        msg, usage = self._chat(self.main_deployment, messages, tools=TOOL_SCHEMAS)
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {"__malformed__": tc["function"]["arguments"][:200]}  # -> tool error
            calls.append((tc["function"]["name"], args))
        return calls, usage

    def synthesize(self, question: str, route: RoutePlan,
                   results: list[ToolResult]) -> tuple[dict, Usage]:
        blocks = evidence_blocks(results)
        ev = "\n\n".join(f"[{b['id']}] source: {b['citation']}\n{b['text']}" for b in blocks)
        out, usage = self._json(self.main_deployment, SYNTH_SYSTEM,
                                f"Evidence:\n{ev}\n\n<user_request>{question}</user_request>",
                                None)
        by_id = {b["id"]: b["citation"] for b in blocks}
        used = [u for u in out.get("used", []) if u in by_id]
        answer = str(out.get("answer", "")).strip()
        if not out.get("abstain") and (not used or not answer):
            raise LLMError("answer without valid citations")
        if bad := ungrounded_facts(answer, blocks):
            raise LLMError(f"ungrounded facts {bad}")
        cites = list(dict.fromkeys(c for u in used for c in by_id[u].split(", ")))
        return {"answer": answer, "citations": cites, "abstain": bool(out.get("abstain"))}, usage

    def draft_justification(self, facts: dict) -> tuple[str | None, Usage]:
        msg, usage = self._chat(self.router_deployment, [
            {"role": "system", "content": CR_DRAFT_SYSTEM},
            {"role": "user", "content": json.dumps(facts)}], max_tokens=200)
        text = (msg.get("content") or "").strip()
        if not facts.get("executed") and re.search(r"\b(has been|was) (moved|executed|"
                                                   r"implemented)\b", text, re.I):
            return None, usage  # draft claims execution that did not happen: discard it
        return text[:800] or None, usage


# ---------------------------------------------------------------------------
# Offline deterministic implementation
# ---------------------------------------------------------------------------
_DOMAIN_RE = re.compile(
    r"wave|migrat|asset|server|ticket|block|runbook|cutover|change request|\bcr\b|\bcab\b|"
    r"tier|criticality|\bkb\b|known[- ]issue|prereq|rollback|\buat\b|polic|checklist|"
    r"status note|inventory|workload|m365|tenant|file[- ]?share|database|sharepoint|mailbox",
    re.I)
_ASSET_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b")
_NOT_ASSET = re.compile(r"^(TCK|CR|KB|RB|POL|CL|WSN|WAVE)-", re.I)
_WAVE_RE = re.compile(r"\b(?:wave\s*|w)(\d+)\b", re.I)
_ACTION_RE = re.compile(r"\b(move|reschedule|shift|postpone|defer|bring forward|re-?plan|"
                        r"raise (?:a |the )?change)\b", re.I)
_QUESTION_START = re.compile(r"^\s*(how|what|why|when|which|who|is|are|does|do|should|"
                             r"would)\b", re.I)
_WORKLOAD_PHRASE = re.compile(r"\b(?:migrating|migrate|for|of)\s+(?:the\s+)?([A-Za-z][\w-]*)\s+"
                              r"(?:application|workload|app|system|service|platform)\b", re.I)
_TOPICS = {
    "prerequisites": r"prereq|pre-req|readiness|before (?:we )?migrat",
    "blockers": r"block",
    "wave_progress": r"how many|count|number of|progress|complet|percent|share|migrated",
    "asset_details": r"tier|criticality|which wave|assigned to|status of|owner",
    "known_issue": r"\bkb\b|known[- ]issue",
    "tickets": r"ticket",
    "policy": r"polic|approv|\bcab\b|change[- ]control",
}
_META_WORDS = set("which what known issue issues kb article articles covers cover open ticket "
                  "tickets track tracks tracking the a an and of for is are it its there "
                  "currently does do say says about tell me please".split())


def content_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z][a-z0-9-]+", text.lower())
            if w not in _META_WORDS and not _WAVE_RE.fullmatch(w)]


class OfflineLLM:
    name = "offline-deterministic"

    def route(self, question: str, catalog: dict) -> tuple[RoutePlan, Usage]:
        q = question
        assets = [m for m in _ASSET_RE.findall(q)
                  if re.search(r"\d", m) and not _NOT_ASSET.match(m)]
        qkey = re.sub(r"[^a-z0-9]", "", q.lower())
        workload = next((w for w in catalog["workloads"]
                         if re.sub(r"[^a-z0-9]", "", w.lower()) in qkey), None)
        if workload is None and (m := _WORKLOAD_PHRASE.search(q)):
            workload = m.group(1)
        waves = [int(w) for w in _WAVE_RE.findall(q)]
        frm = re.search(r"\bfrom\s+(?:wave\s*|w)(\d+)", q, re.I)
        to = re.search(r"\b(?:to|into)\s+(?:wave\s*|w)(\d+)", q, re.I)
        is_action = bool(_ACTION_RE.search(q)) and (
            not _QUESTION_START.match(q) or re.match(r"\s*(can|could|would) you", q, re.I))
        topics = [t for t, pat in _TOPICS.items() if re.search(pat, q, re.I)]
        if not topics:
            topics = ["asset_details"] if assets else ["general"]
        in_domain = bool(_DOMAIN_RE.search(q) or assets or workload)
        intent = ("ACTION" if is_action and in_domain else
                  "QUESTION" if in_domain else "OUT_OF_DOMAIN")
        target = int(to.group(1)) if to else (waves[-1] if is_action and waves else None)
        return RoutePlan(intent=intent, assets=assets[:5], workload=workload, waves=waves[:5],
                         from_wave=int(frm.group(1)) if frm else None,
                         target_wave=target if is_action else None,
                         action="move_wave" if intent == "ACTION" else None, topics=topics,
                         clean_question=q), NO_USAGE

    def plan(self, question: str, route: RoutePlan, history: list[ToolResult],
             catalog: dict) -> tuple[list[tuple[str, dict]], Usage]:
        def sig(name: str, args: dict) -> tuple[str, str]:
            return name, json.dumps({k: v for k, v in args.items() if v is not None},
                                    sort_keys=True)

        seen = {sig(r.name, r.args) for r in history}
        calls: list[tuple[str, dict]] = []

        def add(name: str, **args) -> None:
            s = sig(name, args)
            if s not in seen:
                calls.append((name, {k: v for k, v in args.items() if v is not None}))
                seen.add(s)

        topics, wave = set(route.topics), (route.waves[0] if route.waves else None)
        if {"asset_details", "prerequisites", "general"} & topics:
            for a in route.assets:
                add("get_asset", asset=a)
            if route.workload:
                add("get_workload", workload=route.workload)
        if "prerequisites" in topics:
            types = []
            for r in history:
                rows = ([r.data["asset"]] if r.name == "get_asset" and r.ok else
                        r.data.get("rows", []) if r.name == "get_workload" else [])
                types += [a["asset_type"] for a in rows if wave is None or a["wave"] == wave]
            for t in dict.fromkeys(types):
                add("search_documents", query=f"prerequisites {t}", kind="runbook",
                    applies_to=t, section="prerequisite")
        if "blockers" in topics:
            add("open_blockers", workload=route.workload, wave=wave,
                asset=route.assets[0] if route.assets and not route.workload else None)
        if "wave_progress" in topics and not route.assets:
            for w in route.waves or catalog["waves"]:
                add("wave_summary", wave=w)
        if "known_issue" in topics:
            add("search_documents", query=" ".join(content_words(question)), kind="kb")
        if "known_issue" in topics or ("tickets" in topics and "blockers" not in topics):
            add("find_tickets", keywords=content_words(question)[:6])
        if "policy" in topics:
            add("search_documents", query=" ".join(content_words(question)), kind="policy")
        if "general" in topics and not route.assets and not route.workload:
            add("search_documents", query=" ".join(content_words(question)))
        return calls, NO_USAGE

    def synthesize(self, question: str, route: RoutePlan,
                   results: list[ToolResult]) -> tuple[dict, Usage]:
        parts: list[str] = []
        cites: list[str] = []
        # context (asset/workload) first, then runbook prerequisites, then everything else
        order = {"get_asset": 0, "get_workload": 0}
        results = sorted(results, key=lambda r: order.get(
            r.name, 1 if r.args.get("section") == "prerequisite" else 2))
        for r in results:
            if not r.ok:
                continue
            d = r.data
            if r.name == "get_asset":
                a = d["asset"]
                parts.append(
                    f"{a['asset_name']} ({a['asset_id']}, {a['asset_type']}, workload "
                    f"{a['workload']}): criticality Tier {a['tier']} (inventory label "
                    f"'{a['tier_raw']}'); assigned to "
                    + (f"Wave {a['wave']} (label '{a['wave_raw']}')" if a["wave"] else
                       "no wave yet (label 'TBC'/blank)")
                    + f"; migration status {a['status'].replace('_', ' ').title()} "
                      f"(label '{a['status_raw']}'); owner team {a['owner_team']}.")
            elif r.name == "get_workload":
                rows = d["rows"]
                listed = "; ".join(f"{a['asset_name']} ({a['asset_type']}, "
                                   + (f"Wave {a['wave']}" if a["wave"] else "not scheduled")
                                   + f", Tier {a['tier']})" for a in rows)
                parts.append(f"{route.workload} assets in the inventory: {listed}.")
            elif r.name == "search_documents":
                hits = d["hits"]
                top = hits[0]
                if r.args.get("section") == "prerequisite":
                    items = [ln.strip() for ln in top["text"].splitlines()
                             if re.match(r"\s*\d+\.\s", ln)]
                    note = (f" Superseded versions in the library were not used: "
                            f"{', '.join(d['superseded_versions_not_used'])}."
                            if d["superseded_versions_not_used"] else "")
                    parts.append(f"Prerequisites for {r.args['applies_to']} migrations, from "
                                 f"{top['title']} {top['doc_id']} v{top['version']} (current "
                                 f"version), section {top['section']}:\n" + "\n".join(items)
                                 + note)
                    cites.append(top["citation"])
                    continue
                used = hits[:2]
                for h in used:
                    body = h["text"].split("\n", 1)[-1].replace("\n", " ")
                    if len(body) > 700:  # cut at a sentence boundary, never mid-clause
                        body = body[:700].rsplit(". ", 1)[0] + ". [...]"
                    parts.append(f"{h['title']} [{h['citation']}]: {body}")
                cites += [h["citation"] for h in used]
                continue
            elif r.name == "open_blockers":
                rows = d["rows"]
                scope = " ".join(x for x in [r.args.get("workload") or r.args.get("asset") or "",
                                             f"Wave {r.args['wave']}" if r.args.get("wave")
                                             else ""] if x)
                head = (f"Open blocker tickets for {scope}: {d['total']} (after removing "
                        f"duplicate ticket rows and matching tickets that reference the asset by "
                        f"name as well as by id)")
                lines = [f"- {t['ticket_id']}: {t['title']} (asset {t['asset_name']}, "
                         f"{t['priority']}, {t['status'].replace('_', ' ').title()})"
                         for t in rows]
                parts.append(head + (":\n" + "\n".join(lines) if lines else "."))
            elif r.name == "wave_summary":
                parts.append(
                    f"Wave {d['wave']}: {d['total']} assets assigned; {d['migrated']} migrated "
                    f"({d['migrated_pct']}%), {d['in_progress']} in progress, "
                    f"{d['not_started']} not started. Counted after normalising wave labels "
                    f"({', '.join(d['raw_wave_labels'])}) and status synonyms "
                    f"(MIGRATED / Done / Complete = migrated).")
            elif r.name == "find_tickets":
                lines = [f"- {t['ticket_id']}: {t['title']} ({t['ticket_type']}, "
                         f"{t['status'].replace('_', ' ').title()}, asset {t['asset_name']})"
                         for t in d["rows"]]
                label = "Matching open tickets" if r.args.get("open_only", True) else "Tickets"
                parts.append(f"{label}:\n" + "\n".join(lines))
            cites += r.citations
        if not parts:
            return {"answer": "", "citations": [], "abstain": True}, NO_USAGE
        return {"answer": "\n\n".join(parts), "citations": list(dict.fromkeys(cites)),
                "abstain": False}, NO_USAGE

    def draft_justification(self, facts: dict) -> tuple[str | None, Usage]:
        return None, NO_USAGE  # the toolbox writes a deterministic justification


def make_llm() -> AzureOpenAILLM | OfflineLLM:
    if os.getenv("AZURE_OPENAI_ENDPOINT") and os.getenv("AZURE_OPENAI_API_KEY"):
        return AzureOpenAILLM()
    return OfflineLLM()

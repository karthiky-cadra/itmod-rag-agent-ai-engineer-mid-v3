"""Tools the agent can call. Read-only tools are exposed to the planner model (OpenAI
function-calling schemas below); the one write path, propose_wave_move, is NOT exposed to the
model: the agent calls it only for ACTION requests, and it runs the policy gate before the
executor.

Integration pattern: in-process tool registry instead of MCP. The schemas are the same JSON
Schema an MCP server would publish, so moving them behind an MCP server (or Azure AI Foundry
Agent Service tools) is a transport change; in-process keeps one deployable and no extra hop on
a 20 s latency budget. See APPROACH.md §B.

Guardrails at the tool boundary: every list is capped at MAX_ROWS, personal data (ticket
assignees) is never loaded, and all register access goes through parameter-bound SQL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .corpus import HybridIndex
from .data import Registers, key
from .policy import POLICY_DOC_ID, evaluate_wave_move

MAX_ROWS = 25
INVENTORY = "asset_inventory.csv"
TICKETS = "migration_tickets.csv"
CRS = "change_requests.csv"


@dataclass
class ToolResult:
    name: str
    args: dict
    data: dict
    citations: list[str] = field(default_factory=list)
    ok: bool = True


def _cap(rows: list[dict]) -> dict:
    return {"rows": rows[:MAX_ROWS], "total": len(rows), "truncated": len(rows) > MAX_ROWS}


def _asset_view(a: dict) -> dict:
    return {"asset_id": a["asset_id"], "asset_name": a["asset_name"], "asset_type": a["asset_type"],
            "workload": a["workload"], "tier": a["tier"], "tier_raw": a["tier_raw"],
            "wave": a["wave"], "wave_raw": a["wave_raw"], "status": a["status"],
            "status_raw": a["status_raw"], "owner_team": a["owner_team"]}


class Toolbox:
    def __init__(self, registers: Registers, index: HybridIndex):
        self.reg = registers
        self.index = index

    # ---------------- read-only tools (model-callable) ----------------
    def search_documents(self, query: str, kind: str | None = None,
                         applies_to: str | None = None, section: str | None = None) -> ToolResult:
        hits = self.index.search(query, k=4, kind=kind, applies_to=applies_to, section=section)
        rows = [{"citation": h["chunk"].citation, "doc_id": h["chunk"].doc_id,
                 "title": h["chunk"].title, "version": h["chunk"].version,
                 "section": h["chunk"].section, "text": h["chunk"].text[:1500],
                 "bm25": h["bm25"], "dense": h["dense"]} for h in hits]
        superseded = sorted({f"{c.file} (v{c.version})" for c in self.index.chunks
                             if c.status == "superseded" and any(r["doc_id"] == c.doc_id
                                                                 for r in rows)})
        return ToolResult("search_documents",
                          {"query": query, "kind": kind, "applies_to": applies_to,
                           "section": section},
                          {"hits": rows, "superseded_versions_not_used": superseded},
                          [r["citation"] for r in rows], ok=bool(rows))

    def get_asset(self, asset: str) -> ToolResult:
        a = self.reg.get_asset(asset)
        return ToolResult("get_asset", {"asset": asset},
                          {"asset": _asset_view(a) if a else None},
                          [INVENTORY] if a else [], ok=a is not None)

    def get_workload(self, workload: str) -> ToolResult:
        rows = [_asset_view(a) for a in self.reg.workload_assets(workload)]
        return ToolResult("get_workload", {"workload": workload}, _cap(rows),
                          [INVENTORY] if rows else [], ok=bool(rows))

    def wave_summary(self, wave: int) -> ToolResult:
        s = self.reg.wave_summary(int(wave))
        return ToolResult("wave_summary", {"wave": wave}, s, [INVENTORY] if s["total"] else [],
                          ok=s["total"] > 0)

    def open_blockers(self, workload: str | None = None, wave: int | None = None,
                      asset: str | None = None) -> ToolResult:
        aid = None
        if asset:
            a = self.reg.get_asset(asset)
            if not a:
                return ToolResult("open_blockers", {"asset": asset}, {"error": "unknown asset"},
                                  ok=False)
            aid = a["asset_id"]
        rows = self.reg.open_blockers(workload=workload, wave=wave, asset_id=aid)
        return ToolResult("open_blockers", {"workload": workload, "wave": wave, "asset": asset},
                          _cap(rows), [TICKETS, INVENTORY])

    def find_tickets(self, keywords: list[str], open_only: bool = True) -> ToolResult:
        stems = [re.sub(r"[^a-z0-9]", "", k.lower())[:5] for k in keywords]
        rows = self.reg.tickets_matching([s for s in stems if len(s) >= 3], open_only=open_only)
        return ToolResult("find_tickets", {"keywords": keywords, "open_only": open_only},
                          _cap(rows), [TICKETS] if rows else [], ok=bool(rows))

    # ---------------- the one write path (NOT model-callable) ----------------
    def policy_text(self) -> tuple[str, list[str]]:
        """Approval-matrix and automation sections of the current change-control policy,
        fetched by document id (a lookup, not a ranked search: the gate must always see them)."""
        chunks = [c for c in self.index.chunks if c.doc_id == POLICY_DOC_ID
                  and c.status == "current" and re.match(r"[45]\.", c.section)]
        return "\n".join(c.text for c in chunks), [c.citation for c in chunks]

    def propose_wave_move(self, asset: str, target_wave: int, request: str,
                          justification: str | None = None) -> ToolResult:
        a = self.reg.get_asset(asset)
        if a is None:
            return ToolResult("propose_wave_move", {"asset": asset}, {"error": "unknown asset"},
                              ok=False)
        blockers = self.reg.open_blockers(asset_id=a["asset_id"])
        open_tickets = self.reg.db.execute(
            "SELECT ticket_id, title, ticket_type, status FROM tickets "
            "WHERE asset_id = ? AND is_open = 1 ORDER BY ticket_id", (a["asset_id"],)).fetchall()
        text, policy_cites = self.policy_text()
        decision = evaluate_wave_move(a["tier"], [b["ticket_id"] for b in blockers], text)
        justification = justification or f"Requested by migration engineer: \"{request[:300]}\""
        cr_id = self.reg.record_change(a["asset_id"], a["wave"], int(target_wave),
                                       decision.cr_status, justification,
                                       execute=decision.execute)
        cites = [c for c in policy_cites if any(f"§{cl[0]}." in c for cl in decision.clauses)]
        cites += [INVENTORY] + ([TICKETS] if open_tickets else [])
        return ToolResult("propose_wave_move", {"asset": asset, "target_wave": target_wave},
                          {"asset": _asset_view(a), "cr_id": cr_id, "from_wave": a["wave"],
                           "to_wave": int(target_wave), "executed": decision.execute,
                           "cr_status": decision.cr_status, "approver": decision.approver,
                           "clauses": list(decision.clauses), "reason": decision.reason,
                           "justification": justification,
                           "open_tickets": [dict(t) for t in open_tickets]},
                          cites)

    # ---------------- registry ----------------
    def call(self, name: str, args: dict) -> ToolResult:
        fn = READ_TOOLS.get(name)
        if fn is None:
            return ToolResult(name, args, {"error": f"unknown tool {name}"}, ok=False)
        try:
            res = fn(self, **args)
            res.args = args  # record exactly what the planner asked for (trace + de-dup)
            return res
        except (TypeError, ValueError) as e:  # malformed model arguments
            return ToolResult(name, args, {"error": f"bad arguments: {e}"}, ok=False)

    def catalog(self) -> dict:
        """What exists: given to the router so it can tell a real entity from a false premise."""
        return {"waves": self.reg.waves(), "workloads": self.reg.workloads(),
                "asset_types": self.reg.asset_types()}

    def resolve_workload(self, text: str) -> str | None:
        return self.reg.resolve_workload(text) if key(text) else None


READ_TOOLS = {
    "search_documents": Toolbox.search_documents,
    "get_asset": Toolbox.get_asset,
    "get_workload": Toolbox.get_workload,
    "wave_summary": Toolbox.wave_summary,
    "open_blockers": Toolbox.open_blockers,
    "find_tickets": Toolbox.find_tickets,
}

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "search_documents",
        "description": "Hybrid (keyword + vector) search over the CURRENT versions of runbooks, "
                       "the change-control policy, KB articles, checklists and status notes. "
                       "Returns passages with citations.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "kind": {"type": "string",
                     "enum": ["runbook", "policy", "kb", "checklist", "status_note"]},
            "applies_to": {"type": "string",
                           "description": "Asset type for runbooks, e.g. 'Application Server'."},
            "section": {"type": "string",
                        "description": "Section heading filter, e.g. 'prerequisite'."}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "get_asset",
        "description": "Look up one asset by asset_id or asset_name: type, workload, tier, wave, "
                       "migration status (normalised and raw labels).",
        "parameters": {"type": "object", "properties": {"asset": {"type": "string"}},
                       "required": ["asset"]}}},
    {"type": "function", "function": {
        "name": "get_workload",
        "description": "List the assets of a workload (business service), e.g. 'HR-Payroll'.",
        "parameters": {"type": "object", "properties": {"workload": {"type": "string"}},
                       "required": ["workload"]}}},
    {"type": "function", "function": {
        "name": "wave_summary",
        "description": "Exact asset counts for a wave: total, migrated, in progress, not "
                       "started, migrated percentage.",
        "parameters": {"type": "object", "properties": {"wave": {"type": "integer"}},
                       "required": ["wave"]}}},
    {"type": "function", "function": {
        "name": "open_blockers",
        "description": "Open Blocker tickets (deduplicated, id/name references reconciled), "
                       "filtered by workload, wave and/or asset.",
        "parameters": {"type": "object", "properties": {
            "workload": {"type": "string"}, "wave": {"type": "integer"},
            "asset": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "find_tickets",
        "description": "Find tickets whose title matches keywords (e.g. ['certificate', "
                       "'payroll']).",
        "parameters": {"type": "object", "properties": {
            "keywords": {"type": "array", "items": {"type": "string"}},
            "open_only": {"type": "boolean"}}, "required": ["keywords"]}}},
]

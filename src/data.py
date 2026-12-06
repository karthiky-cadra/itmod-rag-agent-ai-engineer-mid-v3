"""Structured registers: load the three CSV exports, clean + reconcile them in code, and serve
exact lookups from an in-memory SQLite database.

The source CSVs are never edited. Every normalisation rule below is driven by
data/DATA_DICTIONARY.md, and every fix is counted so ARTEFACT.md can be regenerated
(`python -m src.solution report`).

Why SQLite and not embeddings for the registers: counts, statuses and wave membership need
exact answers. Semantic search over CSV rows would return "similar" rows, not the right count.
"""
from __future__ import annotations

import csv
import logging
import re
import sqlite3
import threading
from datetime import date, datetime
from pathlib import Path

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Label normalisation (dictionary-driven). Each map: lowercase raw -> canonical.
# ---------------------------------------------------------------------------
ASSET_STATUS = {
    "migrated": "MIGRATED", "done": "MIGRATED", "complete": "MIGRATED", "completed": "MIGRATED",
    "in progress": "IN_PROGRESS", "wip": "IN_PROGRESS", "in-progress": "IN_PROGRESS",
    "not started": "NOT_STARTED", "scheduled": "NOT_STARTED", "pending": "NOT_STARTED",
}
TICKET_STATUS = {"open": "OPEN", "in progress": "IN_PROGRESS", "resolved": "RESOLVED",
                 "closed": "CLOSED"}
CLOSED_TICKET_STATUSES = {"RESOLVED", "CLOSED"}
TICKET_TYPE = {"blocker": "Blocker", "issue": "Issue", "task": "Task", "risk": "Risk"}
CR_STATUS = {"draft": "DRAFT", "pending cab": "PENDING_APPROVAL",
             "pending approval": "PENDING_APPROVAL", "approved": "APPROVED",
             "implemented": "IMPLEMENTED", "rejected": "REJECTED"}
TIER_WORDS = {"business critical": 1, "important": 2, "standard": 3}

# The spelling the dictionary lists first. A raw value that differs from it is "drifted".
CANONICAL_SPELLING = {
    "asset_status": {"MIGRATED": "MIGRATED", "IN_PROGRESS": "In Progress",
                     "NOT_STARTED": "Not Started"},
    "ticket_status": {"OPEN": "Open", "IN_PROGRESS": "In Progress", "RESOLVED": "Resolved",
                      "CLOSED": "Closed"},
    "cr_status": {"DRAFT": "Draft", "PENDING_APPROVAL": "Pending CAB", "APPROVED": "Approved",
                  "IMPLEMENTED": "Implemented", "REJECTED": "Rejected"},
}
_WAVE_RE = re.compile(r"^(?:wave\s*|w)?\s*(\d+)$", re.I)
_TIER_RE = re.compile(r"^(?:tier\s*|t)?-?\s*(\d)$", re.I)
_ASSET_ID_RE = re.compile(r"^AST-\d+$", re.I)
_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%b %d, %Y")


def norm_wave(raw: str) -> int | None:
    m = _WAVE_RE.match((raw or "").strip())
    return int(m.group(1)) if m else None  # "TBC" / blank -> unscheduled


def norm_tier(raw: str) -> int | None:
    s = (raw or "").strip().lower()
    if s in TIER_WORDS:
        return TIER_WORDS[s]
    m = _TIER_RE.match(s)
    return int(m.group(1)) if m else None


def norm_label(raw: str, table: dict[str, str]) -> str | None:
    return table.get(re.sub(r"\s+", " ", (raw or "").strip().lower()))


def norm_date(raw: str) -> date | None:
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime((raw or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def key(text: str) -> str:
    """Matching key for names/workloads: 'HR Payroll' == 'hr-payroll' == 'HR-PAYROLL'."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


SCHEMA = """
CREATE TABLE assets (
  asset_id TEXT PRIMARY KEY, asset_name TEXT NOT NULL, name_key TEXT UNIQUE NOT NULL,
  asset_type TEXT, workload TEXT, workload_key TEXT, tier INTEGER, tier_raw TEXT,
  wave INTEGER, wave_raw TEXT, status TEXT, status_raw TEXT, owner_team TEXT
);
-- assignee is deliberately NOT loaded: personal data has no use in any answer.
CREATE TABLE tickets (
  ticket_id TEXT PRIMARY KEY, asset_id TEXT REFERENCES assets(asset_id), asset_ref_raw TEXT,
  title TEXT, ticket_type TEXT, priority TEXT, status TEXT, is_open INTEGER, last_updated TEXT
);
CREATE TABLE change_requests (
  cr_id TEXT PRIMARY KEY, asset_id TEXT REFERENCES assets(asset_id), asset_ref_raw TEXT,
  change_type TEXT, from_wave INTEGER, to_wave INTEGER, status TEXT, raised_by TEXT,
  raised_date TEXT, justification TEXT, source TEXT NOT NULL DEFAULT 'register'
);
CREATE INDEX ix_assets_wave ON assets(wave);
CREATE INDEX ix_assets_workload ON assets(workload_key);
CREATE INDEX ix_tickets_asset ON tickets(asset_id, is_open);
"""


class Registers:
    """Cleaned registers + the data-quality ledger produced while cleaning them."""

    def __init__(self, data_dir: Path):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()  # ponytail: one lock for writes; a real DB handles this
        self.dq: dict[str, dict] = {}
        self._load_assets(_read(data_dir / "asset_inventory.csv"))
        self._load_tickets(_read(data_dir / "migration_tickets.csv"))
        self._load_change_requests(_read(data_dir / "change_requests.csv"))

    # ---------------- loading / cleaning ----------------
    def _load_assets(self, rows: list[dict[str, str]]) -> None:
        drifted = 0
        for r in rows:
            wave, tier = norm_wave(r["wave"]), norm_tier(r["criticality"])
            status = norm_label(r["migration_status"], ASSET_STATUS)
            if tier is None or status is None:
                log.warning("unmapped label in asset %s: %r %r", r["asset_id"],
                            r["criticality"], r["migration_status"])
            wave_ok = wave is None or r["wave"].strip() == f"Wave {wave}"
            tier_ok = r["criticality"].strip() == f"Tier {tier}"
            status_ok = r["migration_status"].strip() == CANONICAL_SPELLING["asset_status"].get(
                status or "")
            drifted += not (wave_ok and tier_ok and status_ok)
            self.db.execute(
                "INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["asset_id"].strip().upper(), r["asset_name"].strip(), key(r["asset_name"]),
                 r["asset_type"].strip(), r["workload"].strip(), key(r["workload"]), tier,
                 r["criticality"].strip(), wave, r["wave"].strip(), status,
                 r["migration_status"].strip(), r["owner_team"].strip()))
        self._ids = {row["asset_id"] for row in self.db.execute("SELECT asset_id FROM assets")}
        self._names = {row["name_key"]: row["asset_id"]
                       for row in self.db.execute("SELECT name_key, asset_id FROM assets")}
        self.dq["labels_assets"] = {"rows": drifted, "of": len(rows)}

    def _reconcile_ref(self, ref: str) -> tuple[str | None, bool]:
        """asset_ref -> (asset_id, was_name). Ids are matched exactly, names via the
        inventory's name->id map after case/whitespace normalisation."""
        ref = (ref or "").strip()
        if _ASSET_ID_RE.match(ref):
            aid = ref.upper()
            return (aid if aid in self._ids else None), False
        return self._names.get(key(ref)), True

    def _load_tickets(self, rows: list[dict[str, str]]) -> None:
        names = unresolved = drifted = bad_dates = 0
        latest: dict[str, tuple[date, dict]] = {}
        for r in rows:
            aid, was_name = self._reconcile_ref(r["asset_ref"])
            names += was_name
            unresolved += aid is None
            status = norm_label(r["status"], TICKET_STATUS)
            ttype = norm_label(r["ticket_type"], TICKET_TYPE)
            drifted += (r["status"].strip() != CANONICAL_SPELLING["ticket_status"].get(status or "")
                        or r["ticket_type"].strip() != ttype)
            d = norm_date(r["last_updated"])
            bad_dates += r["last_updated"].strip() != (d.isoformat() if d else "")
            # Dedup rule: one row per ticket_id (trimmed, upper-cased); the row with the latest
            # last_updated wins, ties keep the first row seen.
            tid = r["ticket_id"].strip().upper()
            rec = dict(r, ticket_id=tid, asset_id=aid, status=status, ticket_type=ttype,
                       last_updated=d.isoformat() if d else None)
            stamp = d or date.min
            if tid not in latest or stamp > latest[tid][0]:
                latest[tid] = (stamp, rec)
        for _, rec in latest.values():
            self.db.execute(
                "INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?)",
                (rec["ticket_id"], rec["asset_id"], rec["asset_ref"].strip(), rec["title"].strip(),
                 rec["ticket_type"], rec["priority"].strip(), rec["status"],
                 int(rec["status"] not in CLOSED_TICKET_STATUSES), rec["last_updated"]))
        self.dq["ticket_refs_by_name"] = {"rows": names, "of": len(rows)}
        self.dq["ticket_refs_unresolved"] = {"rows": unresolved, "of": len(rows)}
        self.dq["ticket_duplicates"] = {"rows": len(rows) - len(latest), "of": len(rows),
                                        "unique": len(latest)}
        self.dq["labels_tickets"] = {"rows": drifted, "of": len(rows)}
        self.dq["ticket_dates"] = {"rows": bad_dates, "of": len(rows)}

    def _load_change_requests(self, rows: list[dict[str, str]]) -> None:
        names = unresolved = drifted = 0
        for r in rows:
            aid, was_name = self._reconcile_ref(r["asset_ref"])
            names += was_name
            unresolved += aid is None
            frm, to = norm_wave(r["from_wave"]), norm_wave(r["to_wave"])
            status = norm_label(r["status"], CR_STATUS)
            drifted += (r["from_wave"].strip() != f"Wave {frm}" or r["to_wave"].strip() != f"Wave {to}"
                        or r["status"].strip() != CANONICAL_SPELLING["cr_status"].get(status or ""))
            self.db.execute(
                "INSERT INTO change_requests VALUES (?,?,?,?,?,?,?,?,?,NULL,'register')",
                (r["cr_id"].strip().upper(), aid, r["asset_ref"].strip(), r["change_type"].strip(),
                 frm, to, status, r["raised_by"].strip(), r["raised_date"].strip()))
        self.dq["cr_refs_by_name"] = {"rows": names, "of": len(rows)}
        self.dq["cr_refs_unresolved"] = {"rows": unresolved, "of": len(rows)}
        self.dq["labels_crs"] = {"rows": drifted, "of": len(rows)}

    # ---------------- catalogue: what exists ----------------
    def waves(self) -> list[int]:
        return [r[0] for r in self.db.execute(
            "SELECT DISTINCT wave FROM assets WHERE wave IS NOT NULL ORDER BY wave")]

    def workloads(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT workload FROM assets ORDER BY 1")]

    def asset_types(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT asset_type FROM assets ORDER BY 1")]

    def resolve_workload(self, text: str) -> str | None:
        k = key(text)
        row = self.db.execute("SELECT workload FROM assets WHERE workload_key = ? LIMIT 1",
                              (k,)).fetchone()
        return row[0] if row else None

    # ---------------- exact lookups (parameter-bound SQL only) ----------------
    def get_asset(self, ref: str) -> dict | None:
        aid, _ = self._reconcile_ref(ref)
        if not aid:
            return None
        row = self.db.execute("SELECT * FROM assets WHERE asset_id = ?", (aid,)).fetchone()
        return dict(row) if row else None

    def workload_assets(self, workload: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM assets WHERE workload_key = ? ORDER BY asset_name", (key(workload),))]

    def wave_summary(self, wave: int) -> dict:
        rows = self.db.execute(
            "SELECT status, COUNT(*) n FROM assets WHERE wave = ? GROUP BY status",
            (wave,)).fetchall()
        by_status = {r["status"]: r["n"] for r in rows}
        total = sum(by_status.values())
        migrated = by_status.get("MIGRATED", 0)
        raw_labels = [r[0] for r in self.db.execute(
            "SELECT DISTINCT wave_raw FROM assets WHERE wave = ? ORDER BY 1", (wave,))]
        return {"wave": wave, "total": total, "migrated": migrated,
                "in_progress": by_status.get("IN_PROGRESS", 0),
                "not_started": by_status.get("NOT_STARTED", 0),
                "migrated_pct": round(100 * migrated / total, 1) if total else 0.0,
                "raw_wave_labels": raw_labels}

    def open_blockers(self, workload: str | None = None, wave: int | None = None,
                      asset_id: str | None = None) -> list[dict]:
        sql = ("SELECT t.ticket_id, t.title, t.priority, t.status, t.asset_ref_raw, "
               "a.asset_name, a.workload, a.wave FROM tickets t JOIN assets a USING (asset_id) "
               "WHERE t.is_open = 1 AND t.ticket_type = 'Blocker'")
        params: list = []
        if workload:
            sql += " AND a.workload_key = ?"
            params.append(key(workload))
        if wave is not None:
            sql += " AND a.wave = ?"
            params.append(wave)
        if asset_id:
            sql += " AND a.asset_id = ?"
            params.append(asset_id)
        return [dict(r) for r in self.db.execute(sql + " ORDER BY t.ticket_id", params)]

    def tickets_matching(self, terms: list[str], open_only: bool = True,
                         limit: int = 10) -> list[dict]:
        """Keyword match on ticket titles (each term is a prefix stem). Bound parameters only."""
        terms = [t for t in terms if t][:6]
        if not terms:
            return []
        score = " + ".join("(lower(t.title) LIKE ?)" for _ in terms)
        sql = (f"SELECT t.ticket_id, t.title, t.ticket_type, t.status, a.asset_name, a.workload, "
               f"({score}) AS hits FROM tickets t LEFT JOIN assets a USING (asset_id) "
               f"WHERE ({score}) >= ? {'AND t.is_open = 1' if open_only else ''} "
               f"ORDER BY hits DESC, t.ticket_id LIMIT ?")
        likes = [f"%{t.lower()}%" for t in terms]
        need = min(len(terms), max(2, (len(terms) + 1) // 2))
        return [dict(r) for r in self.db.execute(sql, likes + likes + [need, limit])]

    def record_change(self, asset_id: str, from_wave: int | None, to_wave: int, status: str,
                      justification: str, execute: bool) -> str:
        """Write an assistant-originated CR; move the asset only when `execute` is True.
        Only the policy gate calls this with execute=True."""
        with self.lock:
            n = self.db.execute(
                "SELECT COUNT(*) FROM change_requests WHERE source = 'assistant'").fetchone()[0]
            cr_id = f"CR-NMA-{n + 1:04d}"
            self.db.execute(
                "INSERT INTO change_requests VALUES (?,?,?,?,?,?,?,?,?,?,'assistant')",
                (cr_id, asset_id, asset_id, "Wave reschedule", from_wave, to_wave, status,
                 "Modernization Assistant", date.today().isoformat(), justification))
            if execute:
                self.db.execute("UPDATE assets SET wave = ?, wave_raw = ? WHERE asset_id = ?",
                                (to_wave, f"Wave {to_wave}", asset_id))
            self.db.commit()
        return cr_id

    # ---------------- data-quality ledger ----------------
    def dq_fixes(self) -> list[dict]:
        """Data-quality fixes ranked by rows affected (feeds ARTEFACT.md section b)."""
        d = self.dq
        fixes = [
            {"fix": "Mixed asset references (asset_ref holds a name instead of an asset_id)",
             "rows": d["ticket_refs_by_name"]["rows"] + d["cr_refs_by_name"]["rows"],
             "detail": f"{d['ticket_refs_by_name']['rows']} of {d['ticket_refs_by_name']['of']} "
                       f"ticket rows, {d['cr_refs_by_name']['rows']} of "
                       f"{d['cr_refs_by_name']['of']} change requests"},
            {"fix": "Label normalisation (wave / tier / status / ticket-type spellings)",
             "rows": d["labels_assets"]["rows"] + d["labels_tickets"]["rows"]
             + d["labels_crs"]["rows"],
             "detail": f"{d['labels_assets']['rows']} inventory, {d['labels_tickets']['rows']} "
                       f"ticket, {d['labels_crs']['rows']} change-request rows"},
            {"fix": "Duplicate ticket rows removed",
             "rows": d["ticket_duplicates"]["rows"],
             "detail": f"{d['ticket_duplicates']['of']} raw rows -> "
                       f"{d['ticket_duplicates']['unique']} unique tickets"},
            {"fix": "Mixed date formats in ticket last_updated",
             "rows": d["ticket_dates"]["rows"], "detail": "DD/MM/YYYY and 'Mon D, YYYY' to ISO"},
        ]
        return sorted(fixes, key=lambda f: f["rows"], reverse=True)

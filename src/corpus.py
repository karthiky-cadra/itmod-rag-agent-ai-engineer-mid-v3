"""Document corpus: ingestion (parse, version-resolve, de-duplicate, chunk) and a local hybrid
index (BM25 + hashed embeddings, fused with reciprocal-rank fusion, metadata filters).

Azure mapping: this class stands in for an Azure AI Search index with hybrid search
(BM25 + vector fields, RRF) and `$filter` on the same metadata fields (kind, status,
applies_to). The chunk schema below is the index schema.

Chunking choices (deliberate, not library defaults):
- Split on `##` section headings. Runbook and policy sections are the unit people cite
  ("RB-APP-001 §3", "POL-CC-001 §4.3") and the unit an answer needs: a prerequisites list
  split across two chunks is how an assistant ends up listing four of five prerequisites.
- Sections over MAX_CHARS are windowed by paragraph with one paragraph of overlap. None of the
  current documents hit this; it exists for the long multi-page runbooks.
- Every chunk carries the document title + section heading in its text, so a bare list still
  matches "prerequisites for the application server".
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MAX_CHARS = 1200
KIND_BY_PREFIX = {"RB": "runbook", "POL": "policy", "KB": "kb", "CL": "checklist",
                  "WSN": "status_note"}
_META_RE = re.compile(r"^([A-Za-z ]+):\s*(.+)$")
_STOP = set("a an the of for to in on and or is are be by with from what which who how it its "
            "this that as at do does any all their there currently i we you".split())


@dataclass
class Chunk:
    chunk_id: str
    doc_id: str
    file: str
    title: str
    version: str
    status: str  # "current" | "superseded"
    kind: str
    applies_to: str
    section: str
    text: str

    @property
    def citation(self) -> str:
        return f"{self.file} §{self.section} (v{self.version})"


@dataclass
class Document:
    file: str
    title: str
    meta: dict[str, str]
    body: str
    status: str = "current"
    sha: str = field(default="")


def _read_text(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in (".md", ".txt"):
        return path.read_text(encoding="utf-8")
    try:
        if suffix == ".docx":
            import docx  # python-docx, optional
            return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
        if suffix == ".pdf":
            from pypdf import PdfReader  # optional
            return "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    except ImportError:
        log.warning("skipping %s: install python-docx / pypdf to ingest it", path.name)
        return None
    log.warning("skipping %s: unsupported type", path.name)
    return None


def parse_document(file: str, text: str) -> Document:
    lines = text.splitlines()
    title = lines[0].lstrip("# ").strip() if lines else file
    meta: dict[str, str] = {}
    i = 1
    while i < len(lines) and (m := _META_RE.match(lines[i].strip())):
        meta[m.group(1).strip().lower().replace(" ", "_")] = m.group(2).strip()
        i += 1
    body = "\n".join(lines[i:]).strip()
    return Document(file=file, title=title, meta=meta, body=body,
                    sha=hashlib.sha256(text.strip().encode()).hexdigest())


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in re.findall(r"\d+", v)) or (0,)


def resolve_versions(docs: list[Document]) -> list[Document]:
    """SharePoint habits: 'Copy of X' duplicates and old drafts sit next to the live file.
    1. Byte-identical content -> keep one copy (the shortest file name, i.e. not 'Copy of').
    2. Per Document ID, the highest version whose status is not draft/superseded is current;
       every other version is marked superseded (kept in the index, filtered out by default).
    """
    by_sha: dict[str, Document] = {}
    for d in sorted(docs, key=lambda d: (len(d.file), d.file)):
        if d.sha in by_sha:
            log.info("dropping duplicate %s (same content as %s)", d.file, by_sha[d.sha].file)
            continue
        by_sha[d.sha] = d
    groups: dict[str, list[Document]] = {}
    for d in by_sha.values():
        groups.setdefault(d.meta.get("document_id", d.file), []).append(d)
    for group in groups.values():
        live = [d for d in group
                if not re.search(r"draft|supersed", d.meta.get("status", ""), re.I)]
        best = max(live or group, key=lambda d: _version_key(d.meta.get("version", "0")))
        for d in group:
            d.status = "current" if d is best else "superseded"
    return list(by_sha.values())


def chunk_document(doc: Document) -> list[Chunk]:
    doc_id = doc.meta.get("document_id", doc.file)
    kind = KIND_BY_PREFIX.get(doc_id.split("-")[0].upper(), "other")
    sections = re.split(r"^## +", doc.body, flags=re.M)
    chunks: list[Chunk] = []
    for sec in sections:
        if not sec.strip():
            continue
        heading, _, content = sec.partition("\n")
        paras = [p.strip() for p in re.split(r"\n\s*\n", content) if p.strip()]
        windows, cur = [], []
        for p in paras:  # paragraph windows with one paragraph of overlap
            if cur and sum(len(x) for x in cur) + len(p) > MAX_CHARS:
                windows.append(cur)
                cur = cur[-1:]
            cur.append(p)
        windows.append(cur)
        for n, w in enumerate(windows):
            chunks.append(Chunk(
                chunk_id=f"{doc_id}@{doc.meta.get('version', '?')}#{heading.strip()}#{n}",
                doc_id=doc_id, file=doc.file, title=doc.title,
                version=doc.meta.get("version", "?"), status=doc.status, kind=kind,
                applies_to=doc.meta.get("applies_to", ""), section=heading.strip(),
                text=f"{doc.title} — {heading.strip()}\n" + "\n\n".join(w)))
    return chunks


# Query-side synonym map (Azure AI Search: a synonym map on the searchable fields). Engineers
# say "move"; the policy says "reschedule".
SYNONYMS = {"move": "reschedule", "moves": "reschedule", "moving": "reschedule",
            "postpone": "reschedule", "cert": "certificate", "certs": "certificate",
            "prereqs": "prerequisites", "approver": "approval"}


def expand_query(text: str) -> str:
    extra = [SYNONYMS[w] for w in re.findall(r"[a-z]+", text.lower()) if w in SYNONYMS]
    return " ".join([text, *extra])


def tokenize(text: str) -> list[str]:
    # ponytail: 5-char prefix stemming ("expiry"/"expires" -> "expir"); swap for a real
    # analyzer (Azure AI Search en.microsoft) when vocabulary grows.
    return [w[:5] for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP]


def embed(text: str, dim: int = 1024) -> dict[int, float]:
    """Offline embedding: signed feature hashing of words + character trigrams, L2-normalised.
    Catches morphology/typos BM25 misses ('cert', 'Payroll' vs 'payrol'). In Azure this is
    text-embedding-3-small through the AI Search vectorizer."""
    vec: Counter = Counter()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in _STOP:
            continue
        grams = [w] + [w[i:i + 3] for i in range(max(1, len(w) - 2))]
        for g in grams:
            h = int(hashlib.md5(g.encode()).hexdigest(), 16)
            vec[h % dim] += 1.0 if (h >> 20) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {k: v / norm for k, v in vec.items()}


class HybridIndex:
    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        # Section heading counted 3x (a scoring profile on the `section` field in AI Search):
        # a question about "prerequisites" should land on the §Prerequisites chunk, not on
        # the Scope section that merely mentions a prerequisite.
        self.tf = [Counter(tokenize(c.text)) + Counter(tokenize(c.section) * 2) for c in chunks]
        self.len = [sum(t.values()) for t in self.tf]
        self.avg = sum(self.len) / max(1, len(self.len))
        df: Counter = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(chunks)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}
        self.vecs = [embed(c.text) for c in chunks]

    def _bm25(self, i: int, q: list[str], k1: float = 1.5, b: float = 0.75) -> float:
        tf, s = self.tf[i], 0.0
        for w in q:
            if w in tf:
                f = tf[w]
                s += self.idf[w] * f * (k1 + 1) / (f + k1 * (1 - b + b * self.len[i] / self.avg))
        return s

    def search(self, query: str, k: int = 4, kind: str | None = None,
               applies_to: str | None = None, section: str | None = None,
               include_superseded: bool = False) -> list[dict]:
        """Filter on metadata first, then fuse BM25 and dense rankings with RRF (k=60).
        Returns hits with both raw scores so callers can judge retrieval confidence."""
        cand = [i for i, c in enumerate(self.chunks)
                if (include_superseded or c.status == "current")
                and (kind is None or c.kind == kind)
                and (applies_to is None or applies_to.lower() in c.applies_to.lower())
                and (section is None or section.lower() in c.section.lower())]
        if not cand:
            return []
        query = expand_query(query)
        q, qv = tokenize(query), embed(query)
        bm = {i: self._bm25(i, q) for i in cand}
        dense = {i: sum(qv.get(d, 0.0) * v for d, v in self.vecs[i].items()) for i in cand}
        rrf: Counter = Counter()
        for scores in (bm, dense):
            for rank, i in enumerate(sorted(cand, key=lambda i: -scores[i])):
                rrf[i] += 1 / (60 + rank)
        hits = []
        for i, fused in rrf.most_common(k):
            if bm[i] <= 0 and dense[i] < 0.15:  # nothing lexical, weak semantic: not a hit
                continue
            hits.append({"chunk": self.chunks[i], "rrf": fused, "bm25": round(bm[i], 3),
                         "dense": round(dense[i], 3)})
        return hits


def load_corpus(docs_dir: Path) -> HybridIndex:
    docs = []
    for path in sorted(docs_dir.iterdir()):
        if path.is_file() and (text := _read_text(path)):
            docs.append(parse_document(path.name, text))
    docs = resolve_versions(docs)
    chunks = [c for d in docs for c in chunk_document(d)]
    log.info("indexed %d chunks from %d documents", len(chunks), len(docs))
    return HybridIndex(chunks)

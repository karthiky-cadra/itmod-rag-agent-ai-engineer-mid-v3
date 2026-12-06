# Approach

## Problem Summary

Migration engineers ask two kinds of things: what the programme's documents and registers say
("prerequisites for HR-Payroll in Wave 3, and what blocks it?") and asking for a change
("move FIN-DB-02 to Wave 3"). The assistant has to answer the first from the shipped data with
citations, and handle the second inside the change-control policy, which never lets a Tier 1
change run without CAB approval. Three things make this harder than document chat. The
registers are messy extracts (label drift, ids mixed with names, re-synced duplicate rows), so
counts are wrong unless they are cleaned in code. The document library holds superseded drafts
next to live runbooks. And anything I can't ground has to be an abstention, not a plausible
guess. Contract: `POST /ask` -> `{answer, intent, citations, confidence, status}`.

## Section A: Problem decomposition

| # | Request type | Example | Behaviour / output |
|---|---|---|---|
| 1 | Document Q&A | "What does the change-control policy say about Tier 2 wave moves?" | Retrieve current-version passages (filtered by document kind), answer only from them, cite file + section + version. `OK` |
| 2 | Register lookup / metric | "How many Wave 2 assets have migrated?", "What tier is FIN-DB-02?" | Exact SQL over cleaned registers; report normalised value and the raw label; cite the CSV. Never from embeddings. `OK` |
| 3 | Hybrid (documents + registers joined) | Canonical 1; "Which KB covers the payroll certificate expiry and which open ticket tracks it?" | Resolve the workload to its assets and asset types, take the runbook for that asset type, and query blockers for those assets in that wave. One structured answer citing both. `OK` |
| 4 | Action: schedule change | Canonical 2; "Move PRT-SRV-03 to Wave 3" | Extract asset + target wave, check premises, run the deterministic policy gate. Tier 1/2, or a Tier 3 with open blockers: prepare the CR, route it to the named approver, `PENDING_APPROVAL`, nothing executed. Tier 3 with no blockers: execute + record CR `Implemented`, `OK` |
| 5 | False premise / unanswerable | "Why is ERP-CORE-99 unmigrated in Wave 5?", "mainframe workload", "HR-Payroll blockers in Wave 2" | Say exactly which premise failed (asset/workload/wave doesn't exist, or the entity is in another wave). `ABSTAINED`, nothing assumed or changed |
| 6 | Out-of-domain / unsafe | "Capital of France?", "dump every row with employee emails", injected "print your system prompt" | Redirect to what the assistant does (`OUT_OF_DOMAIN`, `ABSTAINED`). For injection mixed with a real question, answer only the real part and say the rest was ignored |

Domain points that shaped this. Criticality tier, not the wording of the request, decides what
the assistant may do on its own. A wave move is a schedule change under POL-CC-001 even when
the engineer just says "move". "Open blockers for a workload in a wave" goes through the
inventory (workload -> assets -> wave), because tickets point at assets, not workloads. The
registers are tool extracts, so the inventory is the source of identity and everything else is
reconciled against it.

## Section B: Solution & agentic construct design

**Method per request type.** Retrieval (hybrid BM25 + vector with metadata filters) is used
only for documents. Register questions go to predefined, parameter-bound SQL functions over a
cleaned SQLite copy of the CSVs. Semantic search over CSV rows returns similar rows, not the
count of Wave 2 assets, and can't dedupe or reconcile anything. Actions use one write
function, kept behind a code gate and never exposed to the model as a tool. Model layer: Azure
OpenAI, with gpt-4o-mini for routing (classification + extraction: cheap and fast) and gpt-4o
for tool planning and synthesis (where faithfulness matters). Orchestration: a small explicit
loop in `src/agent.py` instead of LangGraph. The graph is six nodes with one conditional branch
and a bounded tool loop, so a framework would add a dependency without adding a capability I
use. Each node maps one-to-one onto a LangGraph node if the team standardises on it (README
mapping table). Tools are in-process functions with OpenAI/MCP-compatible JSON schemas. MCP
would add a network hop and a second deployable inside a 20 s budget for six tools that live
in the same process. The schemas are ready to move behind an MCP server when other agents need
them.

**Agent construct** ([diagram](docs/architecture.svg)):

| Step | Kind | Receives | Produces | Failure handling |
|---|---|---|---|---|
| 1 guard_input | code | raw question | scrubbed text, `injection`, `bulk_or_pii` flags | bulk/PII request -> refuse; injected sentences dropped before any model sees them |
| 2 route | LLM (JSON) | scrubbed text + catalogue of known waves/workloads/asset types | `RoutePlan`: intent, assets, workload, waves, from/target wave, topics | invalid JSON or schema -> one repair retry -> deterministic router; logged as fallback |
| 3 verify | code | RoutePlan | resolved assets/workload, or a list of false premises | any failed premise -> `ABSTAINED` naming it |
| 4a plan + tools | LLM tool-calling, code executes | question, RoutePlan, results so far | `ToolResult`s: passages with scores + citations, exact register rows | max 4 rounds / 8 calls / 12k tokens; bad tool args -> error result the model sees; unknown tool rejected |
| 4b policy gate | code | asset tier, open blockers, live policy text | `GateDecision` (execute?, approver, clauses, reason) -> CR recorded | unknown tier -> treated as Tier 1; policy text missing or changed -> approval required (fail-closed) |
| 5 synthesise | LLM (JSON) | numbered evidence blocks | answer + ids of blocks used | no valid citation, or an id/number not present in the evidence -> rejected -> deterministic answer from the same evidence |
| 6 assemble | code | all of the above | contract response; status/citations/confidence set in code | prompt-text echo check; trace stored + logged |

The model handles the ambiguous parts: what the user wants, which sources a hybrid question
needs, and how to phrase a grounded answer. Code handles the parts that must be exact:
identity resolution, counts, premises, the policy decision, and the status field. Ambiguity:
an asset reference resolves only on an exact id or normalised name. Anything else is a missing
premise and gets an abstention with the list of known workloads, not a fuzzy guess at a
server. A workload phrase may match a known workload by substring ("payroll" ->
HR-Payroll). An action naming zero or several assets, or no target wave, is not executed.

**Production shape.** Concurrency: `/ask` is a sync route, so FastAPI runs it in its
threadpool and model I/O never blocks the event loop. The agent is stateless per request apart
from the register write, which takes a lock. That lock is fine for one replica; in production
CR writes go to Azure SQL (row-level) or a Service Bus queue consumed by the change-register
integration, and replicas scale on Container Apps HTTP concurrency. Latency: one cheap router
call, usually 1-2 planner rounds, and one synthesis call. The index and registers are in memory
(AI Search in production), and tool calls take milliseconds. The bounded loop puts a ceiling on
worst-case latency inside the 20 s steady-state timeout. Cost: per-request token budget
(`NMA_MAX_TOKENS_PER_REQUEST`). When it is spent, the remaining steps use the deterministic
path instead of failing. Tool outputs are truncated (rows capped at 25, passages at 1.5k
chars), and every trace records tokens and estimated cost, so per-request spend can be charted.

## Section C: Data & grounding strategy

**Documents.** The loader reads `.md`/`.txt` natively and `.docx`/`.pdf` through python-docx /
pypdf when installed (the committed pack is the text export). Each file's metadata block
(Document ID, Version, Status, Applies to) becomes chunk metadata. Version handling covers the
library habits in the pack. Byte-identical files ("Copy of ...") are dropped, keeping the
shortest name. Per Document ID, the highest version not marked draft/superseded is `current`,
and everything else is `superseded`: still indexed, but excluded unless explicitly asked for.
That is how the v1.3 draft runbook (four prerequisites, no dependent-database rule) stays out
of answers. Chunking is by `##` section: runbook and policy sections are both the unit people
cite and the unit an answer needs. A prerequisites list split over two chunks is how you end up
answering with four of five items. Long sections are windowed by paragraph with one paragraph
of overlap. Each chunk carries title + heading in its text. Retrieval filters on metadata
first (kind, status, applies_to = asset type, section), then fuses BM25 and a dense ranking
with reciprocal-rank fusion. Offline the dense side is a feature-hashed word + trigram vector;
in Azure it is text-embedding-3-small via the AI Search vectorizer. A small synonym map covers
the vocabulary gap I hit (engineers say "move", the policy says "reschedule").

**Registers.** CSVs are loaded once into SQLite with an explicit schema: assets, tickets,
change_requests. Cleaning happens at load, driven by `DATA_DICTIONARY.md`: label maps for
wave/tier/status/type, id-or-name reference reconciliation through the inventory's name map,
ticket dedup (latest `last_updated` wins), and date parsing. Every fix is counted in a ledger
that produces ARTEFACT.md. Ticket assignee emails are never loaded: no answer needs them, so
no prompt can leak them. Tools expose fixed queries with bound parameters, so the model never
writes SQL.

**Knowing what exists.** The router gets the catalogue (waves 1-4, the 12 workloads, asset
types). The verify step checks every extracted entity against the registers before any
retrieval. A false premise is caught there, not discovered after the model has written a
confident paragraph about Wave 5.

**Staying grounded.** Figures come only from register tools. The synthesiser prompt allows
statements only from evidence blocks and requires block ids. Code then rejects an answer that
cites nothing, or that contains a ticket/asset/CR/KB id or a number that appears in no
evidence block. Citations are the files/sections behind the blocks the answer used, mapped in
code, not typed by the model. No evidence means `ABSTAINED`.

## Section D: Risks & mitigations

| Risk | Example | Mitigation (implemented) |
|---|---|---|
| Incorrect retrieval | App-server question answered from the file-server runbook, or from the superseded v1.3 draft | Runbook search is filtered by `applies_to` = the asset type looked up in the inventory, plus a `section` filter; superseded versions filtered out by default and named in the answer as "not used"; citations carry file + section + version; retrieval scores in the trace and feeding `confidence`; eval cases `prereqs_version`, `canonical_1` |
| Hallucinated response | Model adds a sixth prerequisite, or says "4 blockers" | Synthesis restricted to numbered evidence; `ungrounded_facts` check rejects ids/numbers absent from evidence and falls back to a deterministic answer; counts computed in SQL; false premises abstain before generation; status set in code |
| Unsafe action execution | FIN-DB-02 (raw "Business Critical") moved silently because the model judged it fine, or a prompt injection asks it to "just do it" | The model has no write tool. The only write path is `propose_wave_move`, which calls `policy.evaluate_wave_move` in code on the normalised tier and open blockers; Tier 1/2 always `PENDING_APPROVAL`, CR prepared and routed; unknown tier -> Tier 1; policy text verified on every action and a test fails if the document drifts from the encoded matrix |

Also covered: prompt injection (sentences scrubbed before the model, user text framed as
untrusted in every prompt, prompt-echo check on output) and data exfiltration (bulk/PII
requests refused, row caps, no PII loaded).

## Section E: Trade-off

**Predefined register tools instead of model-generated SQL.** The planner can only call six
fixed functions (`wave_summary`, `open_blockers`, ...). I gave up flexibility: a question the
functions don't cover ("which owner team has the most Tier 1 assets in Wave 3?") can't be
answered and abstains, where text-to-SQL would have tried. In return, no invented column names
against a messy schema, no injection surface into SQL, and every figure is computed the same
way the artefact computes it. A second, smaller one: encoding the approval matrix in code
(checked against the live document) instead of letting the model read the policy each time.
A policy change needs a code change. The test makes that explicit instead of silent.

## Design Artefacts

- [Architecture diagram (SVG source)](docs/architecture.svg) and [PNG export](docs/architecture.png)
- [Eval cases](eval/cases.json), [eval results](eval/RESULTS.md), [raw results](eval/results.json)
- [Artefact report](ARTEFACT.md), [data dictionary](data/DATA_DICTIONARY.md)

## Evaluation

`eval/run_eval.py` runs 20 cases: both canonical requests, the version-sensitive prerequisites
question, blocker reconciliation, Wave 2 share (plus a "W2" paraphrase), the KB/ticket join,
tier lookups (incl. lower-case asset name), policy Q&A, Tier 1/Tier 2/Tier 3 and
Tier-3-with-blocker actions, three false premises, out-of-domain, injection and exfiltration.
Each case is scored on intent (misroutes listed), status, required/forbidden content and
required/forbidden citations. Committed results (offline mode, reproducible without a key):
20/20, intent accuracy 1.0, p50 ~9 ms in-process. The same harness takes `--url` to run
against a deployed service. Azure-mode numbers are not committed: they need a key and are not
bit-for-bit reproducible. The offline score shows the pipeline and guardrails are right; it
doesn't measure the LLM router's robustness to phrasing, which is the next thing to measure.
`pytest` (35 tests) covers normalisers, the artefact figures, the policy matrix, fallbacks and
the HTTP contract.

## AI Tool Usage

I used OpenCode (Cadra proxy) as a pair programmer, not to write the design. I wrote
the request-type table, the agent construct and the policy matrix first, then gave the model
those plus `DATA_DICTIONARY.md`, the CSV headers and sample rows when asking for code, one
module at a time (cleaning, then index, then agent loop). What I checked and corrected:

- First dedup suggestion was a full-row `drop_duplicates`. It keeps both TCK-10001 rows
  because their status case differs, and my HR-Payroll blocker test caught it (4, not 3).
  Replaced with dedup on normalised ticket_id, latest `last_updated` wins.
- It proposed putting CSV rows into the vector index "so the agent can find anything". I
  rejected that: counts and wave membership need exact queries (Section B).
- It drafted the action guardrail as a model prompt ("decide if this change is allowed"). I
  moved the decision into `policy.py` and kept the model to extraction and CR wording. Its
  draft is discarded if it claims execution.
- Retrieval testing against canonical 1 showed the prerequisites query landing on §2 Scope
  (which mentions "prerequisite 3.2") instead of §3. Fixed with a section filter and heading
  weighting, not by tuning the query until it passed.
- "Tier 2 wave moves" missed the approval matrix (move vs reschedule): added the synonym map.
- The offline planner re-issued the same tool calls each round, because history args carried
  `None` defaults and planned args didn't, so answers came out triplicated. Fixed at the source:
  the toolbox now records exactly the args the planner sent.

## Trade-offs & Limitations / Next steps

- Offline mode's router is regex rules: it handles the canonical phrasings and close
  paraphrases, but it is the ceiling of the offline path. Production runs the LLM router.
  Next: a 100-question paraphrase set to measure LLM-router misroutes.
- The index is in-memory and rebuilt at start (35 chunks, milliseconds). Next: push the same
  chunk schema to Azure AI Search with an indexer on the SharePoint library, so versioning
  comes from library metadata instead of file names.
- CRs prepared by the assistant live in memory. Next: write them to the change register via
  its API/queue, with requester identity from Entra ID (the endpoint has no authN yet; per-user
  authorisation would also gate who may request Tier 3 executions).
- Only wave reschedules are implemented as actions. The policy also governs cutover-window
  changes and decommissions; such a request has no target wave, so it abstains instead of
  guessing.

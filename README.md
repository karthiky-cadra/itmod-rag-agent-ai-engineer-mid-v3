# F1 Capstone Template

Starter repository for the Cadra F1 walking-skeleton capstone. Build your solution in OpenCode, document your approach, and submit a public GitHub repo for evaluation.

> Keep this file under 40 non-trivial lines (`test_starter_template_files_stay_below_foreign_read_threshold`).

## Setup

Requires Python 3.11+ and [OpenCode](https://opencode.ai) ≥ 1.17.0.

1. Clone this repo (or use it as a GitHub template).
2. Export the Cadra token from your F1 Setup page:
   ```bash
   export CADRA_TOKEN=<your-cadra-token>          # PowerShell: $env:CADRA_TOKEN="<token>"
   ```
   **Do not paste the token into `opencode.json`.** You will push this repo publicly.
   If your Setup page shows a runtime token, use it for your deployed service's inference. If it does not, bring your own provider key — a free tier or a self-hosted open-source model is fine, and you are not assessed on which provider you choose. Never use CADRA_TOKEN for your deployed service — it is for OpenCode only and stops working when your window closes.
3. **Do not edit `opencode.json`** — the proxy URL is preset. Changes to the provider URL, model, or enabled provider are recorded and reviewed.
4. Run `opencode` in this directory.
5. Fill in `APPROACH.md` and `ARTEFACT.md`, and implement your solution in `src/`.
6. Push to a **public** GitHub repo and submit the URL on the workspace page.

## Deadline

Register your repository on the workspace page as soon as it exists. If the window closes before you submit, only a registered repository is submitted automatically; otherwise you lose the attempt.

## What gets graded

- `APPROACH.md` — problem framing, architecture, AI-tool usage, trade-offs. Required.
- `ARTEFACT.md` — the written deliverable at **this exact path**; do not rename or move it.
- `src/` — your implementation.

## Session budget

Requests, tokens, cost and elapsed time are capped. The live counter is on the Cadra workspace page — **not** inside OpenCode. At the cap the next request fails with `Cadra session budget exhausted`.

## Optional: Python environment

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## How to run (Northgrid Modernization Assistant)

Python 3.11+ (tested on 3.13). No API key needed: without Azure variables the agent runs its
deterministic offline path. To use Azure OpenAI, copy `.env.example` and export the variables.

```bash
pip install -r requirements.txt pytest
python -m src.solution serve            # POST http://127.0.0.1:8000/ask  {"question": "..."}
python -m src.solution ask "Move server FIN-DB-02 from Wave 2 to Wave 3 and raise the change request."
python -m src.solution report           # data-quality figures behind ARTEFACT.md
python -m pytest -q                     # unit + contract tests
python eval/run_eval.py                 # eval harness -> eval/results.json, eval/RESULTS.md
```

Debug a response: `GET /traces/{X-Trace-Id header}` returns every step (route, premise check,
tool calls with scores, policy gate, tokens, cost). Design: [APPROACH.md](APPROACH.md),
[architecture](docs/architecture.svg). Data pack: `data/` (CSVs, `DATA_DICTIONARY.md`, `docs/`).

| Built here | Azure counterpart |
|---|---|
| `AzureOpenAILLM` (REST) / `OfflineLLM` fallback | Azure OpenAI in Foundry: gpt-4o-mini router, gpt-4o planner + synthesis |
| `corpus.HybridIndex` (BM25 + hashed vectors, RRF, filters, synonyms) | Azure AI Search hybrid query + vectorizer (text-embedding-3-small), `$filter`, synonym map, semantic ranker |
| SQLite registers, cleaned at load | Azure SQL Database (same schema; cleaning as an ingestion job) |
| Hand-rolled agent loop (`src/agent.py`) | Same nodes as a LangGraph / Microsoft Agent Framework graph |
| In-process JSON-schema tools | Same schemas served by an MCP server / Foundry Agent Service tools |
| JSON trace log + `/traces/{id}` | Application Insights via OpenTelemetry |
| FastAPI + uvicorn | Azure Container Apps (or Azure Functions HTTP trigger) |

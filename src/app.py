"""FastAPI service exposing the POST /ask contract.

`ask` is a plain `def` route on purpose: FastAPI runs it in its worker threadpool, so the
blocking model HTTP calls and SQLite reads never block the event loop, and concurrent
requests are served in parallel up to the pool size (scale out with more uvicorn workers /
container replicas; see APPROACH.md §B "Production shape").
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from .agent import Agent, AskResponse

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(message)s")
DATA_DIR = Path(os.getenv("NMA_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))

app = FastAPI(title="Northgrid Modernization Assistant", version="1.0.0")
agent = Agent(DATA_DIR)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@app.post("/ask", response_model=AskResponse)
def ask(req: AskRequest, response: Response) -> AskResponse:
    result, trace = agent.ask(req.question)
    response.headers["X-Trace-Id"] = trace["trace_id"]
    return result


@app.get("/traces/{trace_id}")
def get_trace(trace_id: str) -> dict:
    trace = agent.traces.get(trace_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="trace not found")
    return trace


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "model": agent.llm.name, "chunks": len(agent.index.chunks)}

"""HTTP boundary for the Python agent: typed requests, health and SSE trace final."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from ontology import OntologyViolation

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / "config.env")

from .agent import DAAgent

app = FastAPI(title="Dao Teaching Agent", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"], allow_methods=["GET", "POST", "DELETE", "PUT"], allow_headers=["Content-Type", "X-Internal-Key", "X-Internal-Key"])

_agent: DAAgent | None = None


def get_agent() -> DAAgent:
    global _agent
    if _agent is None:
        _agent = DAAgent()
    return _agent


def check_key(key: str | None) -> None:
    expected = os.getenv("AGENT_INTERNAL_KEY")
    if expected and key != expected:
        raise HTTPException(status_code=401, detail="缺少内部服务凭据")


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    session_id: str | None = Field(default=None, max_length=100)
    owner: str | None = Field(default=None, max_length=100)
    reviewer: str | None = Field(default=None, max_length=80)


class QueueActionBody(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)
    action: str = Field(pattern="^(approve|reject)$")
    comment: str = Field(default="", max_length=500)
    publish_text: str = Field(default="", max_length=1500)
    citations: list[dict[str, Any]] = Field(default_factory=list)


class QueueActivateBody(BaseModel):
    actor: str | None = Field(default=None, max_length=80)


class QueueBindBody(BaseModel):
    message_id: str | None = Field(default=None, max_length=100)
    session_id: str | None = Field(default=None, max_length=100)


class CandidateBody(BaseModel):
    proposer: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=120)
    payload: dict[str, Any]


class ReviewBody(BaseModel):
    reviewer: str = Field(min_length=1, max_length=80)
    decision: str = Field(pattern="^(approve|reject)$")
    comment: str = Field(default="", max_length=500)


class ActivateBody(BaseModel):
    actor: str | None = Field(default=None, max_length=80)


class VersionBody(BaseModel):
    proposer: str = Field(min_length=1, max_length=80)
    title: str = Field(default="", max_length=120)
    changes: list[str] | str
    base_version: str = Field(default="", max_length=60)
    note: str = Field(default="", max_length=500)


def _review_error(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail="记录不存在")
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (ValueError, OntologyViolation)):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail="审核服务内部错误")


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    return get_agent().health()


@app.post("/ask")
def ask(body: AskBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().ask(body.question, body.session_id, owner=body.owner, reviewer=body.reviewer)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/review/queue")
def list_queue(action: str = Query(default="all", pattern="^(all|pending_review|approved|published|rejected)$"), x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    return {"items": get_agent().review.list_queue(action)}


@app.post("/review/queue/{item_id}/action")
def queue_action(item_id: str, body: QueueActionBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.act_on_queue_item(item_id, reviewer=body.reviewer, action=body.action, comment=body.comment, publish_text=body.publish_text, citations=body.citations)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/queue/{item_id}/bind")
def queue_bind(item_id: str, body: QueueBindBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.bind_queue_item(item_id, message_id=body.message_id, session_id=body.session_id)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.get("/review/queue/{item_id}")
def get_queue_item(item_id: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.get_queue_item(item_id)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/queue/{item_id}/activate")
def queue_activate(item_id: str, body: QueueActivateBody | None = None, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.activate_queue_item(item_id, actor=(body.actor if body else None))
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/ask/stream")
def ask_stream(body: AskBody, x_internal_key: str | None = Header(default=None)) -> StreamingResponse:
    check_key(x_internal_key)

    def events():
        try:
            for item in get_agent().stream(body.question, body.session_id, owner=body.owner):
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'], ensure_ascii=False)}\n\n"
        except ValueError as exc:
            yield f"event: error\ndata: {json.dumps({'detail': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/guardrails/catalog")
def guardrail_catalog(x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    return get_agent().risk_catalog()


@app.post("/guardrails/check")
def guardrail_check(body: dict[str, Any], x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    from .guardrails import check_input, check_output
    stage = str(body.get("stage", "input"))
    text = str(body.get("text", ""))[:500]
    if stage == "output":
        return check_output(text, body.get("citations") or [])
    return check_input(text)


@app.get("/memory/{session_id}")
def memory_view(session_id: str, user: str | None = Query(default=None), x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    agent = get_agent()
    return {
        "session_id": session_id,
        "working": agent.memory.working(session_id),
        "turns": agent.memory.history(session_id, 100),
        "long_term": agent.memory.profile(user or session_id),
        "persistent": bool(agent.store and agent.store.enabled),
    }


@app.get("/memory/{session_id}/recall")
def memory_recall(session_id: str, q: str = Query(default=""), user: str | None = Query(default=None), x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    agent = get_agent()
    return {"items": agent.memory.recall(user or session_id, q), "profile": agent.memory.profile(user or session_id)}


@app.delete("/memory/{session_id}")
def memory_delete(session_id: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    get_agent().memory.delete_session(session_id)
    return {"ok": True, "session_id": session_id}


@app.delete("/memory/profile/{user}")
def memory_forget(user: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    removed = get_agent().memory.forget_long_term(user)
    return {"ok": True, "removed": removed}


@app.get("/review/candidates")
def list_candidates(status: str | None = Query(default=None), x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    return {"items": get_agent().review.list_candidates(status)}


@app.post("/review/candidates")
def propose_candidate(body: CandidateBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.propose(proposer=body.proposer, title=body.title, payload=body.payload)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.get("/review/candidates/{cand_id}")
def get_candidate(cand_id: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.get_candidate(cand_id)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/candidates/{cand_id}/review")
def review_candidate(cand_id: str, body: ReviewBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.review_candidate(cand_id, reviewer=body.reviewer, decision=body.decision, comment=body.comment)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/candidates/{cand_id}/activate")
def activate_candidate(cand_id: str, body: ActivateBody | None = None, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.activate(cand_id, actor=(body.actor if body else None))
    except Exception as exc:
        raise _review_error(exc) from exc


@app.get("/review/ontology-versions")
def list_versions(x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    return {"items": get_agent().review.list_versions()}


@app.post("/review/ontology-versions")
def propose_version(body: VersionBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.propose_version(proposer=body.proposer, title=body.title, changes=body.changes, base_version=body.base_version, note=body.note)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/ontology-versions/{version}/submit")
def submit_version(version: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.submit_version(version)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/ontology-versions/{version}/review")
def review_version(version: str, body: ReviewBody, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.review_version(version, reviewer=body.reviewer, decision=body.decision, comment=body.comment)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.post("/review/ontology-versions/{version}/publish")
def publish_version(version: str, x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    try:
        return get_agent().review.publish_version(version)
    except Exception as exc:
        raise _review_error(exc) from exc


@app.get("/review/effective-knowledge")
def effective_knowledge(x_internal_key: str | None = Header(default=None)) -> dict[str, Any]:
    check_key(x_internal_key)
    return {"items": get_agent().review.effective_knowledge()}

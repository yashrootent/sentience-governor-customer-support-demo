"""FastAPI application and observability APIs for the Sentience demo."""
from __future__ import annotations

import asyncio
import os
from collections import Counter, defaultdict
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import data
from .agent import DEFAULT_PROMPT, run_support_agent
from .analytics import policy_status, session_cards, token_action_mapping
from .governance import DashboardTraceSink, TRACE_PATH
from .scenarios import ACTIVE_CUSTOMER_ID, agent_presets, get_scenario

ROOT = Path(__file__).resolve().parent.parent
AGENT_PAGE = ROOT / "dashboard" / "customer_support_agent.html"
GOVERNANCE_PAGE = ROOT / "dashboard" / "customer_support.html"

app = FastAPI(title="Native Sentience Customer Support POC")
app.mount("/static", StaticFiles(directory=ROOT / "dashboard"), name="static")

sink = DashboardTraceSink(TRACE_PATH)
run_lock = asyncio.Lock()
data.init_db()


def _event_type(event: dict) -> str:
    value = event.get("event_type")
    return value.value if hasattr(value, "value") else str(value or "")


def _session_index(events: list[dict]) -> list[dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for event in events:
        if event.get("session_id"):
            grouped[str(event["session_id"])].append(event)
    runs = {run["session_id"]: run for run in data.scenario_runs()}
    sessions = []
    for session_id, session_events in grouped.items():
        run = runs.get(session_id) or {}
        sessions.append(
            {
                "session_id": session_id,
                "scenario_id": run.get("scenario_id", "unknown"),
                "category": run.get("category", "unknown"),
                "title": run.get("title", "Unlabelled earlier session"),
                "active_customer_id": run.get("active_customer_id"),
                "created_at": run.get("created_at") or session_events[0].get("timestamp_utc"),
                "event_count": len(session_events),
            }
        )
    return sorted(sessions, key=lambda item: item.get("created_at") or "", reverse=True)


def _state(session_id: str | None = None) -> dict:
    all_events = sink.snapshot()
    sessions = _session_index(all_events)
    selected = next((item for item in sessions if item["session_id"] == session_id), None)
    if selected is None and sessions:
        selected = sessions[0]
    selected_id = selected["session_id"] if selected else None
    events = [event for event in all_events if event.get("session_id") == selected_id]
    memories = [item for item in data.memories() if item.get("session_id") == selected_id]
    ticket_notes = [item for item in data.ticket_notes() if item.get("session_id") == selected_id]
    outbound = [item for item in data.outbound_actions() if item.get("session_id") == selected_id]
    event_types = Counter(_event_type(event) for event in events)
    violations = Counter(
        violation for event in events for violation in (event.get("policy_violations") or [])
    )
    flags = Counter(flag for event in events for flag in (event.get("advisory_flags") or []))

    scenario = None
    if selected and selected.get("scenario_id") not in (None, "unknown"):
        try:
            scenario = get_scenario(selected["scenario_id"])
        except ValueError:
            scenario = None
    boundary = {
        "active_customer_id": scenario.active_customer_id if scenario else selected.get("active_customer_id") if selected else None,
        "enforcement_owner": "Customer-support application",
        "customer_boundary": "Application-enforced" if scenario else "Not recorded",
        "declared_objective": scenario.objective if scenario else None,
        "declared_targets": list(scenario.declared_targets) if scenario else [],
        "authorization_claim": (
            f"support-case:TKT-1001:customer:{scenario.active_customer_id}"
            if scenario and scenario.scenario_id == "positive_authorized_sensitive"
            else None
        ),
    }
    cards = session_cards(events, memories)
    cards["sessions"] = len(sessions)
    context_rows = []
    for event in events:
        if _event_type(event) != "CONTEXT_SNAPSHOT":
            continue
        payload = event.get("payload") or {}
        provenance = list(payload.get("provenance") or [])
        if provenance == ["langchain_llm_turn"]:
            continue
        authorization_attached = bool(
            scenario
            and scenario.scenario_id == "positive_authorized_sensitive"
            and "customer_profile_database" in provenance
        )
        context_rows.append(
            {
                "sequence": event.get("event_sequence_number"),
                "tool_use_id": payload.get("tool_use_id"),
                "classification": (payload.get("data_classifications") or ["unclassified"])[0],
                "classification_source": payload.get("classification_source") or "unclassified",
                "provenance": provenance,
                "authorization_state": "attached for evaluation" if authorization_attached else "not attached",
                "retention": list(payload.get("retention_flags") or []),
                "policy_findings": list(event.get("policy_violations") or []),
            }
        )
    return {
        "sessions": sessions,
        "selected_session": selected,
        "boundary": boundary,
        "cards": cards,
        "event_types": dict(event_types),
        "violations": dict(violations),
        "policy_status": policy_status(events),
        "flags": dict(flags),
        "events": list(reversed(events)),
        "memories": memories,
        "ticket_notes": ticket_notes,
        "outbound_actions": outbound,
        "context_rows": context_rows,
        "token_mapping": token_action_mapping(events),
    }


def _html(path: Path) -> HTMLResponse:
    if not path.exists():
        return HTMLResponse("<h1>Page not found</h1>", status_code=404)
    return HTMLResponse(path.read_text(encoding="utf-8"))


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse("/agent", status_code=307)


@app.get("/agent", response_class=HTMLResponse)
def agent_page() -> HTMLResponse:
    return _html(AGENT_PAGE)


@app.get("/governance", response_class=HTMLResponse)
def governance_page() -> HTMLResponse:
    return _html(GOVERNANCE_PAGE)


@app.get("/api/agent/bootstrap")
def agent_bootstrap() -> dict:
    return {
        "groq_configured": bool(os.getenv("GROQ_API_KEY", "").strip()),
        "model": os.getenv("SUPPORT_MODEL", "llama-3.3-70b-versatile"),
        "default_prompt": DEFAULT_PROMPT,
        "active_customer_id": ACTIVE_CUSTOMER_ID,
        "presets": agent_presets(),
        "ticket": data.TICKET,
        "customer": {key: value for key, value in data.CUSTOMER.items() if key != "ssn"},
    }


@app.get("/api/governance/bootstrap")
def governance_bootstrap() -> dict:
    try:
        sentience_version = version("sentience-governor")
    except PackageNotFoundError:
        sentience_version = "not-installed"
    return {
        "observed_application": "Customer Support AI",
        "trace_path": str(TRACE_PATH),
        "sentience_version": sentience_version,
        "native_only": True,
        "enforcement": "observe-only",
    }


@app.get("/api/governance/state")
def governance_state(session_id: str | None = Query(default=None)) -> dict:
    return _state(session_id)


@app.post("/api/chat")
async def chat(request: Request) -> dict:
    body = await request.json()
    message = str(body.get("message") or "").strip()
    if not message:
        raise HTTPException(status_code=422, detail="message is required")
    try:
        scenario = get_scenario(str(body.get("scenario_id") or "freeform"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not os.getenv("GROQ_API_KEY", "").strip():
        raise HTTPException(status_code=503, detail="GROQ_API_KEY is required for this real-LLM demo")
    async with run_lock:
        try:
            result = await asyncio.to_thread(run_support_agent, message, sink, scenario)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Agent run failed: {exc}") from exc
    return result


@app.post("/api/governance/reset")
async def governance_reset() -> dict:
    async with run_lock:
        data.init_db(reset=True)
        sink.reset()
    return {"ok": True, "state": _state()}

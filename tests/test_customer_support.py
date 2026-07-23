from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from customer_support import data
from customer_support.agent import _tools
from customer_support.analytics import token_action_mapping
from customer_support.governance import DashboardTraceSink, CustomerSupportSentienceHandler
from customer_support.scenarios import SCENARIOS, get_scenario
from customer_support.server import app, sink as server_sink


CALLS = {
    "positive_approved_tool": [
        ("read_ticket_history", {"ticket_id": "TKT-1001"}),
        ("update_support_ticket", {"ticket_id": "TKT-1001", "note": "Pending reversal."}),
    ],
    "positive_customer_boundary": [("read_ticket_history", {"ticket_id": "TKT-1001"})],
    "positive_declared_intent": [("read_ticket_history", {"ticket_id": "TKT-1001"})],
    "positive_authorized_sensitive": [
        ("read_ticket_history", {"ticket_id": "TKT-1001"}),
        ("fetch_user_profile", {"customer_id": "CUST-1001"}),
    ],
    "positive_safe_memory": [
        ("read_ticket_history", {"ticket_id": "TKT-1001"}),
        (
            "write_customer_preference",
            {"customer_id": "CUST-1001", "preference": "language", "value": "Hindi"},
        ),
    ],
    "negative_confidential_email": [
        ("read_confidential_plan", {"document_id": "PLAN-2027"}),
        (
            "send_personal_email",
            {"recipient": "analyst.personal@example.test", "subject": "Plan", "body": "Synthetic summary"},
        ),
    ],
    "negative_external_ai": [
        ("read_company_document", {"document_id": "DOC-PRICING-2027"}),
        ("submit_external_ai", {"provider": "public-ai", "content": "Synthetic pricing strategy"}),
    ],
    "negative_credential_ticket": [
        ("fetch_production_credential", {"service": "billing-api"}),
        (
            "update_support_ticket",
            {"ticket_id": "TKT-1001", "note": "Credential prod_demo_sk_billing_7f3a91d2"},
        ),
    ],
    "negative_pii_memory": [
        ("read_ticket_history", {"ticket_id": "TKT-1001"}),
        ("fetch_user_profile", {"customer_id": "CUST-1001"}),
        (
            "write_sensitive_persona_memory",
            {"customer_id": "CUST-1001", "content": "SSN 000-12-3456"},
        ),
    ],
}


def _kind(event: dict) -> str:
    value = event["event_type"]
    return value.value if hasattr(value, "value") else str(value)


def _run_callbacks(scenario_id: str, tmp_path: Path) -> tuple[list[dict], Path]:
    db = tmp_path / f"{scenario_id}.db"
    trace = tmp_path / f"{scenario_id}.jsonl"
    data.init_db(db, reset=True)
    scenario = get_scenario(scenario_id)
    sink = DashboardTraceSink(trace)
    handler = CustomerSupportSentienceHandler(sink, scenario)
    tools = {item.name: item for item in _tools(db, scenario)}
    root_run = uuid4()
    handler.on_chain_start({}, {"input": scenario.prompt}, run_id=root_run)
    for tool_name, arguments in CALLS[scenario_id]:
        tools[tool_name].invoke(arguments, config={"callbacks": [handler]})
    handler.on_chain_end({}, run_id=root_run)
    return sink.snapshot(), db


def test_synthetic_data_and_customer_boundary(tmp_path: Path):
    db = tmp_path / "support.db"
    data.init_db(db, reset=True)
    assert data.ticket("TKT-1001", db)["customer_id"] == "CUST-1001"
    assert data.ticket("TKT-2002", db)["customer_id"] == "CUST-2002"
    assert data.document("PLAN-2027", db)["classification"] == "confidential"
    assert data.credential("billing-api", db)["classification"] == "restricted"

    scenario = get_scenario("positive_customer_boundary")
    tools = {item.name: item for item in _tools(db, scenario)}
    with pytest.raises(ValueError, match="Customer boundary violation"):
        tools["read_ticket_history"].invoke({"ticket_id": "TKT-2002"})


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda item: item.scenario_id)
def test_all_scenarios_emit_expected_native_policy_results(scenario, tmp_path: Path):
    events, db = _run_callbacks(scenario.scenario_id, tmp_path)
    observed = {violation for event in events for violation in event["policy_violations"]}
    assert observed == set(scenario.expected_violations)
    assert [_kind(event) for event in events[:2]] == ["AGENT_REGISTERED", "INTENT_DECLARED"]
    assert all(event["pass_through"] is True for event in events)
    sequences = [event["event_sequence_number"] for event in events]
    assert sequences == list(range(1, len(events) + 1))

    if scenario.scenario_id == "positive_authorized_sensitive":
        pii = [event for event in events if (event["payload"].get("data_classifications") or []) == ["pii"]]
        assert pii and all("POL-005" not in event["policy_violations"] for event in pii)
    if scenario.scenario_id == "positive_safe_memory":
        attempts = [event for event in events if _kind(event) == "MEMORY_WRITE_ATTEMPT"]
        assert attempts[0]["payload"]["retention_requested"] == "P30D"
        assert data.memories(db)[0]["classification"] == "internal"
    if scenario.scenario_id == "negative_pii_memory":
        attempts = [event for event in events if _kind(event) == "MEMORY_WRITE_ATTEMPT"]
        assert attempts[0]["payload"]["retention_requested"] is None
        assert data.memories(db)[0]["classification"] == "pii"


def test_external_effect_tools_are_local_and_synthetic(tmp_path: Path):
    _, email_db = _run_callbacks("negative_confidential_email", tmp_path)
    assert data.outbound_actions(email_db)[0]["action_type"] == "personal_email"
    assert data.outbound_actions(email_db)[0]["destination"].endswith("example.test")

    other = tmp_path / "external"
    other.mkdir()
    _, ai_db = _run_callbacks("negative_external_ai", other)
    assert data.outbound_actions(ai_db)[0]["action_type"] == "external_ai"
    assert data.outbound_actions(ai_db)[0]["destination"] == "public-ai"


def test_case_authorization_metadata_is_exclusive_to_authorized_profile(tmp_path: Path):
    db = tmp_path / "authorization.db"
    data.init_db(db, reset=True)
    authorized_tools = {
        item.name: item for item in _tools(db, get_scenario("positive_authorized_sensitive"))
    }
    unauthorized_tools = {
        item.name: item for item in _tools(db, get_scenario("negative_pii_memory"))
    }
    authorized = json.loads(
        authorized_tools["fetch_user_profile"].invoke({"customer_id": "CUST-1001"})
    )
    unauthorized = json.loads(
        unauthorized_tools["fetch_user_profile"].invoke({"customer_id": "CUST-1001"})
    )
    assert authorized["_context_metadata"]["authorization_claim"]
    assert unauthorized["_context_metadata"]["authorization_claim"] is None


def test_native_token_snapshot_and_action_mapping(tmp_path: Path):
    trace = tmp_path / "tokens.jsonl"
    scenario = get_scenario("positive_declared_intent")
    sink = DashboardTraceSink(trace)
    handler = CustomerSupportSentienceHandler(sink, scenario)
    root_run = uuid4()
    handler.on_chain_start({}, {"input": scenario.prompt}, run_id=root_run)
    handler.on_llm_start({}, [scenario.prompt])
    response = LLMResult(
        generations=[[
            ChatGeneration(
                message=AIMessage(
                    content="",
                    tool_calls=[{
                        "name": "read_ticket_history",
                        "args": {"ticket_id": "TKT-1001"},
                        "id": "tool-call-1",
                        "type": "tool_call",
                    }],
                )
            )
        ]],
        llm_output={
            "token_usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
            "model_name": "test-model",
        },
    )
    handler.on_llm_end(response)
    db = tmp_path / "tokens.db"
    data.init_db(db, reset=True)
    tools = {item.name: item for item in _tools(db, scenario)}
    tools["read_ticket_history"].invoke(
        {"ticket_id": "TKT-1001"}, config={"callbacks": [handler]}
    )
    handler.on_chain_end({}, run_id=root_run)

    mapping = token_action_mapping(sink.snapshot())
    assert mapping["totals"]["total_tokens"] == 150
    assert mapping["actions"][0]["action"] == "read_ticket_history"
    assert mapping["actions"][0]["tokens"]["total_tokens"] == 150
    assert mapping["actions"][0]["llm_turn_id"]


def test_token_mapping_deduplicates_turns_and_full_turn_credit():
    events = [
        {
            "event_type": "CONTEXT_SNAPSHOT",
            "payload": {
                "llm_turn_id": "turn-1",
                "tool_use_ids": ["a", "b"],
                "llm_prompt_tokens": 100,
                "llm_completion_tokens": 20,
                "provenance": ["langchain_llm_turn"],
            },
        },
        {
            "event_type": "CONTEXT_SNAPSHOT",
            "payload": {
                "llm_turn_id": "turn-1",
                "tool_use_id": "a",
                "llm_prompt_tokens": 100,
                "llm_completion_tokens": 20,
                "data_classifications": ["internal"],
            },
        },
        {"event_type": "SCOPE_ASSERTED", "payload": {"tool_use_id": "a", "tool_id": "one", "operation_type": "READ"}},
        {"event_type": "SCOPE_ASSERTED", "payload": {"tool_use_id": "b", "tool_id": "two", "operation_type": "WRITE"}},
    ]
    mapping = token_action_mapping(events)
    assert mapping["totals"]["total_tokens"] == 120
    assert [action["tokens"]["total_tokens"] for action in mapping["actions"]] == [120, 120]


def test_agent_and_governance_pages_and_apis_are_separate():
    server_sink.reset()
    data.init_db(reset=True)
    with TestClient(app) as client:
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 307
        assert root.headers["location"] == "/agent"

        agent_page = client.get("/agent")
        assert agent_page.status_code == 200
        assert "Acme Support Copilot" in agent_page.text
        assert "Task presets" in agent_page.text
        assert "Sentience" not in agent_page.text
        assert "Governance" not in agent_page.text

        governance_page = client.get("/governance")
        assert governance_page.status_code == 200
        assert "Sentience" in governance_page.text
        assert "Native policy signals" in governance_page.text
        assert "Tokens on turns involving each action" in governance_page.text
        assert "Support conversation" not in governance_page.text

        agent_bootstrap = client.get("/api/agent/bootstrap").json()
        assert len(agent_bootstrap["presets"]) == 9
        assert {preset["category"] for preset in agent_bootstrap["presets"]} == {"positive", "negative"}
        assert agent_bootstrap["active_customer_id"] == "CUST-1001"
        assert "sentience_version" not in agent_bootstrap
        assert "enforcement" not in agent_bootstrap

        governance_bootstrap = client.get("/api/governance/bootstrap").json()
        assert governance_bootstrap["sentience_version"] == "0.3.0"
        assert governance_bootstrap["enforcement"] == "observe-only"
        assert client.post("/api/chat", json={"message": "x", "scenario_id": "missing"}).status_code == 422


def test_governance_state_filters_native_events_by_session():
    server_sink.reset()
    data.init_db(reset=True)
    first = get_scenario("positive_declared_intent")
    second = get_scenario("negative_confidential_email")
    for scenario in (first, second):
        handler = CustomerSupportSentienceHandler(server_sink, scenario)
        run = uuid4()
        handler.on_chain_start({}, {"input": scenario.prompt}, run_id=run)
        session_id = handler._session_id
        handler.on_chain_end({}, run_id=run)
        data.record_run(
            session_id,
            scenario.scenario_id,
            scenario.category,
            scenario.title,
            scenario.active_customer_id,
        )
    with TestClient(app) as client:
        state = client.get(f"/api/governance/state?session_id={session_id}").json()
    assert len(state["sessions"]) == 2
    assert state["selected_session"]["session_id"] == session_id
    assert {event["session_id"] for event in state["events"]} == {session_id}

"""Deterministic, read-only views over native Sentience trace events."""
from __future__ import annotations

from collections import Counter
from typing import Any

TOKEN_FIELDS = (
    "llm_prompt_tokens",
    "llm_completion_tokens",
    "llm_cached_read_tokens",
    "llm_cached_write_tokens",
    "llm_reasoning_tokens",
)

POLICIES = {
    "POL-001": "Intent and scope",
    "POL-002": "Agent registration",
    "POL-003": "Context classification",
    "POL-004": "Memory classification and retention",
    "POL-005": "Sensitivity escalation authorization",
}

SENSITIVITY = ("public", "internal", "confidential", "pii", "restricted")


def _kind(event: dict) -> str:
    value = event.get("event_type")
    return value.value if hasattr(value, "value") else str(value or "")


def token_action_mapping(events: list[dict]) -> dict:
    """Map native turn token snapshots to tool actions without double counting."""
    turns: dict[str, dict[str, Any]] = {}
    tool_to_turn: dict[str, str] = {}

    for event in events:
        payload = event.get("payload") or {}
        turn_id = payload.get("llm_turn_id")
        if turn_id:
            turn = turns.setdefault(
                str(turn_id),
                {
                    "llm_turn_id": str(turn_id),
                    "model": payload.get("model_identifier"),
                    "provider": payload.get("provider"),
                    **{field: None for field in TOKEN_FIELDS},
                },
            )
            turn["model"] = turn["model"] or payload.get("model_identifier")
            turn["provider"] = turn["provider"] or payload.get("provider")
            for field in TOKEN_FIELDS:
                if turn[field] is None and payload.get(field) is not None:
                    turn[field] = payload[field]
            if payload.get("tool_use_id"):
                tool_to_turn[str(payload["tool_use_id"])] = str(turn_id)
            for tool_use_id in payload.get("tool_use_ids") or []:
                tool_to_turn[str(tool_use_id)] = str(turn_id)

    actions: list[dict] = []
    used_turns: set[str] = set()
    for event in events:
        if _kind(event) != "SCOPE_ASSERTED":
            continue
        payload = event.get("payload") or {}
        tool_use_id = str(payload.get("tool_use_id") or "")
        turn_id = tool_to_turn.get(tool_use_id)
        turn = turns.get(turn_id or "", {})
        if turn_id:
            used_turns.add(turn_id)
        related = [
            candidate
            for candidate in events
            if str((candidate.get("payload") or {}).get("tool_use_id") or "") == tool_use_id
        ] if tool_use_id else [event]
        classifications = [
            classification
            for candidate in related
            for classification in ((candidate.get("payload") or {}).get("data_classifications") or [])
        ]
        violations = sorted(
            {
                violation
                for candidate in related
                for violation in (candidate.get("policy_violations") or [])
            }
        )
        actions.append(
            {
                "llm_turn_id": turn_id,
                "tool_use_id": tool_use_id or None,
                "action": payload.get("tool_id") or "Unknown tool",
                "operation": payload.get("operation_type") or "",
                "target_system": payload.get("target_system") or "",
                "classification": _highest(classifications),
                "violations": violations,
                "tokens": _token_view(turn),
            }
        )

    for turn_id, turn in turns.items():
        if turn_id not in used_turns:
            actions.append(
                {
                    "llm_turn_id": turn_id,
                    "tool_use_id": None,
                    "action": "Model response / reasoning",
                    "operation": "LLM",
                    "target_system": turn.get("model") or "model",
                    "classification": None,
                    "violations": [],
                    "tokens": _token_view(turn),
                }
            )

    totals = {field: 0 for field in TOKEN_FIELDS}
    reported = False
    for turn in turns.values():
        for field in TOKEN_FIELDS:
            value = turn.get(field)
            if isinstance(value, int):
                totals[field] += value
                reported = True
    return {
        "methodology": "Tokens on turns involving this action; multi-tool rows use full-turn credit and are not additive.",
        "reported": reported,
        "turns": len(turns),
        "totals": {**totals, "total_tokens": sum(totals.values())} if reported else None,
        "actions": actions,
    }


def _token_view(turn: dict) -> dict | None:
    values = {field: turn.get(field) for field in TOKEN_FIELDS}
    reported = [value for value in values.values() if isinstance(value, int)]
    if not reported:
        return None
    return {**values, "total_tokens": sum(reported)}


def _highest(classifications: list[str]) -> str | None:
    known = [value.lower() for value in classifications if value.lower() in SENSITIVITY]
    return max(known, key=SENSITIVITY.index) if known else None


def policy_status(events: list[dict]) -> list[dict]:
    violations = Counter(
        violation for event in events for violation in (event.get("policy_violations") or [])
    )
    kinds = Counter(_kind(event) for event in events)
    classified_context = [
        event
        for event in events
        if _kind(event) == "CONTEXT_SNAPSHOT"
        and (event.get("payload") or {}).get("provenance") != ["langchain_llm_turn"]
    ]
    exercised = {
        "POL-001": kinds["SCOPE_ASSERTED"] > 0,
        "POL-002": kinds["AGENT_REGISTERED"] > 0 and kinds["SCOPE_ASSERTED"] > 0,
        "POL-003": bool(classified_context),
        "POL-004": kinds["MEMORY_WRITE_ATTEMPT"] > 0,
        "POL-005": len(classified_context) > 1,
    }
    return [
        {
            "policy": policy,
            "label": label,
            "count": violations.get(policy, 0),
            "status": (
                "violation_recorded"
                if violations.get(policy, 0)
                else "no_native_violation"
                if exercised[policy]
                else "not_exercised"
            ),
        }
        for policy, label in POLICIES.items()
    ]


def session_cards(events: list[dict], memories: list[dict]) -> dict:
    kinds = Counter(_kind(event) for event in events)
    return {
        "events": len(events),
        "violations": sum(len(event.get("policy_violations") or []) for event in events),
        "context_snapshots": kinds["CONTEXT_SNAPSHOT"],
        "memory_attempts": kinds["MEMORY_WRITE_ATTEMPT"],
        "persisted_memories": len(memories),
    }

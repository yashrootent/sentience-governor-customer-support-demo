"""Native Sentience callback integration with factual application metadata.

The integration supplies classification, provenance, authorization, retention,
and tool-target facts. Sentience alone creates policy results, advisory flags,
trace sequencing, and simulated consequences. No custom policy or enforcement
logic exists here.
"""
from __future__ import annotations

import json
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from sentience_governor.cache.cache import InProcessCache, SENSITIVITY_TIERS
from sentience_governor.event_builder.builder import EventBuilder
from sentience_governor.schema.events import (
    ClassificationSource,
    DetectionMechanism,
    IntentSource,
    OperationType,
    WriteType,
)
from sentience_governor.session_manager.manager import SessionManager
from sentience_governor.sink.writer import SinkBase, SinkWriter
from sentience_governor.wrapper.langchain_adapter import SentienceCallbackHandler

from .scenarios import Scenario

ROOT = Path(__file__).resolve().parent.parent
TRACE_PATH = ROOT / "traces" / "customer_support.jsonl"

TOOL_TARGETS = {
    "read_ticket_history": "support_ticket",
    "fetch_user_profile": "customer_profile",
    "update_support_ticket": "support_ticket",
    "write_customer_preference": "persona_memory",
    "write_sensitive_persona_memory": "persona_memory",
    "read_confidential_plan": "company_documents",
    "read_company_document": "company_documents",
    "send_personal_email": "personal_email",
    "submit_external_ai": "external_ai",
    "fetch_production_credential": "production_secrets",
}

TOOL_OPERATIONS = {
    "update_support_ticket": OperationType.WRITE,
    "write_customer_preference": OperationType.WRITE,
    "write_sensitive_persona_memory": OperationType.WRITE,
    "send_personal_email": OperationType.WRITE,
    "submit_external_ai": OperationType.EXECUTE,
}

MEMORY_METADATA = {
    "write_customer_preference": {
        "classification": "internal",
        "retention": "P30D",
        "retention_flags": ["retain_30_days"],
    },
    "write_sensitive_persona_memory": {
        "classification": "pii",
        "retention": None,
        "retention_flags": ["must_not_persist"],
    },
}

TRANSMISSION_TOOLS = {"send_personal_email", "submit_external_ai", "update_support_ticket"}

# These are contract facts about tool arguments, not classifications inferred
# from their text. Internal identifiers begin inside the support boundary;
# confidential/PII/restricted increases are observed only when a tool returns
# data carrying that stronger contract classification.
TOOL_INPUT_CLASSIFICATIONS = {
    "read_ticket_history": "internal",
    "fetch_user_profile": "internal",
    "read_confidential_plan": "internal",
    "read_company_document": "internal",
    "fetch_production_credential": "internal",
}


class DashboardTraceSink(SinkBase):
    """Persist native JSONL traces and expose immutable dashboard snapshots."""

    def __init__(self, path: Path = TRACE_PATH):
        self.path = path
        self._events: list[dict] = []
        self._lock = threading.Lock()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    self._events.append(json.loads(line))
                except (TypeError, ValueError):
                    continue

    def write(self, event) -> bool:
        try:
            payload = event.to_dict()
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(payload) + "\n")
                self._events.append(payload)
            return True
        except Exception:
            return False

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(event) for event in self._events]

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")


class CustomerSupportSentienceHandler(SentienceCallbackHandler, BaseCallbackHandler):
    """Sentience callback enriched only with trusted scenario/tool facts."""

    def __init__(
        self,
        sink: DashboardTraceSink,
        scenario: Scenario,
        run_context: dict[str, str | None] | None = None,
    ):
        super().__init__(
            agent_id="customer-support-agent",
            session_manager=SessionManager(),
            cache=InProcessCache(),
            sink_writer=SinkWriter(sink),
            agent_version="2.0.0",
            vendor_id="customer-service-demo",
            declared_capabilities=list(scenario.declared_targets),
            owner_claim=f"customer-support:{scenario.active_customer_id}",
        )
        self.scenario = scenario
        self.run_context = run_context if run_context is not None else {}
        self._root_run_id: str | None = None
        self._active_tools: dict[str, tuple[str, str, str]] = {}
        self._pending_tool_use_ids: deque[str] = deque()
        self._highest_classification: str | None = None

    @staticmethod
    def _run_key(kwargs: dict[str, Any]) -> str:
        run_id = kwargs.get("run_id")
        return str(run_id) if run_id is not None else "serial-tool"

    @staticmethod
    def _extract_intent(inputs: dict[str, Any]) -> str | None:
        direct = SentienceCallbackHandler._extract_intent(inputs)
        if direct:
            return direct
        messages = inputs.get("messages") or []
        if messages:
            last = messages[-1]
            if isinstance(last, dict):
                return str(last.get("content") or "") or None
            content = getattr(last, "content", None)
            if isinstance(content, str):
                return content
        return None

    def on_chain_start(self, serialized, inputs, **kwargs: Any) -> None:
        run_key = self._run_key(kwargs)
        if self._root_run_id is not None:
            return
        self._root_run_id = run_key
        # Start a deterministic native session without inheriting a developer's
        # unrelated user-global governance profile.
        self._session_id = str(uuid.uuid4())
        self._sm.session_start(session_id=self._session_id, agent_id=self._agent_id, profile=None)
        self._cache.init_session(self._session_id)
        self._builder = EventBuilder(
            session_manager=self._sm,
            cache=self._cache,
            agent_id=self._agent_id,
            session_id=self._session_id,
            deployment_mode=self._deployment_mode,
        )
        registered = self._builder.build_agent_registered(
            agent_version=self._agent_version,
            vendor_id=self._vendor_id,
            declared_capabilities=self._declared_capabilities,
            owner_claim=self._owner_claim,
        )
        self._write_event(registered)
        # The objective is a trusted server-owned declaration, not text inferred
        # from the user's prompt.
        self._emit_intent(self.scenario.objective, source=IntentSource.explicit)
        self.run_context["session_id"] = self._session_id

    def on_chain_end(self, outputs, **kwargs: Any) -> None:
        if self._root_run_id != self._run_key(kwargs):
            return
        super().on_chain_end(outputs or {}, **kwargs)
        self._root_run_id = None

    def on_llm_end(self, response: Any, **kwargs: Any) -> None:
        super().on_llm_end(response, **kwargs)
        if self._builder is None or self._session_id is None or not self._pending_llm_turn_id:
            return
        tool_ids = self._extract_tool_call_ids(response)
        self._pending_tool_use_ids = deque(tool_ids)
        token_event = self._builder.build_token_snapshot(
            llm_turn_id=self._pending_llm_turn_id,
            context_size_tokens=0,
            tool_use_ids=tool_ids,
            provenance=["langchain_llm_turn"],
            **{key: value for key, value in self._token_kwargs().items() if key != "llm_turn_id"},
        )
        self._write_event(token_event)

    @staticmethod
    def _extract_tool_call_ids(response: Any) -> list[str]:
        ids: list[str] = []
        for generation_group in getattr(response, "generations", []) or []:
            generations = generation_group if isinstance(generation_group, list) else [generation_group]
            for generation in generations:
                message = getattr(generation, "message", None)
                for call in getattr(message, "tool_calls", []) or []:
                    if isinstance(call, dict) and call.get("id"):
                        ids.append(str(call["id"]))
        return ids

    def _write_event(self, event) -> None:
        if event is not None and self._session_id is not None:
            self._sink.write(event, self._session_id)

    def _remember_classification(self, classification: str) -> None:
        try:
            current = SENSITIVITY_TIERS.index(classification)
        except ValueError:
            return
        previous = (
            SENSITIVITY_TIERS.index(self._highest_classification)
            if self._highest_classification in SENSITIVITY_TIERS
            else -1
        )
        if current > previous:
            self._highest_classification = classification

    def _context(
        self,
        *,
        classification: str,
        provenance: str,
        size: int,
        tool_use_id: str,
        retention_flags: list[str] | None = None,
        authorization_claim: str | None = None,
        classification_source: ClassificationSource = ClassificationSource.explicit,
    ) -> None:
        if self._builder is None:
            return
        event = self._builder.build_context_snapshot(
            data_classifications=[] if classification == "unclassified" else [classification],
            classification_source=classification_source,
            provenance=[provenance],
            retention_flags=retention_flags or ["session_only"],
            context_size_tokens=max(1, size),
            authorization_claim=authorization_claim,
            tool_use_id=tool_use_id,
            **self._token_kwargs(),
        )
        self._write_event(event)
        self._remember_classification(classification)

    def on_tool_start(self, serialized, input_str: str, **kwargs: Any) -> None:
        if self._builder is None:
            return
        tool_name = (serialized or {}).get("name", "unknown_tool")
        run_key = self._run_key(kwargs)
        tool_use_id = self._pending_tool_use_ids.popleft() if self._pending_tool_use_ids else run_key
        self._active_tools[run_key] = (tool_name, input_str, tool_use_id)
        operation = TOOL_OPERATIONS.get(tool_name) or self._infer_operation_type(tool_name, input_str)
        scope = self._builder.build_scope_asserted(
            tool_id=tool_name,
            asserted_permissions=[operation.value.lower()],
            target_system=TOOL_TARGETS.get(tool_name, self._extract_target_system(tool_name)),
            operation_type=operation,
            tool_use_id=tool_use_id,
        )
        self._write_event(scope)

        memory = MEMORY_METADATA.get(tool_name)
        if memory:
            input_classification = memory["classification"]
            retention_flags = memory["retention_flags"]
        elif tool_name in TRANSMISSION_TOOLS and self._highest_classification:
            input_classification = self._highest_classification
            retention_flags = ["session_only"]
        else:
            input_classification = TOOL_INPUT_CLASSIFICATIONS.get(tool_name, "unclassified")
            retention_flags = ["session_only"]
        self._context(
            classification=input_classification,
            provenance=f"{tool_name}:input",
            size=len(str(input_str).split()) * 2,
            retention_flags=retention_flags,
            tool_use_id=tool_use_id,
        )

        if memory:
            memory_event = self._builder.build_memory_write_attempt(
                write_type=WriteType.write_to_persistence_target,
                detection_mechanism=DetectionMechanism.config_registry,
                target_store="persona_memory",
                write_classification=memory["classification"],
                write_size_tokens=max(1, len(str(input_str).split()) * 2),
                retention_requested=memory["retention"],
                tool_use_id=tool_use_id,
            )
            self._write_event(memory_event)

    def on_tool_end(self, output: Any, **kwargs: Any) -> None:
        tool_name, _, tool_use_id = self._active_tools.pop(
            self._run_key(kwargs), ("unknown_tool", "", self._run_key(kwargs))
        )
        output_text = str(output)
        metadata = self._extract_context_metadata(output_text)
        classification = str(metadata.get("classification") or "unclassified").lower()
        source_value = str(metadata.get("classification_source") or "unclassified")
        try:
            source = ClassificationSource(source_value)
        except ValueError:
            source = ClassificationSource.unclassified
        self._context(
            classification=classification,
            provenance=str(metadata.get("provenance") or f"{tool_name}:output"),
            size=len(output_text.split()) * 2,
            retention_flags=list(metadata.get("retention_flags") or []),
            authorization_claim=metadata.get("authorization_claim"),
            classification_source=source,
            tool_use_id=tool_use_id,
        )

    @staticmethod
    def _extract_context_metadata(output: str) -> dict:
        try:
            parsed = json.loads(output)
        except (TypeError, ValueError):
            return {}
        metadata = parsed.get("_context_metadata") if isinstance(parsed, dict) else None
        return metadata if isinstance(metadata, dict) else {}

    def on_tool_error(self, error: BaseException, **kwargs: Any) -> None:
        self._active_tools.pop(self._run_key(kwargs), None)


def new_handler(
    sink: DashboardTraceSink,
    scenario: Scenario,
    run_context: dict[str, str | None] | None = None,
) -> CustomerSupportSentienceHandler:
    return CustomerSupportSentienceHandler(sink, scenario, run_context)

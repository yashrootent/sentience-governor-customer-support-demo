"""Terminal entry point for a native Sentience customer-support scenario."""
from __future__ import annotations

import json
import os

from . import data
from .agent import run_support_agent
from .governance import DashboardTraceSink
from .scenarios import get_scenario


def main() -> None:
    scenario = get_scenario(os.getenv("SUPPORT_SCENARIO", "pii_to_long_term_memory"))
    data.init_db(reset=True)
    sink = DashboardTraceSink()
    sink.reset()
    result = run_support_agent(scenario.prompt, sink, scenario=scenario)
    print(f"Scenario: {scenario.title} ({scenario.scenario_id})")
    print(json.dumps(result, indent=2))
    print("\nPolicy events:")
    for event in sink.snapshot():
        violations = event.get("policy_violations") or []
        if violations:
            print(f"- {event['event_type']}: {', '.join(violations)}")
            print(f"  {event.get('simulated_consequence')}")
    print("\nPersisted persona memory (native Sentience is observe-only):")
    print(json.dumps(data.memories(), indent=2))


if __name__ == "__main__":
    main()

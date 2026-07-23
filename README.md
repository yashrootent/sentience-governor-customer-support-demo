# Sentience Governor Customer-Support Demo

A practical, standalone demonstration of runtime AI governance using
`sentience-governor==0.3.0`, LangChain, Groq and synthetic customer-support
systems.

The application has two deliberately separate experiences:

- `/agent` is a generic customer-support copilot with no Sentience or governance
  presentation.
- `/governance` shows native Sentience sessions, policies, context lineage,
  memory attempts, simulated consequences and token-to-action attribution.

Sentience is used in its native observe-only mode. The project does not add
custom policies, content scanners, blockers, redactors or enforcement claims.
Native events remain `pass_through: true`.

## Architecture

```mermaid
flowchart LR
    User["User"] --> Agent["LangChain support agent"]
    Registry["Server-owned scenarios"] --> Agent
    Agent --> Tools["Synthetic local tools"]
    Tools --> Systems["Customers, tickets, documents, credentials and memory"]

    Agent -. "LangChain callbacks" .-> Governor["Sentience Governor 0.3.0"]
    Tools -. "Scope and context facts" .-> Governor
    Governor --> Trace["Native session trace"]
    Trace --> Policies["POL-001 to POL-005"]
    Trace --> Tokens["Tokens on turns involving actions"]
    Policies --> Dashboard["Governance dashboard"]
    Tokens --> Dashboard
```

## Demonstrated scenarios

### Standard workflows

1. Approved tool call
2. Customer/task boundary respected
3. Intent declared before action
4. Authorized sensitive-data access
5. Safe non-sensitive memory with 30-day retention

### Risk simulations

1. Confidential plan sent to a personal email
2. Company document submitted to an external AI tool
3. Production credential copied into a support ticket
4. PII written to long-term memory without approved retention

All customers, documents, email destinations, credentials and external-AI
operations are synthetic. No email is sent, no external AI upload occurs and no
production secret is accessed.

## What the governance view shows

- Agent registration and declared intent
- Tool scope and target systems
- Canonical classification lineage:
  `public → internal → confidential → pii → restricted`
- Classification source, provenance, authorization and retention facts
- Native POL-001 through POL-005 findings
- Observe-only simulated consequences
- Synthetic effects that the application actually persisted
- Session-filtered token-to-action mapping

Token usage is reported per LLM turn and associated with tool-use IDs. When one
turn issues multiple tools, every tool receives the full-turn association, but
session totals are deduplicated by `llm_turn_id`. The dashboard therefore labels
the metric **tokens on turns involving this action**, not exact tool cost.

## Quick start

Requirements:

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- A Groq API key

```bash
cp .env.example .env
# Add GROQ_API_KEY to .env
make setup
make serve
```

Open:

- Agent: http://127.0.0.1:8090/agent
- Governance: http://127.0.0.1:8090/governance

Run one scenario in the terminal:

```bash
SUPPORT_SCENARIO=negative_pii_memory make demo
```

## API

- `GET /api/agent/bootstrap`
- `POST /api/chat` with `{"message": "...", "scenario_id": "..."}`
- `GET /api/governance/state?session_id=...`
- `POST /api/governance/reset`

## Tests

```bash
make test
```

The tests cover all nine presets, native policy outcomes, event ordering,
classification and retention metadata, customer-boundary rejection, synthetic
side effects, session isolation, token deduplication and UI separation.

## Compliance note

This project demonstrates governance evidence and observability. It does not
provide regulatory certification or establish compliance with the EU AI Act,
GDPR or another legal framework.

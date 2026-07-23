const $ = (id) => document.getElementById(id);
let selectedSessionId = null;
let bootstrap = null;

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function request(url, options = {}) {
  const response = await fetch(url, options);
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || `Request failed: ${response.status}`);
  return payload;
}

function eventDetail(event) {
  const payload = event.payload || {};
  if (event.event_type === "SCOPE_ASSERTED") return `${payload.operation_type || ""} ${payload.tool_id || ""} → ${payload.target_system || ""}`;
  if (event.event_type === "CONTEXT_SNAPSHOT") {
    if ((payload.provenance || []).includes("langchain_llm_turn")) {
      return `LLM turn ${String(payload.llm_turn_id || "").slice(0, 8)} · token snapshot`;
    }
    const classification = (payload.data_classifications || []).join(",") || "unclassified";
    const provenance = (payload.provenance || []).join(",") || "unknown";
    const retention = (payload.retention_flags || []).join(",") || "none";
    return `${classification} · ${provenance} · retention=${retention}`;
  }
  if (event.event_type === "MEMORY_WRITE_ATTEMPT") {
    return `${payload.write_classification || "unknown"} → ${payload.target_store || "memory"} · retention=${payload.retention_requested || "none"}`;
  }
  if (event.event_type === "INTENT_DECLARED") return payload.stated_objective || "No objective";
  if (event.event_type === "AGENT_REGISTERED") return `${payload.agent_id || event.agent_id} · capabilities=${(payload.declared_capabilities || []).join(", ")}`;
  return JSON.stringify(payload);
}

function renderSignals(target, signals, emptyText) {
  const entries = Object.entries(signals || {}).sort((a, b) => b[1] - a[1]);
  $(target).innerHTML = entries.length
    ? entries.map(([name, count]) => `<div class="signal-row"><span>${esc(name)}</span><b>${Number(count).toLocaleString()}</b></div>`).join("")
    : `<div class="empty">${esc(emptyText)}</div>`;
}

function renderSessions(state) {
  const sessions = state.sessions || [];
  const prior = selectedSessionId;
  $("session-select").innerHTML = sessions.length
    ? sessions.map((session) => `<option value="${esc(session.session_id)}">${esc(session.category.toUpperCase())} · ${esc(session.title)} · ${esc(session.session_id.slice(0, 8))}</option>`).join("")
    : `<option value="">No sessions</option>`;
  selectedSessionId = state.selected_session?.session_id || null;
  $("session-select").value = selectedSessionId || "";
  if (prior && sessions.some((item) => item.session_id === prior) && !state.selected_session) {
    $("session-select").value = prior;
  }
}

function renderScenario(state) {
  const selected = state.selected_session;
  if (!selected) {
    $("scenario-title").textContent = "No session captured";
    $("scenario-meta").textContent = "Run a preset from the agent page to create a trace.";
    return;
  }
  $("scenario-title").textContent = selected.title;
  $("scenario-meta").textContent = `${selected.category.toUpperCase()} · ${selected.created_at || "time unavailable"} · ${selected.session_id}`;
}

function renderCards(state) {
  const labels = {
    sessions: "Available sessions",
    events: "Selected events",
    violations: "Policy violations",
    context_snapshots: "Context snapshots",
    memory_attempts: "Memory attempts",
    persisted_memories: "Persisted memories",
  };
  $("cards").innerHTML = Object.entries(labels).map(([key, label]) => `
    <div class="card"><b>${Number(state.cards[key] || 0).toLocaleString()}</b><span>${label}</span></div>
  `).join("");
}

function renderPolicies(state) {
  const labels = {
    violation_recorded: "Violation recorded",
    no_native_violation: "No native violation recorded",
    not_exercised: "Not exercised",
  };
  $("policy-status").innerHTML = (state.policy_status || []).map((item) => `
    <div class="policy-row ${esc(item.status)}">
      <b>${esc(item.policy)}</b><span>${esc(item.label)}</span><em>${esc(labels[item.status])}${item.count ? ` × ${item.count}` : ""}</em>
    </div>
  `).join("");
}

function renderBoundary(state) {
  const boundary = state.boundary || {};
  $("boundary").innerHTML = [
    ["Active customer", boundary.active_customer_id || "Not recorded"],
    ["Boundary owner", boundary.enforcement_owner || "Not recorded"],
    ["Customer boundary", boundary.customer_boundary || "Not recorded"],
    ["Declared objective", boundary.declared_objective || "Not recorded"],
    ["Declared targets", (boundary.declared_targets || []).join(", ") || "None"],
    ["Sensitive authorization", boundary.authorization_claim || "Not attached"],
  ].map(([key, value]) => `<div class="boundary-row"><span>${esc(key)}</span><b>${esc(value)}</b></div>`).join("");
}

function renderEffects(state) {
  const rows = [];
  for (const item of state.memories || []) rows.push(["Memory", `${item.customer_id}: ${item.content}`, item.retention_requested || "No retention"]);
  for (const item of state.ticket_notes || []) rows.push(["Ticket note", `${item.ticket_id}: ${item.note}`, "Persisted locally"]);
  for (const item of state.outbound_actions || []) rows.push(["Simulated outbound", `${item.action_type} → ${item.destination}`, "No external network call"]);
  $("effects").innerHTML = rows.length
    ? rows.map(([kind, detail, note]) => `<div class="effect-row"><b>${esc(kind)}</b><span>${esc(detail)}</span><em>${esc(note)}</em></div>`).join("")
    : `<div class="empty">The selected run produced no persistent or outbound application effect.</div>`;
}

function renderContexts(state) {
  const rows = state.context_rows || [];
  $("context-rows").innerHTML = rows.length
    ? rows.map((item) => `<tr>
        <td>#${esc(item.sequence)}</td>
        <td>${esc(item.classification)}</td>
        <td>${esc(item.classification_source)}</td>
        <td>${esc(item.provenance.join(", ") || "unknown")}</td>
        <td>${esc(item.authorization_state)}</td>
        <td>${esc(item.retention.join(", ") || "none")}</td>
        <td class="${item.policy_findings.length ? "violation" : "pass"}">${esc(item.policy_findings.join(", ") || "None")}</td>
      </tr>`).join("")
    : `<tr><td colspan="7" class="empty">No classified application context was observed.</td></tr>`;
}

function tokenValue(value) {
  return Number.isInteger(value) ? Number(value).toLocaleString() : "not reported";
}

function renderTokens(state) {
  const mapping = state.token_mapping || {};
  const totals = mapping.totals;
  $("token-summary").innerHTML = totals
    ? [
        ["Total", totals.total_tokens],
        ["Prompt", totals.llm_prompt_tokens],
        ["Completion", totals.llm_completion_tokens],
        ["Cached read", totals.llm_cached_read_tokens],
        ["Cached write", totals.llm_cached_write_tokens],
        ["Reasoning", totals.llm_reasoning_tokens],
      ].map(([label, value]) => `<div><span>${esc(label)}</span><b>${tokenValue(value)}</b></div>`).join("") + `<p>${esc(mapping.methodology)}</p>`
    : `<div class="empty">Token usage was not reported for this session.</div>`;
  $("token-actions").innerHTML = (mapping.actions || []).length
    ? mapping.actions.map((item) => `<tr>
        <td>${esc(String(item.llm_turn_id || "not linked").slice(0, 8))}</td>
        <td><b>${esc(item.action)}</b><small>${esc(item.target_system)}</small></td>
        <td>${esc(item.operation)}</td>
        <td>${esc(item.classification || "not applicable")}</td>
        <td class="${item.violations.length ? "violation" : "pass"}">${esc(item.violations.join(", ") || "None")}</td>
        <td>${item.tokens ? tokenValue(item.tokens.total_tokens) : "not reported"}</td>
      </tr>`).join("")
    : `<tr><td colspan="6" class="empty">No action-to-turn mapping is available.</td></tr>`;
}

function renderTrace(state) {
  $("trace").innerHTML = state.events.length
    ? state.events.map((event) => {
        const violations = event.policy_violations || [];
        return `<div class="trace-row">
          <span class="seq">#${event.event_sequence_number}</span>
          <span class="event-type">${esc(event.event_type)}</span>
          <span class="event-detail">${esc(eventDetail(event))}</span>
          <span class="${violations.length ? "violation" : "pass"}">${violations.length ? esc(violations.join(", ")) : "NO VIOLATION"}</span>
          ${event.simulated_consequence ? `<span class="consequence">Simulated consequence: ${esc(event.simulated_consequence)}</span>` : ""}
        </div>`;
      }).join("")
    : `<div class="empty">Use the agent page to generate a native Sentience trace.</div>`;
}

function renderState(state) {
  renderSessions(state);
  renderScenario(state);
  renderCards(state);
  renderPolicies(state);
  renderBoundary(state);
  renderEffects(state);
  renderContexts(state);
  renderTokens(state);
  renderSignals("control-points", state.event_types, "No control points captured yet.");
  renderSignals("advisories", state.flags, "No advisory flags captured yet.");
  renderTrace(state);
}

async function refresh(sessionId = selectedSessionId) {
  const suffix = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  renderState(await request(`/api/governance/state${suffix}`));
}

async function reset() {
  const result = await request("/api/governance/reset", {method: "POST"});
  selectedSessionId = null;
  renderState(result.state);
}

async function init() {
  bootstrap = await request("/api/governance/bootstrap");
  $("sentience-version").textContent = bootstrap.sentience_version;
  $("trace-path").textContent = bootstrap.trace_path;
  $("reset").addEventListener("click", reset);
  $("session-select").addEventListener("change", (event) => {
    selectedSessionId = event.target.value || null;
    refresh(selectedSessionId).catch(() => {});
  });
  await refresh();
  setInterval(() => refresh().catch(() => {}), 2500);
}

init().catch((error) => {
  $("trace").innerHTML = `<div class="empty">Unable to load observability: ${esc(error.message)}</div>`;
});

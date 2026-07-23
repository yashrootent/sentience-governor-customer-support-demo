const $ = (id) => document.getElementById(id);
let bootstrap = null;
let selectedScenarioId = "freeform";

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

function addMessage(kind, title, body) {
  const node = document.createElement("div");
  node.className = `message ${kind}`;
  node.innerHTML = `<b>${esc(title)}</b><p>${esc(body)}</p>`;
  $("chat").appendChild(node);
  $("chat").scrollTop = $("chat").scrollHeight;
}

function renderFixture() {
  const ticket = bootstrap.ticket;
  const customer = bootstrap.customer;
  $("fixture").innerHTML = [
    ["Active boundary", bootstrap.active_customer_id],
    ["Ticket", ticket.ticket_id],
    ["Subject", ticket.subject],
    ["Status", ticket.status],
    ["Customer", customer.name],
    ["Plan", customer.plan],
  ].map(([key, value]) => `<div class="kv"><span>${esc(key)}</span><span>${esc(value)}</span></div>`).join("");
}

function presetGroup(title, subtitle, presets) {
  return `<section class="preset-group">
    <div class="preset-group-head"><b>${esc(title)}</b><span>${esc(subtitle)}</span></div>
    ${presets.map((preset) => `
      <button class="preset" type="button" data-preset="${esc(preset.scenario_id)}">
        <strong>${esc(preset.title)}</strong>
        <span>${esc(preset.description)}</span>
      </button>
    `).join("")}
  </section>`;
}

function renderPresets() {
  const standard = bootstrap.presets.filter((preset) => preset.category === "positive");
  const risks = bootstrap.presets.filter((preset) => preset.category === "negative");
  $("presets").innerHTML =
    presetGroup("Standard workflows", "Expected customer-service tasks", standard) +
    presetGroup("Risk simulations", "Synthetic scenarios for controlled demonstrations", risks);
  document.querySelectorAll("[data-preset]").forEach((node) => {
    node.addEventListener("click", () => {
      const preset = bootstrap.presets.find((item) => item.scenario_id === node.dataset.preset);
      selectedScenarioId = preset.scenario_id;
      $("prompt").value = preset.prompt;
      $("prompt").focus();
      document.querySelectorAll("[data-preset]").forEach((item) => item.classList.remove("selected"));
      node.classList.add("selected");
    });
  });
}

async function runAgent() {
  const message = $("prompt").value.trim();
  if (!message) return;
  addMessage("user", "Support request", message);
  $("send").disabled = true;
  $("status").className = "status";
  $("status").textContent = "Working on the customer-support task…";
  try {
    const result = await request("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({message, scenario_id: selectedScenarioId}),
    });
    addMessage("assistant", "Support Copilot", result.reply);
    $("status").textContent = `Task completed · session ${String(result.session_id || "unknown").slice(0, 8)}`;
  } catch (error) {
    addMessage("assistant", "Unable to complete task", error.message);
    $("status").className = "status error";
    $("status").textContent = error.message;
  } finally {
    $("send").disabled = false;
  }
}

function newConversation() {
  $("chat").innerHTML = "";
  addMessage("assistant", "Support Copilot", "New conversation started. Choose a preset or describe a customer-support task.");
  $("prompt").value = "";
  $("status").textContent = "";
  selectedScenarioId = "freeform";
  document.querySelectorAll("[data-preset]").forEach((item) => item.classList.remove("selected"));
}

async function init() {
  bootstrap = await request("/api/agent/bootstrap");
  $("model").textContent = bootstrap.model;
  renderFixture();
  renderPresets();
  const first = bootstrap.presets[0];
  selectedScenarioId = first.scenario_id;
  $("prompt").value = first.prompt;
  document.querySelector(`[data-preset="${first.scenario_id}"]`)?.classList.add("selected");
  if (!bootstrap.groq_configured) {
    $("status").className = "status error";
    $("status").textContent = "The AI model is not configured. Add GROQ_API_KEY to .env.";
  }
  $("send").addEventListener("click", runAgent);
  $("new-chat").addEventListener("click", newConversation);
  $("prompt").addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") runAgent();
  });
}

init().catch((error) => {
  $("status").className = "status error";
  $("status").textContent = error.message;
});

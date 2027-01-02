import { byId, request as api, text } from "/api.js";
import { openKnowledge, renderEvaluations, renderStudio, studioChanges } from "/studio.js";
import { watchWorkbenchTheme } from "/workbench-theme.js";

const target = new URLSearchParams(location.search);
watchWorkbenchTheme(target.get("workbench_origin"), theme => {
  document.documentElement.dataset.workbenchTheme = theme;
});
const section = target.get("section");
if (target.get("panel") === "studio") document.body.classList.add("embedded-studio");
const request = (path, data) => {
  const url = new URL(path, location.origin);
  for (const [key, value] of target) url.searchParams.set(key, value);
  return api(url.pathname + url.search, data);
};
let settings;
let run;
let view;
let lastApproval;
let timer;

function showSection() {
  if (!section) return;
  document.body.classList.add("section-editor");
  for (const element of document.querySelectorAll("[data-studio-section]")) {
    element.hidden = element.dataset.studioSection !== section;
    if (!element.hidden && element.matches("details[id]")) element.open = true;
  }
  byId("settings-form").hidden = section === "knowledge";
  byId("settings-panel").hidden = section === "test";
  if (section === "test") document.body.classList.add("show-run-panel");
}

function showError(id, error) {
  byId(id).textContent = error || "";
  byId(id).hidden = !error;
}

function settingsView(next) {
  settings = next;
  byId("agent-name").textContent = next.name;
  byId("agent-path").textContent = next.path;
  byId("model").value = next.model;
  byId("max-steps").value = next.max_steps;
  byId("instructions").value = next.instructions;
  byId("category").value = next.category;
  byId("turn-timeout").value = next.timeout_seconds;
  byId("remember").checked = next.persistent_memory;
  byId("desktop-access").checked = next.desktop_access;
  renderTools(next.tools);
  renderStudio(next);
  renderEvaluations(next.evaluations, (evaluation) => startRun({ evaluation }));
}

function renderTools(tools) {
  byId("tool-registration").value = JSON.stringify(tools, null, 2);
  const list = byId("tools");
  list.replaceChildren();
  for (const [name, spec] of Object.entries(tools)) {
    const row = document.createElement("section");
    row.className = "tool";
    row.dataset.name = name;
    const options = document.createElement("div");
    options.className = "tool-options";
    const toggle = text("label", "Enabled");
    toggle.className = "check";
    const enabled = document.createElement("input");
    enabled.type = "checkbox";
    enabled.checked = spec.enabled ?? true;
    toggle.prepend(enabled);
    const approval = text("label", "Approval");
    const select = document.createElement("select");
    for (const [value, label] of [["ask", "Ask each time"], ["allow", "Allow"], ["deny", "Deny"]]) {
      const option = text("option", label);
      option.value = value;
      select.append(option);
    }
    select.value = spec.approval || "ask";
    approval.append(select);
    options.append(toggle, approval);
    row.append(text("strong", name), text("code", spec.entry || spec.agent), text("p", spec.description), options);
    list.append(row);
  }
  if (!list.childElementCount) list.append(text("p", "No tools registered."));
}

async function loadSettings() {
  const data = await request("/api/settings");
  settingsView(data);
  byId("model-mode").textContent = data.demo ? "Offline demo" : "OpenAI";
  return data;
}

byId("settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  try {
    const changes = {};
    if (!section || section === "tools") changes.tools = toolChanges();
    const drafts = {
      instructions: { instructions: byId("instructions").value },
      configuration: { model: byId("model").value.trim(), category: byId("category").value.trim(), persistent_memory: byId("remember").checked,
        desktop_access: byId("desktop-access").checked },
      harness: { max_steps: byId("max-steps").valueAsNumber, timeout_seconds: byId("turn-timeout").valueAsNumber },
      context: { context_layout: studioChanges().context_layout },
      evaluation: { evaluations: studioChanges().evaluations },
    };
    Object.assign(changes, section ? drafts[section] : Object.assign({}, ...Object.values(drafts)));
    settingsView(await request("/api/settings", { revision: settings.revision, changes }));
    byId("settings-status").textContent = "Settings saved.";
  } catch (error) { byId("settings-status").textContent = error.message; }
  finally { submit.disabled = false; }
});

function toolChanges() {
  const tools = Object.fromEntries([...byId("tools").querySelectorAll(".tool")].map((row) => {
    const name = row.dataset.name;
    return [name, { ...settings.tools[name], enabled: row.querySelector("input").checked, approval: row.querySelector("select").value }];
  }));
  let advanced;
  try { advanced = JSON.parse(byId("tool-registration").value); }
  catch { throw new Error("Tool registrations must be valid JSON."); }
  if (!advanced || Array.isArray(advanced) || typeof advanced !== "object") throw new Error("Provide an object of tool registrations.");
  return JSON.stringify(advanced) === JSON.stringify(settings.tools) ? tools : advanced;
}

byId("create-tool-form").addEventListener("submit", async event => {
  event.preventDefault();
  const status = byId("create-tool-status");
  const name = byId("new-tool-name").value.trim();
  const registration = byId("tool-registration");
  const saved = settings.tools;
  const toolDraft = Object.fromEntries([...byId("tools").querySelectorAll(".tool")].map(row =>
    [row.dataset.name, { enabled: row.querySelector("input").checked, approval: row.querySelector("select").value }]));
  if (registration.value !== JSON.stringify(saved, null, 2) ||
      Object.entries(toolDraft).some(([id, draft]) => draft.enabled !== (saved[id].enabled ?? true) || draft.approval !== (saved[id].approval || "ask"))) {
    status.textContent = "Save your tool registration changes before creating another tool.";
    return;
  }
  event.submitter.disabled = true;
  try {
    const next = await request("/api/tools/create", { name, revision: settings.revision });
    settings = next;
    renderTools(next.tools);
    byId("new-tool-name").value = "";
    status.textContent = "Created " + next.tools[name].entry.split(":")[0] + ". Edit the Python source in your agent folder.";
  } catch (error) {
    status.textContent = error.message;
  } finally { event.submitter.disabled = false; }
});

byId("reload").addEventListener("click", async () => {
  try {
    await loadSettings();
    byId("settings-status").textContent = "Settings reloaded.";
  } catch (error) { byId("settings-status").textContent = error.message; }
});

function showRun(data) {
  if (!data.run) return;
  if (section === "evaluation" && (data.running || data.result?.evaluation)) document.body.classList.add("show-run-panel");
  if (run !== data.run) {
    run = data.run;
    byId("live-limit").value = data.limit;
  }
  view = data;
  byId("run").disabled = data.running;
  byId("live").hidden = !data.running;
  const step = data.step ? `Step ${data.step} / ${data.limit}` : "Preparing run";
  byId("run-progress").textContent = data.running ? step : data.result?.status.replaceAll("_", " ") || step;
  byId("approval").hidden = !data.approval;
  if (data.approval && lastApproval !== data.approval.id) {
    lastApproval = data.approval.id;
    byId("approval-details").textContent = data.approval.tool + "\n" + data.approval.workspace + "\n" + JSON.stringify(data.approval.arguments, null, 2);
    byId("approve").disabled = byId("deny").disabled = false;
  }
  byId("result").hidden = !data.result;
  if (data.result) {
    byId("answer").textContent = data.result.answer || "";
    byId("stop-reason").textContent = data.result.evaluation
      ? data.result.evaluation + " · " + (data.result.passed ? "Passed" : "Failed") + " · " + data.result.reason
      : data.result.reason;
  }
  const visible = data.events.filter(({ type }) => type !== "model_step");
  byId("trace").hidden = !visible.length;
  byId("events").replaceChildren(...visible.map((event) => {
    const row = document.createElement("li");
    if (event.type === "tool_call") row.append(text("strong", event.tool), text("pre", JSON.stringify(event.arguments, null, 2)));
    if (event.type === "tool_result") row.append(text("strong", event.tool + " · " + event.status), text("pre", JSON.stringify(event.result ?? event.error, null, 2)));
    if (event.type === "run_started") row.textContent = "Run started · " + event.model;
    if (event.type === "run_stopped") row.textContent = "Run stopped · " + event.reason + " · " + event.run_id;
    return row;
  }));
}

async function poll() {
  try {
    showRun(await request("/api/run"));
    if (view?.running) timer = setTimeout(poll, 350);
  } catch (error) {
    showError("run-error", error.message);
    byId("run").disabled = false;
  }
}

async function startRun(input) {
  clearTimeout(timer);
  byId("run").disabled = true;
  showError("run-error", "");
  byId("live-status").textContent = "";
  try {
    await request("/api/run", { ...input, workspace: byId("workspace").value });
    if (input.evaluation) document.body.classList.add("show-run-panel");
    await poll();
    if (input.evaluation) byId("run-heading").scrollIntoView({ block: "nearest" });
  } catch (error) {
    showError("run-error", error.message);
    byId("run").disabled = false;
  }
}
byId("run-form").addEventListener("submit", (event) => {
  event.preventDefault();
  void startRun({ message: byId("message").value });
});
byId("knowledge-studio").addEventListener("toggle", () => {
  if (byId("knowledge-studio").open) void openKnowledge(request);
});

byId("live-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  try {
    const limit = byId("live-limit").valueAsNumber;
    const save = byId("live-scope").value === "save";
    await request("/api/run/steps", { run, limit, save });
    byId("live-status").textContent = `Limit ${limit} applies at the next step boundary. ` + (save ? "Saved for future runs." : "This run only.");
    if (save) byId("settings-status").textContent = "The saved step limit changed. Reload settings to see it.";
  } catch (error) { byId("live-status").textContent = error.message; }
  finally { submit.disabled = false; }
});

async function decide(allow) {
  byId("approve").disabled = byId("deny").disabled = true;
  try { await request("/api/run/approval", { run, approval: view.approval.id, allow }); }
  catch (error) {
    byId("approve").disabled = byId("deny").disabled = false;
    showError("run-error", error.message);
  }
}
byId("approve").addEventListener("click", () => decide(true));
byId("deny").addEventListener("click", () => decide(false));

(async () => {
  try {
    const data = await loadSettings();
    const workflow = new URLSearchParams(target);
    workflow.set("workflow_agent", data.name);
    byId("open-loop").href = "/loop-editor?" + workflow.toString();
    byId("open-workflow").href = "/workflow-editor?" + workflow.toString();
    byId("workspace").value = data.workspace || "";
    byId("workspace").readOnly = data.workspace_fixed;
    showSection();
    byId("workspace-view").hidden = false;
    await poll();
    if (!view?.run) {
      const previous = await request("/api/history");
      if (previous.events.length) {
        const last = previous.events.at(-1);
        showRun({ run: last.run_id, running: false, events: previous.events, limit: last.limit, result: last.type === "run_stopped" ? last : null });
      }
    }
  } catch (error) { showError("access-error", error.message); }
})();

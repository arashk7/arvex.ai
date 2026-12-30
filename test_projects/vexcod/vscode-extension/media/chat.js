const vscode = acquireVsCodeApi();
const byId = id => document.getElementById(id);
const send = (type, extra = {}) => vscode.postMessage({ type, ...extra });

function element(tag, value) {
  const node = document.createElement(tag);
  node.textContent = value;
  return node;
}
function button(label, type, data, disabled = false) {
  const node = element("button", label);
  node.type = "button";
  node.disabled = disabled;
  node.addEventListener("click", () => send(type, data));
  return node;
}

let lastCount = -1;
const number = new Intl.NumberFormat();
function renderMetrics({ contextWindow, activeSubagents = 0 }) {
  const bar = byId("context-used");
  if (contextWindow) {
    const { used, limit } = contextWindow;
    const percent = Math.round(100 * used / limit);
    const label = used > 0 && percent === 0 ? "<1%" : percent + "%";
    const detail = `${number.format(used)} of ${number.format(limit)} characters used in the latest model step`;
    bar.max = limit;
    bar.value = used;
    bar.setAttribute("aria-valuetext", `${label}, ${detail}`);
    byId("context").title = detail;
    byId("context-percent").textContent = label;
  } else {
    bar.max = 1;
    bar.value = 0;
    bar.setAttribute("aria-valuetext", "No measurement yet");
    byId("context").title = "Context usage appears after the first model step.";
    byId("context-percent").textContent = "—";
  }
  byId("subagents").textContent = activeSubagents === 1 ? "1 active subagent" : `${number.format(activeSubagents)} active subagents`;
}

window.addEventListener("message", ({ data }) => {
  if (data.type !== "state") return;
  byId("workspace").textContent = data.workspace || "";
  renderMetrics(data);
  byId("permission").textContent = { ask: "Ask for approval", edits: "Allow workspace edits", tools: "Allow enabled tools" }[data.permission];
  byId("model").textContent = data.demo ? "Offline demo" : data.model || "Agent default";
  byId("sessions").replaceChildren(...data.conversations.map(({ id, title }) => {
    const option = element("option", title);
    option.value = id;
    return option;
  }));
  byId("sessions").value = data.selected;
  byId("mode").value = data.mode;
  for (const id of ["sessions", "mode", "new", "send", "model", "permission"]) byId(id).disabled = data.busy;
  byId("stop").hidden = !data.busy;
  byId("status").textContent = data.approval ? "Waiting for review" : data.busy ? "Running" : "";
  byId("review").hidden = !data.approval;
  if (data.approval) {
    const { id, tool, arguments: args } = data.approval;
    byId("request").textContent = tool === "replace_text" ? args.path : JSON.stringify(args, null, 2);
    byId("decisions").replaceChildren(
      ...(tool === "replace_text" ? [button("Open diff", "preview", { id })] : []),
      button("Approve once", "allow", { id }), button("Deny", "deny", { id }),
    );
  }
  byId("messages").replaceChildren(...data.messages.map(({ role, text }) => {
    const article = element("article", "");
    article.dataset.role = role;
    const label = element("p", { user: "You", agent: "Arvexer", tool: "Tool activity", notice: "Status" }[role]);
    label.className = "caption";
    article.append(label, element("pre", text));
    return article;
  }));
  if (data.messages.length !== lastCount) {
    lastCount = data.messages.length;
    byId("messages").lastElementChild?.scrollIntoView({ block: "nearest" });
  }
  byId("attachments").replaceChildren(...data.attachments.map(path => button(path + " ×", "detach", { path })));
  byId("changes").hidden = !data.changes.length;
  byId("patches").replaceChildren(...data.changes.map(({ id, relative, undone }) => {
    const item = element("div", "");
    item.append(element("span", relative), button("Diff", "changes", { id }),
      button(undone ? "Undone" : "Undo edit", "undo", { id }, data.busy || undone));
    return item;
  }));
});
byId("new").onclick = () => send("new");
byId("attach").onclick = () => send("attach");
const prompt = byId("prompt");
function updateCommand() {
  const value = prompt.value;
  byId("compact").hidden = !value.startsWith("/") || value === "/compact" || !"/compact".startsWith(value);
}
prompt.addEventListener("input", updateCommand);
byId("compact").onclick = () => {
  prompt.value = "/compact";
  updateCommand();
  prompt.focus();
};
byId("stop").onclick = () => send("stop");
byId("permission").onclick = () => send("permission");
byId("model").onclick = () => send("model");
byId("mode").onchange = event => send("mode", { value: event.target.value });
byId("sessions").onchange = event => send("session", { id: event.target.value });
document.querySelector("form").onsubmit = event => {
  event.preventDefault();
  const prompt = byId("prompt");
  if (prompt.value.trim() && !byId("send").disabled) {
    send("send", { text: prompt.value });
    prompt.value = "";
    updateCommand();
  }
};
byId("prompt").onkeydown = event => {
  const field = event.currentTarget;
  if (event.key === "@" && !event.isComposing && (!field.selectionStart || /\s/.test(field.value[field.selectionStart - 1]))) {
    event.preventDefault();
    send("mention");
    return;
  }
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    event.currentTarget.form.requestSubmit();
  }
};
send("ready");

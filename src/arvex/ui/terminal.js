import { byId, request, text } from "/api.js";

const toggle = byId("terminal-toggle");
// The project workbench around an embedded editor already shows the Terminal for both.
const embedded = window.parent !== window;
toggle.hidden = embedded;
const panel = document.createElement("section");
panel.id = "terminal-panel";
panel.className = "terminal-panel";
panel.hidden = true;
panel.setAttribute("aria-label", "Workbench terminal");

const header = document.createElement("header");
header.className = "terminal-header";
const title = text("h2", "Terminal");
const close = text("button", "Close");
close.type = "button";
close.className = "quiet";
close.setAttribute("aria-label", "Close terminal");
const status = text("span", "");
status.className = "terminal-status";
status.setAttribute("role", "status");
header.append(title, text("span", "Read-only"), status, close);

const output = document.createElement("div");
output.className = "terminal-output";
output.tabIndex = 0;
output.setAttribute("role", "log");
output.setAttribute("aria-label", "Terminal output");
panel.append(header, output);
document.body.append(panel);

let after = 0;
let timer;
let pending = false;
const preference = "arvex-terminal-open";

function line(content, kind) {
  const row = document.createElement("pre");
  row.className = "terminal-line terminal-kind-" + kind;
  if (kind === "command" || kind === "operation") {
    const prefix = text("span", kind === "command" ? "$ " : "› ");
    prefix.setAttribute("aria-hidden", "true");
    row.append(prefix);
  }
  row.append(document.createTextNode(content));
  return row;
}

async function refresh() {
  if (pending || panel.hidden) return;
  pending = true;
  try {
    const result = await request("/api/terminal?after=" + after);
    const follow = output.scrollHeight - output.scrollTop - output.clientHeight < 28;
    if (result.dropped) {
      output.replaceChildren(line("Earlier terminal output expired.", "notice"));
    } else if (result.lines.length) {
      output.querySelector(".terminal-waiting")?.remove();
    }
    for (const item of result.lines) {
      output.append(line(item.text, item.kind));
      after = item.id;
    }
    if (!result.lines.length && !output.childElementCount) {
      const waiting = line("Waiting for workbench output…", "notice");
      waiting.classList.add("terminal-waiting");
      output.append(waiting);
    }
    while (output.childElementCount > 256) output.firstElementChild.remove();
    if (follow) output.scrollTop = output.scrollHeight;
    status.textContent = "";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    pending = false;
    if (!panel.hidden) timer = setTimeout(refresh, 450);
  }
}

function show(open, { focus = false } = {}) {
  clearTimeout(timer);
  panel.hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  document.body.classList.toggle("terminal-open", open);
  sessionStorage.setItem(preference, open ? "1" : "0");
  if (open) {
    void refresh();
    if (focus) output.focus();
  } else if (focus) {
    toggle.focus();
  }
}

toggle.addEventListener("click", () => show(panel.hidden, { focus: true }));
close.addEventListener("click", () => show(false, { focus: true }));
panel.addEventListener("keydown", (event) => {
  if (event.key === "Escape") show(false, { focus: true });
});
if (!embedded && sessionStorage.getItem(preference) === "1") show(true);

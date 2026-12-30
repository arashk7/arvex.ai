const vscode = require("vscode");
const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs/promises");
const { existsSync } = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");
const { currentText, prepareEdit, workspacePath, digest } = require("./workspace");
const { managedRuntime } = require("./runtime");

const providerSecret = "vexcod.openaiApiKey";

function activate(context) {
  const runtime = managedRuntime(context);
  const output = vscode.window.createOutputChannel("Arvexer");
  function prepareRuntime() {
    return runtime().catch(error => {
      output.appendLine(error.cause?.stderr?.trim() || error.cause?.message || error.message);
      throw error;
    });
  }
  void prepareRuntime().catch(() => {});
  let panel, running, pending, selected, root;
  let mode = "review";
  let permission = "ask";
  let attachments = [];
  let changes = [];
  const sessionChanges = new Map();
  const previews = new Map();
  const conversations = context.workspaceState.get("conversations", []);
  const key = () => root?.toString();

  function state() {
    return { type: "state", workspace: root && vscode.workspace.getWorkspaceFolder(root)?.name,
      conversations: conversations.filter(item => item.root === key()).map(({ id, title }) => ({ id, title })),
      selected: selected?.id, messages: selected?.messages || [], mode, permission, busy: Boolean(running),
      demo: vscode.workspace.getConfiguration("vexcod").get("demo"),
      model: vscode.workspace.getConfiguration("vexcod").get("modelTier") || vscode.workspace.getConfiguration("vexcod").get("model"),
      attachments: attachments.map(item => item.path),
      contextWindow: selected?.contextWindow,
      activeSubagents: running?.activeSubagents ?? 0,
      approval: pending && { id: pending.id, tool: pending.tool, arguments: pending.arguments },
      changes: changes.map(({ id, relative, undone }) => ({ id, relative, undone })) };
  }
  function refresh() { void panel?.webview.postMessage(state()); }
  function record(role, text) {
    selected.messages.push({ role, text: String(text).slice(0, 16000) });
    selected.messages = selected.messages.slice(-80);
    void context.workspaceState.update("conversations", conversations.slice(-30));
    refresh();
  }
  function newSession() {
    selected = { id: crypto.randomUUID(), title: "New conversation", root: key(), messages: [] };
    conversations.push(selected);
    if (conversations.length > 30) conversations.shift();
    changes = []; attachments = [];
    refresh();
  }
  async function chooseRoot() {
    if (!vscode.workspace.isTrusted) throw new Error("Open a trusted workspace to use Arvexer.");
    const folders = (vscode.workspace.workspaceFolders || []).filter(folder => folder.uri.scheme === "file");
    const current = vscode.window.activeTextEditor && vscode.workspace.getWorkspaceFolder(vscode.window.activeTextEditor.document.uri);
    const picked = folders.length === 1 ? folders[0] : folders.includes(current) ? current :
      await vscode.window.showQuickPick(folders.map(folder => ({ label: folder.name, folder })), { placeHolder: "Choose the coding workspace" }).then(item => item?.folder);
    if (!picked) throw new Error("Open a local project folder to use Arvexer.");
    root = picked.uri;
    selected = conversations.filter(item => item.root === key()).at(-1);
    if (!selected) newSession();
    else changes = sessionChanges.get(selected.id) || [];
  }
  async function open() {
    if (panel) { panel.reveal(vscode.ViewColumn.Beside, true); return; }
    if (running) throw new Error("Wait for the previous turn to stop.");
    await vscode.window.withProgress({ location: vscode.ProgressLocation.Window, title: "Preparing Arvexer" }, prepareRuntime);
    if (panel) { panel.reveal(vscode.ViewColumn.Beside, true); return; }
    await chooseRoot();
    const media = vscode.Uri.joinPath(context.extensionUri, "media");
    panel = vscode.window.createWebviewPanel("vexcod", "Arvexer", { viewColumn: vscode.ViewColumn.Beside, preserveFocus: true },
      { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [media] });
    permission = "ask";
    panel.iconPath = { light: vscode.Uri.joinPath(media, "arvexer_light_icon.png"), dark: vscode.Uri.joinPath(media, "arvexer_dark_icon.png") };
    const asset = name => panel.webview.asWebviewUri(vscode.Uri.joinPath(media, name));
    const nonce = crypto.randomBytes(24).toString("base64");
    panel.webview.html = (await fs.readFile(vscode.Uri.joinPath(media, "index.html").fsPath, "utf8"))
      .replaceAll("{{nonce}}", nonce).replaceAll("{{csp}}", panel.webview.cspSource)
      .replace("{{icon}}", asset("arvexer_dark_icon.png")).replace("{{lightIcon}}", asset("arvexer_light_icon.png"))
      .replace("{{script}}", asset("chat.js")).replace("{{style}}", asset("chat.css"));
    panel.webview.onDidReceiveMessage(message => {
      handle(message).catch(error => {
        if (selected) record("notice", error.message);
      });
    });
    panel.onDidDispose(() => { panel = undefined; stop(); });
  }

  async function attach(uri, selectionOnly = false) {
    const active = vscode.window.activeTextEditor;
    const target = uri || active?.document.uri;
    await open();
    if (!target || target.scheme !== "file") throw new Error("Choose a local file.");
    const relative = path.relative(root.fsPath, target.fsPath);
    await workspacePath(root.fsPath, relative);
    const document = await vscode.workspace.openTextDocument(target);
    const useSelection = selectionOnly && active?.document.uri.toString() === target.toString() && !active.selection.isEmpty;
    const content = useSelection ? document.getText(active.selection) : document.getText();
    const label = useSelection ? `${relative}:${active.selection.start.line + 1}-${active.selection.end.line + 1}` : relative;
    attachments = [...attachments.filter(item => item.path !== label), { path: label, text: content.slice(0, 3500) }].slice(-4);
    refresh();
  }
  async function diff(edit) {
    const uris = ["Before", "Proposed"].map((label, index) => {
      const uri = vscode.Uri.from({ scheme: "vexcod-preview", path: "/" + edit.relative, query: crypto.randomUUID(), fragment: label });
      previews.set(uri.toString(), index ? edit.after : edit.before ?? "");
      return uri;
    });
    while (previews.size > 80) previews.delete(previews.keys().next().value);
    await vscode.commands.executeCommand("vscode.diff", ...uris, `Arvexer · ${edit.relative}`, { preview: true });
  }
  function dirty(file) {
    return vscode.workspace.textDocuments.some(doc => doc.uri.scheme === "file" && doc.uri.fsPath === file && doc.isDirty);
  }
  async function decide(id, allow) {
    if (!pending || pending.id !== id || !running || pending.child !== running.child) return;
    if (allow && pending.edit) {
      const edit = pending.edit;
      if (dirty(edit.file) || await currentText(edit.file) !== edit.before) {
        record("notice", "The file changed or has unsaved edits. Review a new proposal.");
        allow = false;
      }
    }
    if (!pending || pending.id !== id || !running) return;
    running.approved = allow ? pending.edit : undefined;
    running.child.stdin.write(JSON.stringify({ id, allow }) + "\n");
    clearTimeout(pending.timer);
    pending = undefined;
    refresh();
  }
  function stop() {
    if (!running) return;
    const { child } = running;
    running.cancelled = true;
    if (pending) clearTimeout(pending.timer);
    pending = undefined;
    try {
      if (child.pid && process.platform !== "win32") process.kill(-child.pid, "SIGTERM");
      else child.kill();
    } catch { /* The process already exited. */ }
    refresh();
  }

  async function start(message) {
    const python = await prepareRuntime();
    const config = vscode.workspace.getConfiguration("vexcod");
    const demo = config.get("demo");
    const text = message.trim();
    if (!text) return;
    if (text.length > 12000) throw new Error("Send up to 12,000 characters. Attach a file for longer requirements.");
    const apiKey = demo || text === "/compact" ? undefined : await context.secrets.get(providerSecret);
    if (running) throw new Error("A turn is already running. Stop it or wait for it to finish.");
    if (!vscode.workspace.isTrusted || !root || !panel) throw new Error("Open Arvexer in a trusted workspace.");
    const bundled = context.asAbsolutePath("agent");
    const source = config.get("agentPath", "").trim();
    if (source && (!path.isAbsolute(source) || !existsSync(path.join(source, "agent.json")))) {
      throw new Error("Set Arvexer: Agent Path to the absolute path of an Arvex agent folder containing agent.json.");
    }
    const agent = source || (existsSync(path.join(bundled, "agent.json")) ? bundled : path.resolve(context.extensionPath, "..", "vexcod"));
    const request = { session: selected.id, mode, message: text, tier: config.get("modelTier"), model: config.get("model"), demo, context: attachments, api_key: apiKey };
    if (text !== "/compact" && config.get("attachActiveSelection") && vscode.window.activeTextEditor?.document.uri.scheme === "file") {
      const editor = vscode.window.activeTextEditor;
      const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
      if (folder?.uri.toString() === key() && !editor.selection.isEmpty) request.context = [...attachments, {
        path: path.relative(root.fsPath, editor.document.uri.fsPath), text: editor.document.getText(editor.selection).slice(0, 3500)
      }];
    }
    const child = spawn(python, ["-I", "-B", "-u", context.asAbsolutePath("bridge.py"), agent, root.fsPath],
      { cwd: root.fsPath, shell: false, detached: process.platform !== "win32", stdio: ["pipe", "pipe", "pipe"] });
    const turn = { child, final: false };
    running = turn;
    if (!selected.messages.length) selected.title = text.slice(0, 45);
    record("user", text);
    attachments = [];
    refresh();
    let stderr = "";
    child.stderr.on("data", chunk => { if (stderr.length < 3000) stderr += chunk.toString().slice(0, 3000); });
    child.stdin.on("error", () => {});
    child.on("error", error => {
      turn.final = true;
      output.appendLine(error.message);
      record("notice", "Could not start Arvexer’s Arvex runtime. See the Arvexer output channel for details.");
    });
    let eventQueue = Promise.resolve();
    readline.createInterface({ input: child.stdout }).on("line", line => {
      eventQueue = eventQueue.then(async () => {
        const event = JSON.parse(line);
        if (Number.isSafeInteger(event.active_subagents) && event.active_subagents >= 0) {
          turn.activeSubagents = event.active_subagents;
          refresh();
        }
        if (event.type === "model_step" && event.context) {
          const { selected_characters: used, limit_characters: limit } = event.context;
          if (Number.isSafeInteger(used) && used >= 0 && Number.isSafeInteger(limit) && limit > 0) {
            selected.contextWindow = { used, limit };
            refresh();
          }
        }
        if (event.type === "context_compacted" && !event.archived_turns) {
          record("notice", "Context compacted. The run is continuing.");
        } else if (event.type === "subagent_started") {
          record("notice", `Started ${event.subagent}.`);
        } else if (event.type === "subagent_finished") {
          record("notice", `${event.subagent} · ${event.status}`);
        } else if (event.type === "approval") {
          try {
            const edit = event.tool === "replace_text" ? await prepareEdit(root.fsPath, event.arguments) : undefined;
            pending = { ...event, edit, child, timer: setTimeout(() => { void decide(event.id, false); }, Math.max(50, event.timeout * 1000 - 100)) };
            if (!turn.cancelled && (permission === "tools" || (permission === "edits" && edit && !source))) {
              await decide(event.id, true);
            } else refresh();
          } catch (error) {
            child.stdin.write(JSON.stringify({ id: event.id, allow: false }) + "\n");
            record("notice", error.message);
          }
        } else if (event.type === "tool_call") {
          turn.tool = event.tool; refresh();
          record("tool", `Using ${event.tool}`);
        } else if (event.type === "tool_result") {
          if (turn.approved && event.tool === "replace_text" && event.status === "ok") {
            changes.unshift({ ...turn.approved, id: crypto.randomUUID() });
            changes = changes.slice(0, 20);
            sessionChanges.set(selected.id, changes);
          }
          turn.approved = undefined;
          record("tool", `${event.tool} · ${event.status}\n${event.error || JSON.stringify(event.result ?? "").slice(0, 1400)}`);
        } else if (event.type === "run_stopped" || event.type === "bridge_error") {
          turn.final = true;
          if (text === "/compact" && event.status === "completed") delete selected.contextWindow;
          record(event.answer ? "agent" : "notice", event.answer || event.error || event.reason);
        }
      }).catch(error => record("notice", error.message));
    });
    child.once("close", () => {
      void eventQueue.then(() => {
        if (running !== turn) return;
        if (pending) clearTimeout(pending.timer);
        pending = undefined; running = undefined;
        if (stderr) output.appendLine(stderr);
        if (!turn.final) record("notice", turn.cancelled ? "Run stopped." : "The run stopped before an answer was recorded. See the Arvexer output channel for details.");
        refresh();
      });
    });
    child.stdin.write(JSON.stringify(request) + "\n");
  }

  async function handle(message) {
    if (!vscode.workspace.isTrusted) return;
    if (message.type === "ready") refresh();
    else if (message.type === "send" && typeof message.text === "string") await start(message.text);
    else if (message.type === "stop") stop();
    else if (message.type === "mode" && !running && ["plan", "review"].includes(message.value)) { mode = message.value; refresh(); }
    else if (message.type === "session" && !running) {
      const session = conversations.find(item => item.id === message.id && item.root === key());
      if (session) { selected = session; attachments = []; changes = sessionChanges.get(session.id) || []; refresh(); }
    } else if (message.type === "new" && !running) newSession();
    else if (message.type === "model" && !running) {
      const config = vscode.workspace.getConfiguration("vexcod");
      const choices = [
        { label: "Fast", tier: "fast" }, { label: "Balanced", tier: "balanced" },
        { label: "Most accurate", tier: "advanced" }, { label: "Agent default" },
        { label: "Custom model ID" }, { label: "Offline demo" }
      ];
      const choice = await vscode.window.showQuickPick(choices, { title: "Arvexer model" });
      if (!choice) return;
      let model = "";
      if (choice.label === "Custom model ID") {
        model = await vscode.window.showInputBox({ prompt: "OpenAI model ID", value: config.get("model") });
        if (!model?.trim()) return;
      }
      await config.update("modelTier", choice.tier || "", vscode.ConfigurationTarget.Workspace);
      await config.update("model", model.trim(), vscode.ConfigurationTarget.Workspace);
      await config.update("demo", choice.label === "Offline demo", vscode.ConfigurationTarget.Workspace);
    } else if (message.type === "permission" && !running) {
      const choices = [
        { label: "Ask for approval", description: "Review proposed edits and commands.", value: "ask" },
        { label: "Allow workspace edits", description: "Apply bundled-agent edits automatically. Review commands.", value: "edits" },
        { label: "Allow enabled tools", description: "Run enabled tools and commands without further prompts.", value: "tools" }
      ];
      const choice = await vscode.window.showQuickPick(choices, { title: "Arvexer permissions for this window" });
      if (!choice || running) return;
      if (choice.value === "tools" && await vscode.window.showWarningMessage(
        "Allow commands and enabled tools to run with your user account’s permissions?", { modal: true }, "Allow tools") !== "Allow tools") return;
      if (!running) { permission = choice.value; refresh(); }
    } else if (message.type === "mention" && !running && root) {
      const files = await vscode.workspace.findFiles(new vscode.RelativePattern(root, "**/*"),
        new vscode.RelativePattern(root, "**/{.git,.arvex,.venv,node_modules,dist,build,__pycache__}/**"), 350);
      const picked = await vscode.window.showQuickPick(files.map(uri => ({
        label: path.relative(root.fsPath, uri.fsPath), uri,
      })), { placeHolder: "Find a workspace file to attach" });
      if (picked) await attach(picked.uri);
    } else if (message.type === "attach") {
      const files = await vscode.window.showOpenDialog({ defaultUri: root, canSelectMany: true, openLabel: "Attach to Arvexer" });
      for (const uri of files || []) await attach(uri);
    } else if (message.type === "detach") { attachments = attachments.filter(item => item.path !== message.path); refresh(); }
    else if (message.type === "allow" || message.type === "deny") await decide(message.id, message.type === "allow");
    else if (message.type === "preview" && pending?.id === message.id && pending.edit) await diff(pending.edit);
    else if (message.type === "changes" || message.type === "undo") {
      const edit = changes.find(item => item.id === message.id);
      if (!edit) return;
      if (message.type === "changes") { await diff(edit); return; }
      if (running || edit.undone || dirty(edit.file)) throw new Error("Save the file and let the active run finish before undoing.");
      const approved = await vscode.window.showWarningMessage(`Undo Arvexer’s edit to ${edit.relative}?`, { modal: true }, "Undo edit");
      if (approved !== "Undo edit") return;
      const file = await workspacePath(root.fsPath, edit.relative);
      if (await currentText(file) !== edit.after) throw new Error("The file has changed since that edit. Use the diff to recover it manually.");
      if (edit.before === null) await vscode.workspace.fs.delete(vscode.Uri.file(file), { useTrash: true });
      else await vscode.workspace.fs.writeFile(vscode.Uri.file(file), Buffer.from(edit.before));
      edit.undone = true;
      refresh();
    }
  }

  const command = (name, action) => vscode.commands.registerCommand(name, (...args) =>
    Promise.resolve().then(() => action(...args)).catch(error => vscode.window.showErrorMessage(error.message)));
  context.subscriptions.push(
    output,
    vscode.workspace.registerTextDocumentContentProvider("vexcod-preview", { provideTextDocumentContent: uri => previews.get(uri.toString()) ?? "" }),
    vscode.workspace.onDidChangeConfiguration(event => { if (event.affectsConfiguration("vexcod")) refresh(); }),
    command("vexcod.open", open),
    command("vexcod.configureOpenAI", async () => {
      const key = await vscode.window.showInputBox({ password: true, prompt: "Enter an OpenAI API key. Submit an empty value to clear the saved key." });
      if (key === undefined) return;
      if (key.trim()) {
        await context.secrets.store(providerSecret, key.trim());
        void vscode.window.showInformationMessage("Arvexer saved your OpenAI API key. Select Configured model to use it.");
      } else {
        await context.secrets.delete(providerSecret);
        void vscode.window.showInformationMessage("Arvexer cleared its saved OpenAI API key.");
      }
    }),
    command("vexcod.openProject", async () => {
      const folders = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false,
        canSelectMany: false, openLabel: "Open project folder" });
      if (folders?.length) await vscode.commands.executeCommand("vscode.openFolder", folders[0], { forceNewWindow: true });
    }),
    command("vexcod.attachSelection", () => attach(undefined, true)),
    command("vexcod.attachFile", attach),
    command("vexcod.openTerminal", async () => { await open(); vscode.window.createTerminal({ name: "Arvexer workspace", cwd: root }).show(); }),
    { dispose: stop },
  );
}

module.exports = { activate };

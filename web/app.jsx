import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { WorkPanel, Status, useLiveData } from "./workflow";
import { Constellation, WorkspaceWindow } from "./constellation";
import {
  ArrowDown, ArrowRight, ArrowUp, Check, ChevronRight, CircleDot,
  Command, FileText, FolderOpen, LockKeyhole, MessageSquare, Plus,
  Radio, RotateCw, Search, Settings2, Trash2, X, Activity, GitBranch, ListChecks, Sparkles, ShieldCheck, Zap,
} from "lucide-react";

const SESSION_TOKEN = "arvex-workbench-token";
const THEME_KEY = "arvex-workbench-theme";
const ThemeContext = React.createContext(null);
const rootPath = "/v1/agents";
const agentPath = (name) => `${rootPath}/${encodeURIComponent(name)}`;

function cachedTheme() {
  try { return localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light"; }
  catch { return "light"; }
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "dark" ? "#111521" : "#f7f7fb");
  try { localStorage.setItem(THEME_KEY, theme); } catch { /* The theme still works when storage is disabled. */ }
}

const INITIAL_THEME = cachedTheme();
applyTheme(INITIAL_THEME);

function initialToken() {
  const launchToken = new URLSearchParams(location.hash.slice(1)).get("token");
  if (launchToken) {
    history.replaceState(null, "", location.pathname + location.search);
    sessionStorage.setItem(SESSION_TOKEN, launchToken);
  }
  return sessionStorage.getItem(SESSION_TOKEN) || "";
}

function useData(api, path, revision = 0) {
  const [state, setState] = useState({ loading: true });
  useEffect(() => {
    const controller = new AbortController();
    setState({ loading: true });
    api(path, { signal: controller.signal }).then(
      (data) => setState({ data, loading: false }),
      (error) => { if (!controller.signal.aborted) setState({ error: error.message, loading: false }); },
    );
    return () => controller.abort();
  }, [api, path, revision]);
  return state;
}

function Brand() {
  return <div className="brand"><span className="brand-mark"><Command size={19} /></span> arvex<span className="brand-point">.</span></div>;
}

function Avatar({ name, small = false }) {
  const letters = name.split(/[-_]/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
  const color = [...name].reduce((sum, char) => sum + char.charCodeAt(0), 0) % 4;
  return <span aria-hidden="true" className={`avatar color-${color} ${small ? "avatar-small" : ""}`}>{letters}</span>;
}

function Orb() {
  return <div className="orb-wrap" aria-hidden="true">
    <div className="orbit orbit-one"></div><div className="orbit orbit-two"></div>
    <div className="orb"><span className="orb-lines"></span></div>
    <span className="orbit-dot"></span><span className="orbit-cross">+</span>
  </div>;
}

function EmptyCard({ name, children }) {
  return <section className="empty-card">
    <div className="empty-copy">
      <span className="empty-symbol">{name ? <MessageSquare size={19} /> : <Command size={20} />}</span>
      <h2>{name ? "Start a conversation." : "Create your first agent."}</h2>
      <p>{name ? `Send a message to ${name}. Your conversation is saved in this project.` : "Give your agent a name, then set its instructions and start chatting."}</p>
      {children}
    </div>
    <Orb />
  </section>;
}

function Login({ onConnect, error }) {
  const [value, setValue] = useState("");
  return <main className="login">
    <Brand />
    <form className="login-card" onSubmit={(event) => { event.preventDefault(); onConnect(value.trim()); }}>
      <span className="empty-symbol"><LockKeyhole size={21} /></span>
      <h1>Open your workbench.</h1>
      <p>Enter the workbench token printed by <code>arvex gui</code>.</p>
      <label htmlFor="token">Workbench token</label>
      <input id="token" autoFocus autoComplete="off" type="password" required value={value}
             onChange={(event) => setValue(event.target.value)} />
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary" type="submit" disabled={!value.trim()}>Connect <ArrowRight size={16} /></button>
    </form>
  </main>;
}

function NewAgent({ api, onClose, onCreated }) {
  const dialog = useRef(null);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { dialog.current.showModal(); }, []);

  async function create(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const agent = await api(rootPath, { method: "POST", data: { name } });
      onCreated(agent.name);
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  }

  return <dialog ref={dialog} onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }} aria-labelledby="create-title">
    <form onSubmit={create} className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-4">
        <h2 id="create-title">New agent</h2>
        <button type="button" className="icon-button" disabled={busy} onClick={onClose} aria-label="Close dialog"><X size={18} /></button>
      </div>
      <label>Agent name<input autoFocus required pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,47}" maxLength={48}
                             placeholder="e.g. research" value={name} onChange={(event) => setName(event.target.value)} /></label>
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary self-end" type="submit" disabled={busy}>{busy ? "Creating…" : "Create agent"} <ArrowRight size={16} /></button>
    </form>
  </dialog>;
}

function Chat({ name, api, compact = false, onBusyChange }) {
  const path = agentPath(name);
  const stored = useData(api, path + "/history");
  const [historyOverride, setHistoryOverride] = useState(null);
  const [added, setAdded] = useState([]);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const [clearing, setClearing] = useState(false);
  const [notice, setNotice] = useState("");
  const retry = useRef(null);
  const end = useRef(null);
  const input = useRef(null);
  useEffect(() => { onBusyChange?.(Boolean(pending) || clearing); }, [pending, clearing, onBusyChange]);
  const messages = [...(historyOverride ?? stored.data?.messages ?? []), ...added];
  const count = messages.length;
  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [count, pending]);

  async function clearHistory() {
    if (pending || clearing || !window.confirm(`Clear all chat history for ${name}? This affects every interface using this agent. Saved memory and recalled excerpts will remain.`)) return;
    setClearing(true);
    setError("");
    setNotice("");
    try {
      await api(path + "/history", { method: "DELETE" });
      setHistoryOverride([]);
      setAdded([]);
      retry.current = null;
      setNotice("Chat history cleared. Saved memory is kept.");
      input.current?.focus();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setClearing(false);
    }
  }

  async function send(event) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || pending || clearing || !stored.data) return;
    if (retry.current?.message !== message) {
      retry.current = { message, message_id: Array.from(crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, "0")).join("") };
    }
    setDraft("");
    setPending(message);
    setError("");
    setNotice("");
    const messageId = retry.current.message_id;
    const seenApprovals = new Set();
    let finished = false;
    let polling = false;
    const timer = setInterval(async () => {
      if (finished || polling) return;
      polling = true;
      try {
        const { approvals } = await api(path + "/approvals?message_id=" + encodeURIComponent(messageId));
        for (const request of approvals) {
          if (finished || seenApprovals.has(request.id)) continue;
          seenApprovals.add(request.id);
          const approved = window.confirm(request.message + "\n\nAllow this operation once?");
          await api(path + "/approvals/" + request.id, {
            method: "POST", data: { message_id: messageId, approved },
          });
        }
      } catch (failure) {
        if (!finished) setError(failure.message);
      } finally {
        polling = false;
      }
    }, 500);
    try {
      const response = await api(path + "/chat", { method: "POST", data: retry.current });
      retry.current = null;
      setAdded((current) => [...current, { role: "user", content: message }, { role: "assistant", content: response.answer }]);
    } catch (failure) {
      setError(failure.message);
      setDraft((current) => current || message);
    } finally {
      finished = true;
      clearInterval(timer);
      setPending("");
      input.current?.focus();
    }
  }

  return <div className="chat-layout"><div className="chat-pane">
    <div className="transcript" aria-label="Conversation">
      <div className="transcript-inner">
        <div className="transcript-heading">
          <span><MessageSquare size={15} /> Conversation</span>
          {count > 0 && <div className="flex items-center gap-3">
            <button type="button" className="quiet-button" disabled={Boolean(pending) || clearing} onClick={clearHistory}>
              <Trash2 size={14} /> {clearing ? "Clearing…" : "Clear history"}</button>
            <button type="button" className="quiet-button" onClick={() => end.current?.scrollIntoView()}><ArrowDown size={14} /> Latest</button>
          </div>}
        </div>
        {stored.loading && <p role="status" className="status">Loading conversation…</p>}
        {stored.error && <p className="error" role="alert">{stored.error}</p>}
        {stored.data && !count && !pending && <EmptyCard name={name} />}
        <div className="message-list" role="log" aria-label="Chat messages">
          {messages.map((message, index) => <Message key={index} name={name} {...message} />)}
          {pending && <><Message name={name} role="user" content={pending} /><p className="status flex items-center gap-2"><Radio size={15} /> {name} is replying…</p></>}
        </div>
        <div ref={end} />
      </div>
    </div>
    <form className="composer-wrap" onSubmit={send}>
      {error && <p className="error" role="alert">{error}</p>}
      {notice && <p className="status" role="status">{notice}</p>}
      <div className="composer">
        <textarea ref={input} value={draft} onChange={(event) => setDraft(event.target.value)} maxLength={12000}
                  rows={2} placeholder={`Message ${name}…`} aria-label={`Message ${name}`}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      event.currentTarget.form.requestSubmit();
                    }
                  }} />
        <button type="submit" className="send-button" aria-label="Send message" title="Send message"
                disabled={!draft.trim() || Boolean(pending) || clearing || !stored.data}><ArrowUp size={19} /></button>
      </div>
      <small><span>Enter to send</span><span>Shift + Enter for a new line</span></small>
    </form>
  </div>{!compact && <WorkPanel name={name} api={api} />}</div>;
}

function Message({ name, role, content }) {
  return <article className={`message message-${role}`}>
    {role === "assistant" ? <Avatar name={name} small /> : <span className="avatar avatar-small user-avatar">Y</span>}
    <div><h3>{role === "assistant" ? name : "You"}</h3><p>{content}</p></div>
  </article>;
}

const modelTiers = [
  ["fast", "Fast model", "Light and fast for simple tasks."],
  ["balanced", "Balanced model", "Average everyday use. The default for agents."],
  ["advanced", "Advanced model", "Your most capable model for complex tasks."],
];

function ModelTierSettings({ api, revision, values, onChange, disabled }) {
  const [refresh, setRefresh] = useState(0);
  const listing = useData(api, "/v1/models", `${revision}:${refresh}`);
  const models = listing.data?.models || [];
  return <section className="fields plugin-settings" aria-label="General model choices">
    <div><h2>Three model choices</h2><p className="field-note">Assign a model to each tier. Agents use Balanced by default and follow changes made here.</p></div>
    <div className="flex items-center justify-between gap-3"><p className="field-note" role="status">{listing.loading ? "Loading models from the current connection…" : listing.error || `${models.length} models available to this connection.`}</p>
      <button type="button" className="quiet-button" disabled={disabled || listing.loading} onClick={() => setRefresh((value) => value + 1)}>Refresh models</button></div>
    {modelTiers.map(([tier, label, description]) => <div key={tier} className="model-field"><label htmlFor={`model-${tier}`}>{label}</label>
      <select id={`model-${tier}`} value={values[tier] || ""} disabled={disabled || listing.loading || !listing.data} onChange={(event) => onChange({ ...values, [tier]: event.target.value })}>
        {!values[tier] && <option value="">Select a model</option>}
        {values[tier] && !models.includes(values[tier]) && <option value={values[tier]} disabled>{values[tier]} (unavailable to this connection)</option>}
        {models.map((model) => <option key={model} value={model}>{model}</option>)}
      </select><p className="field-note">{description}</p>
    </div>)}
  </section>;
}

function GeneralSettings({ api }) {
  const config = useData(api, "/v1/config");
  if (config.loading) return <p className="editor-pane status">Loading general settings…</p>;
  if (config.error) return <p className="editor-pane error" role="alert">{config.error}</p>;
  return <GeneralForm api={api} config={config.data} />;
}

function GeneralForm({ api, config }) {
  const { setTheme } = React.useContext(ThemeContext);
  const [saved, setSaved] = useState(config);
  const savedTheme = useRef(saved.theme);
  savedTheme.current = saved.theme;
  useEffect(() => () => setTheme(savedTheme.current), [setTheme]);
  const [fields, setFields] = useState(config);
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const change = (key, value) => { setFields((current) => ({ ...current, [key]: value })); setNotice(""); };
  async function save(event) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    const data = Object.fromEntries(["provider", "account", "theme"].filter((key) => fields[key] && fields[key] !== saved[key]).map((key) => [key, fields[key]]));
    if (apiKey) data.api_key = apiKey;
    if (JSON.stringify(fields.model_tiers) !== JSON.stringify(saved.model_tiers)) data.model_tiers = fields.model_tiers;
    try {
      const updated = await api("/v1/config", { method: "PATCH", data });
      setSaved(updated); setFields(updated); setApiKey(""); setRevision((value) => value + 1); setNotice("Saved");
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  return <div className="editor-pane"><form className="editor-form" onSubmit={save}>
    <div className="editor-title"><h1>General settings</h1><p>Connect your LLM and assign three models for simple, everyday, and complex tasks.</p></div>
    <fieldset disabled={busy}><div className="fields">
      <label>Theme<select aria-label="Theme" value={fields.theme} onChange={(event) => { change("theme", event.target.value); setTheme(event.target.value); }}>
        <option value="light">Light</option><option value="dark">Dark</option>
      </select><span className="field-note">Preview changes immediately. Save general settings to remember the theme for this project.</span></label>
      <label>LLM connection<select value={fields.provider} onChange={(event) => change("provider", event.target.value)}>
        <option value="openai">OpenAI API key</option><option value="chatgpt">ChatGPT account</option><option value="claude">Claude Console</option>
      </select></label>
      {fields.provider === "openai" ? <label>API key<input type="password" autoComplete="off" placeholder={saved.connected && saved.provider === "openai" ? "Key configured · enter a new key to replace" : "Enter your API key"}
        value={apiKey} onChange={(event) => setApiKey(event.target.value)} /></label> :
        <label>Connected account / profile<input value={fields.account} onChange={(event) => change("account", event.target.value)} />
          <span className="field-note">Connect an account using {fields.provider === "chatgpt" ? "arvex setup --openai" : "arvex setup --claude"}, then select its name here.</span></label>}
      <p className="field-note">{saved.connected ? `Active connection: ${saved.provider}${saved.account ? ` / ${saved.account}` : ""}` : "No LLM connected yet."} Save a new connection before refreshing its model list.</p>
      <ModelTierSettings api={api} revision={revision} values={fields.model_tiers} onChange={(tiers) => change("model_tiers", tiers)}
        disabled={fields.provider !== saved.provider || (fields.provider !== "openai" && fields.account !== saved.account) || Boolean(apiKey)} />
      <p className="field-note">Settings directory: {saved.config_dir}</p>
      <p className="field-note">Filesystem and terminal plugins are available locally. Enable access separately for each agent. External MCP services are connected in each agent’s configuration.</p>
    </div></fieldset>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="save-row"><button className="primary" disabled={busy}>{busy ? "Saving…" : "Save general settings"}</button><span role="status">{notice}</span></div>
  </form></div>;
}

function MCPSettings({ servers, onChange }) {
  const [name, setName] = useState("");
  const [transport, setTransport] = useState("stdio");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [cwd, setCwd] = useState("");
  const [url, setUrl] = useState("");
  const [editing, setEditing] = useState("");
  const [error, setError] = useState("");
  function reset() { setName(""); setCommand(""); setArgs(""); setCwd(""); setUrl(""); setEditing(""); setError(""); }
  function edit(key, service) {
    setEditing(key); setName(key); setTransport(service.transport || "stdio");
    setCommand(service.command || ""); setArgs((service.args || []).join("\n")); setCwd(service.cwd || ""); setUrl(service.url || "");
  }
  function add() {
    const key = name.trim();
    if (!key || key.includes("/") || (transport === "stdio" ? !command.trim() : !/^https?:\/\//.test(url))) {
      setError("Enter a service name and a valid command or HTTP URL."); return;
    }
    if (key !== editing && Object.hasOwn(servers, key)) { setError("That service name already exists."); return; }
    const next = { ...servers }; if (editing) delete next[editing];
    next[key] = transport === "http" ? { transport, url } : { transport, command: command.trim(), args: args.split("\n").filter(Boolean), ...(cwd ? { cwd } : {}) };
    onChange(next); reset();
  }
  return <div className="fields plugin-settings"><div><h3>External MCP services</h3><p className="field-note">Arvex connects as an MCP client. Calls use this agent’s approval policy. External MCP tools are available in Arvex chat; arvex-clt uses local plugins.</p></div>
    {Object.entries(servers).map(([key, service]) => <div key={key} className="service-row"><div><strong>{key}</strong><p className="field-note">{service.transport === "http" ? service.url : service.command}</p></div>
      <button type="button" className="quiet-button" onClick={() => edit(key, service)}>Edit</button>
      <button type="button" className="quiet-button" onClick={() => { const next = { ...servers }; delete next[key]; onChange(next); if (editing === key) reset(); }}>Remove</button></div>)}
    <div className="form-grid"><label>Service name<input value={name} onChange={(event) => setName(event.target.value)} placeholder="e.g. documentation" /></label>
      <label>Connection<select value={transport} onChange={(event) => setTransport(event.target.value)}><option value="stdio">Local command (stdio)</option><option value="http">HTTP service</option></select></label></div>
    {transport === "stdio" ? <><label>Command<input value={command} onChange={(event) => setCommand(event.target.value)} placeholder="Executable path or command" /></label>
      <label>Arguments (one per line)<textarea rows={3} value={args} onChange={(event) => setArgs(event.target.value)} /></label>
      <label>Working directory<input value={cwd} onChange={(event) => setCwd(event.target.value)} placeholder="Project directory" /></label></> :
      <label>Service URL<input type="url" value={url} onChange={(event) => setUrl(event.target.value)} placeholder="https://example.com/mcp" /></label>}
    {error && <p className="error" role="alert">{error}</p>}
    <div className="flex gap-3"><button type="button" className="quiet-button" onClick={add}>{editing ? "Update service" : "Add service"}</button>
      {editing && <button type="button" className="quiet-button" onClick={reset}>Cancel edit</button>}</div>
    <p className="field-note">Save agent changes to apply these connections.</p>
  </div>;
}

function SkillsEditor({ name, api }) {
  const [revision, setRevision] = useState(0);
  const config = useData(api, agentPath(name) + "/config", revision);
  const [filename, setFilename] = useState("");
  const [content, setContent] = useState("---\nname: my-skill\ndescription: When to use this skill.\n---\n\n# Instructions\n\n");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  async function edit(skill) {
    setBusy(true); setError(""); setNotice("");
    try { const data = await api(agentPath(name) + "/skills/" + encodeURIComponent(skill)); setFilename(skill); setContent(data.content); }
    catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  async function save(event) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    try { await api(agentPath(name) + "/skills/" + encodeURIComponent(filename), { method: "PUT", data: { content } }); setNotice("Skill saved. Enable it in Configuration."); setRevision((value) => value + 1); }
    catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  return <div className="editor-pane"><div className="editor-form"><div className="editor-title"><h2>Skills</h2><p>Save Markdown instructions. Agents see names and descriptions and load instructions when needed.</p></div>
    {config.error && <p className="error" role="alert">{config.error}</p>}
    <div className="skill-list">{(config.data?.skill_catalog || []).map((skill) => <button disabled={busy} type="button" className="service-row skill-card" key={skill.id} onClick={() => edit(skill.id)}>
      <strong>{skill.name}</strong><span className="field-note">{skill.description}</span><small>{config.data.skills.includes(skill.id) ? "Enabled" : "Disabled"}</small></button>)}</div>
    <form onSubmit={save} className="fields"><fieldset disabled={busy} className="fields"><label>Markdown filename<input required value={filename} onChange={(event) => setFilename(event.target.value)} placeholder="e.g. code-review.md" /></label>
      <label>Skill Markdown<textarea required rows={14} value={content} onChange={(event) => setContent(event.target.value)} /></label></fieldset>
      {error && <p className="error" role="alert">{error}</p>}<div className="save-row"><button className="primary" disabled={busy}>{busy ? "Saving…" : "Save skill"}</button><span role="status">{notice}</span></div>
    </form></div></div>;
}

function Editor({ name, api, tab, onSaved }) {
  const path = agentPath(name) + "/config";
  const config = useData(api, path);
  if (config.loading) return <p className="editor-pane status" role="status">Loading agent settings…</p>;
  if (config.error) return <p className="editor-pane error" role="alert">{config.error}</p>;
  return <EditorForm path={path} config={config.data} api={api} tab={tab} onSaved={onSaved} />;
}

function EditorForm({ path, config, api, tab, onSaved }) {
  const [saved, setSaved] = useState(config);
  const [fields, setFields] = useState(config);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const instructions = tab === "instructions";
  const change = (key, value) => {
    setNotice("");
    setFields((current) => ({ ...current, [key]: value }));
  };
  const keys = instructions ? ["instructions"] : ["name", "model_tier", "file_access", "approval_mode", "active_channel", "config_dir", "tools", "skills", "mcp_servers", "planning_enabled", "subagents_enabled", "subagent_access", "max_subagents"];
  const changes = Object.fromEntries(keys.filter((key) => JSON.stringify(fields[key]) !== JSON.stringify(saved[key]))
    .map((key) => [key, fields[key]]));

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const updated = await api(path, { method: "PATCH", data: changes });
      setSaved(updated);
      setFields(updated);
      setNotice("Saved");
      onSaved(updated);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  function terminal(checked) {
    const tools = fields.file_access === "none" ? [] : ["filesystem"];
    if (checked) tools.push("terminal");
    change("tools", tools);
  }

  function fileAccess(access) {
    const tools = access === "none" ? [] : ["filesystem"];
    if (fields.tools.includes("terminal")) tools.push("terminal");
    change("file_access", access);
    change("tools", tools);
  }

  return <div className="editor-pane"><form onSubmit={save} className="editor-form">
    <div className="editor-title"><h2>{instructions ? "Instructions" : "Agent configuration"}</h2>
      <p>{instructions ? "Set the guidance this agent follows in every conversation." : "Manage the model, tools, and local settings for this agent."}</p></div>
    <fieldset disabled={busy}>
      {instructions ? <label className="instruction-field">instruction.md<textarea aria-label="Agent instructions" rows={13} required value={fields.instructions}
        onChange={(event) => change("instructions", event.target.value)} /></label> :
        <div className="fields">
          <div className="form-grid">
            <label>Agent name<input required pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,47}" value={fields.name}
              onChange={(event) => change("name", event.target.value)} /></label>
            <div><label>Model tier<select aria-label="Model tier" value={fields.model_tier || ""} onChange={(event) => change("model_tier", event.target.value)}>
              {!fields.model_tier && <option value="" disabled>Current custom model · {saved.effective_model}</option>}
              {modelTiers.map(([tier, label]) => <option key={tier} value={tier}>{label.replace(" model", "")} · {fields.model_tiers[tier] || "Not configured"}{tier === "balanced" ? " (default)" : ""}</option>)}
            </select></label><p className="field-note">Active: {saved.provider} / {saved.effective_model || "Account default"}. Change model assignments in General settings.</p></div>
            <label>Filesystem access<select value={fields.file_access} onChange={(event) => fileAccess(event.target.value)}>
              <option value="none">Disabled</option><option value="read">Read only</option><option value="write">Read, create, edit, and delete files</option>
            </select></label>
            <label>Approvals<select value={fields.approval_mode || "ask"} onChange={(event) => change("approval_mode", event.target.value)}>
              <option value="ask">Ask for writes, outside access, and terminal commands</option>
              <option value="always">Always allow; hazardous commands still ask</option>
            </select></label>
            <label>Active channel<select value={fields.active_channel} onChange={(event) => change("active_channel", event.target.value)}>
              <option value="terminal">Terminal</option><option value="telegram">Telegram</option>
            </select></label>
          </div>
          <div className="automation-settings"><div className="panel-section-title"><h3><ListChecks size={17} /> How this agent works</h3></div>
            <label className="check-label"><input type="checkbox" aria-label="Enable planning" checked={fields.planning_enabled} onChange={(event) => change("planning_enabled", event.target.checked)} /><span>Plan complex tasks first<span className="field-note">Create steps, ask for missing details when needed, then work through the plan.</span></span></label>
            <label className="check-label"><input type="checkbox" aria-label="Enable subagents" checked={fields.subagents_enabled} onChange={(event) => change("subagents_enabled", event.target.checked)} /><span>Parallel subagents<span className="field-note">Delegate focused tasks with explicit file grants and a fast, balanced, or advanced model.</span></span></label>
            <div className="form-grid"><label>Subagent file limit<select value={fields.subagent_access} onChange={(event) => change("subagent_access", event.target.value)}><option value="none">No files</option><option value="read">Read only (default)</option><option value="write">Allow scoped writes with approval</option></select></label>
            <label>Parallel worker limit<select value={fields.max_subagents} onChange={(event) => change("max_subagents", Number(event.target.value))}>{[1,2,3,4].map((count) => <option key={count} value={count}>{count} workers</option>)}</select></label></div>
            <p className="scope-note"><ShieldCheck size={15} /> Subagents cannot use shell or MCP, access private state, or create more subagents.</p>
          </div>
          <label className="check-label"><input type="checkbox" checked={fields.tools.includes("terminal")} onChange={(event) => terminal(event.target.checked)} />
            <span>Terminal tool<span className="field-note">Runs shell commands with the host user’s permissions.</span></span></label>
          <label>Shared settings directory<input required value={fields.config_dir} onChange={(event) => change("config_dir", event.target.value)} /></label>
          <div><p className="field-label">Skills</p><div className="skill-list">
            {fields.available_skills.map((skill) => <label key={skill} className="check-label">
              <input type="checkbox" aria-label={`Enable ${fields.skill_catalog.find((entry) => entry.id === skill)?.name || skill}`} checked={fields.skills.includes(skill)} onChange={(event) => change("skills",
                event.target.checked ? [...fields.skills, skill] : fields.skills.filter((name) => name !== skill))} />
              <span>{fields.skill_catalog.find((entry) => entry.id === skill)?.name || skill}<span className="field-note">{fields.skill_catalog.find((entry) => entry.id === skill)?.description}</span></span>
            </label>)}
            {!fields.available_skills.length && <span className="field-note">No skills installed.</span>}
          </div></div>
          <MCPSettings servers={fields.mcp_servers || {}} onChange={(servers) => change("mcp_servers", servers)} />
        </div>}
    </fieldset>
    {error && <p className="error" role="alert">{error}</p>}
    <div className="save-row">
      <button type="submit" className="primary" disabled={busy || !Object.keys(changes).length}>{busy ? "Saving…" : "Save changes"}</button>
      <span className="save-notice" role="status">{notice && <><Check size={16} /> {notice}</>}</span>
    </div>
  </form></div>;
}

const tabs = [
  ["chat", "Chat", MessageSquare],
  ["settings", "Configuration", Settings2],
  ["instructions", "Instructions", FileText],
  ["skills", "Skills", FileText],
  ["activity", "Activity", Activity],
];

function Workbench({ api, onDisconnect }) {
  const { setTheme } = React.useContext(ThemeContext);
  const [revision, setRevision] = useState(0);
  const [windows, setWindows] = useState([]);
  const [creating, setCreating] = useState(false);
  const [placementRequest, setPlacementRequest] = useState(null);
  const creationPoint = useRef(null);
  const nextWindow = useRef(0);
  const health = useData(api, "/health");
  const appearance = useData(api, "/v1/config");
  useEffect(() => { if (appearance.data?.theme) setTheme(appearance.data.theme); }, [appearance.data?.theme, setTheme]);
  const listing = useLiveData(api, rootPath, 3000, revision);
  const liveWork = useLiveData(api, "/v1/workbench", 1500);
  const states = liveWork.data?.agents || [];
  const agents = listing.data?.agents || [];
  const project = health.data?.project || "";
  const projectName = project.split(/[\\/]/).filter(Boolean).at(-1) || "Project";
  const focused = windows.filter((item) => !item.minimised).at(-1);
  const refresh = () => setRevision((value) => value + 1);
  function open(agent = "", tab = "general", childId = "") {
    setWindows((current) => {
      const existing = current.find((item) => item.agent === agent && item.tab === tab);
      if (existing) return [...current.filter((item) => item.id !== existing.id), { ...existing, minimised: false, childId }];
      return [...current, { id: ++nextWindow.current, agent, tab, childId, minimised: false, busy: false, offset: current.filter((item) => !item.minimised).length % 5 }];
    });
  }
  function focus(id) { setWindows((current) => current.at(-1)?.id === id ? current : [...current.filter((item) => item.id !== id), current.find((item) => item.id === id)]); }
  function minimise(id) { setWindows((current) => current.map((item) => item.id === id ? { ...item, minimised: true } : item)); }
  function close(id) { setWindows((current) => current.flatMap((item) => item.id !== id ? [item] : item.busy ? [{ ...item, minimised: true }] : [])); }
  const busyChanged = React.useCallback((id, busy) => setWindows((current) => current.some((item) => item.id === id && item.busy !== busy) ? current.map((item) => item.id === id ? { ...item, busy } : item) : current), []);
  function create(point) { creationPoint.current = point || null; setCreating(true); }
  function saved(oldName, agent) { if (agent.name !== oldName) { setWindows((current) => current.map((item) => item.agent === oldName ? { ...item, agent: agent.name } : item)); refresh(); } }
  return <main className="constellation-workspace">
    <Constellation agents={agents} states={states} project={project} selectedAgent={focused?.agent} placementRequest={placementRequest}
      onSelect={open} onSelectChild={(parent, id) => open(parent, "activity", id)} onCreate={create} onSettings={() => open()} />
    <header className="constellation-hud"><div className="constellation-brand"><Brand /><span /><span title={project}>{projectName}</span></div>
      <nav aria-label="Project controls"><button className="hud-icon" aria-label="Show constellation" title="Show constellation" onClick={() => setWindows((current) => current.map((item) => ({ ...item, minimised: true })))}><Command size={17} /></button><button className="hud-icon" aria-label="Refresh project" title="Refresh project" onClick={refresh}><RotateCw size={17} /></button><button className="hud-icon" aria-label="General settings" title="General settings" onClick={() => open()}><Settings2 size={18} /></button><button className="primary" onClick={() => create()}><Plus size={16} /><span>New agent</span></button><button className="hud-icon disconnect" aria-label="Disconnect" title="Disconnect" onClick={onDisconnect}><LockKeyhole size={16} /></button></nav>
    </header>
    {listing.loading && <p className="canvas-notice" role="status">Connecting your constellation…</p>}
    {(listing.error || health.error || liveWork.error) && <p className="canvas-notice error" role="alert">{listing.error || health.error || liveWork.error}</p>}
    <div className="workspace-windows">{windows.map((item, index) => {
      const [, label = "General settings", Icon = Settings2] = tabs.find(([key]) => key === item.tab) || [];
      const state = states.find((entry) => entry.agent === item.agent);
      const title = item.agent ? `${item.agent} · ${label}` : "General settings";
      return <div key={item.id} className="workspace-window-layer" style={{ zIndex: 30 + index }}><WorkspaceWindow window={item} title={title} icon={Icon} status={item.agent ? state?.status : undefined} activity={state?.activity}
        onFocus={() => focus(item.id)} onClose={() => close(item.id)} onMinimise={() => minimise(item.id)}
        actions={item.agent && tabs.map(([value, name, ActionIcon]) => <button key={value} aria-current={item.tab === value ? "page" : undefined} onClick={() => open(item.agent, value)}><ActionIcon size={14} />{name}</button>)}>
        {item.tab === "general" ? <GeneralSettings api={api} /> : item.tab === "chat" ? <Chat key={item.agent} name={item.agent} api={api} compact onBusyChange={(busy) => busyChanged(item.id, busy)} /> : item.tab === "activity" ? <div className="editor-pane activity-view"><WorkPanel key={item.agent} name={item.agent} api={api} initialSelected={item.childId} expanded /></div> : item.tab === "skills" ? <SkillsEditor key={item.agent} name={item.agent} api={api} /> : <Editor key={item.agent + item.tab} name={item.agent} api={api} tab={item.tab} onSaved={(agent) => saved(item.agent, agent)} />}
      </WorkspaceWindow></div>;
    })}</div>
    {!!windows.length && <nav className="constellation-dock" aria-label="Open windows">{windows.map((item) => { const [, label = "General settings", Icon = Settings2] = tabs.find(([key]) => key === item.tab) || []; return <button key={item.id} aria-label={`Restore ${item.agent ? item.agent + " " : ""}${label}`} aria-pressed={!item.minimised && focused?.id === item.id} onClick={() => { setWindows((current) => [...current.filter((entry) => entry.id !== item.id), { ...item, minimised: false }]); }}><Icon size={15} /><span>{item.agent || "Project"}<small>{label}</small></span>{item.busy && <span className="live-dot" />}</button>; })}</nav>}
    {creating && <NewAgent api={api} onClose={() => setCreating(false)} onCreated={(name) => { setCreating(false); if (creationPoint.current) setPlacementRequest({ name, point: creationPoint.current }); refresh(); open(name, "settings"); }} />}
  </main>;
}

function App() {
  const [theme, setTheme] = useState(INITIAL_THEME);
  useEffect(() => { applyTheme(theme); }, [theme]);
  const [token, setToken] = useState(initialToken);
  const [error, setError] = useState("");
  function connect(value) {
    setToken(value);
    setError("");
    if (value) sessionStorage.setItem(SESSION_TOKEN, value);
    else sessionStorage.removeItem(SESSION_TOKEN);
  }
  const api = React.useCallback(async (path, { data, signal, method = "GET" } = {}) => {
    const response = await fetch(path, {
      method, signal,
      headers: { Authorization: "Bearer " + token, ...(data ? { "Content-Type": "application/json" } : {}) },
      body: data ? JSON.stringify(data) : undefined,
    });
    if (signal?.aborted) throw new DOMException("Request aborted", "AbortError");
    if (response.status === 401 || response.status === 403) {
      connect("");
      setError("Enter a valid workbench token.");
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The request failed.");
    return result;
  }, [token]);
  return <ThemeContext.Provider value={{ theme, setTheme }}>
    {token ? <Workbench api={api} onDisconnect={() => connect("")} /> : <Login onConnect={connect} error={error} />}
  </ThemeContext.Provider>;
}

createRoot(document.getElementById("root")).render(<App />);

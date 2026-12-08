import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowDown, ArrowRight, ArrowUp, Check, ChevronRight, CircleDot,
  Command, FileText, FolderOpen, LockKeyhole, MessageSquare, Plus,
  Radio, RotateCw, Search, Settings2, X,
} from "lucide-react";

const SESSION_TOKEN = "arvex-workbench-token";
const rootPath = "/v1/agents";
const agentPath = (name) => `${rootPath}/${encodeURIComponent(name)}`;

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

function Sidebar({ agents, selected, project, onSelect, onCreate, onRefresh }) {
  const [filter, setFilter] = useState("");
  const visible = agents.filter((name) => name.toLowerCase().includes(filter.trim().toLowerCase()));
  return <aside className="sidebar">
    <div className="sidebar-top"><Brand /></div>
    <div className="agent-nav">
      <div className="section-label"><h2>Agents</h2><span>{agents.length}</span></div>
      <button type="button" className="new-agent" onClick={onCreate}><Plus size={17} /> New agent</button>
      <div className="search-field"><Search size={16} /><input type="search" aria-label="Filter agents" placeholder="Find an agent…" value={filter}
        onChange={(event) => setFilter(event.target.value)} /></div>
      <nav aria-label="Project agents" className="agent-list">
        {visible.map((name) => <button key={name} type="button" onClick={() => onSelect(name)} aria-current={selected === name ? "true" : undefined}>
          <Avatar name={name} small /><span>{name}</span>{selected === name && <ChevronRight className="agent-chevron" size={15} />}
        </button>)}
        {!visible.length && <p>{filter ? "No matching agents." : "No agents yet."}</p>}
      </nav>
    </div>
    <div className="project-foot">
      <FolderOpen size={18} />
      <div className="min-w-0"><span>Project directory</span><strong title={project}>{project}</strong></div>
      <button className="icon-button" onClick={onRefresh} aria-label="Refresh project" title="Refresh project"><RotateCw size={15} /></button>
    </div>
  </aside>;
}

function Chat({ name, api }) {
  const path = agentPath(name);
  const stored = useData(api, path + "/history");
  const [added, setAdded] = useState([]);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const retry = useRef(null);
  const end = useRef(null);
  const input = useRef(null);
  const messages = [...(stored.data?.messages || []), ...added];
  const count = messages.length;
  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [count, pending]);

  async function send(event) {
    event.preventDefault();
    const message = draft.trim();
    if (!message || pending || !stored.data) return;
    if (retry.current?.message !== message) {
      retry.current = { message, message_id: Array.from(crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, "0")).join("") };
    }
    setDraft("");
    setPending(message);
    setError("");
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

  return <div className="chat-pane">
    <div className="transcript" aria-label="Conversation">
      <div className="transcript-inner">
        <div className="transcript-heading">
          <span><MessageSquare size={15} /> Conversation</span>
          {count > 0 && <button className="quiet-button" onClick={() => end.current?.scrollIntoView()}><ArrowDown size={14} /> Latest</button>}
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
                disabled={!draft.trim() || Boolean(pending) || !stored.data}><ArrowUp size={19} /></button>
      </div>
      <small><span>Enter to send</span><span>Shift + Enter for a new line</span></small>
    </form>
  </div>;
}

function Message({ name, role, content }) {
  return <article className={`message message-${role}`}>
    {role === "assistant" ? <Avatar name={name} small /> : <span className="avatar avatar-small user-avatar">Y</span>}
    <div><h3>{role === "assistant" ? name : "You"}</h3><p>{content}</p></div>
  </article>;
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
  const keys = instructions ? ["instructions"] : ["name", "model", "file_access", "approval_mode", "active_channel", "config_dir", "tools", "skills"];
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
      {instructions ? <label className="instruction-field">instruction.md<textarea rows={13} required value={fields.instructions}
        onChange={(event) => change("instructions", event.target.value)} /></label> :
        <div className="fields">
          <div className="form-grid">
            <label>Agent name<input required pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,47}" value={fields.name}
              onChange={(event) => change("name", event.target.value)} /></label>
            <label>Model<input required value={fields.model} onChange={(event) => change("model", event.target.value)} />
              <span className="field-note">Active model · {saved.effective_model || "Account default"}</span></label>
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
          <label className="check-label"><input type="checkbox" checked={fields.tools.includes("terminal")} onChange={(event) => terminal(event.target.checked)} />
            <span>Terminal tool<span className="field-note">Runs shell commands with the host user’s permissions.</span></span></label>
          <label>Shared settings directory<input required value={fields.config_dir} onChange={(event) => change("config_dir", event.target.value)} /></label>
          <div><p className="field-label">Skills</p><div className="skill-list">
            {fields.available_skills.map((skill) => <label key={skill} className="check-label">
              <input type="checkbox" checked={fields.skills.includes(skill)} onChange={(event) => change("skills",
                event.target.checked ? [...fields.skills, skill] : fields.skills.filter((name) => name !== skill))} />
              {skill}
            </label>)}
            {!fields.available_skills.length && <span className="field-note">No skills installed.</span>}
          </div></div>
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
];

function Workbench({ api, onDisconnect }) {
  const [revision, setRevision] = useState(0);
  const [selected, setSelected] = useState("");
  const [tab, setTab] = useState("chat");
  const [creating, setCreating] = useState(false);
  const health = useData(api, "/health");
  const listing = useData(api, rootPath, revision);
  const agents = listing.data?.agents || [];
  const name = agents.includes(selected) ? selected : agents[0];
  const refresh = () => setRevision((value) => value + 1);

  function choose(agent) {
    setSelected(agent);
    setTab("chat");
  }

  function saved(agent) {
    if (agent.name !== name) {
      setSelected(agent.name);
      refresh();
    }
  }

  return <div className="workspace">
    <Sidebar agents={agents} selected={name} project={health.data?.project || "—"} onSelect={choose}
             onCreate={() => setCreating(true)} onRefresh={refresh} />
    <main className="work-area">
      <header className="workspace-bar">
        <div className="breadcrumb"><FolderOpen size={16} /><span title={health.data?.project}>{health.data?.project?.split(/[\\/]/).filter(Boolean).at(-1) || "Project"}</span><ChevronRight size={14} /><strong>Workbench</strong></div>
        <div className="flex items-center gap-3"><span className="mode"><CircleDot size={13} /> {health.data?.demo ? "Demo mode" : "Local project"}</span>
          <button className="icon-button" onClick={onDisconnect} aria-label="Disconnect" title="Disconnect"><LockKeyhole size={16} /></button></div>
      </header>
      {name && <div className="agent-head">
        <div className="agent-title"><Avatar name={name} /><div className="min-w-0"><h1>{name}</h1></div></div>
        <nav className="tabs" aria-label="Agent views">
          {tabs.map(([value, label, Icon]) => <button type="button" key={value} aria-current={tab === value ? "page" : undefined}
            onClick={() => setTab(value)}><Icon size={16} /> {label}</button>)}
        </nav>
      </div>}
      {listing.loading && <p className="editor-pane status" role="status">Loading agents…</p>}
      {(listing.error || health.error) && <p className="editor-pane error" role="alert">{listing.error || health.error}</p>}
      {listing.data && !name && <div className="standalone-empty"><EmptyCard><button className="primary" onClick={() => setCreating(true)}>
        <Plus size={17} /> New agent</button></EmptyCard></div>}
      {name && (tab === "chat" ? <Chat key={name} name={name} api={api} /> :
        <Editor key={name + tab} name={name} api={api} tab={tab} onSaved={saved} />)}
    </main>
    {creating && <NewAgent api={api} onClose={() => setCreating(false)} onCreated={(agent) => {
      setCreating(false);
      choose(agent);
      refresh();
    }} />}
  </div>;
}

function App() {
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
  return token ? <Workbench api={api} onDisconnect={() => connect("")} /> : <Login onConnect={connect} error={error} />;
}

createRoot(document.getElementById("root")).render(<App />);

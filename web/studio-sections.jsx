import React, { useRef, useState } from "react";
import { Activity, ArrowRight, BookOpen, Braces, Cpu, Database, FileText, GitBranch, ListChecks, Play, Plus, Save, Shield, Trash2 } from "lucide-react";
import { useData } from "./project-settings";

function Panel({ title, icon: Icon, action, children }) {
  return <section className="astudio-editor">
    <header className="astudio-editor-head"><span><Icon size={17} /> {title}</span>{action}</header>
    <div className="astudio-editor-body">{children}</div>
  </section>;
}

function LinkButton({ children, onClick }) {
  return <button className="astudio-quiet astudio-link" type="button" onClick={onClick}>{children}<ArrowRight size={14} /></button>;
}

const format = (number) => Number(number).toLocaleString();

export function SectionEditor({ page, state, path, api, navigate, save, renderPage }) {
  const agentPath = path.slice(0, -"/studio".length);
  if (page === "harness") return <Harness limits={state.limits} disabled={!state.packaged} navigate={navigate} save={save} />;
  if (page === "memory") return <Memory state={state} navigate={navigate} />;
  if (page === "knowledge") return <Knowledge path={path} api={api} navigate={navigate} disabled={!state.packaged} />;
  if (page === "tracing") return <Tracing state={state} save={save}>{renderPage("activity", navigate)}</Tracing>;
  if (page === "evaluation") return <Evaluations path={path + "/evaluations"} api={api} disabled={!state.packaged} />;
  return <AgentSettings page={page} path={agentPath + "/config"} api={api} navigate={navigate} />;
}

function Harness({ limits, disabled, navigate, save }) {
  const [values, setValues] = useState({ max_model_calls: limits.max_model_calls, timeout_seconds: limits.timeout_seconds });
  const [busy, setBusy] = useState(false);
  return <Panel title="Run limits" icon={Cpu}>
    <form className="astudio-form" onSubmit={async (event) => {
      event.preventDefault();
      setBusy(true);
      try { await save("runtime", { limits: Object.fromEntries(Object.entries(values).map(([key, value]) => [key, Number(value)])) }, "Run limits saved"); }
      finally { setBusy(false); }
    }}>
      <div className="astudio-field-grid">
        <label>Maximum model calls<input type="number" min="1" max="32" required disabled={disabled || busy} value={values.max_model_calls}
          onChange={(event) => setValues({ ...values, max_model_calls: event.target.value })} /></label>
        <label>Turn timeout in seconds<input type="number" min="10" max="240" required disabled={disabled || busy} value={values.timeout_seconds}
          onChange={(event) => setValues({ ...values, timeout_seconds: event.target.value })} /></label>
      </div>
      <div className="astudio-actions"><button className="astudio-primary" disabled={disabled || busy || Object.keys(values).every((key) => Number(values[key]) === limits[key])}><Save size={15} /> Save limits</button>
        <LinkButton onClick={() => navigate("context")}>Context capacity</LinkButton></div>
    </form>
  </Panel>;
}

function Memory({ state, navigate }) {
  const kinds = ["history", "recall"];
  return <Panel title="Memory in model input" icon={Database} action={<LinkButton onClick={() => navigate("context")}>Manage volumes</LinkButton>}>
    <div className="astudio-memory">{kinds.map((kind) => {
      const detail = state.volume_catalog[kind];
      const size = state.context.volumes.find((item) => item.kind === kind)?.size || 0;
      const label = state.context_configured ? (size ? format(size) + " characters" : "Omitted") : "Automatic";
      return <div key={kind}><strong>{detail.label}</strong><span>{label}</span><p>{detail.description}</p>
        {state.context_configured && <meter aria-label={detail.label + " share of context"} max={state.context.capacity} value={size} />}</div>;
    })}</div>
    <p className="astudio-help">These allocations control what the model sees. Conversation storage and its history controls are available in Test run.</p>
  </Panel>;
}

function DocumentPreview({ api, path, name, disabled, onSaved }) {
  const preview = useData(api, path + "?document=" + encodeURIComponent(name));
  const [editing, setEditing] = useState(false);
  if (preview.error) return <p className="astudio-alert" role="alert">{preview.error}</p>;
  if (!preview.data) return <p className="astudio-help" role="status">Loading preview…</p>;
  if (editing) return <DocumentForm api={api} path={path} document={preview.data} onSaved={onSaved} onCancel={() => setEditing(false)} />;
  return <div className="astudio-form">
    <pre className="astudio-preview" aria-label="Document preview">{preview.data.preview}</pre>
    {!disabled && preview.data.editable && <div className="astudio-actions">
      <button className="astudio-quiet" type="button" onClick={() => setEditing(true)}>Edit document</button>
    </div>}
  </div>;
}

function DocumentForm({ api, path, document, onSaved, onCancel }) {
  const [name, setName] = useState(document?.document ?? "");
  const [text, setText] = useState(document?.preview ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(event) {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      const updated = await api(path, { method: "PUT", data: { name, text, revision: document?.revision ?? null } });
      onSaved(updated.document);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <form className="astudio-form" onSubmit={submit}>
    {document ? <h3>{name}</h3> : <label>File name<input value={name} onChange={(event) => setName(event.target.value)} placeholder="research-notes.md" required maxLength={120} disabled={busy} /></label>}
    <label>Document text<textarea className="astudio-code" rows={10} value={text} onChange={(event) => setText(event.target.value)} maxLength={12000} disabled={busy} /></label>
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    <div className="astudio-actions"><button className="astudio-primary" disabled={busy}><Save size={15} /> Save document</button>
      <button className="astudio-quiet" type="button" onClick={onCancel} disabled={busy}>Cancel</button></div>
  </form>;
}

function Knowledge({ path, api, navigate, disabled }) {
  const endpoint = path + "/knowledge";
  const [revision, setRevision] = useState(0);
  const { data, error } = useData(api, endpoint, revision);
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState("");
  const [adding, setAdding] = useState(false);
  const documents = data?.documents.filter(({ name }) => name.toLowerCase().includes(filter.trim().toLowerCase())) || [];
  function saved(name) {
    setSelected(name); setFilter(""); setAdding(false); setRevision((value) => value + 1);
  }
  return <Panel title="Knowledge documents" icon={BookOpen} action={<LinkButton onClick={() => navigate("context")}>Manage volume</LinkButton>}>
    <div className="astudio-form">
      <div className="astudio-field-grid">
        <label>Filter documents<input type="search" value={filter} onChange={(event) => setFilter(event.target.value)} /></label>
        {!disabled && <div className="astudio-actions"><button className="astudio-quiet" type="button" onClick={() => setAdding(true)}><Plus size={15} /> New document</button></div>}
      </div>
      {error ? <p className="astudio-alert" role="alert">{error}</p> : !data ? <p role="status">Loading documents…</p> :
        <div className="astudio-rows">{documents.map(({ name, bytes }) => <button key={name}
          aria-pressed={selected === name && !adding} type="button" onClick={() => { setSelected(name); setAdding(false); }}><FileText size={16} /><span>{name}</span><small>{format(bytes)} B</small></button>)}</div>}
      {data && !documents.length && !adding && <p>{data.documents.length ? "No documents match this filter." : "Add a document to give the agent a reference source."}</p>}
      {adding ? <DocumentForm api={api} path={endpoint} onSaved={saved} onCancel={() => setAdding(false)} /> :
        selected && <DocumentPreview key={selected + ":" + revision} api={api} path={endpoint} name={selected} disabled={disabled} onSaved={saved} />}
    </div>
  </Panel>;
}

function AgentSettings({ page, path, api, navigate }) {
  const loaded = useData(api, path);
  const [updated, setUpdated] = useState(null);
  const [changes, setChanges] = useState({});
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const config = updated || loaded.data;
  const fields = { ...config, ...changes };
  const change = (key, value) => { setStatus(""); setChanges((previous) => ({ ...previous, [key]: value })); };
  async function submit(event) {
    event.preventDefault();
    let data = changes;
    if (page === "tools") {
      const tools = fields.file_access === "none" ? [] : ["filesystem"];
      if (fields.terminal) tools.push("terminal");
      data = { tools, file_access: fields.file_access };
    }
    setBusy(true); setError(""); setStatus("");
    try {
      setUpdated(await api(path, { method: "PATCH", data }));
      setChanges({});
      setStatus("Settings saved");
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  const [title, icon] = { policy: ["Approval policy", Shield], tools: ["Tool permissions", Braces], routing: ["Model tiers", GitBranch] }[page];
  if (config) fields.terminal = changes.terminal ?? config.tools.includes("terminal");
  return <Panel title={title} icon={icon}>
    {(loaded.error || error) && <p className="astudio-alert" role="alert">{error || loaded.error}</p>}
    {!config && !loaded.error && <p className="astudio-help" role="status">Loading settings…</p>}
    {config && <form className="astudio-form" onSubmit={submit}>
      {page === "policy" && <>
        <label>Host and external action approvals<select value={fields.approval_mode} disabled={busy} onChange={(event) => change("approval_mode", event.target.value)}>
          <option value="ask">Ask for writes, external access, and terminal commands</option>
          <option value="always">Allow routine actions automatically</option></select></label>
        <p>Hazardous commands still require approval. Add Human review in the Agent loop to require review before a tool action.</p>
      </>}
      {page === "tools" && <>
        <label>Filesystem access<select value={fields.file_access} disabled={busy} onChange={(event) => change("file_access", event.target.value)}>
          <option value="none">Disabled</option><option value="read">Read only</option><option value="write">Read and write</option></select></label>
        <label className="astudio-check"><input type="checkbox" checked={fields.terminal} disabled={busy} onChange={(event) => change("terminal", event.target.checked)} /> Enable the terminal tool</label>
        <div className="astudio-tool-list"><h3>MCP servers</h3>
          {Object.keys(config.mcp_servers).length ? <ul>{Object.keys(config.mcp_servers).map((name) => <li key={name}>{name}</li>)}</ul> : <p>No MCP servers configured.</p>}
        </div>
      </>}
      {page === "routing" && <>
        <p>Current model · {config.effective_model || "Account default"}</p>
        <fieldset className="astudio-models" disabled={busy}>{Object.entries(config.model_tiers).map(([tier, model]) => <label key={tier} className="astudio-check">
          <input type="radio" name="studio-tier" value={tier} checked={fields.model_tier === tier} disabled={!model} onChange={() => change("model_tier", tier)} />
          <span><strong>{tier}</strong><small>{model || "Configure in Connections"}</small></span></label>)}</fieldset>
      </>}
      <div className="astudio-actions"><button className="astudio-primary" disabled={busy || !Object.keys(changes).length}><Save size={15} /> Save settings</button>
        {page === "tools" && <LinkButton onClick={() => navigate("configuration")}>Manage MCP servers</LinkButton>}
        {page === "routing" && <LinkButton onClick={() => navigate("connections")}>Configure models</LinkButton>}
        {page === "policy" && <LinkButton onClick={() => navigate("loop")}>Open Agent loop</LinkButton>}
        {status && <span className="astudio-mono" role="status">{status}</span>}
      </div>
    </form>}
  </Panel>;
}

function Tracing({ state, save, children }) {
  const [enabled, setEnabled] = useState(state.record_actions);
  const [busy, setBusy] = useState(false);
  return <Panel title="Run timeline" icon={Activity}>
    <form className="astudio-form" onSubmit={async (event) => {
      event.preventDefault();
      setBusy(true);
      try { await save("runtime", { record_actions: enabled }, "Trace settings saved"); }
      finally { setBusy(false); }
    }}>
      <label className="astudio-check"><input type="checkbox" disabled={!state.packaged || busy} checked={enabled} onChange={(event) => setEnabled(event.target.checked)} /> Record tool actions in future traces</label>
      <div className="astudio-actions"><button className="astudio-primary" disabled={!state.packaged || busy || enabled === state.record_actions}><Save size={15} /> Save trace settings</button></div>
    </form>
    <div className="astudio-timeline">{children}</div>
  </Panel>;
}

function Evaluations({ path, api, disabled }) {
  const { data, error } = useData(api, path);
  return <Panel title="Evaluation cases" icon={ListChecks}>
    {error ? <p role="alert" className="astudio-alert">{error}</p> : !data ? <p className="astudio-help" role="status">Loading cases…</p> :
      <EvaluationCases path={path} api={api} cases={data.cases} disabled={disabled} />}
  </Panel>;
}

function EvaluationCases({ path, api, cases, disabled }) {
  const [rows, setRows] = useState(() => cases.map((item, index) => ({ ...item, id: index })));
  const [saved, setSaved] = useState(cases);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const [status, setStatus] = useState("");
  const nextId = useRef(cases.length);
  const payload = rows.map(({ name, message, contains }) => ({ name, message, contains }));
  const dirty = JSON.stringify(saved) !== JSON.stringify(payload);
  const locked = disabled || busy;
  const change = (id, field, value) => {
    setRows((current) => current.map((item) => item.id === id ? { ...item, [field]: value } : item));
    setStatus("");
  };
  async function submit(event) {
    event.preventDefault();
    setBusy(true); setError(""); setResult(null);
    try {
      const response = await api(path, { method: "PUT", data: { cases: payload } });
      setSaved(response.cases); setStatus("Cases saved");
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function run() {
    setBusy(true); setError(""); setResult(null); setStatus("Running evaluation…");
    try { setResult(await api(path + "/run", { method: "POST" })); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); setStatus(""); }
  }
  return <form className="astudio-form" onSubmit={submit}>
    {rows.map((item, index) => <fieldset disabled={locked} key={item.id} className="astudio-case">
      <legend>Case {index + 1}</legend>
      <label>Name<input required maxLength={160} value={item.name} onChange={(event) => change(item.id, "name", event.target.value)} /></label>
      <button className="astudio-quiet" type="button" aria-label={`Remove case ${index + 1}`} onClick={() => {
        setRows((current) => current.filter(({ id }) => id !== item.id)); setStatus("");
      }}><Trash2 size={15} /></button>
      <label>Test prompt<textarea rows="2" required maxLength={12000} value={item.message} onChange={(event) => change(item.id, "message", event.target.value)} /></label>
      <label>Expected text<input required maxLength={2000} value={item.contains} onChange={(event) => change(item.id, "contains", event.target.value)} /></label>
    </fieldset>)}
    {!rows.length && <p>Add a prompt and the text the agent’s answer should contain.</p>}
    <div className="astudio-actions">
      <button className="astudio-quiet" type="button" disabled={locked || rows.length >= 40} onClick={() => {
        const id = nextId.current++;
        setRows((current) => [...current, { name: "", message: "", contains: "", id }]); setStatus("");
      }}><Plus size={15} /> Add case</button>
      <button className="astudio-quiet" disabled={locked || !dirty}><Save size={15} /> Save cases</button>
      <button className="astudio-primary" type="button" disabled={locked || dirty || !saved.length} onClick={run}><Play size={15} /> Run saved cases</button>
    </div>
    {status && <p role="status">{status}</p>}{error && <p className="astudio-alert" role="alert">{error}</p>}
    {result && <div className="astudio-results" role="status"><h3>{result.cases.filter((item) => item.passed).length} / {result.cases.length} passed</h3>
      {result.cases.map((item, index) => <details key={index}><summary>{item.name} · {item.passed ? "Passed" : "Failed"} · {format(item.milliseconds)} ms</summary>
        <p>{item.error || item.answer}</p></details>)}</div>}
  </form>;
}

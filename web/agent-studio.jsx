import React, { useEffect, useState } from "react";
import { Activity, ArrowLeft, ArrowRight, Blocks, BookOpen, Box, Braces, Cpu, Database, ExternalLink, FileText, GitBranch, Layers, ListChecks, LockKeyhole, Play, Plus, Radio, Save, Search, Settings2, Shield, Workflow, X } from "lucide-react";
import { useData } from "./project-settings";
import { ContextVolumes } from "./studio-context";
import { LoopGraphEditor } from "./studio-loop";
import { SectionEditor } from "./studio-sections";

const icons = { overview: Box, harness: Cpu, loop: Workflow, context: Layers, memory: Database, knowledge: BookOpen,
  policy: Shield, tools: Braces, routing: GitBranch, tracing: Activity, evaluation: ListChecks, instructions: FileText,
  configuration: Settings2, plugins: Blocks, arguments: Braces, wiring: GitBranch, test: Play, activity: Activity, telegram: Radio };
const pages = { overview: "Assembly", instructions: "Instructions", configuration: "Configuration", plugins: "Plugins",
  arguments: "Public arguments", wiring: "Workflow", test: "Test run", activity: "Run history", telegram: "Telegram", skills: "Skills",
  connections: "Connections", channels: "Channels" };
const dragType = "application/x-arvex-studio-component";
const agentPath = (name) => `/v1/agents/${encodeURIComponent(name)}`;
const template = (section) => ({ id: `${section.id}.template`, name: `${section.name} template`, section: section.id });
export function AgentStudio({ name, api, onBack, onDisconnect, initialPage, renderPage }) {
  const path = agentPath(name) + "/studio";
  const loaded = useData(api, path);
  const [changed, setChanged] = useState(null);
  const [page, setPage] = useState(initialPage || "overview");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState(null);
  const [creating, setCreating] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const state = changed || loaded.data;
  const section = state?.sections.find((entry) => entry.id === page);
  const items = state?.components.filter((entry) => entry.section === page) || [];
  const current = state?.components.find((entry) => entry.id === selected);
  const label = section ? `${section.name} studio` : pages[page] || "Assembly";
  const matches = (entry) => entry.name.toLowerCase().includes(query.trim().toLowerCase());

  function navigate(target) {
    setQuery(""); setSelected(null); setCreating(null); setNotice(""); setError(""); setPage(target);

  }
  async function saveStudio(endpoint, data, message) {
    setError(""); setNotice("");
    try {
      setChanged(await api(`${path}/${endpoint}`, { method: "PUT", data }));
      setNotice(message);
      return true;
    } catch (failure) { setError(failure.message); return false; }
  }
  async function mutate(identifier, data) {
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await api(`${path}/components/${encodeURIComponent(identifier)}`, { method: "PUT", data });
      setChanged(next);
      setSelected(identifier);
      setCreating(null);
      setNotice("Saved to agent package");
      return true;
    } catch (failure) { setError(failure.message); return false; }
    finally { setBusy(false); }
  }
  function drop(event) {
    event.preventDefault();
    const identifier = event.dataTransfer.getData(dragType);
    if (identifier === template(section).id) setCreating(section);
    else if (items.some((entry) => entry.id === identifier)) mutate(identifier, { active: true });
  }
  function detached() {
    const url = new URL(location.href);
    url.searchParams.set("studio", name);
    url.searchParams.set("section", page);
    url.hash = "";
    window.open(url.toString(), "_blank");
  }
  function tile(item, action, draggable = false) {
    const Icon = icons[item.section] || Box;
    return <button key={item.id} className="astudio-tile" type="button" draggable={draggable} aria-pressed={selected === item.id}
      onDragStart={(event) => { event.dataTransfer.setData(dragType, item.id); event.dataTransfer.effectAllowed = "copy"; }} onClick={action}>
      <span className="astudio-icon"><Icon size={17} /></span><span><strong>{item.name}</strong>{item.stage && <small>{item.stage.replaceAll("_", " ")}</small>}</span>
      {item.active && <i aria-label="Attached" />}
    </button>;
  }

  return <main className="astudio">
    <header className="astudio-header">
      {onBack && <button className="astudio-quiet" onClick={onBack} aria-label="Back to project"><ArrowLeft size={17} /> Project</button>}
      <span className="astudio-brand"><Box size={22} /> Arvex <small>Studio</small></span><span className="astudio-divider" />
      <strong className="astudio-agent-name">{state?.name || name}</strong>
      <div className="astudio-header-actions">
        <button className="astudio-quiet" onClick={detached} aria-label="Open section in a new window" title="Open section in a new window"><ExternalLink size={16} /></button>
        <button className="astudio-primary" onClick={() => navigate("test")}><Play size={16} /> Test run</button>
        {onDisconnect && <button className="astudio-quiet" onClick={onDisconnect} aria-label="Disconnect"><LockKeyhole size={16} /></button>}
      </div>
    </header>
    <div className={`astudio-body ${(section && (creating || current)) || page === "overview" ? "astudio-three" : "astudio-two"}`}>
      <aside className="astudio-library" aria-label="Studio library">
        <h2>{section ? `${section.name} library` : "Agent Studio"}</h2>
        {(section || page === "overview") && <label className="astudio-search"><Search size={16} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search components" aria-label="Search components" /></label>}
        {section && <div className="astudio-library-group">
          {state.packaged && <button className="astudio-quiet" onClick={() => setCreating(section)}><Plus size={16} /> New Python component</button>}
          {state.packaged && matches(template(section)) && tile(template(section), () => setCreating(section), page === "loop")}
          {items.filter(matches).map((item) => tile(item, () => { setSelected(item.id); setCreating(null); }, page === "loop"))}
        </div>}
        <nav className="astudio-nav" aria-label="Agent Studio sections">
          {["overview", ...(state?.sections.map(({ id }) => id) || []), "wiring", "arguments", "instructions", "configuration", "connections", "plugins", "skills", "channels",
            ...(state?.telegram ? ["telegram"] : []), "activity"].map((id) => {
            const Icon = icons[id] || Blocks;
            const entry = state?.sections.find((part) => part.id === id);
            if (page === "overview" && entry && !matches(entry)) return null;
            return <button type="button" key={id} aria-current={page === id ? "page" : undefined} onClick={() => navigate(id)}><Icon size={16} /> {entry?.name || pages[id]}</button>;
          })}
        </nav>
      </aside>
      <section className="astudio-main" aria-label={label}>
        <header className="astudio-heading"><div><h1>{label}</h1>{section && <p>{section.description}</p>}</div>
          {state && <span className="astudio-mono" title={state.path}>{page === "overview" ? state.path : state.name}</span>}
        </header>
        {(loaded.error || error) && <p className="astudio-alert" role="alert">{error || loaded.error}</p>}
        {!state && !loaded.error && <p role="status">Loading agent definition…</p>}
        {state && page === "overview" && <div className="astudio-assembly">
          <div className="astudio-core"><span className="astudio-core-icon"><Box size={39} /></span><div><h2>{state.name}</h2><p>{state.model}</p></div><div className="astudio-limits"><strong>{state.limits.max_model_calls}</strong><small>Model calls</small><strong>{state.limits.timeout_seconds}s</strong><small>Turn limit</small></div></div>
          <div className="astudio-modules">{state.sections.filter(matches).map((item) => {
            const Icon = icons[item.id];
            const active = state.components.filter((component) => component.section === item.id && component.active);
            return <button className="astudio-module" key={item.id} onClick={() => navigate(item.id)}><Icon size={21} /><ArrowRight size={16} className="astudio-module-arrow" /><strong>{item.name}</strong><small>{active.length ? active.map((component) => component.name).join(", ") : item.description}</small></button>;
          })}</div>
        </div>}
        {section && <>
          {page === "context" ? <ContextVolumes layout={state.context} catalog={state.volume_catalog} reserve={state.context_reserve}
            configured={state.context_configured} disabled={!state.packaged} onSave={(layout) => saveStudio("runtime", { layout }, "Context layout saved")} />
            : page === "loop" ? <LoopGraphEditor graph={state.loop} catalog={state.loop_catalog} disabled={!state.packaged}
              onSave={(graph) => saveStudio("loop", { graph, revision: state.loop_revision }, "Loop saved")} />
            : <SectionEditor key={page} page={page} state={state} path={path} api={api} navigate={navigate} save={saveStudio} renderPage={renderPage} />}
          <section className="astudio-editor astudio-attachments" aria-label="Section components"
            onDragOver={(event) => { if (page === "loop" && event.dataTransfer.types.includes(dragType)) event.preventDefault(); }} onDrop={page === "loop" ? drop : undefined}>
            <header className="astudio-editor-head"><span><Blocks size={17} /> Section components</span>
              {state.packaged && <button className="astudio-quiet" onClick={() => setCreating(section)}><Plus size={16} /> New component</button>}</header>
            <div className="astudio-editor-body">
              {items.filter((entry) => entry.active).map((item) => tile(item, () => { setSelected(item.id); setCreating(null); }))}
              {!items.some((entry) => entry.active) && <p className="astudio-help">{state.packaged
                ? page === "loop" ? "Drop a Python component here or choose one from the library." : "Choose a Python component from the library to attach it."
                : "Export this agent to a portable package to attach Python components."}</p>}
            </div>
          </section>
        </>}
        {state && page === "arguments" && <ArgumentStudio values={state.arguments} disabled={!state.packaged} onSave={async (arguments_) => {
          try { setError(""); setChanged(await api(`${path}/arguments`, { method: "PUT", data: { arguments: arguments_ } })); setNotice("Public arguments saved"); }
          catch (failure) { setError(failure.message); }
        }} />}
        {state && !section && !["overview", "arguments"].includes(page) && <div className="astudio-content" key={page}>{renderPage(page, navigate, () => {
          api(path).then(setChanged).catch((failure) => setError(failure.message));
        })}</div>}
      </section>
      {((section && (creating || current)) || page === "overview") && <aside className="astudio-inspector" aria-label="Inspector">
        <div className="astudio-inspector-head"><h2>Inspector</h2>{section && <button type="button" className="astudio-quiet" aria-label="Close inspector"
          onClick={() => { setCreating(null); setSelected(null); }}><X size={15} /></button>}</div>
        {creating && <CreateComponent key={creating.id} section={creating} busy={busy} onCancel={() => setCreating(null)} onCreate={(key, title) => mutate(`${creating.id}.${key}`, { name: title, source: creating.template, settings: creating.settings, active: false })} />}
        {!creating && current && <ComponentInspector key={current.id} item={current} path={path} api={api} busy={busy} onSave={(payload) => mutate(current.id, payload)} />}
        {page === "overview" && state && <div className="astudio-inspect-list">
          <button onClick={() => navigate("configuration")}><Settings2 size={17} /> Model and runtime <ArrowRight size={15} /></button>
          <button onClick={() => navigate("arguments")}><Braces size={17} /> Public arguments <ArrowRight size={15} /></button>
          <button onClick={() => navigate("wiring")}><GitBranch size={17} /> Workflow connections <ArrowRight size={15} /></button>
        </div>}
      </aside>}
    </div>
    <footer className="astudio-footer"><span><i /> {state?.packaged ? "Portable agent" : "Agent definition"}</span><span role="status">{notice || (state ? "agent.json" : "")}</span></footer>
  </main>;
}

function CreateComponent({ section, busy, onCancel, onCreate }) {
  const [name, setName] = useState("");
  return <form className="astudio-form" onSubmit={(event) => {
    event.preventDefault();
    const title = name.trim();
    const key = title.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 48);
    if (key) onCreate(key, title);
  }}><h3>New {section.name.toLowerCase()} component</h3>
    <label>Name<input value={name} onChange={(event) => setName(event.target.value)} required maxLength={70} pattern=".*[A-Za-z0-9].*" autoFocus /></label>
    <p>Creates an editable Python file in this agent’s {section.id} library.</p>
    <div className="astudio-actions"><button className="astudio-primary" disabled={busy}>Create component</button><button type="button" className="astudio-quiet" onClick={onCancel}>Cancel</button></div>
  </form>;
}

function ComponentInspector({ item, path, api, busy, onSave }) {
  const loaded = useData(api, `${path}/components/${encodeURIComponent(item.id)}`);
  const [name, setName] = useState(item.name);
  const [source, setSource] = useState(null);
  const [revision, setRevision] = useState(null);
  const [settings, setSettings] = useState(JSON.stringify(item.settings, null, 2));
  const [error, setError] = useState("");
  useEffect(() => { if (loaded.data) { setSource(loaded.data.source); setRevision(loaded.data.revision); } }, [loaded.data]);
  async function submit(event) {
    event.preventDefault();
    try {
      setError("");
      const options = JSON.parse(settings);
      if (!options || Array.isArray(options) || typeof options !== "object") throw new Error("Settings must be a JSON object.");
      if (await onSave({ name, settings: options, source, revision })) {
        const latest = await api(`${path}/components/${encodeURIComponent(item.id)}`);
        setRevision(latest.revision);
      }
    } catch (failure) { setError(failure.message); }
  }
  return <form className="astudio-form" onSubmit={submit}>
    <h3>{item.name}</h3><span className="astudio-mono">{item.active ? "Attached" : "Available in library"}</span>
    <label>Component name<input value={name} onChange={(event) => setName(event.target.value)} maxLength={80} required /></label>
    <label>Settings (JSON)<textarea className="astudio-code" rows={4} value={settings} onChange={(event) => setSettings(event.target.value)} /></label>
    <label>Python source<textarea className="astudio-code" aria-label="Python source" rows={16} spellCheck={false} value={source ?? ""} disabled={source === null} onChange={(event) => setSource(event.target.value)} /></label>
    {(error || loaded.error) && <p className="astudio-alert" role="alert">{error || loaded.error}</p>}
    <div className="astudio-actions"><button className="astudio-primary" disabled={busy || source === null}><Save size={15} /> Save component</button>
      <button className="astudio-quiet" type="button" disabled={busy} onClick={() => onSave({ active: !item.active })}>{item.active ? "Detach" : "Attach"}</button></div>
  </form>;
}

function ArgumentStudio({ values, disabled, onSave }) {
  const [draft, setDraft] = useState(values);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  function update(name, changes) { setDraft((current) => ({ ...current, [name]: { ...current[name], ...changes } })); }
  return <form className="astudio-arguments astudio-form" onSubmit={async (event) => { event.preventDefault(); setBusy(true); try { await onSave(draft); } finally { setBusy(false); } }}>
    <p>Project users can change these values in an agent instance’s Properties.</p>
    <fieldset disabled={disabled || busy}>
      {Object.entries(draft).map(([name, item]) => <div key={name} className="astudio-argument">
        <code>{name}</code><label>Label<input value={item.label || ""} onChange={(event) => update(name, { label: event.target.value })} maxLength={80} /></label>
        <label>Type<select value={item.type} onChange={(event) => {
          const type = event.target.value;
          update(name, { type, default: { string: "", number: 0, boolean: false, choice: "Option" }[type], choices: type === "choice" ? ["Option"] : undefined });
        }}><option value="string">Text</option><option value="number">Number</option><option value="boolean">Toggle</option><option value="choice">Choice</option></select></label>
        {item.type === "choice" && <label>Choices<input value={item.choices.join(",")} onChange={(event) => { const choices = event.target.value.split(","); update(name, { choices, default: choices.includes(item.default) ? item.default : choices[0] }); }} /></label>}
        <ArgumentInput name={name} spec={item} value={item.default} onChange={(defaultValue) => update(name, { default: defaultValue })} label="Default" />
        <button type="button" className="astudio-quiet" aria-label={`Remove ${name}`} onClick={() => setDraft(({ [name]: _, ...remaining }) => remaining)}><X size={15} /></button>
      </div>)}
      <div className="astudio-actions"><label>Argument key<input placeholder="output_style" value={key} onChange={(event) => setKey(event.target.value)} maxLength={48} /></label>
        <button className="astudio-quiet" type="button" disabled={!/^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$/.test(key) || Boolean(draft[key])} onClick={() => { update(key, { type: "string", label: key, default: "" }); setKey(""); }}><Plus size={16} /> Add argument</button></div>
      <button className="astudio-primary" disabled={busy}><Save size={16} /> Publish arguments</button>
    </fieldset>
  </form>;
}

export function ArgumentInput({ name, spec, value, onChange, label = spec.label || name }) {
  return <label>{label}{spec.type === "boolean" ? <input type="checkbox" checked={Boolean(value)} onChange={(event) => onChange(event.target.checked)} />
    : spec.type === "choice" ? <select value={value} onChange={(event) => onChange(event.target.value)}>{spec.choices.map((option, index) => <option key={index}>{option}</option>)}</select>
    : <input type={spec.type === "number" ? "number" : "text"} step={spec.type === "number" ? "any" : undefined} value={value} maxLength={2000} onChange={(event) => onChange(spec.type === "number" ? Number(event.target.value) : event.target.value)} />}</label>;
}

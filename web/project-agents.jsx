import React, { useEffect, useState } from "react";
import { Box, FolderPlus, Plus, Search, X } from "lucide-react";
import { useData } from "./project-settings";

export const agentPlacementType = "application/x-arvex-agent-definition";

function ArgumentInput({ name, spec, value, onChange }) {
  return <label>{spec.label || name}{spec.type === "boolean" ? <input type="checkbox" checked={Boolean(value)} onChange={(event) => onChange(event.target.checked)} />
    : spec.type === "choice" ? <select value={value} onChange={(event) => onChange(event.target.value)}>{spec.choices.map((option, index) => <option key={index}>{option}</option>)}</select>
    : <input type={spec.type === "number" ? "number" : "text"} step={spec.type === "number" ? "any" : undefined} value={value} maxLength={2000} onChange={(event) => onChange(spec.type === "number" ? Number(event.target.value) : event.target.value)} />}
  </label>;
}

export function ProjectAgentLibrary({ api, onPlace, onClose }) {
  const path = "/v1/workbench/agent-library";
  const loaded = useData(api, path);
  const portable = useData(api, "/v1/workbench/linked-library");
  const [changed, setChanged] = useState(null);
  const [folder, setFolder] = useState("");
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const library = changed || loaded.data;
  const definitions = [...(library?.agents || []), ...(portable.data?.agents || []).map(agent => ({
    ...agent, id: agent.source, origin: agent.source.startsWith("installed:") ? "installed" : "directory",
  }))];
  async function add(event) {
    event.preventDefault(); setBusy(true); setError("");
    try { setChanged(await api(path + "/folders", { method: "POST", data: { path: folder } })); setFolder(""); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <aside className="project-agent-library" aria-label="Agent library">
    <header><Box size={17} /><h2>Agent library</h2><button className="icon-button" aria-label="Close agent library" onClick={onClose}><X size={16} /></button></header>
    <div className="project-agent-library-body">
      <label className="project-agent-search"><Search size={16} /><input type="search" aria-label="Search agents" placeholder="Search agents" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
      {(error || loaded.error || portable.error) && <p className="error" role="alert">{error || loaded.error || portable.error}</p>}
      {(loaded.loading || portable.loading) && <p role="status">Reading the agent library…</p>}
      {!loaded.loading && !portable.loading && !definitions.length && <p className="field-note">Install an agent or add an agent directory.</p>}
      <div className="project-catalog">{definitions.filter((item) => item.name.toLowerCase().includes(query.toLowerCase())).map((item) => <div key={item.id} className="project-catalog-row" draggable
        onDragStart={(event) => { event.dataTransfer.setData(agentPlacementType, item.id); event.dataTransfer.effectAllowed = "copy"; }}>
        <Box size={16} /><div><strong>{item.name}</strong><small>{item.origin === "installed" ? "Installed" : "Directory"} · {item.version}</small></div>
        <button className="icon-button" aria-label={`Add ${item.name} to project`} onClick={() => onPlace(item.id)}><Plus size={16} /></button>
      </div>)}</div>
      <form className="fields" onSubmit={add}><label>Agent directory<input value={folder} onChange={(event) => setFolder(event.target.value)} required placeholder="/path/to/agents" /></label>
        <button className="quiet-button" disabled={busy}><FolderPlus size={16} /> Add directory</button></form>
      {!!library?.folders.length && <ul className="project-agent-folders">{library.folders.map((path_) => <li key={path_}>{path_}</li>)}</ul>}
    </div>
  </aside>;
}

export function InstanceProperties({ name, api, revision }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/properties`;
  const loaded = useData(api, path, revision);
  const [choice, setChoice] = useState("");
  const [values, setValues] = useState({});
  const [disabledChannels, setDisabledChannels] = useState([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const data = loaded.data;
  const exposed = data?.public_properties ?? [];
  const showModel = exposed.includes("model");
  const showArguments = data?.instance && exposed.includes("arguments") && Object.keys(data.arguments).length > 0;
  const showChannels = data?.instance && exposed.includes("channels") && data.channels.length > 0;
  const editableModel = showModel && Object.keys(data.model_tiers).length > 0;
  useEffect(() => { if (data) { setChoice(data.model_tier || (data.model ? "existing" : "")); setValues(data.values); setDisabledChannels(data.disabled_channels); } }, [data]);
  async function save(event) {
    event.preventDefault(); setBusy(true); setError(""); setMessage("");
    try {
      await api(path, { method: "PUT", data: {
        model: editableModel ? choice === "existing" ? data.model : "" : null,
        model_tier: Object.hasOwn(data.model_tiers, choice) ? choice : null,
        arguments: showArguments ? values : null,
        disabled_channels: showChannels ? disabledChannels : null,
      } });
      setMessage("Properties saved.");
    }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <section className="editor-pane"><form className="editor-form fields" onSubmit={save}>
    <div className="editor-title"><h2>Agent properties</h2>{data && <p>{[data.definition, data.version, data.category].filter(Boolean).join(" · ")}</p>}</div>
    {(error || loaded.error) && <p className="error" role="alert">{error || loaded.error}</p>}
    {loaded.loading && <p role="status">Loading properties…</p>}
    {data && <fieldset className="fields" disabled={busy}>
      {editableModel ? <label>Model<select value={choice} onChange={(event) => { setChoice(event.target.value); setMessage(""); }}>
        <option value="" disabled={!data.instance}>{data.instance ? "Agent default" : "Current model"} · {data.default_model}</option>
        {data.model && <option value="existing">Current override · {data.model}</option>}
        {[["fast", "Fast"], ["balanced", "Medium"], ["advanced", "Most accurate"]].filter(([tier]) => data.model_tiers[tier]).map(([tier, label]) =>
          <option key={tier} value={tier}>{label} · {data.model_tiers[tier]}</option>)}
      </select></label> : showModel && <p className="field-note">Model · {data.model || data.default_model}</p>}
      {showArguments && Object.entries(data.arguments).map(([key, spec]) => <ArgumentInput key={key} name={key} spec={spec} value={values[key] ?? spec.default}
        onChange={(value) => setValues((current) => ({ ...current, [key]: value }))} />)}
      {showChannels && <fieldset className="fields"><legend>Channels</legend>{data.channels.map((channel) => {
        const restricted = data.definition_disabled_channels.includes(channel.id);
        return <label className="check-label" key={channel.id}><input type="checkbox" disabled={restricted} checked={!restricted && !disabledChannels.includes(channel.id)}
          onChange={(event) => setDisabledChannels((current) => event.target.checked ? current.filter((id) => id !== channel.id) : [...current, channel.id])} /><span>{channel.name}</span></label>;
      })}</fieldset>}
      {editableModel || showArguments || showChannels ? <div className="save-row"><button className="primary" disabled={!data.instance && !Object.hasOwn(data.model_tiers, choice)}>Save properties</button>{message && <span role="status">{message}</span>}</div>
        : !showModel && <p className="field-note">This agent has no editable properties.</p>}
    </fieldset>}
  </form></section>;
}

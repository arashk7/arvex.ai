import React, { useEffect, useState } from "react";
import { Box, FolderPlus, Plus, Search, X } from "lucide-react";
import { ArgumentInput } from "./agent-studio";
import { useData } from "./project-settings";

export const agentPlacementType = "application/x-arvex-agent-definition";

export function ProjectAgentLibrary({ api, onPlace, onClose }) {
  const path = "/v1/workbench/agent-library";
  const loaded = useData(api, path);
  const [changed, setChanged] = useState(null);
  const [folder, setFolder] = useState("");
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const library = changed || loaded.data;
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
      {(error || loaded.error) && <p className="error" role="alert">{error || loaded.error}</p>}
      {loaded.loading && <p role="status">Reading the agent library…</p>}
      {library && !library.agents.length && <p className="field-note">Install an agent or add an agent directory.</p>}
      <div className="project-catalog">{library?.agents.filter((item) => item.name.toLowerCase().includes(query.toLowerCase())).map((item) => <div key={item.id} className="project-catalog-row" draggable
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

export function InstanceProperties({ name, api }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/properties`;
  const loaded = useData(api, path);
  const [model, setModel] = useState("");
  const [values, setValues] = useState({});
  const [disabledChannels, setDisabledChannels] = useState([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const data = loaded.data;
  useEffect(() => { if (data) { setModel(data.model); setValues(data.values); setDisabledChannels(data.disabled_channels); } }, [data]);
  async function save(event) {
    event.preventDefault(); setBusy(true); setError(""); setMessage("");
    try { await api(path, { method: "PUT", data: { model, arguments: values, disabled_channels: disabledChannels } }); setMessage("Instance properties saved."); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <section className="editor-pane"><form className="editor-form fields" onSubmit={save}>
    <div className="editor-title"><h2>Agent properties</h2>{data && <p>{data.definition}{!data.instance && " · Local definition"}</p>}</div>
    {(error || loaded.error) && <p className="error" role="alert">{error || loaded.error}</p>}
    {loaded.loading && <p role="status">Loading properties…</p>}
    {data && (data.instance ? <fieldset className="fields" disabled={busy}>
      <label>Model<select value={model} onChange={(event) => setModel(event.target.value)}>
        <option value="">Agent default · {data.default_model}</option>{data.models.map((value) => <option key={value}>{value}</option>)}
      </select></label>
      {Object.entries(data.arguments).map(([key, spec]) => <ArgumentInput key={key} name={key} spec={spec} value={values[key] ?? spec.default}
        onChange={(value) => setValues((current) => ({ ...current, [key]: value }))} />)}
      <fieldset className="fields"><legend>Channels</legend>{data.channels.map((channel) => {
        const restricted = data.definition_disabled_channels.includes(channel.id);
        return <label className="check-label" key={channel.id}><input type="checkbox" disabled={restricted} checked={!restricted && !disabledChannels.includes(channel.id)}
          onChange={(event) => setDisabledChannels((current) => event.target.checked ? current.filter((id) => id !== channel.id) : [...current, channel.id])} /><span>{channel.name}</span></label>;
      })}</fieldset>
      <div className="save-row"><button className="primary">Save properties</button>{message && <span role="status">{message}</span>}</div>
    </fieldset> : <p className="field-note">Model · {data.default_model}</p>)}
  </form></section>;
}

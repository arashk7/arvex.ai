import React, { useEffect, useState } from "react";
import { Box, FileText, FolderOpen, GitBranch, MessageSquare, Plus, Radio, Settings2, Trash2 } from "lucide-react";
import { DirectoryEntries } from "./project-files";
import { ProjectChannels, useData } from "./project-settings";
import { useLiveData } from "./workflow";

const detailsPath = "/v1/workbench/project/details";
const sections = [
  ["details", "Details", FileText],
  ["agents", "Agents", Box],
  ["files", "Files", FolderOpen],
  ["channels", "Channels", Radio],
];

export function ProjectEditor({ api, directory, initialSection, revision, onSaved, onCreateAgent,
                                onEditAgent, onAgentAction, onOpenFile, linkedAgents = [], onLinkedAgent }) {
  const [section, setSection] = useState(initialSection || "details");
  const [form, setForm] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [agentsRevision, refreshAgents] = useState(0);
  const details = useData(api, detailsPath);
  const agents = useLiveData(api, section === "agents" ? "/v1/agents" : null, 3000, `${revision}:${agentsRevision}`);

  useEffect(() => { if (details.data) setForm(details.data); }, [details.data]);
  useEffect(() => { setSection(initialSection || "details"); }, [initialSection]);

  function change(field, value) {
    setForm(current => ({ ...current, [field]: value }));
    setMessage("");
  }
  async function save(event) {
    event.preventDefault();
    setBusy(true); setError(""); setMessage("");
    try {
      setForm(await api(detailsPath, { method: "PUT", data: form }));
      setMessage("Saved to project.json.");
      onSaved();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function remove(name) {
    if (!window.confirm(`Remove ${name} from this project? Project-owned definitions are archived.`)) return;
    setError("");
    try {
      await api("/v1/workbench/agents/" + encodeURIComponent(name), { method: "DELETE" });
      refreshAgents(value => value + 1);
    } catch (failure) { setError(failure.message); }
  }

  return <section className="editor-pane project-editor">
    <nav className="project-editor-nav" aria-label="Project Editor sections">
      {sections.map(([key, label, Icon]) => <button key={key} type="button" className="quiet-button"
        aria-current={section === key ? "true" : undefined} onClick={() => { setSection(key); setError(""); }}>
        <Icon size={15} />{label}
      </button>)}
    </nav>
    {(error || details.error) && <p className="error project-editor-error" role="alert">{error || details.error}</p>}
    {section === "details" && (form ? <form className="editor-form fields" onSubmit={save}>
      <label>Project folder<input value={directory} readOnly /></label>
      <fieldset className="fields" disabled={busy}>
        <label>Project name<input required maxLength={80} value={form.name} onChange={event => change("name", event.target.value)} /></label>
        <label>Description<textarea rows={3} maxLength={4000} value={form.description} onChange={event => change("description", event.target.value)} /></label>
        <label>Requirements<textarea rows={5} maxLength={16000} value={form.requirements} onChange={event => change("requirements", event.target.value)} /></label>
        <label>Planned structure<textarea rows={5} maxLength={16000} value={form.structure} onChange={event => change("structure", event.target.value)} /></label>
        <div className="save-row"><button type="submit" className="primary">{busy ? "Saving…" : "Save project"}</button>{message && <span role="status">{message}</span>}</div>
      </fieldset>
    </form> : details.loading && <p className="editor-form" role="status">Loading project…</p>)}
    {section === "agents" && <div className="editor-form fields">
      <div className="save-row"><button type="button" className="quiet-button" onClick={onCreateAgent}><Plus size={15} /> New agent</button></div>
      {agents.error && <p className="error" role="alert">{agents.error}</p>}
      {agents.loading && <p role="status">Loading agents…</p>}
      {agents.data?.agents.length === 0 && !linkedAgents.length && <p className="field-note">No agents assigned. Create one here or drag an agent from the library onto the project node.</p>}
      <div className="project-catalog">{linkedAgents.map(agent => <div key={agent.id} className="project-editor-agent">
        <strong>{agent.name}</strong>
        <button className="icon-button" aria-label={`Properties for ${agent.name}`} onClick={() => onLinkedAgent(agent.id)}><Settings2 size={16} /></button>
        <button className="icon-button" aria-label={`Open Agent Studio for ${agent.name}`} onClick={() => onLinkedAgent(agent.id, "studio")}><GitBranch size={16} /></button>
      </div>)}{agents.data?.agents.map(name => <div key={name} className="project-editor-agent">
        <strong>{name}</strong>
        <button type="button" className="icon-button" aria-label={`Chat with ${name}`} onClick={() => onAgentAction(name, "chat")}><MessageSquare size={16} /></button>
        <button type="button" className="icon-button" aria-label={`Properties for ${name}`} onClick={() => onAgentAction(name, "properties")}><Settings2 size={16} /></button>
        <button type="button" className="icon-button" aria-label={`Open Agent Studio for ${name}`} onClick={() => onEditAgent(name)}><GitBranch size={16} /></button>
        <button type="button" className="icon-button" aria-label={`Remove ${name}`} onClick={() => remove(name)}><Trash2 size={16} /></button>
      </div>)}</div>
    </div>}
    {section === "files" && <div className="editor-form"><DirectoryEntries api={api} onOpen={onOpenFile} /></div>}
    {section === "channels" && <ProjectChannels api={api} onChange={onSaved} />}
  </section>;
}

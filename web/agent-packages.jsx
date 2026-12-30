import React, { useState } from "react";
import { Check, Package, Play, ShieldCheck } from "lucide-react";
import { useData } from "./project-settings";
import { useLiveData } from "./workflow";
import { PluginDrafts } from "./plugin-drafts";

export function AgentPlugins({ name, api, onChange }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/plugins`;
  const [revision, setRevision] = useState(0);
  const loaded = useData(api, path, revision);
  const [selected, setSelected] = useState("");
  const [version, setVersion] = useState("");
  const [settings, setSettings] = useState("{}");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const active = loaded.data?.enabled || {};
  const installed = loaded.data?.installed || [];
  const plugin = installed.find((item) => item.name === selected);

  function select(item) {
    setSelected(item.name);
    setVersion(active[item.name]?.version || item.version);
    setSettings(JSON.stringify(active[item.name]?.settings || {}, null, 2));
    setError("");
    setNotice("");
  }
  async function save(enabled) {
    setBusy(true); setError(""); setNotice("");
    try {
      const config = enabled ? JSON.parse(settings) : undefined;
      if (enabled && (!config || Array.isArray(config) || typeof config !== "object")) throw new Error("Plugin settings must be a JSON object.");
      await api(`${path}/${encodeURIComponent(selected)}`, { method: "PUT", data: enabled ? { enabled, version, settings: config } : { enabled } });
      setRevision((value) => value + 1);
      setNotice(enabled ? "Plugin settings saved." : "Plugin disabled.");
      onChange?.();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <section className="editor-pane"><div className="editor-form fields">
    <div className="editor-title"><h2>Plugins</h2><p>Choose installed plugins and settings for {name}.</p></div>
    {loaded.loading && <p role="status">Loading installed plugins…</p>}
    {loaded.error && <p className="error" role="alert">{loaded.error}</p>}
    {loaded.data && !installed.length && <p className="field-note">Install a plugin from a draft or use <code>arvex plugin install</code> from its directory.</p>}
    <div className="project-catalog">{installed.map((item) => <button key={item.name} type="button" className={`project-catalog-row plugin-row ${selected === item.name ? "is-selected" : ""}`} aria-pressed={selected === item.name} onClick={() => select(item)}>
      <Package size={16} /><div><strong>{item.name}</strong><small>{item.capabilities.join(" · ")}</small></div>
      {active[item.name] ? <><Check size={14} /><small>Enabled {active[item.name].version}</small></> : <small>Available</small>}
    </button>)}</div>
    {plugin && <form className="fields" onSubmit={(event) => { event.preventDefault(); save(true); }}>
      <label>Version<select value={version} disabled={busy} onChange={(event) => setVersion(event.target.value)}>{plugin.versions.map((value) => <option key={value}>{value}</option>)}</select></label>
      <label>Settings (JSON)<textarea value={settings} disabled={busy} rows={6} onChange={(event) => setSettings(event.target.value)} /></label>
      {Object.values(plugin.permissions).some(Boolean) && <p className="field-note">This version requests ambient permissions. Enable a data-only version to run it in the isolated worker.</p>}
      <div className="save-row"><button className="primary" disabled={busy}>{active[selected] ? "Save plugin settings" : "Enable plugin"}</button>
        {active[selected] && <button className="quiet-button" type="button" disabled={busy} onClick={() => save(false)}>Disable plugin</button>}
      </div>
    </form>}
    <details><summary>Author a Python plugin</summary>
      <PluginDrafts name={name} api={api} onInstalled={() => setRevision(value => value + 1)} />
    </details>
    {error && <p role="alert" className="error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
  </div></section>;
}

export function StoredApprovals({ name, api, onResume }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/pending-approvals`;
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const { data } = useLiveData(api, path, 2500, revision);
  const requests = data?.approvals || [];
  if (!requests.length && !error) return null;
  async function decide(request, approved) {
    setError(""); setBusy(true);
    try {
      await api(`${path}/${encodeURIComponent(request.id)}`, { method: "POST", data: { approved } });
      setRevision((value) => value + 1);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <section className="stored-approvals" aria-label="Pending approvals">
    <h3><ShieldCheck size={16} /> Pending approvals</h3>
    {requests.map((request) => <details key={request.id}>
      <summary>{request.prompt}</summary><pre>{request.detail}</pre>
      <div className="studio-actions">{request.status === "approved" ? <button className="primary" onClick={() => onResume(request)}><Play size={14} /> Resume in chat</button>
        : <><button className="primary" disabled={busy} onClick={() => decide(request, true)}>Allow once</button><button className="quiet-button" disabled={busy} onClick={() => decide(request, false)}>Deny</button></>}
      </div>
    </details>)}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}

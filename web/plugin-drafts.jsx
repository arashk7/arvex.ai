import React, { useState } from "react";
import { PythonEditor } from "./python-editor";
import { useData } from "./project-settings";

export function PluginDrafts({ name, api, onInstalled }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/studio/plugin-drafts`;
  const [revision, refresh] = useState(0);
  const loaded = useData(api, path, revision);
  const [draft, setDraft] = useState(null);
  const [source, setSource] = useState("");
  const [template, setTemplate] = useState("");
  const [title, setTitle] = useState("");
  const [fixture, setFixture] = useState("{}");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [output, setOutput] = useState(null);
  const dirty = draft && source !== draft.source;
  const endpoint = id => path + "/" + encodeURIComponent(id);

  async function perform(action) {
    setBusy(true); setError(""); setNotice(""); setOutput(null);
    try { await action(); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  function open(next) {
    setDraft(next); setSource(next.source);
    setFixture(JSON.stringify({ payload: next.example_payload, settings: next.settings }, null, 2));
  }
  return <section className="fields" aria-label="Plugin authoring">
    {loaded.error && <p role="alert">{loaded.error}</p>}
    <form className="fields" onSubmit={event => {
      event.preventDefault();
      if (dirty && !window.confirm("Discard unsaved Python changes?")) return;
      perform(async () => {
        open(await api(path, { method: "POST", data: { name: title.trim(), template } }));
        setTitle(""); refresh(value => value + 1);
      });
    }}>
      <label>Starter hook<select required disabled={busy} value={template} onChange={event => setTemplate(event.target.value)}>
        <option value="">Choose a hook</option>
        {loaded.data?.templates.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <label>Plugin name<input required maxLength={48} disabled={busy} value={title} onChange={event => setTitle(event.target.value)} /></label>
      <button className="quiet-button" disabled={busy}>Create plugin draft</button>
    </form>
    {loaded.data?.drafts.length > 0 && <label>Open draft<select value={draft?.name ?? ""} disabled={busy} onChange={event => {
      const id = event.target.value;
      if (!id || (dirty && !window.confirm("Discard unsaved Python changes?"))) return;
      perform(async () => open(await api(endpoint(id))));
    }}>
      <option value="">Choose a draft</option>
      {loaded.data.drafts.map(id => <option key={id}>{id}</option>)}
    </select></label>}
    {draft && <>
      <PythonEditor key={draft.name} value={source} onChange={setSource} disabled={busy} />
      <button type="button" className="quiet-button" disabled={busy || !dirty} onClick={() => perform(async () => {
        setDraft(await api(endpoint(draft.name), { method: "PUT", data: { source, revision: draft.revision } }));
        setNotice("Python source saved.");
      })}>Save Python</button>
      <label>Hook fixture JSON<textarea rows={6} disabled={busy} value={fixture} onChange={event => setFixture(event.target.value)} /></label>
      <div className="save-row">
        <button type="button" className="quiet-button" disabled={busy || dirty} onClick={() => perform(async () => {
          const value = await api(endpoint(draft.name) + "/test", { method: "POST", data: JSON.parse(fixture) });
          setOutput(JSON.stringify(value.result, null, 2));
        })}>Test saved hook</button>
        <button type="button" className="quiet-button" disabled={busy || dirty} onClick={() => perform(async () => {
          const item = await api(endpoint(draft.name) + "/install", { method: "POST", data: {} });
          setNotice(`Installed ${item.name} ${item.version}.`);
          onInstalled();
        })}>Install plugin</button>
      </div>
      {output !== null && <pre aria-label="Hook fixture result">{output}</pre>}
    </>}
    {error && <p role="alert" className="error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
  </section>;
}

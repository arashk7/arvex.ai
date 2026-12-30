import React, { useEffect, useRef, useState } from "react";
import { Code2, Download, Plus, Save, Trash2, X } from "lucide-react";
import { PythonEditor } from "./python-editor";

export function WorkflowNodeEditor({ name, api, endpoint, onClose, onChanged, onDeleted, loop = false }) {
  const dialog = useRef(null);
  const [id, setId] = useState(name || "");
  const [label, setLabel] = useState("");
  const [draft, setDraft] = useState(null);
  const [source, setSource] = useState("");
  const [busy, setBusy] = useState(Boolean(name));
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const dirty = draft && source !== draft.source;
  const resource = loop ? "alnodes" : "wnodes";
  const title = loop ? "Agent loop node" : "Workflow node";
  const path = id => endpoint(resource + "/" + encodeURIComponent(id));

  function accept(node) { setDraft(node); setSource(node.source); }
  useEffect(() => { dialog.current.showModal(); }, []);
  useEffect(() => {
    if (!name) return;
    const controller = new AbortController();
    api(endpoint(resource + "/" + encodeURIComponent(name)), { signal: controller.signal }).then(
      node => { if (!controller.signal.aborted) accept(node); },
      failure => { if (!controller.signal.aborted) setError(failure.message); },
    ).finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [name, endpoint, api, resource]);

  function close() {
    if (!busy && (!dirty || window.confirm("Discard unsaved Python changes?"))) onClose();
  }

  async function change(action) {
    if (action === "delete" && !window.confirm(`Delete the local source for ${draft.label}?${dirty ? " Unsaved Python changes will be lost." : ""} Graph nodes using this source will need a replacement.`)) return;
    setBusy(true); setError(""); setNotice("");
    try {
      if (action === "create") {
        accept(await api(endpoint(resource), { method: "POST", data: { name: id, label: label.trim() || null } }));
        setNotice("Python template created.");
      } else if (action === "save") {
        accept(await api(path(draft.name), { method: "PUT", data: { source, revision: draft.revision } }));
        setNotice("Python source saved.");
      } else if (action === "install") {
        const node = await api(path(draft.name) + "/install", {
          method: "POST", data: { revision: draft.revision },
        });
        setNotice(`Installed ${node.label} ${node.version}.`);
      } else {
        await api(`${path(draft.name)}?revision=${encodeURIComponent(draft.revision)}`, { method: "DELETE" });
        onDeleted(draft.name);
        return;
      }
      await onChanged();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  return <dialog ref={dialog} className="wf-source-dialog" aria-label={`${title} editor`}
    onCancel={event => { event.preventDefault(); close(); }}>
    <header className="wf-source-head"><Code2 size={20} /><h2>{draft ? draft.label : name ? `Edit ${title.toLowerCase()}` : `New ${title.toLowerCase()}`}</h2>
      <button type="button" className="icon-button" aria-label={`Close ${title.toLowerCase()} editor`} onClick={close}><X size={18} /></button></header>
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    {notice && <p className="wf-source-notice" role="status">{notice}</p>}
    {draft ? <div className="wf-source-body">
      <div className="wf-source-file"><code>{loop ? "loops/agent-loop-nodes/" : "workflow/workflow-nodes/"}{draft.name}.py</code><span>{draft.version}</span></div>
      <div><p>Python source</p><PythonEditor disabled={busy} value={source}
        onChange={value => { setSource(value); setNotice(""); }} /></div>
      <div className="wf-actions">
        <button type="button" className="astudio-primary" disabled={busy || !dirty} onClick={() => change("save")}><Save size={15} /> Save Python</button>
        <button type="button" className="astudio-quiet" disabled={busy || dirty} onClick={() => change("install")}><Download size={15} /> Install node</button>
        <button type="button" className="astudio-quiet wf-delete" disabled={busy} onClick={() => change("delete")}><Trash2 size={15} /> Delete local node</button>
      </div>
    </div> : !name ? <form className="wf-source-body" onSubmit={event => { event.preventDefault(); change("create"); }}>
      <label>Node name<input autoFocus required maxLength={64} pattern="[A-Za-z][A-Za-z0-9_\\-]{0,63}" value={id}
        onChange={event => setId(event.target.value)} placeholder="format-text" /></label>
      <label>Display label<input maxLength={80} value={label} onChange={event => setLabel(event.target.value)} placeholder="Format text" /></label>
      <p className="field-note">{loop ? "The template passes one input through to its output." : "The template adds a configurable prefix to a text input."}</p>
      <button className="astudio-primary" disabled={busy}><Plus size={15} /> Create Python node</button>
    </form> : busy && <p className="wf-source-notice" role="status">Loading Python source…</p>}
  </dialog>;
}

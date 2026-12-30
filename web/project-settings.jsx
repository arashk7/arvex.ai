import React, { useEffect, useState } from "react";
import { FileText, Pencil, Plus, Radio, Trash2 } from "lucide-react";

export function useData(api, path, revision = 0) {
  const [state, setState] = useState({ loading: true });
  useEffect(() => {
    const controller = new AbortController();
    setState({ loading: true });
    api(path, { signal: controller.signal }).then(
      (data) => { if (!controller.signal.aborted) setState({ data, loading: false }); },
      (error) => { if (!controller.signal.aborted) setState({ error: error.message, loading: false }); },
    );
    return () => controller.abort();
  }, [api, path, revision]);
  return state;
}

const channelPath = "/v1/project/channels";
const skillPath = "/v1/project/skills";
const blankMarkdown = "---\nname:\ndescription:\n---\n\n# Instructions\n\n## When to use this skill\nDescribe the requests that should trigger it.\n\n## Steps\n1. Describe the first action.\n\n## Checks\nDescribe how to verify the result and when to ask for review.\n";

export function ProjectChannels({ api, onChange }) {
  const catalog = useData(api, channelPath);
  const [changes, setChanges] = useState(null);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const channels = changes ?? catalog.data?.channels ?? [];
  const supported = catalog.data?.supported ?? [];
  const available = supported.filter((option) => !channels.some((channel) => channel.id === option.id));

  async function mutate(method, channel) {
    setBusy(true); setError("");
    try {
      const updating = method !== "POST";
      const data = method === "DELETE" ? undefined : updating ? { name: channel.name.trim() }
        : { id: channel.id, name: channel.name.trim() };
      const result = await api(updating ? channelPath + "/" + channel.id : channelPath, { method, data });
      setChanges(result.channels);
      setDraft(null);
      onChange();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  return <section className="editor-pane"><div className="editor-form fields">
    <div className="editor-title"><h2>Channels</h2><p>Choose how people can chat with agents in this project. Agents can use every project channel by default.</p></div>
    {catalog.loading && <p role="status">Loading channels…</p>}
    {catalog.error && <p className="error" role="alert">{catalog.error}</p>}
    <div className="project-catalog">
      {channels.map((channel) => <div className="project-catalog-row" key={channel.id}>
        <Radio size={16} /><div><strong>{channel.name}</strong><small>{supported.find((option) => option.id === channel.id)?.name}</small></div>
        <button type="button" className="icon-button" disabled={busy} aria-label={`Edit ${channel.name}`} onClick={() => { setError(""); setDraft({ ...channel, editing: true }); }}><Pencil size={15} /></button>
        <button type="button" className="icon-button" disabled={busy} aria-label={`Remove ${channel.name}`} onClick={() => {
          if (window.confirm(`Remove ${channel.name} from this project? Agents will stop accepting new chats on this channel.`)) mutate("DELETE", channel);
        }}><Trash2 size={15} /></button>
      </div>)}
      {!catalog.loading && !catalog.error && !channels.length && <p className="field-note">No channels configured.</p>}
    </div>
    {channels.some(({ id }) => id === "telegram") && <p className="field-note">Open an agent’s Telegram tab to pair its bot.</p>}
    {draft ? <form className="fields" onSubmit={(event) => { event.preventDefault(); mutate(draft.editing ? "PATCH" : "POST", draft); }}>
      <fieldset className="fields" disabled={busy}>
        {!draft.editing && <label>Channel type<select value={draft.id} onChange={(event) => {
          const option = available.find(({ id }) => id === event.target.value);
          setDraft({ ...option, editing: false });
        }}>{available.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}</select></label>}
        <label>Channel name<input required maxLength={80} value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
      </fieldset>
      <div className="save-row"><button type="submit" className="primary" disabled={busy}>{draft.editing ? "Save channel" : "Add channel"}</button><button type="button" className="quiet-button" disabled={busy} onClick={() => setDraft(null)}>Cancel</button></div>
    </form> : <div><button type="button" className="quiet-button" disabled={!available.length || busy} onClick={() => { setError(""); setDraft({ ...available[0], editing: false }); }}><Plus size={16} /> Add channel</button></div>}
    {error && <p className="error" role="alert">{error}</p>}
  </div></section>;
}

export function ProjectSkills({ api, onChange }) {
  const [revision, setRevision] = useState(0);
  const catalog = useData(api, skillPath, revision);
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const skills = catalog.data?.skills ?? [];
  const path = (filename) => skillPath + "/" + encodeURIComponent(filename);

  async function edit(skill) {
    setBusy(true); setError(""); setNotice("");
    try {
      const data = await api(path(skill.id));
      setDraft({ filename: skill.id, content: data.content, editing: true });
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  async function mutate(method, filename, content) {
    setBusy(true); setError(""); setNotice("");
    try {
      await api(method === "POST" ? skillPath : path(filename), { method, data: method === "POST" ? { name: filename, content } : method === "PUT" ? { content } : undefined });
      setDraft(null);
      setRevision((value) => value + 1);
      setNotice(method === "DELETE" ? "Skill deleted." : "Skill saved.");
      onChange();
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }

  return <section className="editor-pane"><div className="editor-form fields">
    <div className="editor-title"><h2>Project skills</h2><p>Markdown files in <code>agents/skills/</code> are available in every agent’s Skills tab.</p></div>
    {catalog.loading && <p role="status">Loading skills…</p>}
    {catalog.error && <p className="error" role="alert">{catalog.error}</p>}
    <div className="project-catalog">
      {skills.map((skill) => <div className="project-catalog-row" key={skill.id}>
        <FileText size={16} /><div><strong>{skill.name}</strong><small>{skill.id}</small></div>
        <button type="button" className="icon-button" disabled={busy} aria-label={`Edit ${skill.name}`} onClick={() => edit(skill)}><Pencil size={15} /></button>
        <button type="button" className="icon-button" disabled={busy} aria-label={`Delete ${skill.name}`} onClick={() => {
          if (window.confirm(`Delete ${skill.id} from the project skill library?`)) mutate("DELETE", skill.id);
        }}><Trash2 size={15} /></button>
      </div>)}
      {!catalog.loading && !catalog.error && !skills.length && <p className="field-note">No project skills yet.</p>}
    </div>
    {draft ? <form className="fields" onSubmit={(event) => {
      event.preventDefault();
      const filename = draft.filename.trim();
      if (!draft.editing && skills.some(({ id }) => id === filename)) { setError("A skill with this filename already exists. Edit it from the list."); return; }
      mutate(draft.editing ? "PUT" : "POST", filename, draft.content);
    }}>
      <fieldset disabled={busy} className="fields">
        <label>Markdown filename<input required maxLength={128} readOnly={draft.editing} value={draft.filename} onChange={(event) => setDraft({ ...draft, filename: event.target.value })} placeholder="code-review.md" /></label>
        <label>Skill Markdown<textarea required rows={13} maxLength={60000} value={draft.content} onChange={(event) => setDraft({ ...draft, content: event.target.value })} /></label>
      </fieldset>
      <div className="save-row"><button type="submit" className="primary" disabled={busy}>Save skill</button><button type="button" className="quiet-button" disabled={busy} onClick={() => setDraft(null)}>Cancel</button></div>
    </form> : <div><button type="button" className="quiet-button" disabled={busy} onClick={() => { setError(""); setNotice(""); setDraft({ filename: "", content: blankMarkdown }); }}><Plus size={16} /> Add skill</button></div>}
    {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
  </div></section>;
}

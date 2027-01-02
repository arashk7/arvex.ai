import React, { useState } from "react";
import { ArrowRight } from "lucide-react";
import { useData } from "./project-settings";

/** Connect a local model server or any LLM API, and switch between saved connections. */
export function LLMConnection({ api, local, active, onConnected, onPending }) {
  const [revision, setRevision] = useState(0);
  const catalog = useData(api, "/v1/llm", revision);
  const [choice, setChoice] = useState("");
  const [url, setUrl] = useState(null);
  const [protocol, setProtocol] = useState("openai");
  const [name, setName] = useState("");
  const [key, setKey] = useState("");
  const [model, setModel] = useState("");
  const [found, setFound] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  if (!catalog.data) return <p className={catalog.error ? "error" : "field-note"} role={catalog.error ? "alert" : "status"}>{catalog.error || "Loading connections…"}</p>;

  const services = catalog.data.presets.filter((item) => item.id === "custom" || item.local === local);
  const service = services.find((item) => item.id === choice) || services[0];
  const custom = service.id === "custom";
  const saved = catalog.data.saved.filter((item) => item.local === local);
  const existing = catalog.data.saved.find((item) => item.name === (custom ? name.trim() || "custom" : service.id));
  const address = url ?? existing?.url ?? service.url;
  const editable = custom || service.local;
  function reset() { setFound(null); setModel(""); setError(""); setNotice(""); }
  function details() {
    return { preset: service.id, ...(editable ? { url: address } : {}), ...(custom ? { protocol, ...(name.trim() ? { name: name.trim() } : {}) } : {}),
      ...(key.trim() ? { api_key: key.trim() } : {}) };
  }
  async function act(label, work) {
    setBusy(label); setError(""); setNotice(""); onPending(true);
    try { await work(); } catch (failure) { setError(failure.message); } finally { setBusy(""); onPending(false); }
  }
  const find = () => act("find", async () => {
    const result = await api("/v1/llm/models", { method: "POST", data: details() });
    setFound(result);
    if (result.models.length && !result.models.includes(model)) setModel(existing && result.models.includes(existing.model) ? existing.model : local ? result.models[0] : "");
    setNotice(!result.listed ? "This server does not list its models. Type a model ID." : result.models.length
      ? `${result.models.length} ${result.models.length === 1 ? "model" : "models"} found.` : "The server has no models yet. Download one first, for example with: ollama pull llama3.2");
  });
  const connect = (data) => act("connect", async () => {
    const config = await api("/v1/llm", { method: "POST", data });
    setKey(""); setUrl(null); setFound(null); setModel(""); setRevision((value) => value + 1);
    onConnected(config);
  });
  const test = () => act("test", async () => {
    const result = await api("/v1/llm/check", { method: "POST" });
    setNotice(`${result.model} answered correctly in ${result.seconds} seconds.`);
  });
  const remove = (item) => act("remove", async () => {
    const config = await api(`/v1/llm/${encodeURIComponent(item.name)}`, { method: "DELETE" });
    setRevision((value) => value + 1);
    if (item.active) onConnected(config, "Connection removed");
  });
  const enter = (action) => (event) => { if (event.key === "Enter") { event.preventDefault(); if (!busy) action(); } };

  return <section className="llm-connection fields" aria-label={local ? "Local model" : "LLM API"}>
    {saved.length > 0 && <ul className="llm-saved" aria-label="Saved connections">{saved.map((item) => <li key={item.name}>
      <div><strong>{item.name === item.preset ? item.label : item.name}</strong><span className="field-note">{item.model} · {item.url}</span></div>
      {item.active && active ? <><span className="field-note">In use</span><button type="button" className="quiet-button" disabled={Boolean(busy)} onClick={test}>{busy === "test" ? "Testing…" : "Test"}</button></>
        : <button type="button" className="quiet-button" disabled={Boolean(busy)} onClick={() => connect({ preset: item.preset, name: item.name, model: item.model })}>Use</button>}
      <button type="button" className="quiet-button" aria-label={`Remove ${item.name}`} disabled={Boolean(busy)} onClick={() => remove(item)}>Remove</button>
    </li>)}</ul>}
    <label>{local ? "Model server" : "Service"}<select value={service.id} onChange={(event) => { setChoice(event.target.value); setUrl(null); setKey(""); reset(); }}>
      {services.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}</select></label>
    {editable && <label>Server address<input type="url" autoComplete="off" spellCheck={false} placeholder={local ? "http://127.0.0.1:8000/v1" : "https://api.example.com/v1"} value={address}
      onChange={(event) => { setUrl(event.target.value); reset(); }} onKeyDown={enter(find)} /></label>}
    {custom && <div className="form-grid llm-pair">
      <label>API style<select value={protocol} onChange={(event) => { setProtocol(event.target.value); reset(); }}>
        <option value="openai">OpenAI-compatible</option><option value="anthropic">Anthropic Messages</option><option value="ollama">Ollama</option></select></label>
      <label>Connection name<input value={name} placeholder="custom" maxLength={48} onChange={(event) => { setName(event.target.value); reset(); }} onKeyDown={enter(find)} /></label>
    </div>}
    {(!local || custom) && <label>API key{!service.needs_key && " (optional)"}<input type="password" autoComplete="off" value={key}
      placeholder={existing?.has_key ? "Key saved · enter a new key to replace" : service.needs_key ? "Enter your API key" : "Leave empty if the server needs none"}
      onChange={(event) => { setKey(event.target.value); reset(); }} onKeyDown={enter(find)} /></label>}
    {found && <label>Model<input list="llm-models" autoComplete="off" spellCheck={false} placeholder="Choose or type a model ID" value={model} onChange={(event) => setModel(event.target.value)}
      onKeyDown={enter(() => model.trim() && connect({ ...details(), model: model.trim() }))} />
      <datalist id="llm-models">{found.models.map((item) => <option key={item} value={item} />)}</datalist></label>}
    <div className="flex flex-wrap gap-2">
      {found ? <button type="button" className="primary" disabled={Boolean(busy) || !model.trim()} onClick={() => connect({ ...details(), model: model.trim() })}>{busy === "connect" ? "Connecting…" : "Connect"}<ArrowRight size={15} /></button>
        : <button type="button" className="primary" disabled={Boolean(busy) || editable && !address.trim()} onClick={find}>{busy === "find" ? "Looking…" : "Find models"}<ArrowRight size={15} /></button>}
    </div>
    <p className="field-note">{local ? "The model runs on your own computer or network, so prompts stay there. Start the server first. Small models follow tool instructions less reliably." : "Prompts go to this service, which may charge for them. The key is saved in this project’s private settings."}</p>
    {notice && <p className="field-note" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}

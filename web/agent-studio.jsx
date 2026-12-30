import React, { useState } from "react";
import { Activity, ArrowLeft, Blocks, BookOpen, Box, Cable, Cpu, ExternalLink, FileText, Layers, ListChecks, LockKeyhole, Play, Radio, Settings2, Workflow } from "lucide-react";
import { useData } from "./project-settings";
import { ContextVolumes } from "./studio-context";
import { LoopEditor } from "./studio-loop";
import { SectionEditor } from "./studio-sections";

const pages = {
  instructions: ["Instructions", FileText], configuration: ["Configuration", Settings2], workflow: ["Workflow", Workflow],
  harness: ["Run limits", Cpu], context: ["Context", Layers], loop: ["Agent loop", Workflow], knowledge: ["Knowledge", BookOpen],
  tools: ["Tools", Blocks], plugins: ["Plugins", Blocks], skills: ["Skills", BookOpen], telegram: ["Telegram", Radio], connections: ["Connections", Cable],
  evaluation: ["Evaluations", ListChecks], test: ["Test run", Play], activity: ["Run history", Activity],
};
const portablePages = ["harness", "context", "knowledge", "plugins", "evaluation"];

export function AgentStudio({ name, api, onBack, onDisconnect, initialPage, renderPage }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/studio`;
  const loaded = useData(api, path);
  const [changed, setChanged] = useState(null);
  const [target, setTarget] = useState(initialPage);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const state = changed || loaded.data;
  const visible = Object.keys(pages).filter(id => id !== "tools" && (id === "telegram" ? state?.telegram : !portablePages.includes(id) || state?.packaged));
  const page = visible.includes(target) ? target : "instructions";

  function navigate(id) {
    setTarget(id); setNotice(""); setError("");
  }
  async function saveStudio(endpoint, data, message) {
    setError(""); setNotice("");
    try {
      setChanged(await api(`${path}/${endpoint}`, { method: "PUT", data }));
      setNotice(message);
      return true;
    } catch (failure) { setError(failure.message); return false; }
  }
  function detached() {
    const url = new URL(location.href);
    url.searchParams.set("studio", name);
    url.searchParams.set("section", page);
    url.hash = "";
    window.open(url.toString(), "_blank");
  }

  return <StudioLayout name={state?.name || name} page={page} visible={visible} navigate={navigate}
    onBack={onBack} onDisconnect={onDisconnect} onDetach={detached} notice={notice}
    definition={state?.packaged ? "Portable agent" : "Agent definition"}>
    {(loaded.error || error) && <p className="astudio-alert" role="alert">{error || loaded.error}</p>}
    {!state && !loaded.error && <p role="status">Loading agent definition…</p>}
    {state && (page === "context" ? <ContextVolumes layout={state.context} catalog={state.volume_catalog} reserve={state.context_reserve}
      configured={state.context_configured} onSave={layout => saveStudio("runtime", { layout }, "Context layout saved")} />
      : page === "loop" ? <LoopEditor key={name} name={name} api={api} />
      : ["harness", "knowledge", "evaluation"].includes(page) ? <SectionEditor key={page} page={page} state={state} path={path} api={api} navigate={navigate} save={saveStudio} />
      : <div className={`astudio-content${page === "workflow" ? " astudio-content--workflow" : ""}`} key={page}>{renderPage(page, () => {
        api(path).then(setChanged).catch(failure => setError(failure.message));
      })}</div>)}
  </StudioLayout>;
}

export function StudioLayout({ name, page, visible, navigate, onBack, onDisconnect, onDetach, notice, definition, children }) {
  const [label] = pages[page];
  return <main className="astudio" aria-label={`Agent Studio · ${name}`}>
    <header className="astudio-header">
      {onBack && <button className="astudio-quiet" onClick={onBack} aria-label="Back to project"><ArrowLeft size={17} /> Project</button>}
      <span className="astudio-brand"><Box size={22} /> Arvex <small>Studio</small></span><span className="astudio-divider" />
      <strong className="astudio-agent-name">{name}</strong>
      <div className="astudio-header-actions">
        {onDetach && <button className="astudio-quiet" onClick={onDetach} aria-label="Open section in a new window" title="Open section in a new window"><ExternalLink size={16} /></button>}
        {onDisconnect && <button className="astudio-quiet" onClick={onDisconnect} aria-label="Disconnect"><LockKeyhole size={16} /></button>}
      </div>
    </header>
    <div className="astudio-body astudio-two">
      <aside className="astudio-library">
        <nav className="astudio-nav" aria-label="Agent Studio sections">
          {visible.map(id => {
            const [text, Icon] = pages[id];
            return <button type="button" key={id} aria-current={page === id ? "page" : undefined} onClick={() => navigate(id)}><Icon size={16} /> {text}</button>;
          })}
        </nav>
      </aside>
      <section className={`astudio-main${["workflow", "loop"].includes(page) ? " astudio-main--workflow" : ""}`} aria-label={label}>
        <header className="astudio-heading"><h1>{label}</h1></header>
        {children}
      </section>
    </div>
    <footer className="astudio-footer"><span><i /> {definition}</span><span role="status">{notice}</span></footer>
  </main>;
}

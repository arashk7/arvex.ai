import React, { useEffect, useRef, useState } from "react";
import { ArrowLeft, Bot, Cable, Check, ChevronRight, Database, FileText, Focus, GitBranch, ListChecks, MessageSquare, Plus, Radio, Save, Send, Shield, SlidersHorizontal, Sparkles, Terminal, Trash2, Activity, UserCheck, X, ZoomIn, ZoomOut } from "lucide-react";
import { useData } from "./project-settings";
import { useLiveData } from "./workflow";

const components = {
  agent: { name: "Agent", icon: Bot, about: "Connect the components that supply this agent’s inputs, tools, and outputs." },
  chat: { name: "Chat", group: "Triggers", icon: MessageSquare, about: "Start a turn from the workbench, terminal, or API." },
  telegram: { name: "Telegram", group: "Triggers", icon: Radio, about: "Start a turn from your paired Telegram bot." },
  model: { name: "Model", group: "Runtime", icon: Sparkles, about: "Choose the model tier and give it workflow instructions." },
  harness: { name: "Harness", group: "Runtime", icon: SlidersHorizontal, about: "Set lower limits for model calls, context, and turn duration. Blank fields inherit the agent limits." },
  reply: { name: "Reply", group: "Runtime", icon: Send, about: "Return the answer to the trigger that started this run." },
  memory: { name: "Memory", group: "Context", icon: Database, about: "Supply recent chat, conversation summaries, and retrieved excerpts." },
  skills: { name: "Skills", group: "Context", icon: Sparkles, about: "Load enabled skills from the project or agent." },
  instructions: { name: "Instructions", group: "Context", icon: FileText, about: "Append this text to the model’s workflow instructions when connected to Context." },
  filesystem: { name: "Files", group: "Tools", icon: FileText, about: "Use the file access granted in Configuration." },
  terminal: { name: "Terminal", group: "Tools", icon: Terminal, about: "Run terminal commands within the configured sandbox and approval policy." },
  mcp: { name: "MCP tools", group: "Tools", icon: Cable, about: "Use the MCP services configured for this agent." },
  planning: { name: "Planning", group: "Orchestration", icon: ListChecks, about: "Track steps and ask for input when planning is enabled." },
  delegation: { name: "Subagents", group: "Orchestration", icon: GitBranch, about: "Delegate tasks within the agent’s configured access limits." },
  guardrails: { name: "Tool guardrails", group: "Policy", icon: Shield, about: "Block selected tool routes for runs of this workflow. Connected guardrails combine their restrictions." },
  review: { name: "Human review", group: "Policy", icon: UserCheck, about: "Require approval for host writes, terminal commands, and external MCP calls. Isolated sandbox execution follows its sandbox policy." },
  checks: { name: "Routing checks", group: "Runs", icon: ListChecks, about: "Require the saved routing checks for this trigger to pass before calling the model." },
  tracing: { name: "Tracing", group: "Runs", icon: Activity, about: "Control whether the run trace includes individual tool actions. Model usage and run status are still recorded." },
};
const groups = ["Triggers", "Runtime", "Context", "Tools", "Orchestration", "Policy", "Runs"];
const builtIns = Object.keys(components).filter((kind) => !["agent", "instructions"].includes(kind));
const capabilityKinds = ["memory", "skills", "filesystem", "terminal", "mcp", "planning", "delegation"];
const triggerKinds = ["chat", "telegram"];
const locked = new Set(["agent", "model", "reply"]);
const componentDrag = "application/x-arvex-component";
const wireDrag = "application/x-arvex-wire";
const card = { width: 168, height: 58 };
const hub = { width: 268, height: 333 };
const delta = { ArrowLeft: [-12, 0], ArrowRight: [12, 0], ArrowUp: [0, -12], ArrowDown: [0, 12] };
const limit = (value) => Math.round(Math.min(2400, Math.max(0, value)));
const idOf = (node) => node.id || node.kind;
const titleOf = (node) => node.name || components[node.kind].name;
const customId = () => "custom-" + Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
const positionAt = (event, zoom, box) => ({ x: limit((event.clientX - box.left) / zoom - card.width / 2), y: limit((event.clientY - box.top) / zoom - card.height / 2) });

function wirePath(start, end) {
  const curve = Math.max(36, Math.abs(end.x - start.x) * .48);
  return `M${start.x} ${start.y} C${start.x + curve} ${start.y}, ${end.x - curve} ${end.y}, ${end.x} ${end.y}`;
}

export function AgentGraph({ name, api, configRevision, visible, onBack, onTelegram, onConfiguration }) {
  const agentPath = `/v1/agents/${encodeURIComponent(name)}`;
  const path = agentPath + "/graph";
  const [refresh, setRefresh] = useState(0);
  const loaded = useData(api, path, refresh);
  const registry = useData(api, "/v1/workbench/graph-components");
  const config = useData(api, agentPath + "/config", configRevision).data;
  const [saved, setSaved] = useState(null), [draft, setDraft] = useState(null);
  const [selected, setSelected] = useState("agent"), [armed, setArmed] = useState(null);
  const [dragging, setDragging] = useState(null), [creating, setCreating] = useState(false);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [checks, setChecks] = useState(false);
  const [zoom, setZoom] = useState(1);
  const canvas = useRef(null), viewport = useRef(null), drag = useRef(null), wasVisible = useRef(visible);
  const backButton = useRef(null), fitted = useRef(false);
  const dirty = Boolean(draft && saved && JSON.stringify(draft) !== JSON.stringify(saved.graph));
  const dimensions = {
    width: Math.max(962, ...(draft?.nodes || []).map((node) => node.x + (node.kind === "agent" ? hub.width : card.width) + 32)),
    height: Math.max(562, ...(draft?.nodes || []).map((node) => node.y + (node.kind === "agent" ? hub.height : card.height) + 32)),
  };

  function fit() {
    const scroll = viewport.current;
    if (!scroll) return;
    setZoom(Math.max(.35, Math.min(1, scroll.clientWidth / dimensions.width, scroll.clientHeight / dimensions.height)));
    scroll.scrollTo(0, 0);
  }
  useEffect(() => {
    if (loaded.data) {
      setSaved(loaded.data);
      setDraft(loaded.data.graph);
      setSelected("agent");
      setArmed(null);
      setCreating(false);
    }
  }, [loaded.data]);
  useEffect(() => {
    if (visible && !wasVisible.current && !dirty) setRefresh((value) => value + 1);
    wasVisible.current = visible;
  }, [visible, dirty]);
  useEffect(() => { if (visible) backButton.current?.focus({ preventScroll: true }); }, [visible]);
  useEffect(() => {
    if (visible && draft && registry.data && !fitted.current) {
      fitted.current = true;
      fit();
    }
  }, [visible, draft, registry.data]);

  const back = <button ref={backButton} className="quiet-button" onClick={onBack} aria-label="Back to project"><ArrowLeft size={16} /> Project</button>;
  if (!draft || !registry.data) {
    const failure = loaded.error || registry.error;
    return <section className="studio">
      <header className="studio-bar">{back}<div className="studio-heading"><h2>{name} workflow</h2></div></header>
      <div className="editor-pane" role={failure ? "alert" : "status"}>{failure || "Loading workflow…"}</div>
    </section>;
  }

  const { ports, max_nodes: maxNodes, custom_kinds: customKinds } = registry.data;
  const nodes = Object.fromEntries(draft.nodes.map((node) => [idOf(node), node]));
  const agent = nodes.agent;
  const current = nodes[selected];
  const portFor = Object.fromEntries(Object.entries(ports).flatMap(([key, spec]) => spec.kinds.map((kind) => [kind, key])));
  const counts = Object.fromEntries(Object.keys(ports).map((key) => [key, []]));
  for (const edge of draft.edges) {
    const identifier = edge[0] === "agent" ? edge[1] : edge[0];
    counts[portFor[nodes[identifier].kind]].push(identifier);
  }
  const blocked = new Set(counts.policy.flatMap((id) => nodes[id].block || []));
  const required = Object.entries(ports).filter(([key, spec]) => counts[key].length < spec.min).map(([, spec]) => spec.name);
  const full = draft.nodes.length >= maxNodes;
  const missingSetup = config ? {
    filesystem: config.file_access === "none", terminal: !config.tools.includes("terminal"),
    mcp: !Object.keys(config.mcp_servers).length, planning: !config.planning_enabled, delegation: !config.subagents_enabled,
    telegram: !onTelegram,
  } : {};
  const offsets = {};
  for (const direction of ["in", "out"]) {
    Object.entries(ports).filter(([, spec]) => spec.direction === direction)
      .forEach(([key], index) => { offsets[key] = 92 + index * 47; });
  }
  const linked = (node) => counts[portFor[node.kind]]?.includes(idOf(node));
  const canConnect = (port, kind) => ports[port]?.kinds.includes(kind);
  const canDrop = (port, endpoint) => endpoint?.kind && canConnect(port, endpoint.kind);
  const activeEndpoint = dragging || armed;

  function updateNode(identifier, fields) {
    setDraft((graph) => ({ ...graph, nodes: graph.nodes.map((node) => {
      if (idOf(node) !== identifier) return node;
      return Object.fromEntries(Object.entries({ ...node, ...fields }).filter(([, value]) => value !== undefined));
    }) }));
  }
  function selectNode(identifier) {
    setSelected(identifier);
    setCreating(false);
  }
  function moveHandlers(node) {
    const identifier = idOf(node);
    return {
      onClick: () => selectNode(identifier),
      onPointerDown: (event) => {
        if (event.button !== 0 || busy) return;
        selectNode(identifier);
        drag.current = { identifier, x: event.clientX / zoom - node.x, y: event.clientY / zoom - node.y };
        event.currentTarget.setPointerCapture(event.pointerId);
      },
      onPointerMove: (event) => {
        if (drag.current?.identifier === identifier) {
          updateNode(identifier, { x: limit(event.clientX / zoom - drag.current.x), y: limit(event.clientY / zoom - drag.current.y) });
        }
      },
      onLostPointerCapture: () => { drag.current = null; },
      onKeyDown: (event) => {
        const step = delta[event.key];
        if (!step || !event.shiftKey || busy) return;
        event.preventDefault();
        updateNode(identifier, { x: limit(node.x + step[0]), y: limit(node.y + step[1]) });
      },
    };
  }
  function freePosition(port) {
    const left = ports[port].direction === "in";
    const x = left ? Math.max(12, agent.x - card.width - 95) : Math.min(2400, agent.x + hub.width + 90);
    let y = 24;
    while (y < 2400 && draft.nodes.some((node) => Math.abs(node.x - x) < card.width + 10 && Math.abs(node.y - y) < card.height + 12)) y += 74;
    return { x, y: limit(y) };
  }
  function connectGraph(graph, node, port) {
    const identifier = idOf(node);
    const pair = ports[port].direction === "in" ? [identifier, "agent"] : ["agent", identifier];
    if (graph.edges.some((edge) => edge[0] === pair[0] && edge[1] === pair[1])) return graph;
    const occupied = ports[port].max === 1 ? counts[port] : [];
    return { ...graph, edges: [...graph.edges.filter((edge) => !occupied.some((id) => edge.includes(id))), pair] };
  }
  function connect(identifier, port) {
    const node = nodes[identifier];
    if (busy || !node || !canConnect(port, node.kind)) return;
    setDraft((graph) => connectGraph(graph, node, port));
    selectNode(identifier);
    setArmed(null);
  }
  function add(component, position, port) {
    if (busy || !component || !portFor[component.kind]) return;
    const identifier = idOf(component);
    if (nodes[identifier]) {
      if (port) connect(identifier, port);
      else selectNode(identifier);
      return;
    }
    if (full || (port && !canConnect(port, component.kind))) return;
    const node = { ...component, ...(position || freePosition(portFor[component.kind])) };
    setDraft((graph) => {
      const next = { ...graph, nodes: [...graph.nodes, node] };
      return port ? connectGraph(next, node, port) : next;
    });
    selectNode(identifier);
    setArmed(null);
  }
  function remove() {
    setDraft((graph) => ({ ...graph, nodes: graph.nodes.filter((node) => idOf(node) !== selected), edges: graph.edges.filter((edge) => !edge.includes(selected)) }));
    setArmed(null);
    selectNode("agent");
  }
  function beginDrag(event, endpoint, mime) {
    event.dataTransfer.setData(mime, "workflow");
    event.dataTransfer.effectAllowed = mime === componentDrag ? "copy" : "link";
    setDragging(endpoint);
    setArmed(null);
  }
  function dropOnPort(event, port) {
    event.stopPropagation();
    if (!canDrop(port, dragging)) return;
    event.preventDefault();
    if (dragging.palette) add({ kind: dragging.kind }, undefined, port);
    else connect(dragging.id, port);
    setDragging(null);
  }
  function chooseAgentPort(port) {
    if (armed?.id && canConnect(port, armed.kind)) connect(armed.id, port);
    else setArmed(armed?.port === port ? null : { port });
  }
  function chooseComponentPort(node) {
    const identifier = idOf(node);
    if (armed?.port && canConnect(armed.port, node.kind)) connect(identifier, armed.port);
    else setArmed(armed?.id === identifier ? null : { id: identifier, kind: node.kind });
  }
  function newCustom(name, kind) {
    add({ id: customId(), name, kind });
  }
  async function save() {
    setBusy(true); setError("");
    try {
      const result = await api(path, { method: "PUT", data: { graph: draft, revision: saved.revision } });
      setSaved(result);
      setDraft(result.graph);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  const notice = armed?.port ? `Select a component for ${ports[armed.port].name}.`
    : armed?.id ? `Select the Agent’s ${ports[portFor[armed.kind]].name} port.` : "";
  return <section className="studio" onKeyDown={(event) => { if (event.key === "Escape" && armed) setArmed(null); }}>
    <header className="studio-bar">{back}
      <div className="studio-heading"><h2>{name} workflow</h2><span role="status">{dirty ? "Unsaved changes" : "Saved"}</span></div>
      <div className="studio-actions">
        <div className="studio-zoom" role="group" aria-label="Canvas zoom">
          <button type="button" className="icon-button" aria-label="Zoom out" disabled={zoom <= .35} onClick={() => setZoom(Math.max(.35, zoom - .1))}><ZoomOut size={15} /></button>
          <button type="button" className="icon-button" aria-label="Fit workflow" title="Fit workflow" onClick={fit}><Focus size={15} /></button>
          <button type="button" className="icon-button" aria-label="Zoom in" disabled={zoom >= 1.6} onClick={() => setZoom(Math.min(1.6, zoom + .1))}><ZoomIn size={15} /></button>
        </div>
        <button className="quiet-button" aria-expanded={checks} onClick={() => setChecks(!checks)}><ListChecks size={16} /> Checks</button>
        <button className="primary" disabled={!dirty || busy || !!required.length} onClick={save}><Save size={16} /> {busy ? "Saving…" : "Save workflow"}</button>
      </div>
    </header>
    {(error || loaded.error) && <div className="studio-error" role="alert">{error || loaded.error} <button className="quiet-button" disabled={busy} onClick={() => { if (!dirty || window.confirm("Reload the saved workflow and discard your changes?")) { setError(""); setRefresh((value) => value + 1); } }}>Reload</button></div>}
    {!!required.length && <div className="studio-error" role="status">Connect the required Agent ports · {required.join(", ")}</div>}
    <div className="studio-body">
      <aside className="studio-palette" aria-label="Workflow components"><h3>Components</h3>
        <button className="quiet-button studio-custom" disabled={busy || full} onClick={() => { setCreating(true); setArmed(null); }}><Plus size={15} /> Custom component</button>
        {groups.map((group) => <div key={group}><h4>{group}</h4>
          {builtIns.filter((kind) => components[kind].group === group).map((kind) => {
            const { icon: Icon, name: label } = components[kind];
            return <button key={kind} type="button" className="studio-item" disabled={busy || full && !nodes[kind]} draggable={!nodes[kind] && !busy && !full}
              onDragStart={(event) => beginDrag(event, { kind, palette: true }, componentDrag)} onDragEnd={() => setDragging(null)}
              onClick={() => add({ kind }, undefined, armed?.port)}><Icon size={16} />{label}{nodes[kind] ? <Check size={13} /> : <Plus size={13} />}</button>;
          })}
        </div>)}
        {draft.nodes.some((node) => node.id) && <div><h4>Custom components</h4>
          {draft.nodes.filter((node) => node.id).map((node) => {
            const Icon = components[node.kind].icon;
            return <button key={node.id} type="button" className="studio-item" title={node.name} aria-pressed={selected === node.id} onClick={() => selectNode(node.id)}>
              <Icon size={16} /><span className="studio-palette-name">{node.name}</span>{linked(node) && <Check size={13} />}
            </button>;
          })}
        </div>}
      </aside>
      <div className="studio-scroll" aria-label="Workflow canvas" ref={viewport}>
        <div className="studio-extent" style={{ width: dimensions.width * zoom, height: dimensions.height * zoom }}>
          <div className="studio-canvas" ref={canvas} style={{ ...dimensions, transform: `scale(${zoom})` }}
            onDragOver={(event) => { if (dragging?.palette) event.preventDefault(); }}
            onDrop={(event) => { if (dragging?.palette) { event.preventDefault(); add({ kind: dragging.kind }, positionAt(event, zoom, canvas.current.getBoundingClientRect())); setDragging(null); } }}>
            <svg className="studio-wires" width={dimensions.width} height={dimensions.height} aria-hidden="true">
              {draft.edges.map(([from, to]) => {
                const node = nodes[from === "agent" ? to : from], port = portFor[node.kind];
                const inbound = ports[port].direction === "in";
                const anchor = { x: agent.x + (inbound ? 0 : hub.width), y: agent.y + offsets[port] };
                const tip = { x: node.x + (inbound ? card.width : 0), y: node.y + card.height / 2 };
                return <path className={selected !== "agent" && (from === selected || to === selected) ? "wire-selected" : ""}
                  key={`${from}:${to}`} d={inbound ? wirePath(tip, anchor) : wirePath(anchor, tip)} />;
              })}
            </svg>
            <div className={`studio-agent ${selected === "agent" ? "node-selected" : ""}`} style={{ left: agent.x, top: agent.y, ...hub }}>
              <button type="button" className="studio-agent-title" aria-pressed={selected === "agent"} {...moveHandlers(agent)}>
                <span className="studio-node-icon"><Bot size={21} /></span><span><small>Agent</small><strong>{name}</strong></span>
              </button>
              {Object.entries(ports).map(([port, spec]) => {
                const count = counts[port].length, single = spec.max === 1;
                const match = canDrop(port, activeEndpoint);
                return <button type="button" key={port} className={`studio-anchor anchor-${spec.direction} ${single ? "anchor-fixed" : "anchor-flexible"} ${match ? "anchor-compatible" : ""}`}
                  style={{ top: offsets[port] }} aria-label={`${spec.name} port`} aria-description={`${count} connected. ${single ? "One connection." : "Multiple connections."}${spec.min ? " Required." : ""}`}
                  aria-pressed={armed?.port === port} disabled={busy} onClick={() => chooseAgentPort(port)}
                  draggable={!busy} onDragStart={(event) => beginDrag(event, { port }, wireDrag)} onDragEnd={() => setDragging(null)}
                  onDragOver={(event) => { if (canDrop(port, dragging)) event.preventDefault(); }} onDrop={(event) => dropOnPort(event, port)}>
                  <span>{spec.name}</span><small>{single ? (count ? "Connected" : spec.min ? "Required" : "Optional") : `${count} connected`}</small>
                </button>;
              })}
            </div>
            {draft.nodes.filter((node) => node.kind !== "agent").map((node) => {
              const identifier = idOf(node), { icon: Icon, group } = components[node.kind];
              const label = titleOf(node), port = portFor[node.kind], inbound = ports[port].direction === "in";
              return <div key={identifier} className={`studio-node group-${group.toLowerCase()} ${selected === identifier ? "node-selected" : ""} ${linked(node) ? "" : "node-unlinked"}`} style={{ left: node.x, top: node.y, ...card }}>
                <button type="button" className="studio-node-label" aria-pressed={selected === identifier} {...moveHandlers(node)}>
                  <span className="studio-node-icon"><Icon size={17} /></span><span className="studio-node-copy"><strong>{label}</strong><small>{!linked(node) ? "Disconnected" : blocked.has(node.kind) ? "Blocked by policy" : missingSetup[node.kind] ? "Needs setup" : group}</small></span>
                </button>
                <button type="button" className={`studio-port ${inbound ? "output-port" : "input-port"} ${activeEndpoint?.port === port ? "port-compatible" : ""}`}
                  aria-label={`Connect ${label}`} aria-pressed={armed?.id === identifier} disabled={busy} onClick={() => chooseComponentPort(node)}
                  draggable={!busy} onDragStart={(event) => beginDrag(event, { id: identifier, kind: node.kind }, wireDrag)} onDragEnd={() => setDragging(null)}
                  onDragOver={(event) => { if (dragging?.port === port) event.preventDefault(); }}
                  onDrop={(event) => { if (dragging?.port === port) { event.preventDefault(); connect(identifier, dragging.port); setDragging(null); } }} />
              </div>;
            })}
          </div>
        </div>
      </div>
      <aside className="studio-inspector" aria-label="Component settings">
        {notice && <p className="studio-connect-notice" role="status">{notice} <button className="icon-button" aria-label="Cancel connection" onClick={() => setArmed(null)}><X size={14} /></button></p>}
        {creating ? <CustomComponent kinds={customKinds} onCreate={newCustom} onCancel={() => setCreating(false)} /> : current && <>
          <ComponentSettings node={current} name={name} busy={busy} onChange={(fields) => updateNode(selected, fields)} onChecks={() => setChecks(true)} />
          {current.kind === "telegram" && onTelegram && <button className="quiet-button" onClick={onTelegram}>Manage Telegram <ChevronRight size={14} /></button>}
          {missingSetup[current.kind] && <button className="quiet-button" onClick={onConfiguration}>Open Configuration <ChevronRight size={14} /></button>}
          {selected === "agent" ? <div className="studio-connections"><h4>Ports</h4>
            {Object.entries(ports).map(([port, spec]) => <div key={port}><span>{spec.name}</span><small>{spec.max === 1 ? "Single" : "Multiple"}{spec.min ? " · Required" : ""}</small></div>)}
          </div> : <div className="studio-connections"><h4>Connection</h4>
            <div><span>{ports[portFor[current.kind]].name} port</span>
              {linked(current) ? <button className="icon-button" disabled={busy || locked.has(current.kind)} aria-label={`Disconnect ${titleOf(current)}`} onClick={() => setDraft((graph) => ({ ...graph, edges: graph.edges.filter((edge) => !edge.includes(selected)) }))}><Trash2 size={14} /></button>
                : <button className="quiet-button" disabled={busy} onClick={() => connect(selected, portFor[current.kind])}>{counts[portFor[current.kind]].length && ports[portFor[current.kind]].max === 1 ? "Replace" : "Connect"}</button>}
            </div>
          </div>}
          {current.id && <button className="quiet-button" disabled={busy || full} onClick={() => add({ ...current, id: customId(), name: `Copy of ${current.name}`.slice(0, 80) })}><Plus size={15} /> Duplicate component</button>}
          {!locked.has(current.kind) && <button className="quiet-button" type="button" disabled={busy} onClick={remove}><Trash2 size={15} /> Remove component</button>}
        </>}
      </aside>
    </div>
    <div className="studio-check-panel" hidden={!checks}><WorkflowChecks key={path} path={path} api={api} dirty={dirty} /></div>
  </section>;
}

function CustomComponent({ kinds, onCreate, onCancel }) {
  const [kind, setKind] = useState("instructions");
  const [name, setName] = useState("");
  return <form className="fields studio-custom-form" onSubmit={(event) => { event.preventDefault(); if (name.trim()) onCreate(name.trim(), kind); }}>
    <h3>Custom component</h3>
    <label>Name<input value={name} onChange={(event) => setName(event.target.value)} required maxLength={80} /></label>
    <label>Component type<select value={kind} onChange={(event) => setKind(event.target.value)}>{kinds.map((value) => <option key={value} value={value}>{components[value].name}</option>)}</select></label>
    <p>{components[kind].about}</p>
    <div className="studio-actions"><button className="primary" disabled={!name.trim()}>Create component</button><button type="button" className="quiet-button" onClick={onCancel}>Cancel</button></div>
  </form>;
}

function ComponentSettings({ node, name, busy, onChange, onChecks }) {
  const { icon: Icon, about } = components[node.kind];
  const budgets = [["max_model_calls", "Maximum model calls", 1, 32], ["context_limit", "Context characters", 16000, 256000], ["timeout_seconds", "Turn deadline (seconds)", 10, 240]];
  const blocked = node.block || [];
  return <>
    <div className="studio-component-title"><span className="studio-node-icon"><Icon size={18} /></span><h3>{node.kind === "agent" ? name : titleOf(node)}</h3></div>
    <p>{about}</p>
    <div className="fields">
      {node.id && <label>Component name<input disabled={busy} required maxLength={80} value={node.name} onChange={(event) => onChange({ name: event.target.value })} /></label>}
      {node.kind === "model" && <label>Model tier<select disabled={busy} value={node.tier || ""} onChange={(event) => onChange({ tier: event.target.value })}><option value="">Agent default</option><option value="fast">Fast</option><option value="balanced">Balanced</option><option value="advanced">Advanced</option></select></label>}
      {["model", "instructions"].includes(node.kind) && <label>Workflow instructions<textarea disabled={busy} rows={5} maxLength={4000} value={node.instructions || ""} onChange={(event) => onChange({ instructions: event.target.value })} /></label>}
      {node.kind === "harness" && budgets.map(([field, label, min, max]) => <label key={field}>{label}<input type="number" min={min} max={max} disabled={busy} placeholder="Inherit" value={node[field] ?? ""}
        onChange={(event) => onChange({ [field]: event.target.value === "" ? undefined : Number(event.target.value) })} /></label>)}
      {node.kind === "guardrails" && ["terminal", "mcp", "delegation"].map((kind) => <label key={kind} className="check-label"><input type="checkbox" disabled={busy} checked={blocked.includes(kind)} onChange={(event) => onChange({ block: event.target.checked ? [...blocked, kind] : blocked.filter((entry) => entry !== kind) })} /><span>Block {components[kind].name}</span></label>)}
      {node.kind === "tracing" && <label className="check-label"><input type="checkbox" disabled={busy} checked={node.record_actions !== false} onChange={(event) => onChange({ record_actions: event.target.checked })} /><span>Record tool actions</span></label>}
    </div>
    {node.kind === "checks" && <button className="quiet-button" onClick={onChecks}><ListChecks size={15} /> Edit routing checks</button>}
  </>;
}

function WorkflowChecks({ path, api, dirty }) {
  const blank = () => ({ name: "Chat route", trigger: "chat", enabled: true, capabilities: [] });
  const loaded = useData(api, path + "/checks");
  const [cases, setCases] = useState(null), [selected, setSelected] = useState(0);
  const [results, setResults] = useState(null), [error, setError] = useState(""), [busy, setBusy] = useState(false);
  useEffect(() => {
    if (loaded.data) setCases(loaded.data.cases.length ? loaded.data.cases : [blank()]);
  }, [loaded.data]);
  if (!cases) return <div className="studio-checks">{loaded.error || "Loading checks…"}</div>;
  const current = cases[selected];
  function update(fields) {
    setResults(null);
    setCases((items) => items.map((item, index) => index === selected ? { ...item, ...fields } : item));
  }
  async function act(check) {
    setBusy(true); setError(""); setResults(null);
    try {
      if (check) {
        const data = await api(path + "/evaluate", { method: "POST", data: { cases } });
        setResults(data.cases);
      } else {
        await api(path + "/checks", { method: "PUT", data: { cases } });
        setResults([]);
      }
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <form className="studio-checks fields" onSubmit={(event) => { event.preventDefault(); act(true); }}>
    <div className="studio-actions"><h3>Workflow checks</h3>
      <button className="quiet-button" type="button" disabled={busy || cases.length === 30} onClick={() => { setSelected(cases.length); setCases([...cases, blank()]); setResults(null); }}><Plus size={14} /> Add check</button>
      <button className="quiet-button" type="button" disabled={busy} onClick={() => act(false)}>Save checks</button>
      <button className="primary" disabled={busy || dirty || !cases.length}>Run all</button>
    </div>
    {current && <><div className="form-grid studio-check-fields">
      <label>Check<select value={selected} onChange={(event) => setSelected(Number(event.target.value))}>{cases.map((item, index) => <option value={index} key={index}>{item.name || "Untitled check"}</option>)}</select></label>
      <label>Name<input required value={current.name} maxLength={100} onChange={(event) => update({ name: event.target.value })} /></label>
      <label>Trigger<select value={current.trigger} onChange={(event) => update({ trigger: event.target.value })}>{triggerKinds.map((kind) => <option value={kind} key={kind}>{components[kind].name}</option>)}</select></label>
      <label>Expected route<select value={current.enabled ? "enabled" : "disabled"} onChange={(event) => update({ enabled: event.target.value === "enabled" })}><option value="enabled">Enabled</option><option value="disabled">Disconnected</option></select></label>
      </div>
      <fieldset><legend>Expected capabilities</legend><div className="studio-check-options">{capabilityKinds.map((kind) => <label key={kind}><input type="checkbox" checked={current.capabilities.includes(kind)} onChange={(event) => update({ capabilities: event.target.checked ? [...current.capabilities, kind] : current.capabilities.filter((item) => item !== kind) })} /> {components[kind].name}</label>)}</div></fieldset>
      <button className="quiet-button" type="button" disabled={busy} onClick={() => { setCases(cases.filter((_, index) => index !== selected)); setSelected(Math.max(0, selected - 1)); setResults(null); }}><Trash2 size={14} /> Remove check</button></>}
    {dirty && <p className="field-note">Save the workflow to check this version.</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {results?.length === 0 && <p role="status">Checks saved.</p>}
    {!!results?.length && <ul aria-label="Check results">{results.map((result, index) => <li key={index}><strong>{result.passed ? "Passed" : "Failed"}</strong> · {result.name} · {result.actual_enabled ? "Enabled" : "Disconnected"} · {result.actual_capabilities.map((kind) => components[kind].name).join(", ") || "No capabilities"}</li>)}</ul>}
  </form>;
}

export function TelegramSettings({ name, api, onChange }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/telegram`;
  const [revision, setRevision] = useState(0), [token, setToken] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const live = useLiveData(api, path, 1000, revision);
  const state = live.data;
  const connected = ["connecting", "pairing", "listening", "stopping"].includes(state?.status);
  useEffect(() => { if (state?.paired) onChange?.(); }, [state?.paired]);
  async function act(action) {
    setBusy(true); setError("");
    try {
      await api(action ? path + "/" + action : path, { method: action ? "POST" : "DELETE", ...(action === "pair" ? { data: { token } } : {}) });
      if (action === "pair") setToken("");
      setRevision((value) => value + 1);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  return <section className="editor-pane"><div className="editor-form fields">
    <div className="editor-title"><h2>Telegram</h2><p>Connect a BotFather bot to chat with {name} from one paired private chat.</p></div>
    {state && <div className="integration-status"><Radio size={18} /><div><strong>{state.username ? `@${state.username}` : "Telegram bot"}</strong><p role="status">{connected ? state.status : state.paired ? "Paired · stopped" : "Ready to pair"}</p></div></div>}
    {state?.status === "pairing" && <div className="fields"><a href={`https://t.me/${state.pairing_username}`} target="_blank" rel="noreferrer">Open @{state.pairing_username}</a><p>Send this command in the private bot chat within ten minutes.</p><code className="telegram-code">/pair {state.pairing_code}</code></div>}
    {state && !connected && <form className="fields" onSubmit={(event) => { event.preventDefault(); if (token.trim()) act("pair"); }}><label>{state.paired ? "New bot token" : "Bot token"}<input type="password" autoComplete="off" maxLength={200} required value={token} disabled={busy || !state.enabled} onChange={(event) => setToken(event.target.value)} /></label><button className="primary" disabled={busy || !state.enabled || !token.trim()}>{state.paired ? "Pair another bot" : "Pair bot"}</button></form>}
    <div className="studio-actions">
      {connected ? <button className="quiet-button" disabled={busy || state.status === "stopping"} onClick={() => act("stop")}>{state.status === "pairing" ? "Cancel pairing" : "Stop Telegram"}</button>
        : state?.paired && <><button className="quiet-button" disabled={busy || !state.enabled} onClick={() => act("start")}>Start Telegram</button><button className="quiet-button" disabled={busy} onClick={() => { if (window.confirm("Disconnect this Telegram bot from the agent?")) act(""); }}>Disconnect bot</button></>}
    </div>
    {state && !state.enabled && <p className="field-note">Enable Telegram in Configuration.</p>}
    <p className="field-note">The bot listens while this workbench server is running. Telegram messages share the agent’s conversation history.</p>
    {(error || state?.error || live.error) && <p className="error" role="alert">{error || state?.error || live.error}</p>}
    {state?.notice && <p role="status">{state.notice}</p>}
  </div></section>;
}

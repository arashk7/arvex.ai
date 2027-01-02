import React, { useCallback, useEffect, useState } from "react";
import { Background, Controls, Handle, Position, ReactFlow, ReactFlowProvider, useReactFlow, useUpdateNodeInternals } from "@xyflow/react";
import { Code2, Plus, RefreshCw, Trash2 } from "lucide-react";
import { WorkflowNodeEditor } from "./workflow-node-editor";
import { SchemaFields } from "./node-fields";
import { useInitialFit } from "./use-initial-fit";

const transfer = "application/x-arvex-loop-node";
const clamp = value => Math.max(0, Math.min(1600, Math.round(value)));
const wireId = (from, out) => `${from}:${out}`;

function LoopNode({ id, data, selected }) {
  const update = useUpdateNodeInternals();
  const keys = JSON.stringify(Object.keys(data.outputs));
  useEffect(() => { update(id); }, [id, keys, update]);
  return <article className={`wf-node${selected ? " wf-selected" : ""}`}>
    <header className="wf-node-head"><strong>{data.label}</strong></header>
    <div className="wf-ports">
      <div>{data.input && <div className="wf-port wf-port-target"><Handle id="input" type="target" position={Position.Left}
        className={data.compatible === true ? "wf-compatible" : data.compatible === false ? "wf-incompatible" : ""} />{data.input}</div>}</div>
      <div>{Object.entries(data.outputs).map(([out, label]) => <div key={out} className="wf-port wf-port-source">
        <Handle id={out} type="source" position={Position.Right} />{label}
      </div>)}</div>
    </div>
  </article>;
}
const nodeTypes = { loop: LoopNode };

function LoopDesigner({ loaded, save, refresh, edit, busy }) {
  const flow = useReactFlow();
  useInitialFit();
  const { catalog, nodes: scripts } = loaded;
  const [graph, setGraph] = useState(loaded.graph);
  const [selected, setSelected] = useState(null);
  const [link, setLink] = useState(null);
  const [connecting, setConnecting] = useState(null);
  const [positions, setPositions] = useState({});
  const [search, setSearch] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const nodes = Object.fromEntries(graph.nodes.map(node => [node.id, node]));
  const current = nodes[selected];
  const selectedWire = graph.edges.find(edge => wireId(edge.from, edge.out) === link);
  const script = current && scripts[current.type];
  const dirty = JSON.stringify(graph) !== JSON.stringify(loaded.graph);
  const title = node => catalog.nodes[node.id]?.label || scripts[node.type]?.label || node.type;
  const outputLabel = (node, out) => node.type ? node.output || "value" : catalog.port_labels[out];
  const outputs = node => node.type ? { next: outputLabel(node, "next") }
    : Object.fromEntries(Object.keys(catalog.wires[node.id] || {}).map(out => [out, outputLabel(node, out)]));

  function canConnect(from, out, to) {
    if (!nodes[from] || !nodes[to] || to === "start" || !Object.hasOwn(outputs(nodes[from]), out)) return false;
    if (nodes[from].type) {
      if (from === to) return false;
      const visited = new Set([from]);
      for (let target = to; nodes[target]?.type; target = graph.edges.find(edge => edge.from === target && edge.out === "next")?.to) {
        if (visited.has(target)) return false;
        visited.add(target);
      }
      return true;
    }
    return catalog.wires[from][out].includes(to) || Boolean(nodes[to].type && catalog.transforms[from]?.includes(out));
  }
  function wire(from, out, to) {
    if (to && !canConnect(from, out, to)) return;
    setGraph(previous => ({ ...previous, edges: [...previous.edges.filter(edge => edge.from !== from || edge.out !== out),
      ...(to ? [{ from, out, to }] : [])] }));
  }
  function patch(id, changes) {
    setGraph(previous => ({ ...previous, nodes: previous.nodes.map(node => node.id === id ? { ...node, ...changes } : node) }));
  }
  function select(id, edge = null) { setSelected(id); setLink(edge); }
  function add(type, point) {
    const spec = scripts[type];
    const builtIn = catalog.nodes[type];
    if ((!spec && (!builtIn || nodes[type])) || (spec && graph.nodes.filter(node => node.type).length >= catalog.max_scripts)) return;
    const id = spec ? "python-" + crypto.randomUUID().slice(0, 12) : type;
    const fallback = builtIn || { x: 370 + graph.nodes.length * 22, y: 120 + graph.nodes.length * 32 };
    const node = { id, x: clamp(point?.x ?? fallback.x), y: clamp(point?.y ?? fallback.y) };
    if (spec) Object.assign(node, { type, settings: { ...spec.defaults }, output: Object.keys(spec.outputs)[0] });
    setGraph(previous => ({ ...previous, nodes: [...previous.nodes, node] }));
    select(id);
  }
  function remove() {
    if (selectedWire) wire(selectedWire.from, selectedWire.out, null);
    else if (current && !catalog.required.includes(current.id)) setGraph(previous => ({
      nodes: previous.nodes.filter(node => node.id !== selected),
      edges: previous.edges.filter(edge => edge.from !== selected && edge.to !== selected),
    }));
    else return;
    select(null);
  }
  async function submit() {
    setError(""); setNotice("");
    try { await save(graph); setNotice("Loop saved."); }
    catch (failure) { setError(failure.message); }
  }

  const items = Object.entries({ ...catalog.nodes, ...scripts }).filter(([, spec]) => spec.label.toLowerCase().includes(search.trim().toLowerCase()));
  const flowNodes = graph.nodes.map(node => ({ id: node.id, type: "loop", selected: selected === node.id,
    position: positions[node.id] || { x: node.x, y: node.y }, data: { label: title(node), outputs: outputs(node),
      input: node.id === "start" ? null : scripts[node.type] ? Object.keys(scripts[node.type].inputs)[0] : "Input",
      compatible: connecting ? canConnect(connecting.nodeId, connecting.handleId, node.id) : null } }));
  const flowEdges = graph.edges.map(edge => ({ id: wireId(edge.from, edge.out), source: edge.from, sourceHandle: edge.out,
    target: edge.to, targetHandle: "input", selected: link === wireId(edge.from, edge.out), label: outputLabel(nodes[edge.from], edge.out),
    markerEnd: { type: "arrowclosed" } }));
  return <section className="wf-editor" aria-label="Agent loop graph" onKeyDown={event => {
    if (event.key === "Delete" && !event.target.closest("input,select,textarea,[contenteditable]")) { event.preventDefault(); remove(); }
  }}>
    <header className="wf-toolbar">
      <button className="astudio-quiet" onClick={() => flow.fitView({ padding: .18 })}>Fit</button>
      <span className="wf-status" role="status">{dirty ? "Unsaved" : notice || "Saved"}</span>
      <button className="astudio-primary" disabled={busy || !dirty} onClick={submit}>Save loop</button>
    </header>
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    <div className="wf-body">
      <aside className="wf-palette" aria-label="Loop node palette">
        <header className="wf-palette-heading"><h2>Node palette</h2><button className="icon-button" type="button" aria-label="Refresh loop node library" onClick={() => refresh().catch(failure => setError(failure.message))}><RefreshCw size={14} /></button></header>
        <button className="astudio-primary wf-new-node" onClick={() => edit("")}><Plus size={14} /> New Python node</button>
        <input aria-label="Search loop nodes" placeholder="Search nodes" type="search" value={search} onChange={event => setSearch(event.target.value)} />
        {loaded.diagnostics.map(item => <p role="status" key={item}>{item}</p>)}
        {[["Local nodes", "local"], ["Installed nodes", "installed"], ["Built-in nodes", undefined]].map(([label, family]) => {
          const entries = items.filter(([, item]) => item.wnode === family);
          return <section key={label} className="wf-palette-group" aria-label={label}><h3>{label}</h3>
            {entries.map(([id, item]) => <div key={id} className="wf-palette-row">
              <button type="button" className="wf-item" disabled={Boolean(nodes[id])} draggable={!nodes[id]} aria-label={`Add ${item.label}`}
                onClick={() => add(id)} onDragStart={event => event.dataTransfer.setData(transfer, id)}><strong>{item.label}</strong>{item.version && <small>{item.version}</small>}</button>
              {family === "local" && <button className="icon-button" type="button" aria-label={`Edit ${item.label} Python`} onClick={() => edit(item.name)}><Code2 size={14} /></button>}
            </div>)}
          </section>;
        })}
      </aside>
      <div className="wf-canvas" aria-label="Loop canvas">
        <ReactFlow nodes={flowNodes} edges={flowEdges} nodeTypes={nodeTypes} fitView fitViewOptions={{ padding: .18 }} deleteKeyCode={null}
          onNodesChange={changes => {
            const moved = changes.filter(change => change.type === "position" && change.dragging && change.position);
            if (moved.length) setPositions(previous => ({ ...previous, ...Object.fromEntries(moved.map(change => [change.id, change.position])) }));
          }} onNodeDragStop={(_, node) => {
            setPositions(previous => Object.fromEntries(Object.entries(previous).filter(([id]) => id !== node.id)));
            patch(node.id, { x: clamp(node.position.x), y: clamp(node.position.y) });
          }} onNodeClick={(_, node) => select(node.id)} onEdgeClick={(_, edge) => select(null, edge.id)} onPaneClick={() => select(null)}
          isValidConnection={({ source, sourceHandle, target }) => canConnect(source, sourceHandle, target)}
          onConnectStart={(_, port) => { if (port.handleType === "source") setConnecting(port); }} onConnectEnd={() => setConnecting(null)}
          onConnect={({ source, sourceHandle, target }) => wire(source, sourceHandle, target)}
          onDragOver={event => { if (event.dataTransfer.types.includes(transfer)) event.preventDefault(); }}
          onDrop={event => {
            const item = event.dataTransfer.getData(transfer);
            if (item) { event.preventDefault(); add(item, flow.screenToFlowPosition({ x: event.clientX, y: event.clientY })); }
          }}>
          <Background gap={20} color="var(--line)" /><Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <aside className="wf-inspector" aria-label="Loop inspector">
        <div className="wf-property-bar"><h2>{current ? "Node properties" : selectedWire ? "Link properties" : "Inspector"}</h2>
          {(selectedWire || current && !catalog.required.includes(selected)) && <button className="icon-button wf-delete" aria-label={selectedWire ? "Delete link" : "Remove canvas node"} onClick={remove}><Trash2 size={16} /></button>}</div>
        {!current && !selectedWire && <p className="field-note">Select a node or link.</p>}
        {selectedWire && <p>{title(nodes[selectedWire.from])} → {title(nodes[selectedWire.to])}</p>}
        {current && <>
          <strong>{title(current)}</strong>
          {current.type && !script && <p className="astudio-alert" role="status">This Python node is missing from the library.</p>}
          {script?.wnode === "local" && <button className="astudio-quiet" onClick={() => edit(script.name)}><Code2 size={14} /> Edit Python source</button>}
          {script && <>
            <p className="field-note">Input {Object.entries(script.inputs).map(([name, type]) => `${name} (${type})`).join(", ")}</p>
            {Object.keys(script.outputs).length > 1 && <label>Output to pass on<select value={current.output ?? "value"} onChange={event => patch(selected, { output: event.target.value })}>
              {Object.entries(script.outputs).map(([name, type]) => <option key={name} value={name}>{name} ({type})</option>)}
            </select></label>}
            <SchemaFields key={selected} schema={script.settings} requiredOnly values={current.settings || {}} update={settings => patch(selected, { settings })} />
          </>}
          {selected === "stop" && <label>Return message<textarea maxLength={2000} value={current.message ?? "The configured Loop stopped this run."}
            onChange={event => patch(selected, { message: event.target.value })} /></label>}
          {selected !== "start" && <section className="wf-port-properties" aria-label="Incoming routes">
            {graph.edges.filter(edge => edge.to === selected).map(edge => <button key={wireId(edge.from, edge.out)} type="button" className="astudio-quiet" onClick={() => select(null, wireId(edge.from, edge.out))}>
              From {title(nodes[edge.from])} · {outputLabel(nodes[edge.from], edge.out)}
            </button>)}
            <label>Connect an incoming route<select aria-label="Connect an incoming route" value="" onChange={event => {
              if (!event.target.value) return;
              const [from, out] = event.target.value.split(":");
              wire(from, out, selected);
            }}><option value="">Choose an output</option>
              {graph.nodes.flatMap(node => Object.entries(outputs(node)).filter(([out]) => canConnect(node.id, out, selected))
                .map(([out, label]) => <option key={wireId(node.id, out)} value={wireId(node.id, out)}>{title(node)} · {label}</option>))}
            </select></label>
          </section>}
          {Object.entries(outputs(current)).map(([out, label]) => <label key={out}>{label} target
            <select aria-label={`${label} target`} value={graph.edges.find(edge => edge.from === selected && edge.out === out)?.to || ""} onChange={event => wire(selected, out, event.target.value)}>
              <option value="">Disconnected</option>{graph.nodes.filter(node => canConnect(selected, out, node.id)).map(node => <option key={node.id} value={node.id}>{title(node)}</option>)}
            </select></label>)}
        </>}
      </aside>
    </div>
  </section>;
}

export function LoopEditor({ name, api }) {
  const endpoint = useCallback((suffix = "") => `/v1/agents/${encodeURIComponent(name)}/loop${suffix ? "/" + suffix : ""}`, [name]);
  const [loaded, setLoaded] = useState(null);
  const [editor, edit] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api(endpoint(), { signal: controller.signal }).then(setLoaded, failure => { if (!controller.signal.aborted) setError(failure.message); });
    return () => controller.abort();
  }, [api, endpoint]);
  async function refresh() {
    const { catalog, diagnostics } = await api(endpoint("alnodes"));
    setLoaded(previous => ({ ...previous, nodes: catalog, diagnostics }));
  }
  async function save(document) {
    setBusy(true);
    try { setLoaded(await api(endpoint(), { method: "PUT", data: { document, revision: loaded.revision } })); }
    finally { setBusy(false); }
  }
  function deleted(name) {
    edit(null);
    setLoaded(previous => ({ ...previous, nodes: Object.fromEntries(Object.entries(previous.nodes).filter(([id]) => id !== `alnode:local:${name}`)) }));
    refresh().catch(failure => setError(failure.message));
  }
  return <div className="wf-page">
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    {!loaded && !error && <p role="status">Loading agent loop…</p>}
    {loaded && <ReactFlowProvider><LoopDesigner loaded={loaded} save={save} refresh={refresh} edit={edit} busy={busy} /></ReactFlowProvider>}
    {editor !== null && <WorkflowNodeEditor key={editor} loop name={editor} api={api} endpoint={endpoint} onClose={() => edit(null)} onChanged={refresh} onDeleted={deleted} />}
  </div>;
}

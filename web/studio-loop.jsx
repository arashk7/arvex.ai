import React, { useEffect, useRef, useState } from "react";
import { ArrowDownRight, Cable, StopCircle, Cpu, Eye, Focus, GitBranch, MessageSquare, Minus, Play, Plus, Save, Shield, Trash2, Wrench, X } from "lucide-react";

const icons = { start: Play, model: Cpu, tool: Wrench, observe: Eye, reply: MessageSquare, review: Shield, stop: StopCircle };
const nodeType = "application/x-arvex-loop-node";
const width = 186;
const portOffset = 51;
const portHeight = 24;
const colors = { start: "studio-accent", model: "studio-accent", tool: "volume-tool", observe: "volume-knowledge", reply: "volume-context", review: "volume-tool", stop: "error" };
const clamp = (value) => Math.max(0, Math.min(1600, Math.round(value)));

export function LoopGraphEditor({ graph, catalog, disabled, onSave }) {
  const [draft, setDraft] = useState(graph);
  const [saved, setSaved] = useState(graph);
  const [selected, setSelected] = useState("model");
  const [pending, setPending] = useState(null);
  const [cable, setCable] = useState(null);
  const [zoom, setZoom] = useState(1);
  const [viewportWidth, setViewportWidth] = useState(760);
  const [busy, setBusy] = useState(false);
  const viewport = useRef(null), canvas = useRef(null), dragging = useRef(null), connecting = useRef(null), suppressClick = useRef(false);
  const { nodes: types, wires, port_labels: labels, required } = catalog;
  const nodes = Object.fromEntries(draft.nodes.map((node) => [node.id, node]));
  const sceneWidth = Math.max(760, ...draft.nodes.map((item) => item.x + width + 40));
  const sceneHeight = Math.max(470, ...draft.nodes.map((item) => item.y + portOffset + 30 + Object.keys(wires[item.id] || {}).length * portHeight));
  const scale = dragging.current?.scale ?? zoom * Math.max(.54, Math.min(1, viewportWidth / sceneWidth));
  const current = nodes[selected];
  const locked = busy || disabled;
  const route = (id, out) => draft.edges.find((edge) => edge.from === id && edge.out === out)?.to || "";
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setViewportWidth(entry.contentRect.width));
    observer.observe(viewport.current);
    return () => observer.disconnect();
  }, []);
  function add(id, point = types[id]) {
    if (locked || !types[id] || nodes[id]) return;
    setDraft((current) => ({ ...current, nodes: [...current.nodes, { id, x: clamp(point.x), y: clamp(point.y) }] }));
    setSelected(id);
  }
  function patch(id, values) {
    setDraft((current) => ({ ...current, nodes: current.nodes.map((node) => node.id === id ? { ...node, ...values } : node) }));
  }
  function remove() {
    setDraft((current) => ({ nodes: current.nodes.filter(({ id }) => id !== selected),
      edges: current.edges.filter((edge) => edge.from !== selected && edge.to !== selected) }));
    setSelected("model"); setPending(null);
  }
  function connect(from, out, to) {
    setDraft((current) => {
      const edges = current.edges.filter((edge) => edge.from !== from || edge.out !== out);
      if (to) edges.push({ from, out, to });
      return { ...current, edges };
    });
    setPending(null);
  }
  function origin(from, out) {
    return [nodes[from].x + width, nodes[from].y + portOffset + Object.keys(wires[from]).indexOf(out) * portHeight];
  }
  function draw(edge) {
    const from = nodes[edge.from], to = nodes[edge.to];
    const [x, y] = origin(edge.from, edge.out);
    const endY = to.y + 25;
    if (from.id === to.id) return `M${x} ${y}h22v${from.y - 20 - y}H${to.x - 19}v${endY - from.y + 20}H${to.x}`;
    const mid = Math.max(38, Math.abs(to.x - x) * .46);
    return `M${x} ${y}C${x + mid} ${y},${to.x - mid} ${endY},${to.x} ${endY}`;
  }
  async function save() {
    setBusy(true);
    try { if (await onSave(draft)) setSaved(draft); }
    finally { setBusy(false); }
  }
  function dragStart(event, node) {
    if (locked || event.button !== 0) return;
    setSelected(node.id);
    dragging.current = { id: node.id, scale, x: event.clientX / scale - node.x, y: event.clientY / scale - node.y };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function dragMove(event) {
    const point = dragging.current;
    if (point) patch(point.id, { x: clamp(event.clientX / scale - point.x), y: clamp(event.clientY / scale - point.y) });
  }
  function cableStart(event, from, out) {
    if (locked || event.button !== 0) return;
    suppressClick.current = false;
    connecting.current = { from, out, startX: event.clientX, startY: event.clientY };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function cableMove(event) {
    const port = connecting.current;
    if (!port || (!port.moved && Math.hypot(event.clientX - port.startX, event.clientY - port.startY) < 6)) return;
    if (!port.moved) {
      port.moved = true;
      setPending({ from: port.from, out: port.out });
    }
    const box = canvas.current.getBoundingClientRect();
    const [x, y] = origin(port.from, port.out);
    setCable(`M${x} ${y} L${(event.clientX - box.left) / scale} ${(event.clientY - box.top) / scale}`);
  }
  function cableEnd(event) {
    const port = connecting.current;
    if (!port?.moved) return;
    suppressClick.current = true;
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-loop-input]")?.dataset.loopInput;
    if (target && wires[port.from][port.out].includes(target)) connect(port.from, port.out, target);
  }
  function cableRelease() {
    connecting.current = null;
    setCable(null);
  }
  return <section className="astudio-editor loop-editor" aria-label="Agent loop graph" onKeyDown={(event) => { if (event.key === "Escape") setPending(null); }}>
    <header className="astudio-editor-head"><span><GitBranch size={17} /> Runtime graph</span>
      <div className="loop-zoom" aria-label="Graph zoom"><button className="astudio-quiet" aria-label="Zoom out" disabled={zoom <= .6} onClick={() => setZoom(Math.max(.6, zoom - .1))}><Minus size={15} /></button>
        <output>{Math.round(scale * 100)}%</output><button className="astudio-quiet" aria-label="Zoom in" disabled={zoom >= 1.8} onClick={() => setZoom(Math.min(1.8, zoom + .1))}><Plus size={15} /></button>
        <button className="astudio-quiet" aria-label="Fit graph" onClick={() => { setZoom(1); viewport.current.scrollTo(0, 0); }}><Focus size={15} /></button></div>
      <button className="astudio-primary" disabled={locked || JSON.stringify(draft) === JSON.stringify(saved)} onClick={save}><Save size={15} /> Save loop</button>
    </header>
    <div className="loop-palette" aria-label="Add Loop nodes">{Object.entries(types).map(([id, type]) => {
      const Icon = icons[id];
      return <button key={id} type="button" className="astudio-quiet" disabled={locked || Boolean(nodes[id])} draggable={!locked && !nodes[id]}
        onDragStart={(event) => event.dataTransfer.setData(nodeType, id)} onClick={() => add(id)}><Icon size={15} /> {type.label}</button>;
    })}</div>
    <div className="loop-viewport" ref={viewport} onDragOver={(event) => { if (event.dataTransfer.types.includes(nodeType)) event.preventDefault(); }}
      onDrop={(event) => {
        const id = event.dataTransfer.getData(nodeType);
        if (!id) return;
        event.preventDefault();
        const box = canvas.current.getBoundingClientRect();
        add(id, { x: (event.clientX - box.left) / scale - width / 2, y: (event.clientY - box.top) / scale - 23 });
      }}>
      <div className="loop-extent" style={{ width: sceneWidth * scale, height: sceneHeight * scale }}>
        <div className="loop-canvas" ref={canvas} style={{ width: sceneWidth, height: sceneHeight, transform: `scale(${scale})` }}>
          <svg width={sceneWidth} height={sceneHeight} aria-hidden="true">{draft.edges.map((edge) => <path key={`${edge.from}.${edge.out}`} d={draw(edge)} className={edge.out === "draft" ? "loop-wire loop-wire-draft" : "loop-wire"} />)}{cable && <path d={cable} className="loop-wire loop-wire-preview" />}</svg>
          {draft.nodes.map((node) => {
            const Icon = icons[node.id], compatible = pending && wires[pending.from][pending.out].includes(node.id);
            return <article key={node.id} className={`loop-node ${selected === node.id ? "is-selected" : ""}`} style={{ left: node.x, top: node.y, width, "--loop-node-color": `var(--${colors[node.id]})` }}>
              <button className="loop-node-head" type="button" onClick={() => setSelected(node.id)} onPointerDown={(event) => dragStart(event, node)} onPointerMove={dragMove} onLostPointerCapture={() => { dragging.current = null; }}
                onKeyDown={(event) => { const offset = { ArrowLeft: [-12, 0], ArrowRight: [12, 0], ArrowUp: [0, -12], ArrowDown: [0, 12] }[event.key];
                  if (locked || !event.shiftKey || !offset) return;
                  event.preventDefault(); patch(node.id, { x: clamp(node.x + offset[0]), y: clamp(node.y + offset[1]) }); }}><Icon size={17} /> {types[node.id].label}</button>
              {node.id !== "start" && <button className={`loop-in ${compatible ? "target" : ""}`} type="button" data-loop-input={node.id} aria-label={`Connect to ${types[node.id].label}`} disabled={locked || !compatible}
                onClick={() => connect(pending.from, pending.out, node.id)} />}
              {Object.keys(wires[node.id] || {}).map((out) => <button key={out} className={`loop-out ${route(node.id, out) ? "wired" : ""}`} type="button"
                aria-label={`${types[node.id].label} ${labels[out]} output`} aria-pressed={pending?.from === node.id && pending?.out === out}
                disabled={locked} onPointerDown={(event) => cableStart(event, node.id, out)} onPointerMove={cableMove}
                onPointerUp={cableEnd} onLostPointerCapture={cableRelease} onClick={(event) => {
                  if (event.detail && suppressClick.current) return;
                  setPending(pending?.from === node.id && pending?.out === out ? null : { from: node.id, out });
                  setSelected(node.id);
                }}>{labels[out]}</button>)}
              {!wires[node.id] && <small>{node.id === "stop" ? "End the run" : "Return the answer"}</small>}
            </article>;
          })}
        </div>
      </div>
    </div>
    <div className="loop-node-settings astudio-form">
      {pending && <p role="status">Choose an input for {types[pending.from].label} → {labels[pending.out]}. <button type="button" className="astudio-quiet" onClick={() => setPending(null)} aria-label="Cancel connection"><X size={14} /></button></p>}
      {current && <><div className="loop-settings-title"><h3>{types[current.id].label}</h3>{!required.includes(current.id) && <button type="button" className="astudio-quiet" onClick={remove} disabled={locked}><Trash2 size={15} /> Remove node</button>}</div>
        <p>{types[current.id].description}</p>
        {current.id === "stop" && <label>Return message<textarea rows="2" maxLength={2000} value={current.message ?? "The configured Loop stopped this run."} disabled={locked}
          onChange={(event) => patch(current.id, { message: event.target.value })} /></label>}
        <div className="loop-route-fields">{Object.entries(wires[current.id] || {}).map(([out, targets]) => <label key={out}><span><Cable size={13} /> {labels[out]}</span>
          <select value={route(current.id, out)} disabled={locked} aria-label={`${types[current.id].label} ${labels[out]} target`} onChange={(event) => connect(current.id, out, event.target.value)}>
            <option value="">Disconnected</option>{targets.filter((id) => nodes[id]).map((id) => <option key={id} value={id}>{types[id].label}</option>)}
          </select></label>)}</div></>}
      <small><ArrowDownRight size={13} /> Drag or click an output and connect it to a highlighted input.</small>
    </div>
  </section>;
}

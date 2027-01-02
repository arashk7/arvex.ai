import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Background, BaseEdge, Controls, EdgeLabelRenderer, Handle, Position, ReactFlow, ReactFlowProvider, useReactFlow, useUpdateNodeInternals,
} from "@xyflow/react";
import { Box, Code2, Plus, Radio, RefreshCw, Settings2, Sparkles, Trash2 } from "lucide-react";
import { WorkflowNodeEditor } from "./workflow-node-editor";
import { JsonField, SchemaFields } from "./node-fields";
import { useInitialFit } from "./use-initial-fit";

const DND = "application/x-arvex-workflow-node";
const copy = value => JSON.parse(JSON.stringify(value));
const identifier = prefix => prefix + "-" + crypto.randomUUID().slice(0, 12);
const compatible = (a, b) => Boolean(a && b && (a === b || a === "any" || b === "any"));
const names = ["any", "string", "number", "boolean", "object", "array"];

function ports(node, document, catalog) {
  if (!node) return { inputs: {}, outputs: {} };
  const declared = source => Object.fromEntries(Object.entries(source).map(([name, value]) => [name, value.type]));
  if (node.type === "Start") return { inputs: {}, outputs: declared(document.inputs) };
  if (node.type === "End") return { inputs: declared(document.outputs), outputs: {} };
  return (node.type === "Subworkflow" && node.ports) || catalog[node.type] || { inputs: {}, outputs: {} };
}

function WorkflowNode({ id, data, selected }) {
  const update = useUpdateNodeInternals();
  const portNames = JSON.stringify([Object.keys(data.inputs), Object.keys(data.outputs)]);
  useEffect(() => { update(id); }, [id, portNames, update]);

  const handles = (ports, type, side) => Object.entries(ports).map(([name, kind]) =>
    <div key={name} className={`wf-port wf-port-${type}${data.accepts?.(kind, type) === true ? " wf-compatible" : data.accepts?.(kind, type) === false ? " wf-incompatible" : ""}`}>
      <Handle id={name} type={type} position={side} title={`${name} · ${kind}`} aria-label={`${type === "source" ? "Output" : "Input"} ${name} · ${kind}`}
        className={data.accepts?.(kind, type) === true ? "wf-compatible" : data.accepts?.(kind, type) === false ? "wf-incompatible" : ""} />
      <span>{name}</span><small>{kind}</small>
    </div>);
  return <article className={`wf-node ${selected ? "wf-selected" : ""} ${data.active ? "wf-active" : ""} ${data.invalid ? "wf-invalid" : ""}`}>
    <header><span><Box size={11} /> {data.category}</span><strong>{data.label || data.type}</strong></header>
    <div className="wf-ports">
      <div>{handles(data.inputs, "target", Position.Left)}</div>
      <div>{handles(data.outputs, "source", Position.Right)}</div>
    </div>
  </article>;
}

function roundedPath(points) {
  let path = `M ${points[0].x},${points[0].y}`;
  for (let index = 1; index < points.length - 1; index++) {
    const [before, point, after] = points.slice(index - 1, index + 2);
    const toward = next => {
      const length = Math.hypot(next.x - point.x, next.y - point.y);
      const ratio = length ? Math.min(10 / length, .4) : 0;
      return { x: point.x + (next.x - point.x) * ratio, y: point.y + (next.y - point.y) * ratio };
    };
    const a = toward(before), b = toward(after);
    path += ` L ${a.x},${a.y} Q ${point.x},${point.y} ${b.x},${b.y}`;
  }
  const last = points.at(-1);
  return path + ` L ${last.x},${last.y}`;
}

function route(source, target, points, offset) {
  if (points.length) return [source, ...points, target];
  if (target.x <= source.x + 25) return [source, { x: source.x + 32, y: source.y },
    { x: source.x + 32, y: Math.min(source.y, target.y) - 48 - offset },
    { x: target.x - 32, y: Math.min(source.y, target.y) - 48 - offset }, { x: target.x - 32, y: target.y }, target];
  const middle = (source.x + target.x) / 2 + offset;
  return [source, { x: middle, y: source.y }, { x: middle, y: target.y }, target];
}

function distance(point, a, b) {
  const dx = b.x - a.x, dy = b.y - a.y;
  const length = dx * dx + dy * dy;
  const ratio = length ? Math.max(0, Math.min(1, ((point.x - a.x) * dx + (point.y - a.y) * dy) / length)) : 0;
  return Math.hypot(point.x - a.x - ratio * dx, point.y - a.y - ratio * dy);
}

function WorkflowEdge({ id, sourceX, sourceY, targetX, targetY, markerEnd, selected, data }) {
  const source = { x: sourceX, y: sourceY }, target = { x: targetX, y: targetY };
  const path = route(source, target, data.points, data.offset);
  const labelPoint = path[Math.floor((path.length - 1) / 2)];
  return <>
    <BaseEdge id={id} path={roundedPath(path)} markerEnd={markerEnd} interactionWidth={24}
      className={`wf-edge ${selected ? "wf-selected" : ""} ${data.active ? "wf-active" : ""} ${data.invalid ? "wf-invalid" : ""}`} />
    <EdgeLabelRenderer>
      {data.label && <span className="wf-edge-label" style={{ left: labelPoint.x + 9, top: labelPoint.y - 14 }}>{data.label}</span>}
      {selected && data.points.map((point, index) => <button key={index} type="button" className="wf-waypoint nodrag nopan"
        aria-label={`Move waypoint ${index + 1}`} style={{ left: point.x, top: point.y }}
        onClick={event => event.stopPropagation()} onDoubleClick={event => event.stopPropagation()}
        onPointerDown={event => data.startDrag(event, id, index, point)}
        onKeyDown={event => {
          if (event.key === "Delete" || event.key === "Backspace") { event.stopPropagation(); data.remove(id, index); }
        }} />)}
    </EdgeLabelRenderer>
  </>;
}

const nodeTypes = { workflow: WorkflowNode };
const edgeTypes = { workflow: WorkflowEdge };

function Designer({ api, endpoint, loaded, reload, onEditNode, refreshLibrary, libraryIssues }) {
  const flow = useReactFlow();
  useInitialFit();
  const [saveState, setSaveState] = useState({ document: loaded.document, revision: loaded.revision });
  const [history, setHistory] = useState({ past: [], now: loaded.document, future: [] });
  const [selection, select] = useState({ nodes: [], edge: null });
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [diagnostics, setDiagnostics] = useState(loaded.diagnostics);
  const [saving, setSaving] = useState(false);
  const [portsFrom, setPortsFrom] = useState(null);
  const [previewNodes, setPreviewNodes] = useState({});
  const [previewPoints, setPreviewPoints] = useState(null);
  const waypointDrag = useRef(null);
  useEffect(() => () => waypointDrag.current?.(), []);
  const [panel, setPanel] = useState("inspector");
  const [edgeStart, setEdgeStart] = useState(null);
  const [canvasMenu, setCanvasMenu] = useState(null);
  const inspector = useRef(null);
  const menu = useRef(null);
  const [showRun, setShowRun] = useState(false);
  const [running, setRunning] = useState(false);
  const [events, setEvents] = useState([]);
  const [demo, setDemo] = useState(true);
  const [runInputs, setRunInputs] = useState({});
  const [runResult, setRunResult] = useState(null);
  const [approvals, setApprovals] = useState([]);
  const [presets, setPresets] = useState(loaded.presets || []);
  const [presetId, setPresetId] = useState("");
  const document = history.now;
  const dirty = JSON.stringify(document) !== JSON.stringify(saveState.document);
  const catalog = loaded.catalog;
  const selectedNode = document.nodes.find(node => node.id === selection.nodes.at(-1));
  const selectedEdge = document.edges.find(edge => edge.id === selection.edge);
  const selectedSpec = selectedNode && catalog[selectedNode.type];
  const localNode = selectedSpec?.wnode === "local" ? selectedSpec.name : null;
  const pythonNode = selectedSpec?.wnode || selectedSpec?.plugin;
  const selectedPorts = selectedNode && ports(selectedNode, document, catalog);
  const nodeLabel = id => {
    const node = document.nodes.find(item => item.id === id);
    return node?.label || catalog[node?.type]?.label || node?.type || id;
  };
  const deleteLabel = selectedEdge ? "Delete link" : selection.nodes.length > 1 ? "Delete selected nodes" : "Delete node";
  useEffect(() => { inspector.current.scrollTop = 0; }, [selectedNode?.id, selectedEdge?.id, panel]);
  useEffect(() => {
    if (!canvasMenu) return;
    menu.current?.querySelector("button")?.focus({ preventScroll: true });
    const dismiss = event => { if (!menu.current?.contains(event.target)) setCanvasMenu(null); };
    window.addEventListener("pointerdown", dismiss);
    return () => window.removeEventListener("pointerdown", dismiss);
  }, [canvasMenu]);
  const activeNodes = new Set(events.filter(event => event.type === "node_started").map(event => event.node));
  const activeEdges = new Set(events.filter(event => event.type === "edge_taken").map(event => event.edge));

  const commit = useCallback(change => {
    setHistory(current => {
      const next = copy(current.now);
      change(next);
      if (JSON.stringify(next) === JSON.stringify(current.now)) return current;
      return { past: [...current.past.slice(-59), current.now], now: next, future: [] };
    });
  }, []);
  const undo = useCallback(() => setHistory(current => current.past.length ? {
    past: current.past.slice(0, -1), now: current.past.at(-1), future: [current.now, ...current.future],
  } : current), []);
  const redo = useCallback(() => setHistory(current => current.future.length ? {
    past: [...current.past, current.now], now: current.future[0], future: current.future.slice(1),
  } : current), []);

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api(endpoint("validate"), { method: "POST", data: { document }, signal: controller.signal }).then(
        result => { if (!controller.signal.aborted) setDiagnostics(result.diagnostics); },
        failure => { if (!controller.signal.aborted) setDiagnostics([{ message: failure.message }]); },
      );
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [document, api, endpoint, catalog]);

  function updateNode(node, fields) {
    commit(updated => Object.assign(updated.nodes.find(item => item.id === node.id), fields));
  }
  function updateEdge(edge, fields) {
    commit(updated => Object.assign(updated.edges.find(item => item.id === edge.id), fields));
  }
  function addNode(type, point, preset) {
    const id = identifier("node");
    commit(updated => {
      updated.nodes.push({ type, settings: copy(catalog[type]?.defaults || {}), bindings: {}, assign: {}, ...copy(preset || {}), id });
      updated.layout.nodes[id] = point || { x: 110 + updated.nodes.length * 22, y: 120 + updated.nodes.length * 22 };
    });
    inspectItem({ nodes: [id], edge: null });
  }
  function inspectItem(item) {
    select(item);
    setPanel("inspector");
    setCanvasMenu(null);
  }
  function openCanvasMenu(event, item) {
    event.preventDefault();
    inspectItem(item);
    const { left, top, width, height } = event.currentTarget.closest(".wf-canvas").getBoundingClientRect();
    setCanvasMenu({
      x: Math.max(4, Math.min(event.clientX - left, width - 190)),
      y: Math.max(4, Math.min(event.clientY - top, height - 122)),
      anchor: event.currentTarget,
    });
  }
  function removeSelection() {
    commit(updated => {
      const removed = new Set(selection.nodes);
      const removedEdges = updated.edges.filter(edge => removed.has(edge.from) || removed.has(edge.to) || edge.id === selection.edge);
      updated.nodes = updated.nodes.filter(node => !removed.has(node.id));
      updated.edges = updated.edges.filter(edge => !removedEdges.includes(edge));
      for (const id of removed) delete updated.layout.nodes[id];
      for (const edge of removedEdges) delete updated.layout.edges[edge.id];
    });
    select({ nodes: [], edge: null });
    setCanvasMenu(null);
  }
  function focusProperties() {
    setCanvasMenu(null);
    inspector.current.querySelector(".wf-property-heading")?.focus();
  }
  function duplicate() {
    if (!selectedNode) return;
    const point = document.layout.nodes[selectedNode.id] || { x: 10, y: 10 };
    addNode(selectedNode.type, { x: point.x + 36, y: point.y + 36 }, selectedNode);
  }
  function connectionValid(connection, errorEdge = false) {
    const source = ports(document.nodes.find(node => node.id === connection.source), document, catalog);
    const target = ports(document.nodes.find(node => node.id === connection.target), document, catalog);
    const sourceType = errorEdge && connection.sourceHandle === "error" ? "object" : source.outputs[connection.sourceHandle];
    return compatible(sourceType, target.inputs[connection.targetHandle]);
  }
  function connect(connection, previous) {
    if (!connectionValid(connection, previous?.error)) {
      setError("Connection rejected. Choose compatible output and input ports.");
      return false;
    }
    const fields = { from: connection.source, out: connection.sourceHandle, to: connection.target, in: connection.targetHandle };
    if (previous) updateEdge(previous, fields);
    else {
      const id = identifier("edge");
      commit(updated => { updated.edges.push({ id, ...fields }); });
      inspectItem({ nodes: [], edge: id });
    }
    setError("");
    return true;
  }
  function updatePoints(edge, change) {
    commit(updated => { updated.layout.edges[edge] = change(updated.layout.edges[edge] || []); });
  }
  function addWaypoint(edge, position) {
    const source = document.layout.nodes[edge.from] || { x: 0, y: 0 }, target = document.layout.nodes[edge.to] || { x: 100, y: 100 };
    const start = { x: source.x + 184, y: source.y + 63 }, end = { x: target.x, y: target.y + 63 };
    updatePoints(edge.id, points => {
      if (points.length >= 24) return points;
      const anchors = [start, ...points, end];
      const next = position || { x: (anchors.at(-2).x + end.x) / 2, y: (anchors.at(-2).y + end.y) / 2 + 25 };
      const segments = anchors.slice(1).map((point, index) => distance(next, anchors[index], point));
      const index = segments.indexOf(Math.min(...segments));
      return [...points.slice(0, index), next, ...points.slice(index)];
    });
  }
  function startWaypointDrag(event, id, index, point) {
    if (event.button !== 0 || waypointDrag.current) return;
    event.preventDefault();
    event.stopPropagation();
    const pointer = event.pointerId;
    const origin = flow.screenToFlowPosition({ x: event.clientX, y: event.clientY });
    let next = point;
    function cleanup() {
      window.removeEventListener("pointermove", move, true);
      window.removeEventListener("pointerup", end, true);
      window.removeEventListener("pointercancel", cancel, true);
      waypointDrag.current = null;
    }
    function move(input) {
      if (input.pointerId !== pointer) return;
      input.preventDefault();
      input.stopPropagation();
      const position = flow.screenToFlowPosition({ x: input.clientX, y: input.clientY });
      next = { x: point.x + position.x - origin.x, y: point.y + position.y - origin.y };
      setPreviewPoints({ id, points: (document.layout.edges[id] || []).map((item, i) => i === index ? next : item) });
    }
    function end(input) {
      if (input.pointerId !== pointer) return;
      move(input);
      cleanup();
      setPreviewPoints(null);
      updatePoints(id, points => points.map((item, i) => i === index ? next : item));
    }
    function cancel(input) {
      if (input.pointerId !== pointer) return;
      cleanup();
      setPreviewPoints(null);
    }
    waypointDrag.current = cleanup;
    window.addEventListener("pointermove", move, true);
    window.addEventListener("pointerup", end, true);
    window.addEventListener("pointercancel", cancel, true);
  }
  function reorderLayout() {
    commit(updated => {
      updated.nodes.forEach((node, index) => {
        updated.layout.nodes[node.id] = { x: 40 + (index % 4) * 235, y: 40 + Math.floor(index / 4) * 175 };
      });
    });
    setTimeout(() => flow.fitView({ padding: .18 }), 50);
  }
  async function save() {
    setError(""); setSaving(true);
    try {
      const result = await api(endpoint(), { method: "PUT", data: { document, revision: saveState.revision } });
      setSaveState({ document, revision: result.revision }); setDiagnostics(result.diagnostics);
      setNotice(result.diagnostics.length ? "Draft saved." : "Workflow saved.");
    } catch (failure) { setError(failure.message); }
    finally { setSaving(false); }
  }
  async function loadApprovals() {
    try { setApprovals(await api(endpoint("approvals"))); }
    catch (failure) { setError(failure.message); }
  }
  async function run(resume) {
    if (running) return;
    setRunning(true); setError(""); setRunResult(null);
    if (!resume) setEvents([]);
    try {
      const result = await api(endpoint(resume ? `resume/${resume}` : "run"), {
        method: "POST", data: resume ? {} : { inputs: runInputs, demo },
        onEvent: event => setEvents(current => [...current.slice(-999), event]),
      });
      setRunResult(result.result);
      await loadApprovals();
    } catch (failure) { setError(failure.message); }
    finally { setRunning(false); }
  }
  async function decide(item, approved) {
    try {
      await api(endpoint(`approvals/${item.id}`), { method: "POST", data: { approved } });
      await run(item.run_id);
    } catch (failure) { setError(failure.message); }
  }
  async function persistPreset(node) {
    try {
      const item = await api(endpoint("presets"), { method: "POST", data: { id: presetId, node } });
      setPresets(current => [...current, item]); setPresetId(""); setNotice("Preset saved.");
    } catch (failure) { setError(failure.message); }
  }
  function keys(event) {
    if (event.target.closest("input, textarea, select, [contenteditable]")) return;
    const modifier = event.ctrlKey || event.metaKey;
    if (modifier && event.key.toLowerCase() === "z") {
      event.preventDefault(); event.shiftKey ? redo() : undo();
    } else if (modifier && event.key.toLowerCase() === "y") {
      event.preventDefault(); redo();
    } else if (modifier && event.key.toLowerCase() === "d" && selectedNode) {
      event.preventDefault(); duplicate();
    } else if (event.key === "Delete" && (selectedNode || selectedEdge)) {
      event.preventDefault(); removeSelection();
    }
  }

  const nodes = document.nodes.map((node, index) => {
    const port = ports(node, document, catalog);
    const outputs = node.type === "End" ? port.outputs : { ...port.outputs, error: "object" };
    return { id: node.id, type: "workflow", position: previewNodes[node.id] || document.layout.nodes[node.id] || { x: 70 + index * 190, y: 120 },
      selected: selection.nodes.includes(node.id), data: { ...port, ...node, outputs,
        label: node.label || catalog[node.type]?.label, category: catalog[node.type]?.wnode === "local" ? "Local Python" :
          catalog[node.type]?.wnode === "installed" || catalog[node.type]?.plugin ? "Installed Python" : node.type,
        active: activeNodes.has(node.id),
        invalid: diagnostics.some(item => item.node === node.id), accepts: portsFrom && ((kind, side) => {
          if (side === portsFrom.side) return null;
          return compatible(kind, portsFrom.kind);
        }) } };
  });
  const edges = document.edges.map((edge, index) => ({
    id: edge.id, source: edge.from, target: edge.to, sourceHandle: edge.out, targetHandle: edge.in, type: "workflow",
    markerEnd: { type: "arrowclosed", color: "var(--accent-dark)" }, selected: selection.edge === edge.id,
    data: { points: previewPoints?.id === edge.id ? previewPoints.points : document.layout.edges[edge.id] || [],
      label: edge.label || (edge.error ? "error" : edge.default ? "default" : edge.when ? "condition" : ""),
      offset: document.edges.slice(0, index).filter(item => item.from === edge.from && item.to === edge.to).length * 24,
      active: activeEdges.has(edge.id), invalid: diagnostics.some(item => item.edge === edge.id),
      startDrag: startWaypointDrag,
      remove: (id, index) => updatePoints(id, points => points.filter((_, i) => index !== i)),
    },
  }));
  const items = [...Object.entries(catalog).map(([type, spec]) => ({ id: type, type, label: spec.label,
    group: spec.wnode === "local" ? "Local nodes" : spec.wnode === "installed" || spec.plugin ? "Installed nodes" : "Built-in nodes",
    version: spec.version, editable: spec.wnode === "local" ? spec.name : null })),
    ...presets.filter(item => Object.hasOwn(catalog, item.node.type))
      .map(item => ({ id: "preset:" + item.id, type: item.node.type, label: item.id, group: "Presets", node: item.node }))];
  const visibleItems = items.filter(item => `${item.label} ${item.id}`.toLowerCase().includes(query.toLowerCase()));


  return <div className="wf-editor" onKeyDown={keys}>
    <header className="wf-toolbar">
      <button className="astudio-quiet" onClick={undo} disabled={!history.past.length}>Undo</button>
      <button className="astudio-quiet" onClick={redo} disabled={!history.future.length}>Redo</button>
      <button className="astudio-quiet" onClick={() => flow.fitView({ padding: .18 })}>Fit</button>
      <button className="astudio-quiet" onClick={reorderLayout}>Auto-layout</button>
      <button className="astudio-quiet" onClick={() => setPanel(panel === "settings" ? "inspector" : "settings")}>Workflow settings</button>
      <button className="astudio-quiet" onClick={() => { setShowRun(!showRun); if (!showRun) loadApprovals(); }}>Test workflow</button>
      <span className="wf-status">{dirty ? "Unsaved" : notice || "Saved"}</span>
      <button className="astudio-quiet" onClick={() => { if (!dirty || window.confirm("Reload and discard unsaved changes?")) reload(); }}>Reload</button>
      <button className="astudio-primary" onClick={save} disabled={saving || !dirty}>Save workflow</button>
    </header>
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    <div className="wf-body">
      <aside className="wf-palette" aria-label="Node palette">
        <header className="wf-palette-heading"><h2>Node palette</h2>
          <button type="button" className="icon-button" aria-label="Refresh node library"
            onClick={() => refreshLibrary().catch(failure => setError(failure.message))}><RefreshCw size={14} /></button></header>
        <button type="button" className="astudio-primary wf-new-node" onClick={() => onEditNode("")}><Plus size={14} /> New workflow node</button>
        <input aria-label="Search nodes" type="search" value={query} onChange={event => setQuery(event.target.value)} placeholder="Search nodes" />
        {libraryIssues.map(issue => <p key={issue} className="field-note" role="status">{issue}</p>)}
        {["Local nodes", "Installed nodes", "Built-in nodes", "Presets"].map(group => {
          const entries = visibleItems.filter(item => item.group === group);
          if (!entries.length) return null;
          return <section key={group} className="wf-palette-group" aria-label={group}>
            <h3>{group}</h3>
            {entries.map(item => <div key={item.id} className="wf-palette-row">
              <button className="wf-item" type="button" draggable aria-label={`Add ${item.label}`}
                onDragStart={event => event.dataTransfer.setData(DND, item.id)} onClick={() => addNode(item.type, undefined, item.node)}>
                <strong>{item.label}</strong>{item.version && <small>{item.version}</small>}
              </button>
              {item.editable && <button className="icon-button" type="button" aria-label={`Edit ${item.label} Python`}
                onClick={() => onEditNode(item.editable)}><Code2 size={14} /></button>}
            </div>)}
          </section>;
        })}
      </aside>
      <div className="wf-canvas" aria-label="Workflow canvas">
        <div className="wf-canvas-status" role="status"><Radio size={13} />
          {portsFrom ? `Connect to a highlighted ${portsFrom.side === "source" ? "input" : "output"}` : "Workflow canvas"}
        </div>
        <ReactFlow nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes} fitView fitViewOptions={{ padding: .18 }}
          minZoom={.15} maxZoom={2.2} deleteKeyCode={null} multiSelectionKeyCode={["Shift", "Meta", "Control"]}
          onNodesChange={changes => {
            const moved = changes.filter(item => item.type === "position" && item.position && item.dragging);
            if (moved.length) setPreviewNodes(current => ({ ...current, ...Object.fromEntries(moved.map(item => [item.id, item.position])) }));
            const chosen = changes.filter(item => item.type === "select");
            if (chosen.length) select(current => {
              const ids = new Set(current.nodes);
              for (const item of chosen) item.selected ? ids.add(item.id) : ids.delete(item.id);
              return { nodes: [...ids], edge: ids.size ? null : current.edge };
            });
          }}
          onNodeDragStop={(_, node, group) => {
            setPreviewNodes({});
            commit(updated => { for (const item of group?.length ? group : [node]) updated.layout.nodes[item.id] = item.position; });
          }}
          onNodeClick={(event, node) => {
            if (!event.shiftKey && !event.ctrlKey && !event.metaKey) inspectItem({ nodes: [node.id], edge: null });
            setPanel("inspector");
          }}
          onPaneClick={() => inspectItem({ nodes: [], edge: null })}
          onEdgeClick={(_, edge) => inspectItem({ nodes: [], edge: edge.id })}
          onNodeContextMenu={(event, node) => openCanvasMenu(event, {
            nodes: selection.nodes.includes(node.id) ? [...selection.nodes.filter(id => id !== node.id), node.id] : [node.id],
            edge: null,
          })}
          onEdgeContextMenu={(event, edge) => openCanvasMenu(event, { nodes: [], edge: edge.id })}
          onEdgeDoubleClick={(event, edge) => addWaypoint(document.edges.find(item => item.id === edge.id), flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }))}
          onConnectStart={(_, params) => {
            const record = nodes.find(node => node.id === params.nodeId);
            const port = params.handleType === "source" ? record?.data.outputs : record?.data.inputs;
            setPortsFrom({ side: params.handleType, kind: port?.[params.handleId] });
          }}
          onConnectEnd={() => setPortsFrom(null)}
          onReconnectStart={(_, edge, end) => {
            const side = end === "target" ? "source" : "target";
            const record = nodes.find(node => node.id === edge[side]);
            setPortsFrom({ side, kind: (side === "source" ? record?.data.outputs : record?.data.inputs)?.[edge[side + "Handle"]] });
          }}
          onReconnectEnd={() => setPortsFrom(null)}
          isValidConnection={connection => connectionValid(connection, connection.sourceHandle === "error")}
          onConnect={connection => {
            if (connection.sourceHandle === "error") {
              if (!connectionValid(connection, true)) return;
              const id = identifier("edge");
              commit(updated => { updated.edges.push({ id, from: connection.source, out: "error", to: connection.target, in: connection.targetHandle, error: true }); });
              inspectItem({ nodes: [], edge: id });
            } else connect(connection);
          }}
          onReconnect={(edge, connection) => connect(connection, document.edges.find(item => item.id === edge.id))}
          onDragOver={event => { if (event.dataTransfer.types.includes(DND)) event.preventDefault(); }}
          onDrop={event => {
            const item = items.find(item => item.id === event.dataTransfer.getData(DND));
            if (item) { event.preventDefault(); addNode(item.type, flow.screenToFlowPosition({ x: event.clientX, y: event.clientY }), item.node); }
          }}>
          <Background gap={20} color="var(--line)" /><Controls showInteractive={false} />
        </ReactFlow>
        {canvasMenu && <div ref={menu} className="wf-canvas-menu" role="menu" aria-label="Workflow selection actions"
          style={{ left: canvasMenu.x, top: canvasMenu.y }} onContextMenu={event => event.preventDefault()} onKeyDown={event => {
            if (event.key === "Escape") {
              event.stopPropagation();
              canvasMenu.anchor.focus({ preventScroll: true });
              setCanvasMenu(null);
            } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
              event.preventDefault();
              const items = [...menu.current.querySelectorAll("button")];
              const index = items.indexOf(event.currentTarget.ownerDocument.activeElement);
              items[(index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length].focus();
            } else if (event.key === "Tab") setCanvasMenu(null);
          }}>
          <button role="menuitem" type="button" onClick={focusProperties}><Settings2 size={15} /> Properties</button>
          {localNode && <button role="menuitem" type="button" onClick={() => { setCanvasMenu(null); onEditNode(localNode); }}>
            <Code2 size={15} /> Edit Python source
          </button>}
          <button role="menuitem" type="button" className="wf-delete" onClick={removeSelection}><Trash2 size={15} />{deleteLabel}</button>
        </div>}
      </div>
      <aside ref={inspector} className="wf-inspector" aria-label="Workflow inspector">
        {panel === "settings" ? <>
          <h2>Workflow settings</h2>
          {Object.entries({ steps: [1, 2000, 100], cycle_iterations: [1, 100, 8], seconds: [1, 900, 120] }).map(([key, [min, max, fallback]]) =>
            <label key={key}>{key.replaceAll("_", " ")}<input type="number" min={min} max={max} value={document.limits[key] ?? fallback}
              onChange={event => { const value = Number(event.target.value); if (value >= min && value <= max) commit(next => { next.limits[key] = value; }); }} /></label>)}
          <JsonField label="Workflow inputs" value={document.inputs} onChange={value => {
            if (!value || Array.isArray(value) || typeof value !== "object" || Object.values(value).some(item => !names.includes(item?.type))) throw new Error();
            commit(next => { next.inputs = value; });
          }} />
          <JsonField label="Workflow outputs" value={document.outputs} onChange={value => {
            if (!value || Array.isArray(value) || typeof value !== "object" || Object.values(value).some(item => !names.includes(item?.type))) throw new Error();
            commit(next => { next.outputs = value; });
          }} />
          <label>Preset name<input value={presetId} onChange={event => setPresetId(event.target.value)} /></label>
          <button className="astudio-quiet" disabled={!presetId || dirty} onClick={() => persistPreset(null)}>Save subworkflow preset</button>
        </> : <>
          <div className="wf-property-bar">
            <h2 className="wf-property-heading" tabIndex={-1}>{selectedNode ? "Node properties" : selectedEdge ? "Link properties" : "Inspector"}</h2>
            {(selectedNode || selectedEdge) && <button type="button" className="icon-button wf-delete"
              onClick={removeSelection} title={deleteLabel} aria-label={deleteLabel}><Trash2 size={16} /></button>}
          </div>
          {selectedNode && <div className="wf-selection-summary">
            <strong>{nodeLabel(selectedNode.id)}</strong>
            {selection.nodes.length > 1 && <small>{selection.nodes.length} nodes selected</small>}
            {localNode && <button type="button" className="astudio-quiet" onClick={() => onEditNode(localNode)}><Code2 size={14} /> Edit Python source</button>}
          </div>}
          {selectedEdge && <p className="wf-selection-summary">
            <span>{nodeLabel(selectedEdge.from)} · {selectedEdge.out}</span>
            <span>→ {nodeLabel(selectedEdge.to)} · {selectedEdge.in}</span>
          </p>}
          {!selectedNode && !selectedEdge && <>
            <label>Nodes<select aria-label="Nodes" value="" onChange={event => inspectItem({ nodes: event.target.value ? [event.target.value] : [], edge: null })}>
              <option value="">Choose a node</option>{document.nodes.map(node => <option key={node.id} value={node.id}>{nodeLabel(node.id)} · {node.id}</option>)}
            </select></label>
            <label>Links<select aria-label="Edges" value="" onChange={event => inspectItem({ nodes: [], edge: event.target.value || null })}>
              <option value="">Choose a link</option>{document.edges.map(edge => <option key={edge.id} value={edge.id}>{edge.label || `${nodeLabel(edge.from)} → ${nodeLabel(edge.to)}`} · {edge.id}</option>)}
            </select></label>
            <button className="astudio-quiet" onClick={() => { setEdgeStart(null); setPanel("edge"); }}>New edge</button>
          </>}
          {selectedNode && selectedSpec && <section className="wf-port-properties" aria-label="Node inputs and outputs">
            {[["Inputs", selectedPorts.inputs, "to", "in"], ["Outputs", selectedPorts.outputs, "from", "out"]].map(([label, items, side, port]) =>
              Object.keys(items).length > 0 && <div key={label}><h3>{label}</h3>{Object.entries(items).map(([name, type]) => <div key={name} className="wf-port-property">
                <span>{name} <small>{type}</small></span>
                {document.edges.filter(edge => edge[side] === selectedNode.id && edge[port] === name).map(edge =>
                  <button key={edge.id} className="astudio-quiet" type="button" onClick={() => inspectItem({ nodes: [], edge: edge.id })}>
                    {side === "to" ? `From ${nodeLabel(edge.from)}` : `To ${nodeLabel(edge.to)}`}
                  </button>)}
                {side === "from" && <button className="astudio-quiet" type="button" aria-label={`Connect ${name} output`}
                  onClick={() => { setEdgeStart({ source: selectedNode.id, sourceHandle: name }); setPanel("edge"); }}><Plus size={13} /> Connect</button>}
              </div>)}</div>)}
            {pythonNode && Object.keys(selectedPorts.inputs).length > 0 && <details><summary>Input bindings</summary>
              <JsonField label="Binding expressions" value={selectedNode.bindings || {}} onChange={bindings => {
                if (!bindings || typeof bindings !== "object" || Array.isArray(bindings) || Object.keys(bindings).some(name => !Object.hasOwn(selectedPorts.inputs, name))) throw new Error();
                updateNode(selectedNode, { bindings });
              }} help='Use {"ref":"workflow.value"} to bind a workflow input.' />
            </details>}
          </section>}
          {selectedNode && selectedSpec && (pythonNode ? (
            selectedSpec.settings.required?.length ? <SchemaFields key={selectedNode.id} schema={selectedSpec.settings} requiredOnly
              values={selectedNode.settings || {}} update={settings => updateNode(selectedNode, { settings })} />
              : <p className="field-note">This node has no required settings.</p>
          ) : <>
            <label>Node label<input value={selectedNode.label || ""} onChange={event => updateNode(selectedNode, { label: event.target.value })} /></label>
            <SchemaFields key={selectedNode.id} schema={selectedSpec.settings} values={selectedNode.settings || {}}
              update={settings => updateNode(selectedNode, { settings })} />
            {selectedNode.type === "Subworkflow" && <JsonField label="Subworkflow ports"
              value={selectedNode.ports || { inputs: { value: "any" }, outputs: { value: "any" } }}
              onChange={value => {
                if (!value || !value.inputs || !value.outputs) throw new Error();
                updateNode(selectedNode, { ports: value });
              }} />}
            <JsonField label="Input bindings" value={selectedNode.bindings || {}} onChange={bindings => updateNode(selectedNode, { bindings })}
              help='Use {"ref":"state.key"} to map data into a port.' />
            <JsonField label="State assignments" value={selectedNode.assign || {}} onChange={assign => updateNode(selectedNode, { assign })}
              help='Use {"ref":"output.value"} to copy an output into state.' />
            <button className="astudio-quiet" onClick={duplicate}>Duplicate</button>
            <label>Preset name<input value={presetId} onChange={event => setPresetId(event.target.value)} /></label>
            <button className="astudio-quiet" disabled={!presetId} onClick={() => persistPreset(selectedNode)}>Save node preset</button>
          </>)}
          {selectedEdge && <>
            <label>Edge label<input value={selectedEdge.label || ""} onChange={event => updateEdge(selectedEdge, { label: event.target.value })} /></label>
            <label>Route<select value={selectedEdge.error ? "error" : selectedEdge.default ? "default" : selectedEdge.when === undefined ? "direct" : "condition"}
              onChange={event => {
                const route = event.target.value;
                commit(next => {
                  const edge = next.edges.find(item => item.id === selectedEdge.id);
                  delete edge.error; delete edge.default; delete edge.when;
                  if (route === "error") { edge.error = true; edge.out = "error"; }
                  else {
                    if (edge.out === "error") edge.out = Object.keys(ports(document.nodes.find(node => node.id === edge.from), document, catalog).outputs)[0] || "value";
                    if (route === "default") edge.default = true;
                    if (route === "condition") edge.when = true;
                  }
                });
              }}>
              <option value="direct">Direct</option><option value="condition">Conditional</option><option value="default">Default</option><option value="error">Error</option>
            </select></label>
            {selectedEdge.when !== undefined && <JsonField label="Edge condition" value={selectedEdge.when} onChange={when => updateEdge(selectedEdge, { when })} />}
            <EdgeForm key={selectedEdge.id} edge={selectedEdge} document={document} catalog={catalog} onConnect={connect} />
            <div className="wf-actions">
              <button className="astudio-quiet" onClick={() => addWaypoint(selectedEdge)}>Add waypoint</button>
              <button className="astudio-quiet" onClick={() => updatePoints(selectedEdge.id, () => [])}>Reset route</button>
            </div>
            {(document.layout.edges[selectedEdge.id] || []).map((point, index) => <div key={index} className="wf-point-row">
              {["x", "y"].map(axis => <label key={axis}>Waypoint {index + 1} {axis.toUpperCase()}<input type="number" value={Math.round(point[axis] * 100) / 100}
                onChange={event => { const value = Number(event.target.value); updatePoints(selectedEdge.id, points => points.map((item, i) => i === index ? { ...item, [axis]: value } : item)); }} /></label>)}
              <button className="astudio-quiet" onClick={() => updatePoints(selectedEdge.id, points => points.filter((_, i) => index !== i))}>Remove waypoint {index + 1}</button>
            </div>)}
          </>}
        </>}
        {panel === "edge" && <EdgeForm key={JSON.stringify(edgeStart)} initial={edgeStart} document={document} catalog={catalog}
          onConnect={connection => { if (connect(connection)) setPanel("inspector"); }} />}
        <section className="wf-diagnostics" aria-label="Workflow diagnostics"><h3>Validation</h3>
          {!diagnostics.length && <p>Workflow is valid.</p>}
          {diagnostics.map((issue, index) => <button key={index} className="wf-item" onClick={() => inspectItem({ nodes: issue.node ? [issue.node] : [], edge: issue.edge })}>
            {issue.node || issue.edge ? `${issue.node || issue.edge}: ` : ""}{issue.message}
          </button>)}
        </section>
      </aside>
    </div>
    {showRun && <section className="wf-run" aria-label="Workflow test run">
      <header className="wf-actions"><strong>Workflow test run</strong>
        <label className="wf-check"><input type="checkbox" checked={demo} onChange={event => setDemo(event.target.checked)} /> Offline demo</label>
        <button className="astudio-primary" disabled={dirty || diagnostics.length > 0 || running} onClick={() => run(null)}>{running ? "Running…" : "Run saved workflow"}</button>
        <button className="astudio-quiet" onClick={loadApprovals}>Refresh approvals</button>
      </header>
      <JsonField label="Run inputs" value={runInputs} onChange={value => {
        if (!value || Array.isArray(value) || typeof value !== "object") throw new Error();
        setRunInputs(value);
      }} help={`Expected inputs · ${Object.keys(document.inputs).join(", ")}`} />
      {approvals.map(item => <div key={item.id} className="wf-actions"><span>{item.prompt}</span>
        {item.status === "pending" ? <>
          <button className="astudio-primary" disabled={running} onClick={() => decide(item, true)}>Approve and resume</button>
          <button className="astudio-quiet" disabled={running} onClick={() => decide(item, false)}>Deny and resume</button>
        </> : <button className="astudio-quiet" disabled={running} onClick={() => run(item.run_id)}>Resume {item.run_id.slice(0, 8)}</button>}
      </div>)}
      {runResult && <pre role="status">{JSON.stringify(runResult, null, 2)}</pre>}
      <div className="wf-events" role="log" aria-label="Workflow execution events">{events.map((event, index) =>
        <pre key={index}>{JSON.stringify(event)}</pre>)}</div>
    </section>}
  </div>;
}

function EdgeForm({ edge, initial, document, catalog, onConnect }) {
  const [draft, setDraft] = useState(initial || {});
  useEffect(() => setDraft(edge ? { source: edge.from, target: edge.to, sourceHandle: edge.out, targetHandle: edge.in } : initial || {}),
    [edge?.from, edge?.to, edge?.out, edge?.in, initial]);
  const source = ports(document.nodes.find(node => node.id === draft.source), document, catalog);
  const target = ports(document.nodes.find(node => node.id === draft.target), document, catalog);
  const outputs = Object.keys(edge?.error ? { error: "object" } : source.outputs);
  return <form className="wf-reconnect" onSubmit={event => { event.preventDefault(); onConnect(draft, edge); }}>
    {["source", "target"].map(side => <label key={side}>{side === "source" ? "Source node" : "Target node"}
      <select aria-label={side === "source" ? "Source node" : "Target node"} required value={draft[side] || ""} onChange={event => setDraft(current => ({ ...current, [side]: event.target.value, [side + "Handle"]: "" }))}>
        <option value="">Choose</option>{document.nodes.map(node => <option key={node.id} value={node.id}>{node.label || catalog[node.type]?.label || node.id}</option>)}
      </select>
    </label>)}
    {[["sourceHandle", outputs, "Output port"], ["targetHandle", Object.keys(target.inputs), "Input port"]].map(([key, values, label]) =>
      <label key={key}>{label}<select aria-label={label} required value={draft[key] || ""} onChange={event => setDraft(current => ({ ...current, [key]: event.target.value }))}>
        <option value="">Choose</option>{values.map(name => <option key={name}>{name}</option>)}
      </select></label>)}
    <button className="astudio-quiet">{edge ? "Reconnect edge" : "Connect edge"}</button>
  </form>;
}

export function WorkflowEditor({ name, api }) {
  const [loaded, setLoaded] = useState(null);
  const [error, setError] = useState("");
  const [serial, setSerial] = useState(0);
  const [nodeEditor, setNodeEditor] = useState(null);
  const [libraryIssues, setLibraryIssues] = useState([]);

  const endpoint = useCallback((suffix = "") => `/v1/agents/${encodeURIComponent(name)}/workflow${suffix ? "/" + suffix : ""}`, [name]);
  useEffect(() => {
    const controller = new AbortController();
    setLoaded(null); setError("");
    api(endpoint(), { signal: controller.signal }).then(setLoaded, failure => {
      if (!controller.signal.aborted) setError(failure.message);
    });
    return () => controller.abort();
  }, [api, endpoint, serial]);
  async function refreshLibrary() {
    const result = await api(endpoint("wnodes"));
    setLoaded(current => current && ({ ...current, catalog: result.catalog }));
    setLibraryIssues(result.diagnostics);
  }
  function nodeDeleted(id) {
    setNodeEditor(null);
    setLoaded(current => {
      if (!current) return current;
      const catalog = { ...current.catalog };
      delete catalog[`wnode:local:${id}`];
      return { ...current, catalog };
    });
    refreshLibrary().catch(failure => setError(failure.message));
  }
  async function make(template) {
    try { setLoaded(await api(endpoint("template"), { method: "POST", data: { template } })); }
    catch (failure) { setError(failure.message); }
  }
  return <section className="wf-page">
    {error && <p className="astudio-alert" role="alert">{error}</p>}
    {!loaded && !error && <p role="status">Loading workflow…</p>}
    {loaded && !loaded.document && <div className="wf-empty"><h2><Sparkles size={17} /> Start with a workflow template</h2>
      <button className="astudio-primary" onClick={() => make("agent")}>Agent template</button>
      <button className="astudio-quiet" onClick={() => make("model-tool")}>Model and tool template</button>
      <button className="astudio-quiet" onClick={() => setNodeEditor("")}>New workflow node</button>
      {Object.values(loaded.catalog).filter(spec => spec.wnode === "local").map(spec =>
        <button key={spec.name} type="button" className="astudio-quiet" onClick={() => setNodeEditor(spec.name)}><Code2 size={14} /> Edit {spec.label}</button>)}
    </div>}
    {loaded?.document && <ReactFlowProvider key={serial}>
      <Designer api={api} endpoint={endpoint} loaded={loaded} reload={() => setSerial(value => value + 1)}
        onEditNode={setNodeEditor}
        refreshLibrary={refreshLibrary} libraryIssues={libraryIssues} />
    </ReactFlowProvider>}
    {nodeEditor !== null && <WorkflowNodeEditor key={nodeEditor} name={nodeEditor} api={api} endpoint={endpoint}
      onClose={() => setNodeEditor(null)} onChanged={refreshLibrary} onDeleted={nodeDeleted} />}
  </section>;
}

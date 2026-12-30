import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Activity, ArrowUpRight, Command, Focus, FolderOpen, GitBranch, Laptop, Link2, Maximize2, MessageSquare, Minus, MoreHorizontal, Plus, Search, Settings2, Sparkles, Trash2, X, ZoomIn, ZoomOut } from "lucide-react";
import { Status, TokenCount, workerUsage } from "./workflow";
import { agentPlacementType } from "./project-agents";

const isActive = (task) => ["queued", "running"].includes(task.status);
const clamp = (value, min, max) => Math.min(Math.max(value, min), Math.max(min, max));
const agentSize = { width: 212, height: 84 };
const workerSize = { width: 132, height: 68 };
const origin = { x: 0, y: 0 };
const agentActions = [["chat", "Chat", MessageSquare], ["properties", "Properties", Settings2], ["profiler", "Profiler", Activity], ["studio", "Open Agent Studio", GitBranch]];
const skillColors = ["#f3a83b", "#37c79a", "#55a9f5", "#b28afb", "#ef77ad", "#39c6d6", "#f2806b", "#97bd52"];

function SkillLights({ skills, onSelect }) {
  if (!skills.length) return null;
  return <div className="agent-skill-lights" role="group" aria-label="Enabled skills">
    {skills.map((skill, index) =>
      <button key={skill.id} type="button" className="agent-skill-light" style={{ "--skill-light": skillColors[index % skillColors.length] }}
        onClick={onSelect} aria-label={`Skill: ${skill.name}`}>
        <span className="skill-light-diode" aria-hidden="true" /><span className="skill-light-label" aria-hidden="true">{skill.name}</span>
      </button>)}
  </div>;
}

function curvedLink(from, to) {
  const middleX = (from.x + to.x) / 2;
  return `M${from.x} ${from.y} C${middleX} ${from.y} ${middleX} ${to.y} ${to.x} ${to.y}`;
}

function ContextMenu({ menu, onClose, onSelect, onSelectLinkedAgent, onSelectChild, onDeleteChild, onCreate, onCreateProject, onDeleteNode, onEditProject, canCreateProject, onSettings, onFit }) {
  const ref = useRef(null);
  const [position, setPosition] = useState({ left: menu.x, top: menu.y });
  const actions = menu.linkedAgent ? agentActions : menu.child ? [["activity", "Activity & messages", Activity], ["delete", "Delete subagent", Trash2]] : menu.agent ? [...agentActions, ["delete-node", "Delete agent", Trash2]] :
    menu.projectEntry ? [["edit-project", "Project Editor", Settings2], ["delete-node", "Delete project", Trash2]] :
    menu.projectNode ? [["create", "New agent here", Plus], ["edit-project", "Project Editor", Settings2], ["delete-node", "Delete project", Trash2]] :
    [["create", "New agent here", Plus], ...(canCreateProject ? [["new-project", "New project", Plus]] : []), ["general", "Project settings", Settings2], ["fit", "Fit constellation", Focus]];
  useLayoutEffect(() => {
    const box = ref.current.getBoundingClientRect();
    setPosition({ left: clamp(menu.x, 10, innerWidth - box.width - 10), top: clamp(menu.y, 10, innerHeight - box.height - 10) });
    ref.current.querySelector('[role="menuitem"]')?.focus();
  }, [menu]);
  useEffect(() => {
    const dismiss = (event) => { if (!ref.current?.contains(event.target)) onClose(); };
    document.addEventListener("pointerdown", dismiss);
    window.addEventListener("blur", onClose);
    return () => { document.removeEventListener("pointerdown", dismiss); window.removeEventListener("blur", onClose); };
  }, [onClose]);
  function choose(action) {
    onClose();
    if (action === "create") onCreate(menu.point);
    else if (action === "general") onSettings();
    else if (action === "fit") onFit();
    else if (action === "new-project") onCreateProject();
    else if (action === "edit-project") onEditProject(menu.projectEntry);
    else if (action === "delete-node") onDeleteNode(menu.agent, menu.projectEntry);
    else if (action === "delete") onDeleteChild(menu.agent, menu.child);
    else if (menu.child) onSelectChild(menu.agent, menu.child);
    else if (menu.linkedAgent) onSelectLinkedAgent(menu.linkedAgent, action);
    else onSelect(menu.agent, action);
  }
  return <div ref={ref} className="constellation-menu" style={position} role="menu" aria-label={`${menu.child?.name || menu.agent || "Project"} actions`} onContextMenu={(event) => event.preventDefault()} onKeyDown={(event) => {
    const items = [...ref.current.querySelectorAll('[role="menuitem"]')]; const index = items.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); onClose(); menu.anchor?.focus(); }
    else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) { event.preventDefault(); items[event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus(); }
    else if (event.key === "Tab") onClose();
  }}><div className="constellation-menu-title"><span>{menu.child ? "SUBAGENT" : menu.agent ? "AGENT" : "PROJECT"}</span><strong>{menu.child?.name || menu.agent || menu.project}</strong></div>
    {actions.map(([action, label, Icon]) => <button key={action} role="menuitem" onClick={() => choose(action)}><Icon size={16} />{label}<ArrowUpRight size={12} /></button>)}
  </div>;
}

function layoutGraph(agents, states, clients, placements, projects, hasProject, hubPosition, linkedAgents) {
  const placed = [{ x: -160, y: -115, width: 320, height: 265 }];
  if (hubPosition) placed.push({ x: hubPosition.x - 112, y: hubPosition.y - 112, width: 224, height: 224 });
  const projectNodes = projects.map((entry, index) => {
    const row = Math.floor(index / 3), start = row * 3;
    const count = Math.min(3, projects.length - start);
    const x = entry.position?.x ?? (index - start - (count - 1) / 2) * 235;
    const y = entry.position?.y ?? row * 220 + (hasProject ? 235 : 0);
    placed.push({ x: x - 112, y: y - 112, width: 224, height: 224 });
    return { ...entry, x, y };
  });
  const overlaps = (box) => placed.some((other) => box.x < other.x + other.width && box.x + box.width > other.x && box.y < other.y + other.height && box.y + box.height > other.y);
  const bounds = (x, y, { width, height }, margin) => ({
    x: x - margin, y: y - margin, width: width + margin * 2, height: height + margin * 2,
  });
  const families = agents.map((name, index) => {
    const state = states.find((item) => item.agent === name);
    const skills = state?.skills || [];
    const size = { ...agentSize, height: agentSize.height + (skills.length ? 7 + Math.ceil(skills.length / 8) * 20 : 0) };
    const angle = agents.length === 1 ? -Math.PI * .83 : -Math.PI * .85 + index * Math.PI * 2 / Math.max(agents.length, 2);
    let distance = 355 + Math.floor(index / 8) * 130;
    let x, y, box;
    const custom = placements[name] || state?.placement;
    do {
      x = Math.cos(angle) * distance - agentSize.width / 2;
      y = Math.sin(angle) * distance * .73 - agentSize.height / 2;
      box = bounds(x, y, size, 25);
      distance += 55;
    } while (overlaps(box) && distance < 5000);
    if (custom && Number.isFinite(custom.x) && Number.isFinite(custom.y)) { x = custom.x; y = custom.y; }
    placed.push(bounds(x, y, size, 25));
    return { name, state, skills, working: ["running", "delegating"].includes(state?.status), x, y, angle,
      center: { x: x + agentSize.width / 2, y: y + agentSize.height / 2 } };
  });
  const portable = linkedAgents.map((agent, index) => {
    const parents = projectNodes.filter(entry => agent.projects.includes(entry.id));
    const parent = parents.find(entry => entry.id === agent.project);
    const anchor = parent || origin;
    const angle = -Math.PI / 3 + index * 2.4;
    let distance = 220, x, y, box;
    do {
      x = anchor.x + Math.cos(angle) * distance - agentSize.width / 2;
      y = anchor.y + Math.sin(angle) * distance - agentSize.height / 2;
      box = bounds(x, y, agentSize, 20);
      distance += 55;
    } while (overlaps(box) && distance < 5000);
    const position = placements[agent.id] || agent.position;
    if (position) {
      ({ x, y } = position);
      box = bounds(x, y, agentSize, 20);
    }
    placed.push(box);
    return { ...agent, parent, parents, x, y, positioned: Boolean(position) };
  });
  const peers = clients.map((client, index) => {
    const angle = -.26 + index * 2.4;
    let distance = 240, x, y, box;
    do {
      x = Math.cos(angle) * distance;
      y = Math.sin(angle) * distance * .84;
      box = { x: x - 68, y: y - 68, width: 136, height: 136 };
      distance += 66;
    } while (overlaps(box) && distance < 5000);
    placed.push(box);
    return { ...client, x, y };
  });
  for (const family of families) {
    const directions = [0, -.62, .62, -1.24, 1.24];
    family.children = (family.state?.subagents || []).map((worker, index) => {
      const direction = family.angle + directions[index % directions.length];
      let distance = 175 + Math.floor(index / directions.length) * 120;
      let center, x, y, box;
      do {
        center = { x: family.center.x + Math.cos(direction) * distance,
                   y: family.center.y + Math.sin(direction) * distance };
        x = center.x - workerSize.width / 2;
        y = center.y - workerSize.height / 2;
        box = bounds(x, y, workerSize, 12);
        distance += 36;
      } while (overlaps(box) && distance < 5000);
      placed.push(box);
      return { ...worker, x, y, center };
    });
  }
  return { families, peers, placed, projectNodes, portable };
}

export function Constellation({ treeOpen, onToggleTree, agents, states, clients, usage, project, projectName, hasProject, projects, hubPosition, canCreateProject, onEditProject, ready, selectedAgent, placementRequest, onSelect, onSelectChild, onSelectClient, onDeleteChild, onCreate, onCreateProject, onDeleteNode, onSettings, workflowAgent, studioOpen, onDropAgent, onMoveAgent, onMoveProject, linkedAgents, nativeLinks, onConnectNative, selectedLinkedAgent, onSelectLinkedAgent, onMoveLinkedAgent, onConnectLinkedAgent, renderProfile, children }) {
  const ref = useRef(null), gesture = useRef(null), suppressClick = useRef(false), fitted = useRef(false);
  const [size, setSize] = useState({ width: 1200, height: 800 });
  const [camera, setCamera] = useState({ x: 600, y: 400, scale: 1 });
  const [placements, setPlacements] = useState({});
  const [projectDraft, setProjectDraft] = useState(null);
  const [projectMoves, setProjectMoves] = useState({});
  const [menu, setMenu] = useState(null), [query, setQuery] = useState("");
  const [connection, setConnection] = useState(null);
  const connector = useRef(null);
  const [chooseProject, setChooseProject] = useState("");
  const [zooming, setZooming] = useState(false);
  const previousWorkflow = useRef("");
  const { families, peers, placed, projectNodes, portable } = useMemo(() => layoutGraph(agents, states, clients, placements, projects, hasProject, hubPosition, linkedAgents), [agents, states, clients, placements, projects, hasProject, hubPosition, linkedAgents]);
  const projectPointAt = (id, fallback) => (projectDraft?.id === id ? projectDraft.point : projectMoves[id]) || fallback;
  const portablePoint = ({ x, y, parent, positioned }) => {
    if (!parent || positioned) return { x, y };
    const point = projectPointAt(parent.id, parent);
    return { x: x + point.x - parent.x, y: y + point.y - parent.y };
  };
  const port = (agent) => {
    const point = portablePoint(agent);
    return { x: point.x + agentSize.width, y: point.y + agentSize.height / 2 };
  };
  const connectionAgent = connection && (connection.native ? families.find(agent => agent.name === connection.id) : portable.find(agent => agent.id === connection.id));
  const hub = projectPointAt("", hubPosition || origin);
  useEffect(() => {
    setProjectMoves(current => {
      const entries = Object.entries(current);
      const remaining = entries.filter(([id, point]) => {
        const saved = id ? projects.find(entry => entry.id === id)?.position : hubPosition;
        return saved?.x !== point.x || saved?.y !== point.y;
      });
      return remaining.length === entries.length ? current : Object.fromEntries(remaining);
    });
  }, [projects, hubPosition]);
  const workflowFamily = families.find((family) => family.name === workflowAgent);
  const workflowScale = clamp(size.width / agentSize.width * .8, 2, 6);
  const view = workflowFamily ? {
    x: size.width / 2 - workflowFamily.center.x * workflowScale,
    y: size.height / 2 - workflowFamily.center.y * workflowScale,
    scale: workflowScale,
  } : camera;
  const empty = ready && !hasProject && !projects.length && !agents.length && !linkedAgents.length && !clients.length;
  const workers = states.flatMap((state) => state.subagents || []);
  const busy = clients.some((client) => client.status === "running") || families.some((family) => family.working || family.children.some(isActive));
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setSize({ width: entry.contentRect.width, height: entry.contentRect.height }));
    observer.observe(ref.current); return () => observer.disconnect();
  }, []);
  const fit = React.useCallback(() => {
    const left = Math.min(...placed.map((box) => box.x));
    const right = Math.max(...placed.map((box) => box.x + box.width));
    const top = Math.min(...placed.map((box) => box.y));
    const bottom = Math.max(...placed.map((box) => box.y + box.height));
    const scale = clamp(Math.min((size.width - 64) / (right - left), (size.height - 210) / (bottom - top)), .25, 1.15);
    setCamera({ x: size.width / 2 - (left + right) / 2 * scale, y: (size.height + 30) / 2 - (top + bottom) / 2 * scale, scale });
    setMenu(null);
  }, [placed, size]);
  useEffect(() => { if (!fitted.current && size.width && (hasProject || agents.length || clients.length || projects.length || linkedAgents.length)) { fitted.current = true; fit(); } }, [hasProject, agents.length, clients.length, projects.length, linkedAgents.length, size, fit]);
  const previousSize = useRef(size);
  useEffect(() => { const previous = previousSize.current; setCamera((current) => ({ ...current, x: current.x + (size.width - previous.width) / 2, y: current.y + (size.height - previous.height) / 2 })); previousSize.current = size; }, [size]);
  useEffect(() => { if (placementRequest) { setPlacements((current) => ({ ...current, [placementRequest.name]: placementRequest.point })); } }, [placementRequest]);
  useEffect(() => {
    setPlacements(current => {
      const saved = linkedAgents.filter(({ id, position }) => current[id]?.x === position?.x && current[id]?.y === position?.y && current[id]);
      if (!saved.length) return current;
      const next = { ...current };
      for (const { id } of saved) delete next[id];
      return next;
    });
  }, [linkedAgents]);
  useLayoutEffect(() => {
    const previous = previousWorkflow.current;
    previousWorkflow.current = workflowAgent;
    if (!workflowAgent && !previous) return;
    setZooming(true);
    if (!workflowAgent) {
      const index = agents.indexOf(previous);
      const action = ref.current.querySelector(`[data-agent-index="${index}"] .graph-node-menu`);
      (action || ref.current).focus({ preventScroll: true });
    }
    const timer = setTimeout(() => setZooming(false), 290);
    return () => clearTimeout(timer);
  }, [workflowAgent]);
  function zoom(factor, point = { x: size.width / 2, y: size.height / 2 }) {
    setCamera((current) => { const scale = clamp(current.scale * factor, .2, 2); return { scale, x: point.x - (point.x - current.x) * scale / current.scale, y: point.y - (point.y - current.y) * scale / current.scale }; });
    setMenu(null);
  }
  useEffect(() => {
    const element = ref.current;
    const wheel = (event) => { if (studioOpen || event.target.closest(".graph-search, .constellation-menu, .canvas-controls")) return; event.preventDefault(); const box = element.getBoundingClientRect(); zoom(Math.exp(-clamp(event.deltaY, -100, 100) * .004), { x: event.clientX - box.left, y: event.clientY - box.top }); };
    element.addEventListener("wheel", wheel, { passive: false }); return () => element.removeEventListener("wheel", wheel);
  }, [size, studioOpen]);
  function worldPoint(event) { const box = ref.current.getBoundingClientRect(); return { x: (event.clientX - box.left - camera.x) / camera.scale, y: (event.clientY - box.top - camera.y) / camera.scale }; }
  function openMenu(event, agent, child, anchor, projectNode = false, projectEntry = null, linkedAgent = null) {
    event.preventDefault(); event.stopPropagation();
    const keyboard = event.type === "keydown" || !Number.isFinite(event.clientX) || event.detail === 0 && !event.clientX;
    const box = (anchor || event.currentTarget).getBoundingClientRect();
    const point = worldPoint(keyboard ? { clientX: box.left + box.width / 2, clientY: box.top + box.height / 2 } : event);
    setMenu({ agent, child, linkedAgent, projectNode, projectEntry, project: projectEntry?.name || projectName, x: keyboard ? box.left : event.clientX, y: keyboard ? box.bottom + 5 : event.clientY, anchor: anchor || event.currentTarget, point });
  }
  function start(event, family, projectNode) {
    if (studioOpen || gesture.current || event.button !== 0 || !family && !projectNode && event.target.closest("button, input, .graph-search")) return;
    event.stopPropagation(); setMenu(null); suppressClick.current = false;
    event.currentTarget.setPointerCapture(event.pointerId);
    gesture.current = { pointer: event.pointerId, startX: event.clientX, startY: event.clientY, camera, family, projectNode, moved: false };
  }
  function projectPoint(drag, event) {
    return {
      x: clamp(drag.projectNode.x + (event.clientX - drag.startX) / drag.camera.scale, -20000, 20000),
      y: clamp(drag.projectNode.y + (event.clientY - drag.startY) / drag.camera.scale, -20000, 20000),
    };
  }
  function move(event) {
    const drag = gesture.current; if (!drag || drag.pointer !== event.pointerId) return;
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (Math.hypot(dx, dy) < 5 && !drag.moved) return;
    drag.moved = true;
    if (drag.projectNode) setProjectDraft({ id: drag.projectNode.id, point: projectPoint(drag, event) });
    else if (drag.family) setPlacements((current) => ({ ...current, [drag.family.id || drag.family.name]: { x: clamp(drag.family.x + dx / drag.camera.scale, -20000, 20000), y: clamp(drag.family.y + dy / drag.camera.scale, -20000, 20000) } }));
    else setCamera({ ...drag.camera, x: drag.camera.x + dx, y: drag.camera.y + dy });
  }
  function stop(event) {
    const current = gesture.current;
    if (current?.pointer !== event.pointerId) return;
    suppressClick.current = Boolean((current.family || current.projectNode) && current.moved);
    gesture.current = null;
    if (current.projectNode && current.moved) {
      setProjectDraft(null);
      if (event.type !== "pointerup") return;
      const { id } = current.projectNode;
      const point = projectPoint(current, event);
      setProjectMoves(positions => ({ ...positions, [id]: point }));
      onMoveProject(id, point).catch(() => {
        setProjectMoves(positions => {
          if (positions[id] !== point) return positions;
          const restored = { ...positions };
          delete restored[id];
          return restored;
        });
      });
    }
    if (current.family && current.moved) {
      const { id, name, x, y } = current.family;
      const point = { x: clamp(x + (event.clientX - current.startX) / current.camera.scale, -20000, 20000),
                      y: clamp(y + (event.clientY - current.startY) / current.camera.scale, -20000, 20000) };
      const restore = () => setPlacements(positions => {
        const next = { ...positions };
        delete next[id || name];
        return next;
      });
      if (event.type !== "pointerup") restore();
      else if (id) onMoveLinkedAgent(id, point).catch(restore);
      else onMoveAgent?.(name, point);
    }
  }
  function startConnection(event, agent) {
    if (event.button !== 0 || studioOpen) return;
    event.stopPropagation();
    suppressClick.current = false;
    setMenu(null);
    connector.current = { native: !agent.id, id: agent.id || agent.name, pointer: event.pointerId, x: event.clientX, y: event.clientY };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function updateConnection(event) {
    const drag = connector.current;
    if (drag?.pointer !== event.pointerId) return;
    if (!drag.moved && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return;
    drag.moved = true;
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-project-connect-target]");
    setConnection({ native: drag.native, id: drag.id, point: worldPoint(event), target: target?.dataset.projectConnectTarget });
  }
  function finishConnection(event, agent) {
    const drag = connector.current;
    if (drag?.pointer !== event.pointerId) return;
    connector.current = null;
    setConnection(null);
    suppressClick.current = Boolean(drag.moved);
    if (event.type !== "pointerup" || !drag.moved) return;
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest("[data-project-connect-target]");
    if (target) {
      if (drag.native) { onConnectNative(agent.name, target.dataset.projectConnectTarget); return; }
      const { x, y } = portablePoint(agent);
      onConnectLinkedAgent(agent.id, target.dataset.projectConnectTarget,
        { x: clamp(x, -20000, 20000), y: clamp(y, -20000, 20000) }).catch(() => {});
    }
  }
  function activateNode(event, action) {
    if (suppressClick.current && event.detail !== 0) {
      suppressClick.current = false;
      return;
    }
    action();
  }
  function focusFamily(family) { setCamera({ scale: 1, x: size.width / 2 - family.center.x, y: size.height / 2 - family.center.y }); setQuery(""); ref.current.querySelector(`[data-agent-index="${agents.indexOf(family.name)}"] .graph-agent-button`)?.focus(); }
  function keyboardMenu(event, agent, child) { if (event.key === "ContextMenu" || event.key === "F10" && event.shiftKey) openMenu(event, agent, child); }
  const searchResults = families.filter((family) => family.name.toLowerCase().includes(query.trim().toLowerCase()) || family.children.some((child) => child.name.toLowerCase().includes(query.trim().toLowerCase())));
  return <section ref={ref} className={`constellation-canvas ${busy ? "has-live-work" : ""} ${zooming ? "camera-transition" : ""}`} aria-label="Live agent constellation" tabIndex={studioOpen ? -1 : 0}
    onDragOver={(event) => { if (!studioOpen && event.dataTransfer.types.includes(agentPlacementType)) event.preventDefault(); }}
    onDrop={(event) => { const source = event.dataTransfer.getData(agentPlacementType); if (source && !studioOpen) { event.preventDefault(); onDropAgent?.(source, worldPoint(event), event.target.closest("[data-workspace-project]")?.dataset.workspaceProject); } }}
    onPointerDown={studioOpen ? undefined : (event) => start(event)} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={stop}
    onContextMenu={studioOpen ? undefined : (event) => openMenu(event)} onKeyDown={(event) => {
      if (studioOpen || event.target !== event.currentTarget) return;
      if (event.key === "Home") { event.preventDefault(); fit(); }
      if (event.key === "+" || event.key === "=") zoom(1.2);
      if (event.key === "-") zoom(1 / 1.2);
      if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); setCamera((current) => ({ ...current, x: current.x + (event.key === "ArrowLeft" ? 60 : event.key === "ArrowRight" ? -60 : 0), y: current.y + (event.key === "ArrowUp" ? 60 : event.key === "ArrowDown" ? -60 : 0) })); }
    }}>
    <div className="constellation-view" inert={studioOpen ? "" : undefined}>
    <div className="canvas-aura" aria-hidden="true" /><div className="canvas-grid" style={{ backgroundSize: `${30 * view.scale}px ${30 * view.scale}px`, backgroundPosition: `${view.x}px ${view.y}px` }} aria-hidden="true" />
    <div className="constellation-world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}>
      <svg hidden={empty} className="graph-lines" aria-hidden="true"><defs><radialGradient id="project-aura"><stop stopColor="var(--accent)" stopOpacity=".15" /><stop offset="1" stopColor="var(--accent)" stopOpacity="0" /></radialGradient></defs>
        <circle r="480" fill="url(#project-aura)" /><g className="graph-orbits" fill="none"><ellipse rx="330" ry="235" /><ellipse rx="490" ry="355" /><ellipse rx="185" ry="310" transform="rotate(-35)" /><path d="M-750 0H750M0-600V600" strokeDasharray="3 14" /></g>
        {families.map((family) => <React.Fragment key={family.name}>
          {hasProject && <path className={`graph-edge graph-agent-edge ${family.working ? "is-live" : ""}`} d={curvedLink(hub, family.center)} />}
          {projectNodes.filter(entry => nativeLinks?.[family.name]?.includes(entry.id)).map(entry =>
            <path key={entry.id} className="graph-edge graph-agent-edge" d={curvedLink(port(family), projectPointAt(entry.id, entry))} />)}
          {family.children.map((child) => <path key={child.id} className={`graph-edge graph-worker-edge ${isActive(child) ? "is-live" : ""}`} d={curvedLink(family.center, child.center)} />)}
        </React.Fragment>)}
        {portable.map(agent => agent.parents.map(parent =>
          <path key={agent.id + ":" + parent.id} data-connected-agent={agent.id} data-connected-project={parent.id}
            className={`graph-edge graph-agent-edge${parent.id === agent.project ? "" : " graph-secondary-edge"}`}
            d={curvedLink(port(agent), projectPointAt(parent.id, parent))} />))}
        {connectionAgent && <path className="graph-edge graph-connection-preview" d={curvedLink(port(connectionAgent), connection.point)} />}
        {peers.map((peer) => <path key={peer.id} className={`graph-edge graph-client-edge ${peer.status === "running" ? "is-live" : ""}`} d={`M${hub.x} ${hub.y} L${peer.x} ${peer.y}`} />)}
        {[[240,-190],[-235,170],[410,110],[-420,-90],[40,380]].map(([x,y]) => <path key={x} className="graph-star" d={`M${x-4} ${y}h8m-4-4v8`} />)}
      </svg>
      {hasProject && <div className="project-core" style={{ left: hub.x - 88, top: hub.y - 88 }} onContextMenu={(event) => openMenu(event, null, null, null, true)}><span className="project-core-ring" aria-hidden="true" /><button className="project-node" onPointerDown={(event) => start(event, null, { id: "", ...hub })} onClick={(event) => activateNode(event, onToggleTree)} onKeyDown={(event) => { if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) openMenu(event, null, null, null, true); }} aria-label={`${projectName} project files`} aria-expanded={treeOpen} aria-controls="project-files-tree" title={project}>
        <FolderOpen size={22} /><span className="eyebrow">PROJECT</span><strong>{projectName}</strong><small>{agents.length} agents connected</small>
      </button><button className="project-add" onClick={() => onCreate()} aria-label="Add agent to project" title="Add agent"><Plus size={19} /></button>
      </div>}
      {projectNodes.map((entry) => {
        const { x, y } = projectPointAt(entry.id, entry);
        return <div key={entry.id} data-workspace-project={entry.id} data-project-connect-target={entry.id}
          className={`project-core${connection?.target === entry.id ? " connection-target" : ""}`} style={{ left: x - 88, top: y - 88 }}
          onContextMenu={(event) => openMenu(event, null, null, null, true, entry)}>
          <span className="project-core-ring" aria-hidden="true" />
          <button className="project-node" aria-label={`Open project ${entry.name}`} title={entry.directory}
            onPointerDown={(event) => start(event, null, { id: entry.id, x, y })}
            onClick={(event) => activateNode(event, () => onEditProject(entry))}
            onKeyDown={(event) => { if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) openMenu(event, null, null, null, true, entry); }}>
            <FolderOpen size={22} /><span className="eyebrow">PROJECT</span><strong>{entry.name}</strong><small>Project Editor</small>
          </button>
        </div>;
      })}
      {peers.map((peer) => <button key={peer.id} type="button" className="graph-client" aria-label={`${peer.name} connection`} aria-haspopup="dialog" style={{ left: peer.x, top: peer.y }} onClick={() => onSelectClient(peer)}>
        <Laptop size={18} /><strong>{peer.name}</strong><Status value={peer.status} /><TokenCount usage={peer.usage} label={peer.name} />
      </button>)}
      {portable.map(agent => {
        const point = portablePoint(agent);
        const selected = selectedLinkedAgent === agent.id;
        const actions = event => openMenu(event, agent.name, null, null, false, null, agent.id);
        return <article key={agent.id} className={`graph-agent ${selected ? "is-selected" : ""}`} data-linked-agent={agent.id} style={{ left: point.x, top: point.y }}>
          <button type="button" className="graph-agent-button" aria-label={`Select ${agent.name}`} aria-pressed={selected}
            onPointerDown={agent.preview ? undefined : (event) => start(event, { ...agent, ...point })}
            onClick={(event) => activateNode(event, () => onSelectLinkedAgent(agent.id))}
            onContextMenu={actions} onKeyDown={(event) => {
              if (event.key === "ContextMenu" || event.shiftKey && event.key === "F10") actions(event);
            }}>
            <span className="graph-agent-glyph"><Sparkles size={20} /></span><span className="graph-agent-copy"><strong>{agent.name}</strong><small>{agent.parent?.name || "Local agent"}</small></span>
          </button>
          <button type="button" className="graph-node-menu" aria-label={`Actions for ${agent.name}`} aria-haspopup="menu" onClick={actions}><MoreHorizontal size={17} /></button>
          <button type="button" className="graph-connection-handle" aria-label={`Connect ${agent.name} to a project`} title="Drag to a project. Click to choose a project."
            onPointerDown={(event) => startConnection(event, agent)} onPointerMove={updateConnection}
            onPointerUp={(event) => finishConnection(event, agent)} onPointerCancel={(event) => finishConnection(event, agent)}
            onLostPointerCapture={(event) => finishConnection(event, agent)}
            onClick={(event) => activateNode(event, () => onSelectLinkedAgent(agent.id))}><Link2 size={12} /></button>
        </article>;
      })}
      {families.map((family, index) => <React.Fragment key={family.name}><article className={`graph-agent ${selectedAgent === family.name ? "is-selected" : ""} ${family.working ? "is-working" : ""}`} data-agent-index={index} aria-label={family.name} style={{ left: family.x, top: family.y }}>
        <button className="graph-agent-button" onPointerDown={(event) => start(event, family)} onClick={(event) => activateNode(event, () => onSelect(family.name, "properties"))} onContextMenu={(event) => openMenu(event, family.name)} onKeyDown={(event) => keyboardMenu(event, family.name)} aria-label={`Select ${family.name}`} aria-pressed={selectedAgent === family.name}>
          <span className="graph-agent-glyph"><Sparkles size={20} /></span><span className="graph-agent-copy"><strong>{family.name}</strong><Status value={family.state?.status} activity={family.state?.activity} /><TokenCount usage={usage?.[family.name]?.total} label="Agent and subagents" /></span>
        </button><button className="graph-node-menu" aria-label={`Actions for ${family.name}`} aria-haspopup="menu" onClick={(event) => openMenu(event, family.name)}><MoreHorizontal size={17} /></button>
        <button type="button" className="graph-connection-handle" aria-label={`Connect ${family.name} to a project`} title="Drag to connect to a project"
          onPointerDown={event => startConnection(event, family)} onPointerMove={updateConnection}
          onPointerUp={event => finishConnection(event, family)} onPointerCancel={event => finishConnection(event, family)}
          onClick={event => { if (!suppressClick.current) setChooseProject(family.name); suppressClick.current = false; }}>
          <Link2 size={12} /></button>
        <SkillLights skills={family.skills} onSelect={() => onSelect(family.name, "skills")} />
        {renderProfile?.(family.name)}
      </article>
        {family.children.map((child) => <div key={child.id} className={`graph-worker-node ${child.status === "running" ? "is-working" : ""}`} style={{ left: child.x, top: child.y }}>
          <button className="graph-child" aria-label={`Subagent ${child.name} created by ${family.name}`} onClick={() => onSelectChild(family.name, child)} onContextMenu={(event) => openMenu(event, family.name, child)} onKeyDown={(event) => keyboardMenu(event, family.name, child)} title={child.name}>
            <span className="graph-agent-glyph"><GitBranch size={13} /></span><span className="graph-agent-copy">
              <strong>{child.name}</strong><Status value={child.status} activity={child.activity} /><TokenCount usage={workerUsage(usage?.[family.name], child.id)} />
            </span>
          </button><button className="graph-child-menu" aria-label={`Actions for ${child.name}`} aria-haspopup="menu" onClick={(event) => openMenu(event, family.name, child)}><MoreHorizontal size={13} /></button>
        </div>)}
      </React.Fragment>)}
    </div>
    {chooseProject && <div className="constellation-menu" role="dialog" aria-label="Connect to project">
      {projects.map(entry => <button key={entry.id} onClick={() => { onConnectNative(chooseProject, entry.id); setChooseProject(""); }}>{entry.name}</button>)}
      {!projects.length && <span>Create a project first.</span>}
      <button onClick={() => setChooseProject("")}>Close</button>
    </div>}
    <div className="canvas-heading"><span className="eyebrow"><span className="live-dot" /> LIVE CONSTELLATION</span><p>{agents.length ? "A shared orbit. Independent minds." : "Your next idea starts with one agent."}</p></div>
    <div className="graph-search"><Search size={16} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Find an agent" placeholder="Find an agent…" onKeyDown={(event) => { if (event.key === "Escape") setQuery(""); if (event.key === "Enter" && searchResults[0]) { event.preventDefault(); focusFamily(searchResults[0]); } }} />
      {!!query.trim() && <div className="graph-search-results">{searchResults.map((family) => <button key={family.name} onClick={() => focusFamily(family)}><Sparkles size={14} /><span>{family.name}</span><Status value={family.state?.status} activity={family.state?.activity} /></button>)}{!searchResults.length && <p>No matching agents.</p>}</div>}
    </div>
    {empty && <div className="canvas-welcome"><p>No project or agent in this directory.</p><div className="canvas-welcome-actions">
      <button className="primary" onClick={() => onCreate()}><Plus size={15} /> Create agent</button>
      {canCreateProject && <button className="quiet-button" onClick={onCreateProject}><Plus size={15} /> Create project</button>}
    </div></div>}
    <div className="canvas-legend"><span className="live-dot" />{workers.filter(isActive).length} workers active<span>·</span><span>Scoped by default</span></div>
    <div className="canvas-controls" aria-label="Canvas controls"><button aria-label="Zoom out" onClick={() => zoom(1 / 1.2)}><ZoomOut size={17} /></button><output aria-label="Canvas zoom">{Math.round(camera.scale * 100)}%</output><button aria-label="Zoom in" onClick={() => zoom(1.2)}><ZoomIn size={17} /></button><span /><button aria-label="Fit constellation" title="Fit constellation (Home)" onClick={fit}><Focus size={17} /></button></div>
    <div className="canvas-help">Drag to explore<span>·</span>Scroll to zoom<span>·</span>Right-click a node for actions</div>
    {menu && <ContextMenu menu={menu} onClose={() => setMenu(null)} onSelect={onSelect} onSelectLinkedAgent={onSelectLinkedAgent} onSelectChild={onSelectChild} onDeleteChild={onDeleteChild} onCreate={onCreate} onCreateProject={onCreateProject} onDeleteNode={onDeleteNode} onEditProject={onEditProject} canCreateProject={canCreateProject} onSettings={onSettings} onFit={fit} />}
    </div>
    {children}
  </section>;
}

export function WorkspaceWindow({ window: item, active, title, icon: Icon = Command, status, activity, onClose, onMinimise, onWorkflow, children, actions, side = false }) {
  const ref = useRef(null);
  const [expanded, setMaximised] = useState(false);
  const titleId = React.useId();
  useEffect(() => { if (active && !item.minimised) ref.current.focus({ preventScroll: true }); }, [active, item.minimised]);
  return <section ref={ref} role="dialog" aria-labelledby={titleId} tabIndex={-1} hidden={!active || item.minimised} className={`constellation-window${side ? " agent-sidebar" : ""}${expanded && !side ? " is-maximised" : ""}`}>
    <header className="constellation-window-bar" onDoubleClick={(event) => { if (!side && !event.target.closest("button")) setMaximised(!expanded); }}>
      <span className="window-icon"><Icon size={17} /></span><h2 id={titleId}>{title}</h2>{status && <Status value={status} activity={activity} />}
      <div className="window-actions">
        {onWorkflow && <button aria-label="Open Agent Studio" title="Open Agent Studio" onClick={onWorkflow}><GitBranch size={16} /></button>}
        <button aria-label={side ? `Collapse ${title} sidebar` : `Minimise ${title}`} onClick={onMinimise}><Minus size={16} /></button>{!side && <button aria-label={`${expanded ? "Restore" : "Maximise"} ${title}`} onClick={() => setMaximised(!expanded)}><Maximize2 size={14} /></button>}<button aria-label={`Close ${title}`} onClick={onClose}><X size={17} /></button>
      </div>
    </header>
    {actions && <nav className="window-shortcuts" role="tablist" aria-label={`${item.agent || "Project settings"} tabs`}>{actions}</nav>}
    <div className="constellation-window-content">{children}</div>
  </section>;
}

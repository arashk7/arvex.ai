import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Activity, ArrowUpRight, Command, Focus, FolderOpen, GitBranch, Laptop, Maximize2, MessageSquare, Minus, MoreHorizontal, Plus, Search, Settings2, Sparkles, Trash2, X, ZoomIn, ZoomOut } from "lucide-react";
import { Status, TokenCount, workerUsage } from "./workflow";
import { agentPlacementType } from "./project-agents";

const isActive = (task) => ["queued", "running"].includes(task.status);
const clamp = (value, min, max) => Math.min(Math.max(value, min), Math.max(min, max));
const agentSize = { width: 212, height: 84 };
const workerSize = { width: 132, height: 68 };
const agentActions = [["chat", "Chat", MessageSquare], ["properties", "Properties", Settings2], ["studio", "Open Agent Studio", GitBranch]];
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

function ContextMenu({ menu, onClose, onSelect, onSelectChild, onDeleteChild, onCreate, onSettings, onFit }) {
  const ref = useRef(null);
  const [position, setPosition] = useState({ left: menu.x, top: menu.y });
  const actions = menu.child ? [["activity", "Activity & messages", Activity], ["delete", "Delete subagent", Trash2]] : menu.agent ? agentActions : [["create", "New agent here", Plus], ["general", "Project settings", Settings2], ["fit", "Fit constellation", Focus]];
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
    else if (action === "delete") onDeleteChild(menu.agent, menu.child);
    else if (menu.child) onSelectChild(menu.agent, menu.child);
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

function layoutGraph(agents, states, clients, placements) {
  const placed = [{ x: -160, y: -115, width: 320, height: 265 }];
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
  return { families, peers, placed };
}

export function Constellation({ treeOpen, onToggleTree, agents, states, clients, usage, project, selectedAgent, placementRequest, onSelect, onSelectChild, onSelectClient, onDeleteChild, onCreate, onSettings, workflowAgent, onDropAgent, onMoveAgent, children }) {
  const ref = useRef(null), gesture = useRef(null), suppressClick = useRef(false), fitted = useRef(false);
  const [size, setSize] = useState({ width: 1200, height: 800 });
  const [camera, setCamera] = useState({ x: 600, y: 400, scale: 1 });
  const [placements, setPlacements] = useState({});
  const [menu, setMenu] = useState(null), [query, setQuery] = useState("");
  const [zooming, setZooming] = useState(false);
  const previousWorkflow = useRef("");
  const { families, peers, placed } = useMemo(() => layoutGraph(agents, states, clients, placements), [agents, states, clients, placements]);
  const workflowFamily = families.find((family) => family.name === workflowAgent);
  const workflowScale = clamp(size.width / agentSize.width * .8, 2, 6);
  const view = workflowFamily ? {
    x: size.width / 2 - workflowFamily.center.x * workflowScale,
    y: size.height / 2 - workflowFamily.center.y * workflowScale,
    scale: workflowScale,
  } : camera;
  const projectName = project?.split(/[\\/]/).filter(Boolean).at(-1) || "Project";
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
  useEffect(() => { if (!fitted.current && size.width && (agents.length || clients.length)) { fitted.current = true; fit(); } }, [agents.length, clients.length, size, fit]);
  const previousSize = useRef(size);
  useEffect(() => { const previous = previousSize.current; setCamera((current) => ({ ...current, x: current.x + (size.width - previous.width) / 2, y: current.y + (size.height - previous.height) / 2 })); previousSize.current = size; }, [size]);
  useEffect(() => { if (placementRequest) { setPlacements((current) => ({ ...current, [placementRequest.name]: placementRequest.point })); } }, [placementRequest]);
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
    const wheel = (event) => { if (workflowAgent || event.target.closest(".graph-search, .constellation-menu, .canvas-controls")) return; event.preventDefault(); const box = element.getBoundingClientRect(); zoom(Math.exp(-clamp(event.deltaY, -100, 100) * .004), { x: event.clientX - box.left, y: event.clientY - box.top }); };
    element.addEventListener("wheel", wheel, { passive: false }); return () => element.removeEventListener("wheel", wheel);
  }, [size, workflowAgent]);
  function worldPoint(event) { const box = ref.current.getBoundingClientRect(); return { x: (event.clientX - box.left - camera.x) / camera.scale, y: (event.clientY - box.top - camera.y) / camera.scale }; }
  function openMenu(event, agent, child, anchor) {
    event.preventDefault(); event.stopPropagation();
    const keyboard = event.type === "keydown" || !Number.isFinite(event.clientX) || event.detail === 0 && !event.clientX;
    const box = (anchor || event.currentTarget).getBoundingClientRect();
    const point = worldPoint(keyboard ? { clientX: box.left + box.width / 2, clientY: box.top + box.height / 2 } : event);
    setMenu({ agent, child, project: projectName, x: keyboard ? box.left : event.clientX, y: keyboard ? box.bottom + 5 : event.clientY, anchor: anchor || event.currentTarget, point });
  }
  function start(event, family) {
    if (event.button !== 0 || !family && event.target.closest("button, input, .graph-search")) return;
    event.stopPropagation(); setMenu(null); suppressClick.current = false;
    event.currentTarget.setPointerCapture(event.pointerId);
    gesture.current = { pointer: event.pointerId, startX: event.clientX, startY: event.clientY, camera, family, moved: false };
  }
  function move(event) {
    const drag = gesture.current; if (!drag || drag.pointer !== event.pointerId) return;
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (Math.hypot(dx, dy) < 5 && !drag.moved) return;
    drag.moved = true;
    if (drag.family) setPlacements((current) => ({ ...current, [drag.family.name]: { x: drag.family.x + dx / drag.camera.scale, y: drag.family.y + dy / drag.camera.scale } }));
    else setCamera({ ...drag.camera, x: drag.camera.x + dx, y: drag.camera.y + dy });
  }
  function stop(event) {
    const current = gesture.current;
    if (current?.pointer !== event.pointerId) return;
    suppressClick.current = Boolean(current.family && current.moved);
    if (current.family?.state?.instance && current.moved && event.type === "pointerup") {
      onMoveAgent?.(current.family.name, {
        x: current.family.x + (event.clientX - current.startX) / current.camera.scale,
        y: current.family.y + (event.clientY - current.startY) / current.camera.scale,
      });
    }
    gesture.current = null;
  }
  function focusFamily(family) { setCamera({ scale: 1, x: size.width / 2 - family.center.x, y: size.height / 2 - family.center.y }); setQuery(""); ref.current.querySelector(`[data-agent-index="${agents.indexOf(family.name)}"] .graph-agent-button`)?.focus(); }
  function keyboardMenu(event, agent, child) { if (event.key === "ContextMenu" || event.key === "F10" && event.shiftKey) openMenu(event, agent, child); }
  const searchResults = families.filter((family) => family.name.toLowerCase().includes(query.trim().toLowerCase()) || family.children.some((child) => child.name.toLowerCase().includes(query.trim().toLowerCase())));
  return <section ref={ref} className={`constellation-canvas ${busy ? "has-live-work" : ""} ${zooming ? "camera-transition" : ""}`} aria-label="Live agent constellation" tabIndex={workflowAgent ? -1 : 0}
    onDragOver={(event) => { if (!workflowAgent && event.dataTransfer.types.includes(agentPlacementType)) event.preventDefault(); }}
    onDrop={(event) => { const source = event.dataTransfer.getData(agentPlacementType); if (source && !workflowAgent) { event.preventDefault(); onDropAgent?.(source, worldPoint(event)); } }}
    onPointerDown={workflowAgent ? undefined : start} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop}
    onContextMenu={workflowAgent ? undefined : (event) => openMenu(event)} onKeyDown={(event) => {
      if (workflowAgent || event.target !== event.currentTarget) return;
      if (event.key === "Home") { event.preventDefault(); fit(); }
      if (event.key === "+" || event.key === "=") zoom(1.2);
      if (event.key === "-") zoom(1 / 1.2);
      if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); setCamera((current) => ({ ...current, x: current.x + (event.key === "ArrowLeft" ? 60 : event.key === "ArrowRight" ? -60 : 0), y: current.y + (event.key === "ArrowUp" ? 60 : event.key === "ArrowDown" ? -60 : 0) })); }
    }}>
    <div className="constellation-view" inert={workflowAgent ? "" : undefined}>
    <div className="canvas-aura" aria-hidden="true" /><div className="canvas-grid" style={{ backgroundSize: `${30 * view.scale}px ${30 * view.scale}px`, backgroundPosition: `${view.x}px ${view.y}px` }} aria-hidden="true" />
    <div className="constellation-world" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}>
      <svg className="graph-lines" aria-hidden="true"><defs><radialGradient id="project-aura"><stop stopColor="var(--accent)" stopOpacity=".15" /><stop offset="1" stopColor="var(--accent)" stopOpacity="0" /></radialGradient></defs>
        <circle r="480" fill="url(#project-aura)" /><g className="graph-orbits" fill="none"><ellipse rx="330" ry="235" /><ellipse rx="490" ry="355" /><ellipse rx="185" ry="310" transform="rotate(-35)" /><path d="M-750 0H750M0-600V600" strokeDasharray="3 14" /></g>
        {families.map((family) => <React.Fragment key={family.name}>
          <path className={`graph-edge graph-agent-edge ${family.working ? "is-live" : ""}`} d={curvedLink({ x: 0, y: 0 }, family.center)} />
          {family.children.map((child) => <path key={child.id} className={`graph-edge graph-worker-edge ${isActive(child) ? "is-live" : ""}`} d={curvedLink(family.center, child.center)} />)}
        </React.Fragment>)}
        {peers.map((peer) => <path key={peer.id} className={`graph-edge graph-client-edge ${peer.status === "running" ? "is-live" : ""}`} d={`M0 0 L${peer.x} ${peer.y}`} />)}
        {[[240,-190],[-235,170],[410,110],[-420,-90],[40,380]].map(([x,y]) => <path key={x} className="graph-star" d={`M${x-4} ${y}h8m-4-4v8`} />)}
      </svg>
      <div className="project-core" onContextMenu={(event) => openMenu(event)}><span className="project-core-ring" aria-hidden="true" /><button className="project-node" onClick={onToggleTree} onKeyDown={(event) => keyboardMenu(event)} aria-label={`${projectName} project files`} aria-expanded={treeOpen} aria-controls="project-files-tree" title={project}>
        <FolderOpen size={22} /><span className="eyebrow">PROJECT</span><strong>{projectName}</strong><small>{agents.length} agents connected</small>
      </button><button className="project-add" onClick={() => onCreate()} aria-label="Add agent to project" title="Add agent"><Plus size={19} /></button>
      </div>
      {peers.map((peer) => <button key={peer.id} type="button" className="graph-client" aria-label={`${peer.name} connection`} aria-haspopup="dialog" style={{ left: peer.x, top: peer.y }} onClick={() => onSelectClient(peer)}>
        <Laptop size={18} /><strong>{peer.name}</strong><Status value={peer.status} /><TokenCount usage={peer.usage} label={peer.name} />
      </button>)}
      {families.map((family, index) => <React.Fragment key={family.name}><article className={`graph-agent ${selectedAgent === family.name ? "is-selected" : ""} ${family.working ? "is-working" : ""}`} data-agent-index={index} aria-label={family.name} style={{ left: family.x, top: family.y }}>
        <button className="graph-agent-button" onPointerDown={(event) => start(event, family)} onClick={() => { if (suppressClick.current) { suppressClick.current = false; return; } onSelect(family.name, "chat"); }} onContextMenu={(event) => openMenu(event, family.name)} onKeyDown={(event) => keyboardMenu(event, family.name)} aria-label={`Chat with ${family.name}`}>
          <span className="graph-agent-glyph"><Sparkles size={20} /></span><span className="graph-agent-copy"><strong>{family.name}</strong><Status value={family.state?.status} activity={family.state?.activity} /><TokenCount usage={usage?.[family.name]?.total} label="Agent and subagents" /></span>
        </button><button className="graph-node-menu" aria-label={`Actions for ${family.name}`} aria-haspopup="menu" onClick={(event) => openMenu(event, family.name)}><MoreHorizontal size={17} /></button>
        <SkillLights skills={family.skills} onSelect={() => onSelect(family.name, "skills")} />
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
    <div className="canvas-heading"><span className="eyebrow"><span className="live-dot" /> LIVE CONSTELLATION</span><p>{agents.length ? "A shared orbit. Independent minds." : "Your next idea starts with one agent."}</p></div>
    <div className="graph-search"><Search size={16} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Find an agent" placeholder="Find an agent…" onKeyDown={(event) => { if (event.key === "Escape") setQuery(""); if (event.key === "Enter" && searchResults[0]) { event.preventDefault(); focusFamily(searchResults[0]); } }} />
      {!!query.trim() && <div className="graph-search-results">{searchResults.map((family) => <button key={family.name} onClick={() => focusFamily(family)}><Sparkles size={14} /><span>{family.name}</span><Status value={family.state?.status} activity={family.state?.activity} /></button>)}{!searchResults.length && <p>No matching agents.</p>}</div>}
    </div>
    {!agents.length && <div className="canvas-welcome"><span>START YOUR CONSTELLATION</span><p>Add an agent, give it a purpose, and start a conversation.</p><button className="primary" onClick={() => onCreate()}><Plus size={15} /> Create your first agent</button></div>}
    <div className="canvas-legend"><span className="live-dot" />{workers.filter(isActive).length} workers active<span>·</span><span>Scoped by default</span></div>
    <div className="canvas-controls" aria-label="Canvas controls"><button aria-label="Zoom out" onClick={() => zoom(1 / 1.2)}><ZoomOut size={17} /></button><output aria-label="Canvas zoom">{Math.round(camera.scale * 100)}%</output><button aria-label="Zoom in" onClick={() => zoom(1.2)}><ZoomIn size={17} /></button><span /><button aria-label="Fit constellation" title="Fit constellation (Home)" onClick={fit}><Focus size={17} /></button></div>
    <div className="canvas-help">Drag to explore<span>·</span>Scroll to zoom<span>·</span>Right-click a node for actions</div>
    {menu && <ContextMenu menu={menu} onClose={() => setMenu(null)} onSelect={onSelect} onSelectChild={onSelectChild} onDeleteChild={onDeleteChild} onCreate={onCreate} onSettings={onSettings} onFit={fit} />}
    </div>
    {children}
  </section>;
}

export function WorkspaceWindow({ window: item, active, title, icon: Icon = Command, status, activity, onClose, onMinimise, onWorkflow, children, actions }) {
  const ref = useRef(null);
  const [expanded, setMaximised] = useState(false);
  const titleId = React.useId();
  useEffect(() => { if (active && !item.minimised) ref.current.focus({ preventScroll: true }); }, [active, item.minimised]);
  return <section ref={ref} role="dialog" aria-labelledby={titleId} tabIndex={-1} hidden={!active || item.minimised} className={`constellation-window ${expanded ? "is-maximised" : ""}`}>
    <header className="constellation-window-bar" onDoubleClick={(event) => { if (!event.target.closest("button")) setMaximised(!expanded); }}>
      <span className="window-icon"><Icon size={17} /></span><h2 id={titleId}>{title}</h2>{status && <Status value={status} activity={activity} />}
      <div className="window-actions">
        {onWorkflow && <button aria-label="Open Agent Studio" title="Open Agent Studio" onClick={onWorkflow}><GitBranch size={16} /></button>}
        <button aria-label={`Minimise ${title}`} onClick={onMinimise}><Minus size={16} /></button><button aria-label={`${expanded ? "Restore" : "Maximise"} ${title}`} onClick={() => setMaximised(!expanded)}><Maximize2 size={14} /></button><button aria-label={`Close ${title}`} onClick={onClose}><X size={17} /></button>
      </div>
    </header>
    {actions && <nav className="window-shortcuts" role="tablist" aria-label={`${item.agent || "Project settings"} tabs`}>{actions}</nav>}
    <div className="constellation-window-content">{children}</div>
  </section>;
}

import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Activity, ArrowUpRight, Command, FileText, Focus, FolderOpen, GitBranch, Maximize2, MessageSquare, Minus, MoreHorizontal, Plus, Search, Settings2, Sparkles, X, ZoomIn, ZoomOut } from "lucide-react";
import { Status } from "./workflow";

const isActive = (task) => ["queued", "running"].includes(task.status);
const clamp = (value, min, max) => Math.min(Math.max(value, min), Math.max(min, max));
const agentActions = [["chat", "Chat", MessageSquare], ["settings", "Configuration", Settings2], ["instructions", "Instructions", FileText], ["skills", "Skills", Sparkles], ["activity", "Activity & subagents", Activity]];

function ContextMenu({ menu, onClose, onSelect, onSelectChild, onCreate, onSettings, onFit }) {
  const ref = useRef(null);
  const [position, setPosition] = useState({ left: menu.x, top: menu.y });
  const actions = menu.child ? [["activity", "Activity & messages", Activity]] : menu.agent ? agentActions : [["create", "New agent here", Plus], ["general", "General settings", Settings2], ["fit", "Fit constellation", Focus]];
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
    else if (menu.child) onSelectChild(menu.agent, menu.child.id);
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

function layoutFamilies(agents, states, placements) {
  const placed = [{ x: -145, y: -115, width: 290, height: 265 }];
  return agents.map((name, index) => {
    const state = states.find((item) => item.agent === name);
    const allChildren = state?.subagents || [];
    const working = allChildren.filter(isActive);
    const children = working.length ? working : allChildren.slice(0, 2);
    const height = 88 + children.length * 52 + (allChildren.length > children.length ? 32 : 0);
    const angle = agents.length === 1 ? -Math.PI * .83 : -Math.PI * .85 + index * Math.PI * 2 / Math.max(agents.length, 2);
    let distance = 355 + Math.floor(index / 8) * 130;
    let x, y, box;
    const custom = placements[name];
    do {
      x = Math.cos(angle) * distance - 106; y = Math.sin(angle) * distance * .73 - height / 2;
      box = { x: x - 25, y: y - 25, width: 262, height: height + 50 };
      distance += 55;
    } while (placed.some((other) => box.x < other.x + other.width && box.x + box.width > other.x && box.y < other.y + other.height && box.y + box.height > other.y) && distance < 5000);
    if (custom && Number.isFinite(custom.x) && Number.isFinite(custom.y)) { x = custom.x; y = custom.y; }
    placed.push({ x: x - 25, y: y - 25, width: 262, height: height + 50 });
    return { name, state, children, allChildren, x, y, height };
  });
}

export function Constellation({ agents, states, project, selectedAgent, placementRequest, onSelect, onSelectChild, onCreate, onSettings }) {
  const ref = useRef(null), gesture = useRef(null), suppressClick = useRef(false), fitted = useRef(false);
  const [size, setSize] = useState({ width: 1200, height: 800 });
  const [camera, setCamera] = useState({ x: 600, y: 400, scale: 1 });
  const [placements, setPlacements] = useState({});
  const [menu, setMenu] = useState(null), [query, setQuery] = useState("");
  const families = useMemo(() => layoutFamilies(agents, states, placements), [agents, states, placements]);
  const projectName = project?.split(/[\\/]/).filter(Boolean).at(-1) || "Project";
  const workers = states.flatMap((state) => state.subagents || []);
  const busy = states.some((state) => state.status === "running" || state.subagents?.some(isActive));
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setSize({ width: entry.contentRect.width, height: entry.contentRect.height }));
    observer.observe(ref.current); return () => observer.disconnect();
  }, []);
  const fit = React.useCallback(() => {
    const left = Math.min(-155, ...families.map((family) => family.x - 24));
    const right = Math.max(155, ...families.map((family) => family.x + 236));
    const top = Math.min(-125, ...families.map((family) => family.y - 20));
    const bottom = Math.max(155, ...families.map((family) => family.y + family.height + 24));
    const scale = clamp(Math.min((size.width - 64) / (right - left), (size.height - 210) / (bottom - top)), .25, 1.15);
    setCamera({ x: size.width / 2 - (left + right) / 2 * scale, y: (size.height + 30) / 2 - (top + bottom) / 2 * scale, scale });
    setMenu(null);
  }, [families, size]);
  useEffect(() => { if (!fitted.current && size.width && agents.length) { fitted.current = true; fit(); } }, [agents.length, size, fit]);
  const previousSize = useRef(size);
  useEffect(() => { const previous = previousSize.current; setCamera((current) => ({ ...current, x: current.x + (size.width - previous.width) / 2, y: current.y + (size.height - previous.height) / 2 })); previousSize.current = size; }, [size]);
  useEffect(() => { if (placementRequest) { setPlacements((current) => ({ ...current, [placementRequest.name]: placementRequest.point })); } }, [placementRequest]);
  function zoom(factor, point = { x: size.width / 2, y: size.height / 2 }) {
    setCamera((current) => { const scale = clamp(current.scale * factor, .2, 2); return { scale, x: point.x - (point.x - current.x) * scale / current.scale, y: point.y - (point.y - current.y) * scale / current.scale }; });
    setMenu(null);
  }
  useEffect(() => {
    const element = ref.current;
    const wheel = (event) => { if (event.target.closest(".graph-search, .constellation-menu, .canvas-controls")) return; event.preventDefault(); const box = element.getBoundingClientRect(); zoom(Math.exp(-clamp(event.deltaY, -100, 100) * .004), { x: event.clientX - box.left, y: event.clientY - box.top }); };
    element.addEventListener("wheel", wheel, { passive: false }); return () => element.removeEventListener("wheel", wheel);
  }, [size]);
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
  function stop(event) { if (gesture.current?.pointer === event.pointerId) { suppressClick.current = Boolean(gesture.current.family && gesture.current.moved); gesture.current = null; } }
  function focusFamily(family) { setCamera({ scale: 1, x: size.width / 2 - (family.x + 106), y: size.height / 2 - (family.y + 44) }); setQuery(""); ref.current.querySelector(`[data-agent-index="${agents.indexOf(family.name)}"] .graph-agent-button`)?.focus(); }
  function keyboardMenu(event, agent, child) { if (event.key === "ContextMenu" || event.key === "F10" && event.shiftKey) openMenu(event, agent, child); }
  const searchResults = families.filter((family) => family.name.toLowerCase().includes(query.trim().toLowerCase()) || family.allChildren.some((child) => child.name.toLowerCase().includes(query.trim().toLowerCase())));
  return <section ref={ref} className={`constellation-canvas ${busy ? "has-live-work" : ""}`} aria-label="Live agent constellation" tabIndex={0}
    onPointerDown={(event) => start(event)} onPointerMove={move} onPointerUp={stop} onPointerCancel={stop}
    onContextMenu={(event) => openMenu(event)} onKeyDown={(event) => {
      if (event.target !== event.currentTarget) return;
      if (event.key === "Home") { event.preventDefault(); fit(); }
      if (event.key === "+" || event.key === "=") zoom(1.2);
      if (event.key === "-") zoom(1 / 1.2);
      if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); setCamera((current) => ({ ...current, x: current.x + (event.key === "ArrowLeft" ? 60 : event.key === "ArrowRight" ? -60 : 0), y: current.y + (event.key === "ArrowUp" ? 60 : event.key === "ArrowDown" ? -60 : 0) })); }
    }}>
    <div className="canvas-aura" aria-hidden="true" /><div className="canvas-grid" style={{ backgroundSize: `${30 * camera.scale}px ${30 * camera.scale}px`, backgroundPosition: `${camera.x}px ${camera.y}px` }} aria-hidden="true" />
    <div className="constellation-world" style={{ transform: `translate(${camera.x}px, ${camera.y}px) scale(${camera.scale})` }}>
      <svg className="graph-lines" aria-hidden="true"><defs><radialGradient id="project-aura"><stop stopColor="var(--accent)" stopOpacity=".15" /><stop offset="1" stopColor="var(--accent)" stopOpacity="0" /></radialGradient></defs>
        <circle r="480" fill="url(#project-aura)" /><g className="graph-orbits" fill="none"><ellipse rx="330" ry="235" /><ellipse rx="490" ry="355" /><ellipse rx="185" ry="310" transform="rotate(-35)" /><path d="M-750 0H750M0-600V600" strokeDasharray="3 14" /></g>
        {families.map((family) => <g key={family.name} className={`graph-edge ${family.state?.status === "running" || family.allChildren.some(isActive) ? "is-live" : ""}`}><path d={`M0 0 C${family.x / 2} 0 ${family.x + 106} ${family.y / 2} ${family.x + 106} ${family.y + 42}`} /><circle cx={family.x + 106} cy={family.y + 42} r="4" /></g>)}
        {[[240,-190],[-235,170],[410,110],[-420,-90],[40,380]].map(([x,y]) => <path key={x} className="graph-star" d={`M${x-4} ${y}h8m-4-4v8`} />)}
      </svg>
      <div className="project-core" onContextMenu={(event) => openMenu(event)}><span className="project-core-ring" aria-hidden="true" /><button className="project-node" onClick={onSettings} onKeyDown={(event) => keyboardMenu(event)} aria-label={`${projectName} project settings`} title={project}>
        <FolderOpen size={22} /><span className="eyebrow">PROJECT</span><strong>{projectName}</strong><small>{agents.length} agents connected</small>
      </button><button className="project-add" onClick={() => onCreate()} aria-label="Add agent to project" title="Add agent"><Plus size={19} /></button></div>
      {families.map((family, index) => <article key={family.name} className={`graph-agent ${selectedAgent === family.name ? "is-selected" : ""}`} data-agent-index={index} aria-label={`${family.name} and its subagents`} style={{ left: family.x, top: family.y }}>
        <button className="graph-agent-button" onPointerDown={(event) => start(event, family)} onClick={() => { if (suppressClick.current) { suppressClick.current = false; return; } onSelect(family.name, "chat"); }} onContextMenu={(event) => openMenu(event, family.name)} onKeyDown={(event) => keyboardMenu(event, family.name)} aria-label={`Chat with ${family.name}`}>
          <span className="graph-agent-glyph"><Sparkles size={20} /></span><span className="graph-agent-copy"><strong>{family.name}</strong><Status value={family.state?.status} activity={family.state?.activity} /></span>
        </button><button className="graph-node-menu" aria-label={`Actions for ${family.name}`} aria-haspopup="menu" onClick={(event) => openMenu(event, family.name)}><MoreHorizontal size={17} /></button>
        {!!family.children.length && <ul className="graph-children" aria-label={`${family.name}'s subagents`}>{family.children.map((child) => <li key={child.id}><button className="graph-child" onClick={() => onSelectChild(family.name, child.id)} onContextMenu={(event) => openMenu(event, family.name, child)} onKeyDown={(event) => keyboardMenu(event, family.name, child)} title={child.name}><GitBranch size={13} /><span><strong>{child.name}</strong><Status value={child.status} activity={child.activity} /></span></button><button className="graph-child-menu" aria-label={`Actions for ${child.name}`} aria-haspopup="menu" onClick={(event) => openMenu(event, family.name, child)}><MoreHorizontal size={13} /></button></li>)}</ul>}
        {family.allChildren.length > family.children.length && <button className="graph-more" onClick={() => onSelect(family.name, "activity")}>+{family.allChildren.length - family.children.length} more workers <ArrowUpRight size={11} /></button>}
      </article>)}
    </div>
    <div className="canvas-heading"><span className="eyebrow"><span className="live-dot" /> LIVE CONSTELLATION</span><p>{agents.length ? "A shared orbit. Independent minds." : "Your next idea starts with one agent."}</p></div>
    <div className="graph-search"><Search size={16} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Find an agent" placeholder="Find an agent…" onKeyDown={(event) => { if (event.key === "Escape") setQuery(""); if (event.key === "Enter" && searchResults[0]) { event.preventDefault(); focusFamily(searchResults[0]); } }} />
      {!!query.trim() && <div className="graph-search-results">{searchResults.map((family) => <button key={family.name} onClick={() => focusFamily(family)}><Sparkles size={14} /><span>{family.name}</span><Status value={family.state?.status} activity={family.state?.activity} /></button>)}{!searchResults.length && <p>No matching agents.</p>}</div>}
    </div>
    {!agents.length && <div className="canvas-welcome"><span>START YOUR CONSTELLATION</span><p>Add an agent, give it a purpose, and start a conversation.</p><button className="primary" onClick={() => onCreate()}><Plus size={15} /> Create your first agent</button></div>}
    <div className="canvas-legend"><span className="live-dot" />{workers.filter(isActive).length} workers active<span>·</span><span>Scoped by default</span></div>
    <div className="canvas-controls" aria-label="Canvas controls"><button aria-label="Zoom out" onClick={() => zoom(1 / 1.2)}><ZoomOut size={17} /></button><output aria-label="Canvas zoom">{Math.round(camera.scale * 100)}%</output><button aria-label="Zoom in" onClick={() => zoom(1.2)}><ZoomIn size={17} /></button><span /><button aria-label="Fit constellation" title="Fit constellation (Home)" onClick={fit}><Focus size={17} /></button></div>
    <div className="canvas-help">Drag to explore<span>·</span>Scroll to zoom<span>·</span>Right-click a node for actions</div>
    {menu && <ContextMenu menu={menu} onClose={() => setMenu(null)} onSelect={onSelect} onSelectChild={onSelectChild} onCreate={onCreate} onSettings={onSettings} onFit={fit} />}
  </section>;
}

export function WorkspaceWindow({ window: item, title, icon: Icon = Command, status, activity, onFocus, onClose, onMinimise, children, actions }) {
  const ref = useRef(null), drag = useRef(null);
  const [bounds, setBounds] = useState(() => {
    const width = Math.min(item.tab === "chat" ? 980 : 780, innerWidth - 16);
    const height = Math.max(200, Math.min(710, innerHeight - (innerWidth <= 640 ? 220 : 170)));
    return { x: clamp(110 + item.offset * 25, 8, innerWidth - width - 8), y: clamp(92 + item.offset * 22, 76, innerHeight - height - (innerWidth <= 640 ? 125 : 70)), width, height };
  });
  const [maximised, setMaximised] = useState(false);
  const titleId = React.useId();
  useEffect(() => { if (!item.minimised) ref.current.focus({ preventScroll: true }); }, [item.minimised]);
  useEffect(() => { const resize = () => setBounds((current) => ({ ...current, x: clamp(current.x, 8, innerWidth - Math.min(current.width, innerWidth - 16) - 8), y: clamp(current.y, 76, innerHeight - 110), width: Math.min(current.width, innerWidth - 16), height: Math.min(current.height, innerHeight - (innerWidth <= 640 ? 220 : 150)) })); window.addEventListener("resize", resize); return () => window.removeEventListener("resize", resize); }, []);
  function start(event, resizing = false) { if (event.button !== 0 || !resizing && event.target.closest("button")) return; event.preventDefault(); event.currentTarget.setPointerCapture(event.pointerId); drag.current = { resizing, x: event.clientX, y: event.clientY, bounds }; }
  function move(event) { const current = drag.current; if (!current) return; const dx = event.clientX - current.x, dy = event.clientY - current.y; setBounds(current.resizing ? { ...current.bounds, width: clamp(current.bounds.width + dx, Math.min(360, innerWidth - 16), innerWidth - current.bounds.x - 8), height: clamp(current.bounds.height + dy, 260, innerHeight - current.bounds.y - (innerWidth <= 640 ? 130 : 54)) } : { ...current.bounds, x: clamp(current.bounds.x + dx, 8, innerWidth - current.bounds.width - 8), y: clamp(current.bounds.y + dy, 76, innerHeight - current.bounds.height - (innerWidth <= 640 ? 125 : 70)) }); }
  const style = maximised ? { left: 12, top: 82, width: "calc(100vw - 24px)", height: "calc(100dvh - 146px)" } : { left: bounds.x, top: bounds.y, width: bounds.width, height: bounds.height };
  return <section ref={ref} role="dialog" aria-labelledby={titleId} tabIndex={-1} hidden={item.minimised} className={`constellation-window ${maximised ? "is-maximised" : ""}`} style={style} onPointerDownCapture={onFocus}>
    <header className="constellation-window-bar" onPointerDown={(event) => { if (!maximised) start(event); }} onPointerMove={move} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }} onDoubleClick={(event) => { if (!event.target.closest("button")) setMaximised(!maximised); }}>
      <span className="window-icon"><Icon size={17} /></span><h2 id={titleId}>{title}</h2>{status && <Status value={status} activity={activity} />}<div className="window-actions"><button aria-label={`Minimise ${title}`} onClick={onMinimise}><Minus size={16} /></button><button aria-label={`${maximised ? "Restore" : "Maximise"} ${title}`} onClick={() => setMaximised(!maximised)}><Maximize2 size={14} /></button><button aria-label={`Close ${title}`} onClick={onClose}><X size={17} /></button></div>
    </header>
    {actions && <nav className="window-shortcuts" aria-label={`${item.agent} window actions`}>{actions}</nav>}
    <div className="constellation-window-content">{children}</div>{!maximised && <button className="window-resize" aria-label={`Resize ${title}`} onPointerDown={(event) => start(event, true)} onPointerMove={move} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }} onKeyDown={(event) => { if (["ArrowRight", "ArrowLeft", "ArrowUp", "ArrowDown"].includes(event.key)) { event.preventDefault(); setBounds((current) => ({ ...current, width: clamp(current.width + (event.key === "ArrowRight" ? 25 : event.key === "ArrowLeft" ? -25 : 0), Math.min(360, innerWidth - 16), innerWidth - current.x - 8), height: clamp(current.height + (event.key === "ArrowDown" ? 25 : event.key === "ArrowUp" ? -25 : 0), 260, innerHeight - current.y - (innerWidth <= 640 ? 130 : 54)) })); } }} />}
  </section>;
}

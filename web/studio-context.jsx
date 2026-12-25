import React, { useRef, useState } from "react";
import { GaugeCircle, Minus, Plus, Save, Trash2 } from "lucide-react";

const colors = { history: "#6176e9", recall: "#9b69d2", knowledge: "#269c91", components: "#cd875d", skills: "#4b91c3" };
const MIN_VOLUME = 250;
const clamp = (number, low, high) => Math.min(high, Math.max(low, number));
const amount = (number) => Number(number).toLocaleString();
const sum = (volumes) => volumes.reduce((total, item) => total + item.size, 0);
const angleAt = (event, box) => Math.atan2(event.clientX - box.left - box.width / 2, box.top + box.height / 2 - event.clientY);

function SizeInput({ value, onSize, ...props }) {
  const [text, setText] = useState(null);
  return <input {...props} type="number" value={text ?? value} onChange={(event) => {
    const next = event.target.value;
    setText(next);
    if (next && event.target.validity.valid) onSize(Number(next));
  }} onBlur={() => {
    if (text && Number.isFinite(Number(text))) onSize(Number(text));
    setText(null);
  }} />;
}

export function ContextVolumes({ layout, catalog, reserve, configured, disabled, onSave }) {
  const [draft, setDraft] = useState(layout);
  const [saved, setSaved] = useState(configured ? layout : null);
  const [addition, setAddition] = useState("");
  const [busy, setBusy] = useState(false);
  const disk = useRef(null), drag = useRef(null);
  const allocated = sum(draft.volumes);
  const free = draft.capacity - allocated;
  const choices = Object.keys(catalog).filter((kind) => !draft.volumes.some((volume) => volume.kind === kind));
  const next = choices.includes(addition) ? addition : choices[0];
  let position = 0;
  const segments = draft.volumes.map((volume) => {
    const begin = position;
    position += volume.size / draft.capacity * 360;
    return { ...volume, begin, end: position };
  });
  const stops = segments.map((item) => `${colors[item.kind]} ${item.begin}deg ${item.end}deg`);
  stops.push(`var(--studio-line) ${position}deg 360deg`);
  function resizeCapacity(value) {
    const capacity = clamp(Math.round(value), 16000, 256000);
    setDraft((current) => {
      if (sum(current.volumes) <= capacity - reserve) return { ...current, capacity };
      const minimum = MIN_VOLUME * current.volumes.length;
      const ratio = (capacity - reserve - minimum) / (sum(current.volumes) - minimum);
      return { capacity, volumes: current.volumes.map((item) => ({ ...item, size: MIN_VOLUME + Math.floor((item.size - MIN_VOLUME) * ratio) })) };
    });
  }
  function resize(kind, size) {
    setDraft((current) => {
      const usedByOthers = sum(current.volumes.filter((entry) => entry.kind !== kind));
      const nextSize = clamp(Math.round(size), MIN_VOLUME, current.capacity - reserve - usedByOthers);
      return { ...current, volumes: current.volumes.map((entry) => entry.kind === kind ? { ...entry, size: nextSize } : entry) };
    });
  }
  function start(event, item) {
    if (disabled || busy || event.button !== 0) return;
    const box = disk.current.getBoundingClientRect();
    drag.current = { kind: item.kind, size: item.size, angle: angleAt(event, box), box };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function move(event) {
    const current = drag.current;
    if (!current) return;
    const angle = angleAt(event, current.box);
    const change = Math.atan2(Math.sin(angle - current.angle), Math.cos(angle - current.angle));
    current.angle = angle;
    const usedByOthers = sum(draft.volumes.filter((entry) => entry.kind !== current.kind));
    current.size = clamp(current.size + change / (Math.PI * 2) * draft.capacity, MIN_VOLUME, draft.capacity - reserve - usedByOthers);
    resize(current.kind, current.size);
  }
  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    try { if (await onSave(draft)) setSaved(draft); }
    finally { setBusy(false); }
  }
  return <form className="astudio-editor context-editor" onSubmit={submit}>
    <header className="astudio-editor-head"><span><GaugeCircle size={18} /> Context capacity</span><button className="astudio-primary" disabled={disabled || busy || JSON.stringify(saved) === JSON.stringify(draft)}><Save size={15} /> Save layout</button></header>
    <div className="context-layout">
      <div className="context-visual">
        <div ref={disk} className="context-disk" style={{ backgroundImage: `conic-gradient(${stops.length > 1 ? stops.join(", ") : "var(--studio-line), var(--studio-line)"})` }}>
          <div className="context-disk-center"><strong>{amount(draft.capacity)}</strong><span>Characters total</span><small>{amount(allocated)} allocated</small></div>
          {segments.map((item) => <button key={item.kind} type="button" className="context-handle"
            title={`Resize ${catalog[item.kind].label}`} aria-label={`Resize ${catalog[item.kind].label} on disk`}
            style={{ "--angle": `${item.end}deg`, "--volume-color": colors[item.kind] }} disabled={disabled || busy}
            onPointerDown={(event) => start(event, item)} onPointerMove={move} onLostPointerCapture={() => { drag.current = null; }}
            onKeyDown={(event) => { if (["ArrowRight", "ArrowUp", "ArrowLeft", "ArrowDown"].includes(event.key)) {
              event.preventDefault(); resize(item.kind, item.size + (["ArrowRight", "ArrowUp"].includes(event.key) ? 250 : -250));
            } }} />)}
        </div>
        <div className="context-capacity-fields astudio-form">
          <label>Total capacity <SizeInput min="16000" max="256000" step="1" value={draft.capacity} disabled={disabled || busy} onSize={resizeCapacity} /></label>
          <input type="range" min="16000" max="256000" step="1000" aria-label="Adjust total capacity" value={draft.capacity} disabled={disabled || busy}
            onChange={(event) => resizeCapacity(Number(event.target.value))} />
        </div>
        <div className="context-reserve"><span>Available for required context</span><strong>{amount(free)} characters</strong></div>
        <p>Required instructions, the current request, and the latest result keep priority.</p>
      </div>
      <div className="context-volumes astudio-form">
        <h3>Volumes</h3>
        {!draft.volumes.length && <p>Add a volume to include an optional source.</p>}
        {draft.volumes.map((item) => {
          const detail = catalog[item.kind];
          const ceiling = draft.capacity - reserve - allocated + item.size;
          return <section className="context-volume" key={item.kind} style={{ "--volume-color": colors[item.kind] }}>
            <header><span><i />{detail.label}</span><button className="astudio-quiet" type="button" aria-label={`Remove ${detail.label} volume`} disabled={disabled || busy}
              onClick={() => setDraft((current) => ({ ...current, volumes: current.volumes.filter(({ kind }) => kind !== item.kind) }))}><Trash2 size={15} /></button></header>
            <p>{detail.description}</p>
            <div className="context-resize"><button className="astudio-quiet" type="button" disabled={disabled || busy || item.size <= MIN_VOLUME} aria-label={`Shrink ${detail.label}`} onClick={() => resize(item.kind, item.size - 500)}><Minus size={13} /></button>
              <input aria-label={`${detail.label} allocation`} type="range" min={MIN_VOLUME} max={ceiling} step="1" value={item.size} disabled={disabled || busy}
                onChange={(event) => resize(item.kind, Number(event.target.value))} />
              <button className="astudio-quiet" type="button" disabled={disabled || busy || item.size >= ceiling} aria-label={`Grow ${detail.label}`} onClick={() => resize(item.kind, item.size + 500)}><Plus size={13} /></button>
              <SizeInput aria-label={`${detail.label} characters`} min={MIN_VOLUME} max={ceiling} value={item.size} disabled={disabled || busy} onSize={(value) => resize(item.kind, value)} />
            </div>
          </section>;
        })}
        {!!choices.length && <div className="context-add"><label>Source to add <select value={next} disabled={disabled || busy} onChange={(event) => setAddition(event.target.value)}>
          {choices.map((kind) => <option key={kind} value={kind}>{catalog[kind].label}</option>)}
        </select></label><button className="astudio-quiet" type="button" disabled={disabled || busy || free - reserve < MIN_VOLUME} onClick={() => {
          const size = Math.min(4000, free - reserve);
          setDraft((current) => ({ ...current, volumes: [...current.volumes, { kind: next, size }] }));
        }}><Plus size={16} /> Add volume</button></div>}
      </div>
    </div>
  </form>;
}

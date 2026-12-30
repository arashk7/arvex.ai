import React, { useEffect, useState } from "react";
import { Pin, X } from "lucide-react";
import { useLiveData } from "./workflow";

export const profileMetrics = ["state", "context", "cpu", "memory"];
const labels = { state: "State", context: "Context window", cpu: "CPU", memory: "Worker memory" };
const pinsKey = key => `arvex-profiler-pins:${key}`;
function readPins(key) {
  try { return profileMetrics.filter(item => JSON.parse(localStorage.getItem(pinsKey(key)))?.includes(item)); }
  catch { return []; }
}

export function useProfilePins(key) {
  const [pins, setPins] = useState(() => readPins(key));
  useEffect(() => {
    const refresh = event => { if (!event.key || event.key === pinsKey(key)) setPins(readPins(key)); };
    setPins(readPins(key));
    window.addEventListener("storage", refresh);
    window.addEventListener("arvex-profile-pins", refresh);
    return () => {
      window.removeEventListener("storage", refresh);
      window.removeEventListener("arvex-profile-pins", refresh);
    };
  }, [key]);
  function toggle(item) {
    const previous = readPins(key);
    try { localStorage.setItem(pinsKey(key), JSON.stringify(previous.includes(item) ? previous.filter(id => id !== item) : [...previous, item])); }
    catch { return; }
    window.dispatchEvent(new CustomEvent("arvex-profile-pins"));
  }
  return [pins, toggle];
}

const format = value => new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 }).format(value);
function bytes(value) {
  if (value === 0) return "0 MiB";
  return `${format(value / 2 ** 20)} MiB`;
}
function metric(id, data) {
  if (!data) return { text: "—" };
  if (id === "state") return { text: data.stage, detail: [data.mode, data.node].filter(Boolean).join(" · ") };
  if (id === "context") {
    const context = data.context;
    if (!context) return { text: "Waiting for a model request" };
    return { text: `${format(context.selected_characters)}${context.limit_characters ? " / " + format(context.limit_characters) : ""} characters`,
      value: context.selected_characters, max: context.limit_characters,
      detail: `${data.active ? "Model request" : "Last model request"} · ${context.included_messages} messages${context.omitted_messages ? ` · ${context.omitted_messages} omitted` : ""}` };
  }
  if (id === "cpu") return { text: data.cpu_percent == null ? data.active ? "Sampling…" : "Idle" : `${format(data.cpu_percent)}%`, value: data.cpu_percent, max: 100 };
  return { text: data.worker_memory_bytes == null ? "Unavailable" : bytes(data.worker_memory_bytes),
    value: data.worker_memory_bytes, max: data.host_memory_bytes };
}

function Reading({ id, data, compact = false }) {
  const reading = metric(id, data);
  return <div className="profile-reading">
    <div><strong>{labels[id]}</strong><span>{reading.text}</span></div>
    {!compact && reading.detail && <small>{reading.detail}</small>}
    {reading.max > 0 && reading.value != null && <progress aria-label={labels[id]} value={Math.min(reading.max, reading.value)} max={reading.max} />}
  </div>;
}

function useProfile(api, name, active) {
  return useLiveData(api, active ? `/v1/agents/${encodeURIComponent(name)}/profiler` : null, 1000);
}

export function AgentProfiler({ name, api, profileKey, active = true }) {
  const [pins, toggle] = useProfilePins(profileKey);
  const { data, error } = useProfile(api, name, active);
  return <section className="agent-profiler" aria-label={`${name} profiler`}>
    {error && <p className="error" role="alert">{error}</p>}
    {profileMetrics.map(id => <div className="profile-row" key={id}>
      <Reading id={id} data={data} />
      <button type="button" className="icon-button" aria-label={`${pins.includes(id) ? "Unpin" : "Pin"} ${labels[id]}`} aria-pressed={pins.includes(id)}
        title={`${pins.includes(id) ? "Remove from" : "Show on"} agent node`} onClick={() => toggle(id)}><Pin size={16} /></button>
    </div>)}
    <p className="field-note">CPU includes the local runner and its active workers. 100% is one CPU core. Worker memory shows resident memory relative to system memory.</p>
  </section>;
}

export function ProfilePins({ name, api, profileKey }) {
  const [pins, toggle] = useProfilePins(profileKey);
  const { data } = useProfile(api, name, pins.length > 0);
  if (!pins.length) return null;
  return <div className="agent-profile-pins" aria-label={`${name} pinned profiler readings`}>
    {pins.map(id => <div className="profile-row" key={id}>
      <Reading id={id} data={data} compact />
      <button type="button" aria-label={`Unpin ${labels[id]} from ${name}`} title="Remove from node" onClick={() => toggle(id)}><X size={12} /></button>
    </div>)}
  </div>;
}

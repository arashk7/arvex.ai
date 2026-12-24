import React, { useEffect, useRef, useState } from "react";
import { Activity, ArrowRight, Check, ChevronRight, Circle, GitBranch, ListChecks, Loader2, MessageSquare, Plus, Send, ShieldCheck, Sparkles, Square, Trash2, X, Zap } from "lucide-react";

export function useLiveData(api, path, interval = 1500, revision = 0) {
  const [state, setState] = useState({ loading: true });
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController(); let timer;
    async function update() {
      try {
        const data = await api(path, { signal: controller.signal });
        if (!controller.signal.aborted) setState({ data, loading: false });
      } catch (error) {
        if (!controller.signal.aborted) setState((current) => ({ ...current, loading: false, error: error.message }));
      }
      if (!controller.signal.aborted) timer = setTimeout(update, interval);
    }
    update();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [api, path, interval, revision]);
  return state;
}

const active = (task) => ["queued", "running"].includes(task.status);
const emptyUsage = { total_tokens: 0, calls: 0, usage_reported_calls: 0 };

export function workerUsage(usage, id) {
  return usage ? usage.workers[id] || emptyUsage : null;
}

export function TokenCount({ usage, label = "" }) {
  if (!usage) return null;
  const { calls, usage_reported_calls: reported, total_tokens: tokens } = usage;
  const title = `${label ? `${label} · ` : ""}${reported.toLocaleString()} of ${calls.toLocaleString()} calls reported usage`;
  return <span className="token-count" title={title}>
    {calls && !reported ? "Tokens unavailable" : `${tokens.toLocaleString()} tokens`}
    {reported > 0 && reported < calls && <small> partial</small>}
  </span>;
}

export async function deleteSubagent(api, name, task) {
  const action = active(task) ? "Cancel and delete" : "Delete";
  if (!window.confirm(`${action} ${task.name}? Its task history and messages will be permanently removed.`)) return false;
  await api(`/v1/agents/${encodeURIComponent(name)}/subagents/${task.id}`, { method: "DELETE" });
  return true;
}

export function Status({ value = "idle", activity }) {
  const label = ["running", "delegating"].includes(value) && activity ? activity : value === "delegating" ? "supervising" : value;
  return <span className={`run-status status-${label}`} title={label === value ? value : `${value} · ${label}`}><span aria-hidden="true" />{label.replaceAll("_", " ")}</span>;
}

function DelegateDialog({ name, api, capabilities, onClose, onCreated }) {
  const dialog = useRef(null);
  const [templates, setTemplates] = useState([]);
  const [fields, setFields] = useState({ task: "", name: "helper", template: name, model_tier: "balanced", access: "read", paths: "" });
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const request = useRef({ signature: "", id: "" });
  useEffect(() => { dialog.current.showModal(); const controller = new AbortController(); api("/v1/agents", { signal: controller.signal }).then((data) => setTemplates(data.agents)).catch((failure) => { if (!controller.signal.aborted) setError(failure.message); }); return () => controller.abort(); }, [api]);
  const change = (key, value) => setFields((current) => ({ ...current, [key]: value }));
  async function submit(event) {
    event.preventDefault(); setError("");
    const scope = fields.paths.split("\n").map((path) => path.trim()).filter(Boolean).map((path) => ({ path: path.endsWith("/") ? path.slice(0, -1) : path, kind: path.endsWith("/") ? "directory" : "file" }));
    if (fields.access === "write" && scope.length && !window.confirm(`Allow this one subagent task to write only these paths?\n${scope.map((item) => item.path).join("\n")}`)) return;
    setBusy(true);
    const data = { task: fields.task, name: fields.name, template: fields.template, model_tier: fields.model_tier, access: fields.access, scope };
    const signature = JSON.stringify(data);
    if (request.current.signature !== signature) request.current = { signature, id: Array.from(crypto.getRandomValues(new Uint8Array(16)), (value) => value.toString(16).padStart(2, "0")).join("") };
    try { const task = await api(`/v1/agents/${encodeURIComponent(name)}/subagents`, { method: "POST", data: { ...data, request_id: request.current.id } }); onCreated(task); }
    catch (failure) { setError(failure.message); setBusy(false); }
  }
  return <dialog ref={dialog} className="delegate-dialog" aria-labelledby="delegate-title" onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}><form onSubmit={submit} className="fields">
    <div className="flex items-center justify-between"><div><span className="eyebrow">A NEW ORBIT</span><h2 id="delegate-title">Delegate a task</h2></div><button type="button" className="icon-button" onClick={onClose} disabled={busy} aria-label="Close delegation"><X size={18} /></button></div>
    <fieldset disabled={busy} className="fields"><label>Task<textarea required rows={3} maxLength={8000} value={fields.task} onChange={(event) => change("task", event.target.value)} placeholder="Describe a focused, independent piece of work…" /></label>
      <div className="form-grid"><label>Subagent label<input required pattern="[A-Za-z0-9][A-Za-z0-9_\-]{0,47}" value={fields.name} onChange={(event) => change("name", event.target.value)} /></label>
      <label>Inherit from<select value={fields.template} onChange={(event) => change("template", event.target.value)}>{[...new Set([name, ...templates])].map((item) => <option key={item}>{item}</option>)}</select></label>
      <label>Subagent model<select value={fields.model_tier} onChange={(event) => change("model_tier", event.target.value)}><option value="fast">Fast · simple tasks</option><option value="balanced">Balanced · everyday work</option><option value="advanced">Advanced · complex tasks</option></select></label>
      <label>Delegated access<select value={fields.access} onChange={(event) => change("access", event.target.value)}><option value="none">No files</option><option value="read">Read only</option><option value="write" disabled={capabilities.subagent_access !== "write"}>Read and write</option></select></label></div>
      <label>Files and directories<textarea rows={3} value={fields.paths} onChange={(event) => change("paths", event.target.value)} placeholder={"src/\nnotes.txt"} /><span className="field-note">One project-relative path per line. End directories with /. Leave empty for no file access.</span></label>
    </fieldset><p className="scope-note"><ShieldCheck size={16} /> No shell, MCP, private state, or further delegation. Parent access limits still apply.</p>
    {error && <p className="error" role="alert">{error}</p>}<button className="primary" disabled={busy}>{busy ? "Starting…" : "Launch subagent"}<ArrowRight size={16} /></button>
  </form></dialog>;
}

function ExecutionUsage({ name, api }) {
  const { data, error } = useLiveData(api, `/v1/agents/${encodeURIComponent(name)}/execution`, 5000);
  const totals = data?.totals;
  const format = (value) => Number(value || 0).toLocaleString();
  return <div className="execution-usage">
    {error && <p className="error" role="alert">{error}</p>}
    {!data && !error && <p>Loading usage…</p>}
    {totals && <><p>{format(totals.calls)} model calls · {totals.duration_seconds}s in model requests</p>
      {totals.estimated_cost_usd !== undefined && <p>Estimated model cost ${totals.estimated_cost_usd.toFixed(5)}</p>}
      <p>{format(totals.input_tokens)} input · {format(totals.output_tokens)} output · {format(totals.cached_input_tokens)} cached input · {format(totals.cache_creation_input_tokens)} cache creation tokens</p>
      <p className="field-note">Provider usage available for {format(totals.usage_reported_calls)} of {format(totals.calls)} calls. OpenAI cached tokens are included in input; Claude cache reads and creation are separate counters. Shows up to 2,000 calls over {data.retention_days} days. These are usage counters, not a bill.</p>
      {!!data.calls.length && <div className="execution-calls"><table><caption>Recent model requests</caption><thead><tr><th>Model / worker</th><th>Duration</th><th>Context characters</th><th>Omitted messages</th></tr></thead><tbody>{data.calls.slice(0, 10).map((call, index) => <tr key={`${call.run_id}-${index}`}><td>{call.model}<small>{call.provider || "unknown"} · {call.context.phase === "memory_recap" ? "Memory recap" : call.worker === "main" ? "Main agent" : "Subagent"} · {call.status}</small></td><td>{call.duration_seconds}s</td><td>{format(call.context.selected_characters)} / {format(call.context.limit_characters)}</td><td>{format(call.context.omitted_messages)}</td></tr>)}</tbody></table></div>}
    </>}
  </div>;
}

function RunHistory({ name, api }) {
  const { data, error } = useLiveData(api, `/v1/agents/${encodeURIComponent(name)}/runs`, 3000);
  if (error) return <p className="error" role="alert">{error}</p>;
  if (!data) return <p role="status">Loading runs…</p>;
  if (!data.runs.length) return <p className="field-note">Run the agent to see its trace here.</p>;
  return <div className="run-list">{data.runs.map((run) => <details key={run.id}><summary><ChevronRight size={13} />
    <strong>{run.channel}</strong><Status value={run.status} />
    <span>{run.model_calls} model calls</span><time dateTime={new Date(run.started * 1000).toISOString()}>{new Date(run.started * 1000).toLocaleString()}</time></summary>
    <p className="field-note">Workflow revision {run.revision.slice(0, 12)}{run.finished && ` · ${(run.finished - run.started).toFixed(2)}s`}</p>
    {!!run.actions.length && <ol>{run.actions.map((action, index) => <li key={index}>{action.operation.replaceAll("_", " ")} · {action.status} · {action.duration_seconds}s</li>)}</ol>}
  </details>)}</div>;
}

export function WorkPanel({ name, api, expanded = false, revision = 0, onWorkChange, usage }) {
  const path = `/v1/agents/${encodeURIComponent(name)}`;
  const [localRevision, setLocalRevision] = useState(0);
  const live = useLiveData(api, path + "/work?include_archived=true", 1500, `${revision}:${localRevision}`);
  const data = live.data;
  const [selected, setSelected] = useState(""), [creating, setCreating] = useState(false), [error, setError] = useState("");
  const [showUsage, setShowUsage] = useState(false);
  const [showRuns, setShowRuns] = useState(false);
  function refreshWork() {
    setLocalRevision((value) => value + 1);
    onWorkChange?.();
  }
  const [busy, setBusy] = useState(false);
  const children = data?.subagents || [];
  const archived = data?.archived_subagents || [];
  const current = children.find((item) => item.id === selected) || archived.find((item) => item.id === selected);
  const plan = data?.plan;
  const completed = plan?.steps.filter((step) => step.status === "completed").length || 0;
  async function remove(child) {
    setBusy(true); setError("");
    try {
      if (await deleteSubagent(api, name, child)) {
        if (selected === child.id) setSelected("");
        refreshWork();
      }
    } catch (failure) { setError(failure.message); } finally { setBusy(false); }
  }
  function workerRow(child) {
    return <div key={child.id} className="worker-row">
      <button className={`worker-card ${selected === child.id ? "is-selected" : ""}`} onClick={() => setSelected(selected === child.id ? "" : child.id)} aria-expanded={selected === child.id}>
        <span className="worker-orbit"><GitBranch size={13} /></span><span className="worker-copy"><strong>{child.name}</strong><span>{child.history_cleared ? "History cleared" : child.task}</span><small><Zap size={11} /> {child.tier} · template: {child.template}</small><TokenCount usage={workerUsage(usage, child.id)} /></span><Status value={child.status} activity={child.activity} />
      </button>
      <button className="icon-button worker-delete" disabled={busy} onClick={() => remove(child)} aria-label={`Delete ${child.name}`} title="Delete subagent"><Trash2 size={15} /></button>
    </div>;
  }
  return <aside className={`work-panel ${expanded ? "work-expanded" : ""}`} aria-label="Agent live activity">
    <div className="work-panel-head"><div><span className="eyebrow">MISSION CONTROL</span><h2><Activity size={18} /> Live activity</h2></div><Status value={data?.status} activity={data?.activity} /></div>
    {live.error && <p className="error" role="alert">{live.error}</p>}
    {usage && <dl className="agent-token-usage" aria-label="Accumulated token usage">
      <div><dt>Agent only</dt><dd><TokenCount usage={usage.own} /></dd></div>
      <div><dt>Subagents</dt><dd><TokenCount usage={usage.subagents} /></dd></div>
      <div><dt>Combined</dt><dd><TokenCount usage={usage.total} /></dd></div>
    </dl>}
    <details className="execution-section" onToggle={(event) => setShowUsage(event.currentTarget.open)}><summary><Zap size={15} /> Usage and context</summary>{showUsage && <ExecutionUsage name={name} api={api} />}</details>
    <details className="execution-section" onToggle={(event) => setShowRuns(event.currentTarget.open)}><summary><Activity size={15} /> Run history</summary>{showRuns && <RunHistory name={name} api={api} />}</details>
    <section className="plan-section"><div className="panel-section-title"><h3><ListChecks size={16} /> Task plan</h3>{plan && <span>{completed}/{plan.steps.length}</span>}</div>
      {plan ? <><progress value={completed} max={plan.steps.length} aria-label="Plan completion" /><ol className="plan-steps">{plan.steps.map((step, index) => <li key={index} data-status={step.status}><span className="step-mark">{step.status === "completed" ? <Check size={13} /> : step.status === "in_progress" ? <Loader2 className="spin" size={13} /> : index + 1}</span><div><span>{step.title}</span><small>{step.status.replaceAll("_", " ")}</small></div></li>)}</ol>{plan.question && <p className="waiting-question"><MessageSquare size={15} />{plan.question}</p>}</> : <div className="plan-empty"><svg viewBox="0 0 160 65" fill="none" aria-hidden="true"><path d="M20 33H140" stroke="var(--line)" strokeDasharray="4 5" />{[25,80,135].map((x, i) => <g key={x}><path d={`M${x} 19l14 14-14 14-14-14Z`} fill="var(--surface)" stroke="var(--accent)" opacity={1 - i * .2} /><circle cx={x} cy="33" r="3" fill="var(--accent)" /></g>)}</svg><p>{data?.capabilities?.planning ? "Complex tasks start with a plan. Steps appear here as your agent works." : "Enable planning in Configuration to break complex tasks into clear steps."}</p></div>}
    </section>
    <section className="subagent-section"><div className="panel-section-title"><h3><GitBranch size={16} /> Subagents</h3><span>{children.filter(active).length} active</span></div>
      <button className="delegate-button" disabled={!data?.capabilities?.subagents} onClick={() => setCreating(true)}><Plus size={16} /> Delegate a task<ArrowRight size={14} /></button>
      <div className="worker-creator"><span className="node-glyph"><Sparkles size={16} /></span><strong>{name}<small>Creator</small></strong><Status value={data?.own_status || data?.status} activity={data?.own_activity} /></div>
      <div className="worker-list worker-tree">{children.map(workerRow)}{!children.length && <p className="activity-empty">No current subagents.</p>}</div>
      {!!archived.length && <details className="finished-workers"><summary>Finished subagents ({archived.length})</summary><div className="worker-list">{archived.map(workerRow)}</div></details>}
      {current && <SubagentDetails key={current.id} name={name} id={current.id} api={api} usage={workerUsage(usage, current.id)} onClose={() => setSelected("")} />}
      {error && <p className="error" role="alert">{error}</p>}
    </section><div className="work-panel-foot"><ShieldCheck size={14} /> Up to {data?.capabilities?.max_subagents || 3} parallel workers · scoped by default</div>
    {creating && <DelegateDialog name={name} api={api} capabilities={data.capabilities} onClose={() => setCreating(false)}
      onCreated={(child) => { setCreating(false); setSelected(child.id); refreshWork(); }} />}
  </aside>;
}

export function SubagentDetails({ name, id, api, usage, onClose, onDeleted, standalone = false }) {
  const path = `/v1/agents/${encodeURIComponent(name)}/subagents/${encodeURIComponent(id)}`;
  const [revision, setRevision] = useState(0);
  const live = useLiveData(api, path, 1500, revision);
  const [message, setMessage] = useState(""), [evidence, setEvidence] = useState("");
  const [error, setError] = useState(""), [notice, setNotice] = useState(""), [busy, setBusy] = useState(false);
  const [reviewed, setReviewed] = useState(null);
  const task = reviewed && (!live.data || reviewed.updated >= live.data.updated) ? { ...live.data, ...reviewed } : live.data;
  const details = task?.history_cleared ? null : live.data;
  const thread = details?.messages || [];
  async function act(action, payload) {
    setBusy(true);
    setError("");
    try {
      const result = await api(path + "/" + action, { method: "POST", ...(payload ? { data: payload } : {}) });
      if (action === "messages") setMessage("");
      if (action === "review") {
        setReviewed(result);
        setNotice(result.history_cleared ? "Task history cleared. Verification record kept." : result.review_status === "verified" ? "Verified. Task history kept for reference." : "Task history kept until verification.");
      }
      setRevision((value) => value + 1);
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  async function remove() {
    setBusy(true);
    setError("");
    try { if (await deleteSubagent(api, name, task)) onDeleted(); }
    catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  }
  if (live.error && !task) return <p className="error" role="alert">{live.error}</p>;
  if (!task) return <p role="status">Loading subagent…</p>;
  return <div className="worker-detail"><div className="flex items-center justify-between"><h4>{task.name}</h4>{!standalone && <button className="icon-button" onClick={onClose} aria-label="Close subagent details"><X size={14} /></button>}</div>
        {standalone && <p className="field-note">Creator · {name}</p>}<p>{task.task}</p><Status value={task.status} activity={task.activity} /><div className="grant-list"><ShieldCheck size={14} />{task.access} · {task.scope.length ? task.scope.map((grant) => grant.path).join(", ") : "No file grants"}</div><TokenCount usage={usage} />
        {thread.length > 0 && <div className="worker-thread">{thread.map((entry, index) => <p key={index}><strong>{entry.sender}</strong>{entry.text}</p>)}</div>}
        {task.result && <p className="worker-result">{task.result}</p>}{task.error && <p className="error">{task.error}</p>}
        {!!details?.history?.length && <details className="task-history"><summary>Task history ({details.history.length})</summary><div className="worker-thread">{details.history.map((entry, index) => <p key={index}><strong>{entry.role}</strong>{entry.content}</p>)}</div></details>}
        {task.status === "completed" && <div className="worker-review"><h5>{task.history_cleared ? "Verified · history cleared" : task.review_status === "verified" ? "Verified · history kept" : "Awaiting verification"}</h5>{task.verification && <p className="verification-note">{task.verification}</p>}
          {!task.history_cleared && <><p>History is kept by default while the result is checked and tested.</p><label>Checks and test results<textarea rows={2} maxLength={2000} value={evidence} onChange={(event) => setEvidence(event.target.value)} placeholder="Record what was checked and the outcome…" /></label><div className="review-actions">
            <button className="quiet-button" disabled={busy} onClick={() => act("review", {})}>Keep history</button>
            {task.review_status !== "verified" ? <button className="quiet-button" disabled={busy || !evidence.trim()} onClick={() => act("review", { verified: true, evidence })}><Check size={13} /> Mark verified & keep</button> : <button className="quiet-button" disabled={busy} onClick={() => act("review", { verified: false, evidence })}>Needs more checks</button>}
            <button className="quiet-button" disabled={busy || task.review_status !== "verified"} onClick={() => { if (window.confirm(`Permanently clear ${task.name}'s task, result, tool history and messages? Its verification record will remain.`)) act("review", { clear_history: true }); }}>Clear verified history</button>
          </div></>}{notice && <p role="status">{notice}</p>}</div>}
        {active(task) && <><form className="worker-message" onSubmit={(event) => { event.preventDefault(); if (message.trim()) act("messages", { message }); }}><label>Message subagent<input required maxLength={4000} value={message} onChange={(event) => setMessage(event.target.value)} /></label><button className="icon-button" disabled={busy || !message.trim()} aria-label="Send to subagent"><Send size={16} /></button></form><button className="quiet-button" disabled={busy} onClick={() => act("cancel")}><Square size={12} /> Cancel task</button></>}
        {standalone && <button className="quiet-button" disabled={busy} onClick={remove}><Trash2 size={14} /> Delete subagent</button>}
        {(error || live.error) && <p className="error" role="alert">{error || live.error}</p>}
      </div>;
}

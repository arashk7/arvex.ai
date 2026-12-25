"""Bounded context and private execution evidence; no extra inference calls."""

from contextlib import contextmanager
from hashlib import sha256
import json
import re
import time
from uuid import uuid4

from .settings import ArvexError
from .workflow import WorkflowStore


DEFAULT_CONTEXT_LIMIT = 64_000
_ARTIFACT_LIMIT = 128_000
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens", "total_tokens")


def usage_counts(data, *, claude=False):
    """Normalize provider counters without guessing missing billing information."""
    if not isinstance(data, dict):
        return {}
    result = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        value = data.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    details = data.get("input_tokens_details")
    cached = data.get("cache_read_input_tokens") if claude else details.get("cached_tokens") if isinstance(details, dict) else None
    if type(cached) is int and cached >= 0:
        result["cached_input_tokens"] = cached
    created = data.get("cache_creation_input_tokens") if claude else None
    if type(created) is int and created >= 0:
        result["cache_creation_input_tokens"] = created
    return result


def _call_usage(call):
    usage = call["usage"]
    fields = ("input_tokens", "output_tokens")
    if call.get("provider") in {"claude", "claude_account"}:
        fields += ("cached_input_tokens", "cache_creation_input_tokens")
    tokens = usage.get("total_tokens", sum(usage.get(key, 0) for key in fields))
    reported = "total_tokens" in usage or any(key in usage for key in fields)
    return {"total_tokens": tokens, "calls": 1, "usage_reported_calls": int(reported)}


def _record_token_usage(db, worker, usage):
    db.execute("""INSERT INTO token_usage(worker, total_tokens, calls, usage_reported_calls) VALUES (?, ?, 1, ?)
        ON CONFLICT(worker) DO UPDATE SET total_tokens = total_tokens + excluded.total_tokens,
        calls = calls + 1, usage_reported_calls = usage_reported_calls + excluded.usage_reported_calls""",
               (worker, usage["total_tokens"], usage["usage_reported_calls"]))


def _initialize_token_usage(db):
    lookup = "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'token_usage'"
    if db.execute(lookup).fetchone():
        return
    db.execute("BEGIN IMMEDIATE")
    if db.execute(lookup).fetchone():
        return
    db.execute("""CREATE TABLE token_usage (
        worker TEXT PRIMARY KEY, total_tokens INTEGER NOT NULL,
        calls INTEGER NOT NULL, usage_reported_calls INTEGER NOT NULL
    )""")
    for worker, value in db.execute("SELECT worker, value FROM model_calls"):
        _record_token_usage(db, worker, _call_usage(json.loads(value)))


def _empty_token_usage():
    return {"total_tokens": 0, "calls": 0, "usage_reported_calls": 0}


def _add_token_usage(total, usage):
    for key in total:
        total[key] += usage[key]


def agent_token_usage(agent):
    own, subagents, total = _empty_token_usage(), _empty_token_usage(), _empty_token_usage()
    workers = {}
    store = WorkflowStore(agent)
    if store.path.exists():
        with store.connect() as db:
            _initialize_token_usage(db)
            rows = db.execute("""SELECT usage.*, tasks.id AS task_id FROM token_usage AS usage
                LEFT JOIN tasks ON tasks.id = usage.worker""").fetchall()
        for row in rows:
            _add_token_usage(own if row["worker"] == "main" else subagents, row)
            if row["task_id"] is not None:
                workers[row["task_id"]] = {key: row[key] for key in total}
    _add_token_usage(total, own)
    _add_token_usage(total, subagents)
    return {"own": own, "subagents": subagents, "total": total, "workers": workers}


def project_token_usage(project):
    from .agent import agent_names, load_agent
    from .project_agents import instances

    agents = {}
    total = _empty_token_usage()
    deployments = instances(project)
    for name in agent_names(project):
        try:
            usage = agent_token_usage(load_agent(name, project))
        except (ArvexError, OSError):
            if name not in deployments:
                raise
            continue
        agents[name] = usage
        _add_token_usage(total, usage["total"])
    return {"total": total, "agents": agents}


class ExecutionTrace:
    def __init__(self, agent, *, worker="main", max_calls=32, on_usage=None, channel=None, graph_revision="",
                 record_actions=True, max_cost=None, pricing=None):
        self.store = WorkflowStore(agent)
        self.id, self.worker = uuid4().hex, worker
        if type(max_calls) is not int or not 1 <= max_calls <= 32:
            raise ArvexError("max_model_calls must be between 1 and 32.")
        self.max_calls, self.calls = max_calls, 0
        self.on_usage = on_usage
        self.channel, self.graph_revision = channel, graph_revision
        self.record_actions = record_actions
        self.max_cost, self.pricing, self.cost = max_cost, pricing, 0.0

    @contextmanager
    def run(self):
        from .approval_store import ApprovalPending

        started = time.time()
        with self.store.connect() as db:
            db.execute("INSERT INTO turn_runs(id, channel, revision, started, status) VALUES (?, ?, ?, ?, 'running')",
                       (self.id, self.channel, self.graph_revision, started))
            db.execute("DELETE FROM turn_runs WHERE id NOT IN "
                       "(SELECT id FROM turn_runs WHERE started >= ? ORDER BY started DESC LIMIT 200)",
                       (started - 30 * 86400,))
            db.execute("DELETE FROM run_actions WHERE run_id NOT IN (SELECT id FROM turn_runs)")
        status = "failed"
        try:
            yield
            status = "completed"
        except ApprovalPending:
            status = "waiting"
            raise
        finally:
            with self.store.connect() as db:
                db.execute("UPDATE turn_runs SET status = ?, finished = ? WHERE id = ?", (status, time.time(), self.id))

    def action(self, operation, status, duration):
        if self.channel is not None and self.record_actions:
            with self.store.connect() as db:
                db.execute("INSERT INTO run_actions(run_id, operation, status, duration_seconds) VALUES (?, ?, ?, ?)",
                           (self.id, operation, status, round(duration, 3)))

    def artifact(self, operation, result):
        text = json.dumps(result, ensure_ascii=False)
        identifier = uuid4().hex
        with self.store.connect() as db:
            saved = db.execute("""INSERT INTO tool_artifacts
                SELECT ?, ?, ?, ?, ?, ?, ?, ? WHERE ? = 'main' OR EXISTS (SELECT 1 FROM tasks WHERE id = ?)""",
                               (identifier, self.id, self.worker, time.time(), operation, text[:_ARTIFACT_LIMIT],
                                len(text), sha256(text.encode()).hexdigest(), self.worker, self.worker))
            db.execute("DELETE FROM tool_artifacts WHERE created < ? OR id NOT IN "
                       "(SELECT id FROM tool_artifacts ORDER BY created DESC, id DESC LIMIT 128)", (time.time() - 86400,))
        return identifier if saved.rowcount else None, text

    def read(self, identifier, content):
        try:
            options = json.loads(content or "{}")
        except ValueError:
            raise ArvexError("Artifact options must be a JSON object.") from None
        if (not isinstance(identifier, str) or re.fullmatch(r"[a-f0-9]{32}", identifier) is None
                or not isinstance(options, dict) or options.keys() - {"start", "length"}):
            raise ArvexError("Invalid artifact request.")
        start, length = options.get("start", 0), options.get("length", 4000)
        if type(start) is not int or start < 0 or type(length) is not int or not 1 <= length <= 4000:
            raise ArvexError("Artifact start must be nonnegative and length between 1 and 4,000 characters.")
        with self.store.connect() as db:
            row = db.execute("SELECT content, original_chars, sha256 FROM tool_artifacts "
                             "WHERE id = ? AND run_id = ? AND worker = ? AND created >= ?",
                             (identifier, self.id, self.worker, time.time() - 86400)).fetchone()
        if row is None:
            raise ArvexError("Artifact unavailable for this turn and worker; rerun an authorized read if needed.")
        return {"text": row[0][start:start + length], "next_start": min(start + length, len(row[0])),
                "stored_characters": len(row[0]), "original_characters": row[1],
                "truncated": len(row[0]) < row[1], "sha256": row[2]}

    def call(self, provider, instructions, messages, draft, *, context, **options):
        if self.max_cost is not None and self.cost >= self.max_cost:
            raise ArvexError("The turn reached its configured estimated cost limit.")
        if self.calls >= self.max_calls:
            raise ArvexError("The turn reached its configured model-call limit.")
        self.calls += 1
        started = time.monotonic()
        status = "failed"
        try:
            result = provider.step(instructions, messages, draft, **options)
            status = "completed"
            return result
        finally:
            model = getattr(provider, "model", "unknown")
            source = getattr(provider, "provider", "unknown")
            usage = getattr(provider, "last_usage", None)
            value = {"model": model[:200] if isinstance(model, str) else "unknown", "status": status,
                     "provider": source[:80] if isinstance(source, str) else "unknown",
                     "duration_seconds": round(time.monotonic() - started, 4), "context": context,
                     "usage": {key: count for key, count in usage.items()
                               if key in _TOKEN_FIELDS
                               and type(count) is int and count >= 0} if isinstance(usage, dict) else {}}
            totals = _call_usage(value)
            if self.pricing and "input_tokens" in value["usage"] and "output_tokens" in value["usage"]:
                cost = (value["usage"]["input_tokens"] * self.pricing["input_per_million"]
                        + value["usage"]["output_tokens"] * self.pricing["output_per_million"]) / 1_000_000
                self.cost += cost
                value["estimated_cost_usd"] = round(cost, 9)
            elif self.max_cost is not None:
                # Unknown totals cannot authorize any more calls in this run.
                self.cost = self.max_cost
            if self.on_usage is not None:
                self.on_usage(totals)
            with self.store.connect() as db:
                _initialize_token_usage(db)
                db.execute("INSERT INTO model_calls(run_id, worker, created, value) VALUES (?, ?, ?, ?)",
                           (self.id, self.worker, time.time(), json.dumps(value)))
                _record_token_usage(db, self.worker, totals)
                db.execute("DELETE FROM model_calls WHERE created < ? OR id NOT IN "
                           "(SELECT id FROM model_calls ORDER BY id DESC LIMIT 2000)", (time.time() - 30 * 86400,))


class ContextBuilder:
    """Keep the latest request and loaded skills intact; evict older evidence first."""
    def __init__(self, messages, limit=DEFAULT_CONTEXT_LIMIT):
        if type(limit) is not int or not 16_000 <= limit <= 256_000:
            raise ArvexError("context_limit must be between 16,000 and 256,000 characters.")
        self.limit = limit
        self.entries = [(dict(message), index == len(messages) - 1, None) for index, message in enumerate(messages)]

    def append(self, message, *, pinned=False, artifact=None):
        self.entries.append((message, pinned, artifact))

    @staticmethod
    def text_fields(message):
        # Images have their own upload limits and are counted in provider usage.
        return {key: value for key, value in message.items() if key != "images"}

    def build(self, instructions, draft=None, *, schema=None):
        overhead = len(instructions) + len(draft or "") + len(json.dumps(schema or {}, ensure_ascii=False)) + 2048
        chosen = {index for index, (_, pinned, _) in enumerate(self.entries) if pinned}
        if self.entries:
            chosen.add(len(self.entries) - 1)
        size = overhead + sum(len(self.entries[index][0]["content"]) for index in chosen)
        if size > self.limit:
            raise ArvexError("Required instructions, current request, or latest result exceed context_limit. "
                             "Increase the limit or request a smaller result; mandatory instructions were preserved.")
        omitted = []
        for index in range(len(self.entries) - 1, -1, -1):
            if index in chosen:
                continue
            message, _, artifact = self.entries[index]
            length = len(json.dumps(self.text_fields(message), ensure_ascii=False))
            if size + length <= self.limit:
                chosen.add(index)
                size += length
            elif artifact:
                omitted.append(artifact)
        messages = [message for index, (message, _, _) in enumerate(self.entries) if index in chosen]
        if omitted:
            note = "Earlier tool evidence omitted to fit the context budget. Read using read_artifact: " + ", ".join(omitted[:20])
            # The fixed reserve covers this bounded index and message framing.
            messages.insert(0, {"role": "user", "content": note})
        selected = overhead - 2048 + len(json.dumps([self.text_fields(message) for message in messages], ensure_ascii=False))
        if selected > self.limit:
            raise ArvexError("Context framing exceeds context_limit; increase the limit.")
        return messages, {"limit_characters": self.limit, "selected_characters": selected,
                          "included_messages": len(chosen), "omitted_messages": len(self.entries) - len(chosen)}


class SummaryProvider:
    """Include existing memory recap requests in the same usage and call budget."""
    def __init__(self, provider, trace, context_limit):
        self.provider, self.trace, self.limit = provider, trace, context_limit

    def step(self, instructions, messages, draft):
        messages, context = ContextBuilder(messages, self.limit).build(instructions, draft)
        return self.trace.call(self.provider, instructions, messages, draft, context={**context, "phase": "memory_recap"})


def execution_report(agent):
    store = WorkflowStore(agent)
    if not store.path.exists():
        return {"calls": [], "totals": {"calls": 0, "usage_reported_calls": 0, "duration_seconds": 0}, "retention_days": 30}
    with store.connect() as db:
        rows = db.execute("SELECT run_id, worker, created, value FROM model_calls WHERE created >= ? ORDER BY id DESC LIMIT 2000",
                          (time.time() - 30 * 86400,)).fetchall()
    calls = [{"run_id": row[0], "worker": row[1], "created": row[2], **json.loads(row[3])} for row in rows]
    totals = {"calls": len(calls), "usage_reported_calls": sum(bool(call["usage"]) for call in calls),
              "duration_seconds": round(sum(call["duration_seconds"] for call in calls), 3)}
    if any("estimated_cost_usd" in call for call in calls):
        totals["estimated_cost_usd"] = round(sum(call.get("estimated_cost_usd", 0) for call in calls), 9)
    for key in ("input_tokens", "output_tokens", "cached_input_tokens", "cache_creation_input_tokens"):
        totals[key] = sum(call["usage"].get(key, 0) for call in calls)
    return {"calls": calls[:30], "totals": totals, "retention_days": 30}


def recent_runs(agent):
    store = WorkflowStore(agent)
    if not store.path.exists():
        return []
    now = time.time()
    with store.connect() as db:
        runs = [dict(row) for row in db.execute(
            "SELECT id, channel, revision, started, finished, status FROM turn_runs "
            "WHERE started >= ? ORDER BY started DESC LIMIT 20", (now - 30 * 86400,))]
        for run in runs:
            if run["status"] == "running" and now - run["started"] >= 240:
                run["status"] = "interrupted"
            run["actions"] = [dict(row) for row in db.execute(
                "SELECT operation, status, duration_seconds FROM run_actions WHERE run_id = ? ORDER BY id", (run["id"],))]
            run["model_calls"] = db.execute("SELECT COUNT(*) FROM model_calls WHERE run_id = ?", (run["id"],)).fetchone()[0]
    return runs

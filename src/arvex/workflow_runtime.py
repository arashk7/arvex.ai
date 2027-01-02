"""Execute an immutable workflow graph and persist approval checkpoints."""

from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os

from time import monotonic, time
from types import SimpleNamespace
from uuid import uuid4

from filelock import FileLock

from arvex_server.approval_store import ApprovalStore
from arvex_server.agent_resources import check_tool, context, guardrails
from arvex_server.plugin_runtime import PluginSet
from arvex_server.registry import ID, Registry, private_directory, regular, resource_files, runtime_directory
from arvex_server.settings import ArvexError, read_json, write_json
from arvex_server.structured import parse_json

from . import workflow_definition as definition
from .runtime import _redact, run_agent, state_directory
from .tool_sandbox import open_sandbox

MODEL_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["value", "done", "tool", "arguments"],
                "properties": {"value": {"type": "string"}, "done": {"type": "boolean"},
                               "tool": {"type": "string"}, "arguments": {"type": "string"}}}


class WorkflowLimit(ArvexError):
    def __init__(self, limit, message):
        super().__init__(message)
        self.limit = limit


class Paused(Exception):
    pass


def _storage(agent):
    if not hasattr(agent, "state_dir"):
        return state_directory(agent)
    data = read_json(agent.path / "agent.json")
    identifier = (agent.instance or {}).get("id", data["id"])
    return private_directory(runtime_directory(agent.path, identifier, persistent=True) / "state")


def approvals(agent):
    return ApprovalStore(SimpleNamespace(state_dir=_storage(agent)))


def _paths(agent, identifier):
    if not isinstance(identifier, str) or not ID.fullmatch(identifier):
        raise ArvexError("Provide a valid workflow run ID.")
    root = private_directory(_storage(agent) / "workflow-runs")
    return root / f"{identifier}.json", root / f"{identifier}.jsonl"


def trace(agent, identifier):
    _, journal = _paths(agent, identifier)
    if not journal.exists():
        raise ArvexError("Workflow run was not found.")
    with regular(journal).open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.endswith("\n")]


def _event_safe(value, secrets):
    if isinstance(value, dict):
        return {key: "[redacted]" if key.lower().replace("-", "_") in
                {"token", "authorization", "password", "credentials", "api_key", "secret", "headers"}
                else _event_safe(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_event_safe(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[redacted]")
        return _redact(value, "")
    return value


def _values(entries, values):
    result = {}
    if set(values) - set(entries):
        raise ArvexError("Workflow received an unknown input or output.")
    for key, info in entries.items():
        if key in values or "default" in info:
            value = values.get(key, info.get("default"))
            if not definition.typed(value, info["type"]):
                raise ArvexError(f"Value for '{key}' must have type {info['type']}.")
            result[key] = value
        elif info.get("required", True):
            raise ArvexError(f"Provide a value for '{key}'.")
    return result


def _prepare(root, name, specs, documents, parents=()):
    if name in parents or len(parents) >= 6:
        raise ArvexError("Subworkflows cannot recursively reference themselves or nest more than six levels.")
    if name in documents:
        return
    document = definition.read(root, name)
    if document is None:
        raise ArvexError(f"Workflow '{name}' does not exist.")
    issues = definition.validate(document, specs)
    if issues:
        raise ArvexError(f"Workflow '{name}' cannot run: {issues[0]['message']}")
    documents[name] = document
    for node in document["nodes"]:
        if node["type"] == "Subworkflow":
            target = node["settings"]["name"]
            _prepare(root, target, specs, documents, (*parents, name))
            child = documents[target]
            declared = node.get("ports", {"inputs": {"value": "any"}, "outputs": {"value": "any"}})
            for field in ("inputs", "outputs"):
                ports = {key: item["type"] for key, item in child[field].items()}
                if set(declared[field]) != set(ports) or any(
                        not definition.types_match(type_, ports[key]) for key, type_ in declared[field].items()):
                    raise ArvexError(f"Subworkflow '{target}' does not match the declared {field} on {node['id']}.")


def _agent_digest(agent):
    digest = sha256()
    files = [regular(agent.path / filename) for filename in ("agent.json", "instructions.md")]
    files.extend(resource_files(agent.path / "tools"))
    for path in files:
        digest.update(path.relative_to(agent.path).as_posix().encode() + b"\x00")
        digest.update(sha256(path.read_bytes()).digest())
    data = read_json(agent.path / "agent.json")
    from arvex_server.loop_plan import read_graph as read_loop, node_library, validate_graph

    loop = read_loop(agent.path, data=data)
    loop_types = {node["type"] for node in loop["nodes"] if "type" in node}
    scripts = node_library(agent.path)[0] if loop_types else {}
    validate_graph(loop, scripts)
    revisions = {kind: scripts[kind]["revision"] for kind in sorted(loop_types)}
    loop["nodes"] = [{key: value for key, value in node.items() if key not in {"x", "y"}} for node in loop["nodes"]]
    digest.update(json.dumps([loop, context(agent.path, data), guardrails(agent.path, data)], sort_keys=True).encode())
    if revisions:
        digest.update(json.dumps(revisions, sort_keys=True).encode())
    return digest.hexdigest()


def _dependencies(agent, documents, specs, targets):
    registry = Registry()
    types = {node["type"] for document in documents.values() for node in document["nodes"]}
    plugins = {kind: registry.locate("plugin", specs[kind]["plugin"], specs[kind]["version"]).name
               for kind in types if "plugin" in specs[kind]}
    wnodes = {kind: specs[kind]["revision"] for kind in types if "wnode" in specs[kind]}
    return {"agent": _agent_digest(agent), "plugins": plugins, **({"wnodes": wnodes} if wnodes else {}),
            **({"agents": {name: _agent_digest(target) for name, target in targets.items()}} if targets else {})}

def preflight(agent, workspace, name=None):
    """Report the exact dependencies of a saved workflow without starting it."""
    from .workflow_cli import resolve_agent

    name = definition.bounded_path(agent.path, name).stem
    specs = definition.catalog(agent.path)
    documents = {}
    _prepare(agent.path, name, specs, documents)
    selected = {node["settings"]["agent"] for document in documents.values() for node in document["nodes"]
                if node["type"] == "Agent" and node.get("settings", {}).get("agent")}
    targets = {key: resolve_agent(key, workspace) for key in sorted(selected)}
    types = {node["type"] for document in documents.values() for node in document["nodes"]}
    return {"workflow": name, "graphs": {key: definition.revision(document, execution=True) for key, document in documents.items()},
            "dependencies": _dependencies(agent, documents, specs, targets),
            "plugins": {kind: {"name": specs[kind]["plugin"], "version": specs[kind]["version"]}
                        for kind in sorted(types) if "plugin" in specs[kind]}}


def _frame(document, inputs):
    start = next(node for node in document["nodes"] if node["type"] == "Start")
    return {"inputs": _values(document["inputs"], inputs), "queue": [{"node": start["id"], "input": {}, "state": {}, "forks": []}],
            "joins": {}, "end": None, "next_group": 0, "visits": {}, "steps": 0}


def _context(frame, token, node_input=None, output=None):
    return {"workflow": frame["inputs"], "state": token["state"],
            "input": token["input"] if node_input is None else node_input, "output": output or {}}


def _provider(agent, demo, model, workspace=None):
    if hasattr(agent, "_provider"):
        return agent._provider(demo, model_override=model) if model else agent._provider(demo)
    from .runtime import _provider as single_provider

    override = replace(agent, data={**agent.data, "model": model}) if model else agent
    return single_provider(override, demo, workspace)[0]


def _model(agent, message, config, demo, seconds, workspace=None):
    allowed = config.get("tools", [])
    if demo:
        if allowed and not message.startswith("Observation:"):
            return {"value": message, "done": False, "tool": allowed[0], "arguments": {"value": message}}
        return {"value": message.removeprefix("Observation: "), "done": True, "tool": "", "arguments": {}}
    from arvex_server.profiler import update

    instructions = (config.get("instructions", "Answer the request.") +
                    "\nReturn done=true for a final answer. For a tool call set done=false and supply a JSON object encoded "
                    "as a string in arguments. Only choose from these tools: " + json.dumps(allowed))
    used = len(instructions) + len(json.dumps(MODEL_SCHEMA, ensure_ascii=False)) + len(message)
    update(stage="Thinking", node="Model", context={"selected_characters": used, "limit_characters": None, "included_messages": 1})
    provider = _provider(agent, False, config.get("model"), workspace)
    if hasattr(provider, "request_timeout"):
        provider.request_timeout = min(provider.request_timeout, seconds)
    result = provider.step(
        instructions,
        [{"role": "user", "content": message}], None, schema=MODEL_SCHEMA,
    )
    if not isinstance(result, dict) or type(result.get("done")) is not bool or not isinstance(result.get("value"), str):
        raise ArvexError("The Model node returned an invalid response.")
    if result["done"]:
        return {"value": result["value"], "done": True, "tool": "", "arguments": {}}
    if result.get("tool") not in allowed:
        raise ArvexError("The Model node proposed a tool outside its allowlist.")
    try:
        arguments = parse_json(result["arguments"])
    except (ValueError, KeyError, TypeError):
        raise ArvexError("Model tool arguments must be a JSON object.") from None
    if not isinstance(arguments, dict):
        raise ArvexError("Model tool arguments must be a JSON object.")
    return {**result, "arguments": arguments}


def _tool(agent, workspace, name, arguments, timeout, demo):
    check_tool(guardrails(agent.path), name, name.partition(".")[2])
    if name == "workflow.echo":
        return arguments.get("value")
    if not hasattr(agent, "tools"):
        if demo:
            raise ArvexError("Project filesystem and terminal operations are disabled in offline demo mode.")
        return _legacy_tool(agent, name, arguments)
    tool = agent.tools.get(name)
    if tool is None or not tool.enabled:
        raise ArvexError(f"Tool {name} is unavailable or disabled.")
    if tool.approval != "allow":
        raise ArvexError(f"Tool {name} needs an allowed policy in the agent settings.")
    arguments = tool.arguments(arguments)
    # Workflow runs have nobody to ask, so a policy that needs network approval refuses the tool.
    if sandbox := open_sandbox(workspace):
        try:
            result = sandbox.invoke(tool, arguments, timeout=timeout)
        finally:
            sandbox.close()
    else:
        result = tool.invoke(arguments, workspace, timeout=timeout)
    if result["status"] != "ok":
        raise ArvexError(result["error"])
    return result.get("result")


def _legacy_tool(agent, name, arguments):
    from arvex_clt.tools.file_manager import FILE_OPERATIONS
    from arvex_server.agent_graph import AgentGraph, workflow_settings
    from arvex_server.tools.plugins import PluginServices

    subsystem, _, operation = name.partition(".")
    if not ((subsystem == "filesystem" and operation in FILE_OPERATIONS)
            or (subsystem == "terminal" and operation == "execute")):
        raise ArvexError("Choose workflow.echo or a connected filesystem or terminal operation.")
    settings = workflow_settings(agent)
    if not AgentGraph(settings).allows(subsystem):
        raise ArvexError(f"The {subsystem} tool is disconnected in this agent.")
    path, content = arguments.get("path", "."), arguments.get("content", "")
    if not isinstance(path, str) or not isinstance(content, str):
        raise ArvexError("Legacy tool arguments use string path and content fields.")
    extensions = PluginSet(settings, project=agent.project, definition=agent.path)
    extensions.guard("tool_action", {"operation": operation, "path": path, "content": content})
    with closing(PluginServices(agent)) as service:
        return service.execute(operation, path, content)


def _agent(agent, workspace, message, config, demo, timeout, emit, operation_id):
    if hasattr(agent, "chat_session"):
        with agent.chat_session(demo=demo, connect_mcp=False) as send:
            try:
                return send(message, message_id=operation_id, workflow_options={**config, "timeout": timeout},
                            on_event=lambda event: emit("agent_event", event=event))
            except ArvexError as error:
                if "step limit" in str(error):
                    raise WorkflowLimit("agent_turns", str(error)) from None
                if "time limit" in str(error):
                    raise WorkflowLimit("agent_timeout", str(error)) from None
                raise
    allowed = set(config.get("tools", []))
    data = {**agent.data, "max_steps": min(agent.max_steps, config.get("max_turns", agent.max_steps)),
            "timeout_seconds": min(agent.data.get("timeout_seconds", 240), timeout),
            "workflow_context_limit": config.get("context", 256000)}
    if config.get("model"):
        data["model"] = config["model"]
    effective = replace(agent, data=data, instructions=agent.instructions + "\n" + config.get("instructions", ""),
                        tools={key: item for key, item in agent.tools.items() if key in allowed})
    result = run_agent(effective, message, workspace=workspace, demo=demo, on_event=lambda event: emit("agent_event", event=event))
    if result.status == "step_limit":
        raise WorkflowLimit("agent_turns", result.reason)
    if result.status == "timeout":
        raise WorkflowLimit("agent_timeout", result.reason)
    if result.status != "completed":
        raise ArvexError(result.reason)
    return result.answer


class Execution:
    def __init__(self, agent, workspace, documents, specs, targets, run, emit):
        self.agent, self.workspace, self.documents, self.specs, self.run = agent, workspace, documents, specs, run
        self.emit = emit
        self.targets = targets
        self.started = monotonic()
        self.limits = {key: run["limits"].get(key, spec[2]) for key, spec in definition.LIMITS.items()}
        self.graphs = {}
        for name, document in documents.items():
            outgoing = defaultdict(list)
            links = defaultdict(list)
            for edge in document["edges"]:
                outgoing[edge["from"]].append(edge)
                links[edge["from"]].append(edge["to"])
            self.graphs[name] = ({node["id"]: node for node in document["nodes"]}, outgoing, definition.cyclic_nodes(links))

    def elapsed(self):
        return self.run["elapsed"] + monotonic() - self.started

    def remaining(self):
        value = self.limits["seconds"] - self.elapsed()
        if value <= 0:
            raise WorkflowLimit("workflow_timeout", "Workflow elapsed-time limit reached.")
        return value

    def step(self, node, key, cyclic, frame, name):
        self.remaining()
        local_limits = self.documents[name]["limits"]
        if self.run["steps"] >= self.limits["steps"] or frame["steps"] >= local_limits.get("steps", self.limits["steps"]):
            raise WorkflowLimit("workflow_steps", "Workflow graph-step limit reached.")
        frame["steps"] += 1
        self.run["steps"] += 1
        visits = frame["visits"].get(node, 0) + 1
        frame["visits"][node] = visits
        if cyclic and visits > local_limits.get("cycle_iterations", self.limits["cycle_iterations"]):
            raise WorkflowLimit("cycle_iterations", f"Cycle iteration limit reached at {key}.")
        self.emit("node_started", node=key, step=self.run["steps"], iteration=visits)

    def inputs(self, frame, token, node, document):
        ports, _ = definition.node_ports(node, document, self.specs)
        supplied = dict(token["input"])
        for port, value in node.get("bindings", {}).items():
            supplied[port] = definition.expression(value, _context(frame, token))
        if node["type"] == "End":
            return _values(document["outputs"], supplied)
        return _values({port: {"type": type_} for port, type_ in ports.items()}, supplied)

    def node(self, frame, token, node, values, key):
        from arvex_server.profiler import update

        kind, config = node["type"], node.get("settings", {})
        stage = {"Model": "Thinking", "Agent": "Thinking", "Tool": "Calling tool", "Approval": "Reviewing",
                 "Condition": "Routing", "Fan-out": "Routing", "Join": "Joining", "Transform": "Transforming",
                 "Subworkflow": "Running workflow", "Start": "Starting", "End": "Finishing"}.get(kind, "Running Python")
        update(stage=stage, node=node.get("label") or self.specs[kind]["label"])
        value = values.get("value")
        seconds = min(config.get("timeout", 240), self.remaining())
        demo = self.run["demo"]
        if kind == "Start":
            return frame["inputs"]
        if kind in ("Fan-out", "Join", "End"):
            return values
        if kind in ("Transform", "Condition"):
            result = definition.expression(config["expression"], _context(frame, token, values))
            if kind == "Condition" and type(result) is not bool:
                raise ArvexError("Condition expressions must return a boolean.")
            return {"value": result}
        if kind == "Approval":
            wait = self.run.get("approval")
            if wait is None:
                identifier = approvals(self.agent).offer_workflow(self.run["id"], config["prompt"])
                self.run["approval"] = {"id": identifier, "node": key, "prompt": config["prompt"]}
                self.emit("approval_pending", **self.run["approval"])
                raise Paused()
            if "decision" not in wait or wait["node"] != key:
                raise ArvexError("Resume the workflow from its current approval.")
            self.emit("approval_resolved", node=key, approved=wait["decision"])
            self.run["approval"] = None
            return {"value": value, "approved": wait["decision"]}
        if kind == "Subworkflow":
            name = config["name"]
            if "sub" not in token:
                token["sub"] = _frame(self.documents[name], values)
            return self.advance(name, token["sub"], key + "/")
        if kind == "Model":
            return _model(self.agent, values["message"], config, demo, seconds, self.workspace)
        if kind == "Tool":
            return {"value": _tool(self.agent, self.workspace, config["name"], values["arguments"], seconds, demo)}
        if kind == "Agent":
            agent = self.targets.get(config.get("agent"), self.agent)
            return {"value": _agent(agent, self.workspace, values["message"], config, demo, seconds,
                                    lambda event_type, **fields: self.emit(event_type, node=key, agent=agent.name, **fields),
                                    f"{self.run['id']}-{self.run['steps']}")}
        plugin = self.specs[kind]
        if "wnode" in plugin:
            from .wnodes import invoke

            return invoke(plugin, values, config, timeout=seconds)
        binding = {"version": plugin["version"], "settings": config}
        worker = PluginSet({"plugins": {plugin["plugin"]: binding}}, project=self.workspace, check=self.remaining)
        return worker.invoke(plugin["plugin"], "workflow_node", {"type": plugin["node_type"], "inputs": values},
                             timeout=seconds)

    def routes(self, node, outgoing, output, scopes, failed):
        if failed:
            return [edge for edge in outgoing if edge.get("error")]
        normal = [edge for edge in outgoing if not edge.get("error")]
        if node["type"] == "Fan-out":
            return normal
        matching, default = [], None
        for edge in normal:
            if edge.get("default"):
                default = edge
                continue
            if node["type"] == "Approval" and output.get("approved") is False and "when" not in edge:
                continue
            condition = definition.expression(edge.get("when", True), scopes)
            if type(condition) is not bool:
                raise ArvexError(f"Condition on edge {edge['id']} must return a boolean.")
            if condition:
                matching.append(edge)
        if len(matching) > 1:
            raise ArvexError("Routing error: multiple conditions matched.")
        if matching:
            return matching
        if default is not None:
            return [default]
        if node["type"] == "Approval" and output.get("approved") is False:
            raise ArvexError("Workflow approval was denied and no denial route matched.")
        raise ArvexError("Routing error: no condition matched and no default is connected.")

    def join(self, frame, token, config):
        if not token["forks"] or token["forks"][-1]["join"] != token["node"]:
            raise ArvexError("Join received a path outside its matching Fan-out.")
        fork = token["forks"][-1]
        entry = frame["joins"].setdefault(str(fork["group"]), {"arrivals": [], "done": False})
        if entry["done"]:
            return None
        arrivals = entry["arrivals"]
        arrivals.append(token)
        policy = config.get("policy", "all")
        if policy == "all" and len(arrivals) < fork["count"]:
            return None
        if policy == "any":
            # The first branch to arrive cancels the queued siblings in this group.
            frame["queue"][:] = [item for item in frame["queue"]
                                 if not any(group["group"] == fork["group"] for group in item["forks"])]
        state = dict(fork["base"])
        changed = {}
        conflicts = config.get("conflicts", "error")
        for branch in sorted(arrivals, key=lambda item: item["forks"][-1]["index"]):
            for key, value in branch["state"].items():
                if key in fork["base"] and fork["base"][key] == value:
                    continue
                if key in changed and changed[key] != value:
                    if conflicts == "error":
                        raise ArvexError(f"Join has conflicting state assignments for {key}.")
                    if conflicts == "first":
                        continue
                changed[key] = value
        state.update(changed)
        entry["done"] = True
        entry["arrivals"] = []
        first = sorted(arrivals, key=lambda item: item["forks"][-1]["index"])[0]
        return {**first, "state": state, "forks": first["forks"][:-1]}

    def advance(self, name, frame, prefix=""):
        document = self.documents[name]
        nodes, outgoing, cyclic = self.graphs[name]
        while frame["queue"]:
            token = frame["queue"].pop(0)
            identifier = token["node"]
            node, key = nodes[identifier], prefix + identifier
            kind = node["type"]
            if kind == "Join":
                token = self.join(frame, token, node.get("settings", {}))
                if token is None:
                    continue
            if not token.get("started"):
                self.step(identifier, key, identifier in cyclic, frame, name)
                token["started"] = True
            if kind == "End" and token["forks"]:
                raise ArvexError("A fan-out branch reached End before its Join.")
            failed = False
            values = {}
            retry = node.get("settings", {}).get("retries", 0) if kind == "Model" else 0
            for attempt in range(retry + 1):
                started = monotonic()
                try:
                    values = self.inputs(frame, token, node, document)
                    output = self.node(frame, token, node, values, key)
                    if monotonic() - started > node.get("settings", {}).get("timeout", 900):
                        raise WorkflowLimit("node_timeout", f"Timeout reached at {key}.")
                    _, ports = definition.node_ports(node, document, self.specs)
                    if kind != "End" and (not isinstance(output, dict) or set(output) - set(ports)
                            or (kind != "Start" and set(output) != set(ports))
                            or any(not definition.typed(item, ports[port]) for port, item in output.items())):
                        raise ArvexError("Node returned values that do not match its output ports.")
                    try:
                        if len(json.dumps(output, allow_nan=False).encode()) > 128_000:
                            raise ArvexError("Node output exceeded 128 KB.")
                    except (TypeError, ValueError, RecursionError):
                        raise ArvexError("Node outputs must contain finite JSON values.") from None
                    self.remaining()
                    break
                except Paused:
                    frame["queue"].insert(0, token)
                    raise
                except WorkflowLimit:
                    self.remaining()
                    raise
                except (ArvexError, OSError) as reason:
                    self.remaining()
                    if attempt < retry:
                        self.emit("node_retry", node=key, attempt=attempt + 1, error=str(reason))
                        continue
                    failed = True
                    output = {"error": {"message": str(reason)}}
                    self.emit("node_error", node=key, error=str(reason))
            scope = _context(frame, token, values, output)
            if not failed:
                updates = {field: definition.expression(spec, scope) for field, spec in node.get("assign", {}).items()}
                token["state"].update(updates)
                self.emit("node_completed", node=key, output=output)
            if kind == "End" and not failed:
                if frame["end"] is not None:
                    raise ArvexError("More than one path reached End.")
                frame["end"] = output
                continue
            routes = self.routes(node, outgoing[identifier], output, scope, failed)
            if not routes:
                raise ArvexError(output["error"]["message"])
            group = frame["next_group"]
            if kind == "Fan-out" and not failed:
                frame["next_group"] += 1
            for index, edge in enumerate(routes):
                forks = deepcopy(token["forks"])
                if kind == "Fan-out" and not failed:
                    forks.append({"group": group, "join": node["settings"]["join"], "index": index,
                                  "count": len(routes), "base": deepcopy(token["state"])})
                carried = {edge["in"]: output[edge["out"]]} if edge["out"] in output else {}
                self.emit("edge_taken", edge=prefix + edge["id"], source=key, target=prefix + edge["to"],
                          label=edge.get("label", ""), branch=index + 1 if kind == "Fan-out" else None)
                frame["queue"].append({"node": edge["to"], "input": carried, "state": deepcopy(token["state"]), "forks": forks})
        if frame["end"] is None:
            raise ArvexError("The workflow stopped before reaching End. Check the join routes.")
        return frame["end"]


def cancel_paused(agent, run_id):
    checkpoint, _ = _paths(agent, run_id)
    with FileLock(checkpoint.with_suffix(".lock"), timeout=0, mode=0o600):
        state = read_json(regular(checkpoint))
        if state["status"] != "paused":
            raise ArvexError("Only a workflow paused for approval can be cancelled.")
        state.pop("frame", None)
        state.pop("approval", None)
        state["status"] = "cancelled"
        write_json(checkpoint, state)
        approvals(agent).cancel_workflow(run_id)


def run(agent, *, workspace, inputs=None, name=None, demo=False, run_id=None, on_event=None):
    from arvex_server.profiler import track, waiting

    with track(agent, "Workflow"):
        result = _run(agent, workspace=workspace, inputs=inputs, name=name, demo=demo, run_id=run_id, on_event=on_event)
        if result["status"] == "paused":
            waiting()
        return result


def _run(agent, *, workspace, inputs=None, name=None, demo=False, run_id=None, on_event=None):
    if not workspace.is_dir():
        raise ArvexError("Choose an existing workflow workspace directory.")
    identifier = run_id or uuid4().hex
    name = definition.bounded_path(agent.path, name).stem
    checkpoint, journal = _paths(agent, identifier)
    with FileLock(checkpoint.with_suffix(".lock"), timeout=0, mode=0o600):
        specs, documents = definition.catalog(agent.path, include_source=True), {}
        if run_id is not None:
            if not checkpoint.is_file():
                raise ArvexError("Workflow run was not found.")
            state = read_json(regular(checkpoint))
            if state["status"] != "paused" or not state.get("approval"):
                raise ArvexError("Only runs paused for approval can be resumed.")
            name = state["name"]
        _prepare(agent.path, name, specs, documents)
        revisions = {key: definition.revision(document, execution=True) for key, document in documents.items()}
        from .workflow_cli import resolve_agent

        target_names = {node["settings"]["agent"] for document in documents.values() for node in document["nodes"]
                        if node["type"] == "Agent" and node.get("settings", {}).get("agent")}
        targets = {name: resolve_agent(name, workspace) for name in sorted(target_names)}
        dependencies = _dependencies(agent, documents, specs, targets)
        if run_id is not None:
            if revisions != state["revisions"] or dependencies != state["dependencies"] or str(workspace) != state["workspace"]:
                raise ArvexError("Execution settings changed after this run paused. Start a new run.")
            state["approval"]["decision"] = approvals(agent).consume_workflow(state["approval"]["id"], identifier)
        else:
            state = {"name": name, "id": identifier, "demo": demo, "revisions": revisions, "dependencies": dependencies,
                     "steps": 0, "elapsed": 0,
                     "workspace": str(workspace), "limits": documents[name]["limits"], "frame": _frame(documents[name], inputs or {})}
        state["status"] = "running"
        # A crashed action may already have side effects. Only explicit approval checkpoints are resumable.
        write_json(checkpoint, state)
        agent_data = read_json(agent.path / "agent.json")
        secrets = [os.environ.get("OPENAI_API_KEY", "").strip()]
        secrets += [os.environ.get(value.removeprefix("env:"), "").strip()
                    for value in agent_data.get("secret_refs", {}).values() if isinstance(value, str)]
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
        with os.fdopen(os.open(journal, flags, 0o600), "a", encoding="utf-8") as stream:
            def emit(kind, **fields):
                event = _event_safe({"type": kind, "run_id": identifier, "time": time(), **fields}, tuple(filter(None, secrets)))
                stream.write(json.dumps(event, allow_nan=False, ensure_ascii=False) + "\n")
                stream.flush()
                if on_event:
                    on_event(event)

            execution = Execution(agent, workspace, documents, specs, targets, state, emit)
            emit("run_resumed" if run_id else "run_started", limits=execution.limits)
            result = {"run_id": identifier, "status": "completed"}
            try:
                result["outputs"] = execution.advance(name, state["frame"])
            except Paused:
                result.update(status="paused", approval=state["approval"])
            except WorkflowLimit as error:
                result.update(status="failed", limit=error.limit, error=str(error))
            except (ArvexError, OSError) as error:
                result.update(status="failed", error=str(error))
            state["elapsed"], state["status"] = execution.elapsed(), result["status"]
            result["steps"] = state["steps"]
            if state["status"] != "paused":
                state.pop("frame", None)
                state.pop("approval", None)
            write_json(checkpoint, state)
            emit("run_finished", **{key: value for key, value in result.items() if key != "run_id"})
            return _event_safe(result, tuple(filter(None, secrets)))

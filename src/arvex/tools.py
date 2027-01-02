"""Validate explicitly registered tools and invoke trusted Python in a bounded child."""

import ast
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic

from jsonschema import Draft202012Validator, SchemaError

from arvex_server.registry import regular, valid_name
from arvex_server.settings import ArvexError
from arvex_server.structured import parse_json, validate_json


APPROVALS = ("ask", "allow", "deny")
_ENTRY = re.compile(r"tools/([A-Za-z_][A-Za-z0-9_]*\.py):([A-Za-z_][A-Za-z0-9_]*)")
_MAX_OUTPUT = 24_000
MAX_DIAGNOSTIC = 8_000
_MAX_SOURCE = 128_000
DEFAULT_TIMEOUT, MAX_TIMEOUT = 30, 600


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict
    enabled: bool
    approval: str
    timeout: int = field(default=DEFAULT_TIMEOUT, kw_only=True)

    def arguments(self, value):
        if not isinstance(value, dict):
            raise ArvexError("Tool arguments must be a JSON object.")
        return validate_json(value, self.parameters, error=f"Arguments do not match the schema for {self.name}.")


@dataclass(frozen=True)
class AgentTool(ToolSpec):
    agent_path: Path

    def template(self):
        from .config import load_agent
        return load_agent(self.agent_path)

    def invoke(self, arguments, workspace, *, timeout, cancelled=None):
        raise ArvexError("Delegate to this agent from an Agent Loop.")


def _run_worker(command, request, *, timeout, cancelled=None, **options):
    """Run the tool in its own process group so a stop also reaches the commands it started."""
    ends = monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.PIPE, start_new_session=os.name == "posix", **options) as process:
        try:
            pending = request
            while True:
                if cancelled is not None and cancelled.is_set():
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    process.communicate(pending, timeout=max(.01, min(.2, ends - monotonic())))
                    return process.returncode
                except subprocess.TimeoutExpired:
                    pending = None  # communicate keeps the unsent remainder of the first request.
                    if monotonic() >= ends:
                        raise
        finally:
            if process.returncode is None:
                try:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass


@dataclass(frozen=True)
class Tool(ToolSpec):
    entry: str
    function: str
    source_path: Path
    source: str

    def invoke(self, arguments, workspace, *, timeout, cancelled=None):
        request = json.dumps({"source": self.source, "file": str(self.source_path), "function": self.function,
                              "arguments": arguments, "workspace": str(workspace)}, allow_nan=False).encode()
        # Tool code is trusted developer code. The child gets a dedicated result
        # channel so stdout/stderr cannot be mistaken for its returned value.
        env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if name in os.environ}
        with TemporaryFile() as output, TemporaryFile() as stdout, TemporaryFile() as stderr:
            command = [sys.executable, "-I", str(Path(__file__).with_name("_tool_worker.py")), str(output.fileno())]
            try:
                status = _run_worker(command, request, timeout=timeout, cancelled=cancelled, stdout=stdout, stderr=stderr,
                                     pass_fds=(output.fileno(),), cwd=workspace, env=env)
            except subprocess.TimeoutExpired:
                stopped = cancelled is not None and cancelled.is_set()
                result = {"status": "tool_error", "error": "The run was interrupted." if stopped else "The tool exceeded its time limit."}
            except OSError:
                result = {"status": "tool_error", "error": "The Python tool process could not start."}
            else:
                output.seek(0)
                result = tool_response(status, output.read(_MAX_OUTPUT + 1))
            for name, stream in (("stdout", stdout), ("stderr", stderr)):
                stream.seek(0)
                contents = stream.read(MAX_DIAGNOSTIC + 1)
                if contents:
                    result[name] = contents[:MAX_DIAGNOSTIC].decode("utf-8", errors="replace")
                    if len(contents) > MAX_DIAGNOSTIC:
                        result[name] += "\n[Output truncated]"
        return result


def tool_response(return_code, raw):
    if return_code or len(raw) > _MAX_OUTPUT:
        return {"status": "tool_error", "error": "The Python tool failed or returned too much data."}
    try:
        result = parse_json(raw)
    except (ValueError, RecursionError):
        return {"status": "tool_error", "error": "The Python tool returned an invalid response."}
    if isinstance(result, dict) and set(result) == {"result"}:
        return {"status": "ok", **result}
    if isinstance(result, dict) and set(result) == {"error"} and isinstance(result["error"], str):
        return {"status": "tool_error", "error": result["error"]}
    return {"status": "tool_error", "error": "The Python tool returned an invalid response."}


def load_tools(root, settings):
    if not isinstance(settings, dict) or len(settings) > 24:
        raise ArvexError("tools must be an object with at most 24 registered tools.")
    if (root / "tools").is_symlink():
        raise ArvexError("The tools directory cannot be a symbolic link.")
    tools = {}
    for name, spec in settings.items():
        valid_name(name)
        if not isinstance(spec, dict) or spec.keys() - {"entry", "agent", "description", "parameters", "enabled", "approval", "timeout_seconds"}:
            raise ArvexError(f"Invalid tool registration for {name}.")
        entry = spec.get("entry")
        match = _ENTRY.fullmatch(entry) if isinstance(entry, str) else None
        description = spec.get("description")
        enabled = spec.get("enabled", True)
        approval = spec.get("approval", "ask")
        if not isinstance(description, str) or not description.strip() or len(description) > 600:
            raise ArvexError(f"Tool {name} needs a description of 1–600 characters.")
        if type(enabled) is not bool or approval not in APPROVALS:
            raise ArvexError(f"Tool {name} needs a boolean enabled flag and ask, allow, or deny approval.")
        timeout = spec.get("timeout_seconds", DEFAULT_TIMEOUT)
        if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
            raise ArvexError(f"Tool {name} timeout_seconds must be an integer from 1 to {MAX_TIMEOUT}.")
        parameters = spec.get("parameters")
        if (not isinstance(parameters, dict) or parameters.get("type") != "object"
                or parameters.get("additionalProperties") is not False
                or not isinstance(parameters.get("properties"), dict) or "workspace" in parameters["properties"]):
            raise ArvexError(f"Tool {name} parameters need an object schema, explicit properties, and additionalProperties false. workspace is reserved.")
        try:
            Draft202012Validator.check_schema(parameters)
        except (SchemaError, RecursionError):
            raise ArvexError(f"Tool {name} has an invalid JSON schema.") from None
        if "agent" in spec:
            reference = spec["agent"]
            if (not isinstance(reference, str) or not reference.startswith("subagents/") or "entry" in spec
                    or set(parameters["properties"]) != {"task"} or parameters.get("required") != ["task"]):
                raise ArvexError(f"Tool {name} needs one bundled subagents/NAME template and a required task.")
            template = root / "subagents" / valid_name(reference.removeprefix("subagents/"))
            if template.parent.is_symlink() or template.is_symlink() or not template.is_dir():
                raise ArvexError(f"Subagent template is unavailable for {name}.")
            tools[name] = AgentTool(name, description, parameters, enabled, approval, template)
            continue
        if not match:
            raise ArvexError(f"Tool {name} needs an entry such as tools/example.py:run.")
        source_file = regular(root / "tools" / match[1])
        if source_file.stat().st_size > _MAX_SOURCE:
            raise ArvexError(f"Tool {name} source must be at most 128 KB.")
        try:
            source = source_file.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=entry)
        except (SyntaxError, UnicodeError, RecursionError):
            raise ArvexError(f"Tool {name} needs valid UTF-8 Python source in {match[1]}.") from None
        if not any(isinstance(node, ast.FunctionDef) and node.name == match[2] for node in tree.body):
            raise ArvexError(f"Tool {name} needs a top-level synchronous function named {match[2]}.")
        tools[name] = Tool(name, description, parameters, enabled, approval, entry, match[2], source_file, source, timeout=timeout)
    return tools

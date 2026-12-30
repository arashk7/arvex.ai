"""Versioned JSON plugin calls. Only the isolated worker imports plugin code."""

import json
from pathlib import Path
from tempfile import TemporaryFile
import time

from arvex_clt.tools.permissions import ApprovalRequest
from arvex_clt.tools.terminal import run_process

from .registry import API_VERSION, Registry, check_activation, regular
from .settings import ArvexError, read_json
from .structured import parse_json, validate_json


WORKER = r'''
import contextlib
import ctypes
import importlib
import io
import json
import resource
import sys

for key, ceiling in ((resource.RLIMIT_AS, 256 * 1024**2), (resource.RLIMIT_CPU, 5),
                     (resource.RLIMIT_FSIZE, 1024**2), (resource.RLIMIT_NOFILE, 64),
                     (resource.RLIMIT_NPROC, 0), (resource.RLIMIT_CORE, 0)):
    resource.setrlimit(key, (ceiling, ceiling))

# Install the filter before importing untrusted code. A worker cannot spawn or
# replace a process, acquire network sockets, or enter another namespace.
seccomp = ctypes.CDLL('libseccomp.so.2')
seccomp.seccomp_init.argtypes = [ctypes.c_uint32]
seccomp.seccomp_init.restype = ctypes.c_void_p
seccomp.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
seccomp.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
seccomp.seccomp_load.argtypes = [ctypes.c_void_p]
seccomp.seccomp_release.argtypes = [ctypes.c_void_p]
filter_ = seccomp.seccomp_init(0x7fff0000)
if not filter_:
    raise SystemExit(75)
for name in (b'execve', b'execveat', b'clone', b'clone3', b'fork', b'vfork', b'socket', b'socketpair',
             b'io_uring_setup', b'io_uring_enter', b'io_uring_register', b'ptrace', b'process_vm_writev',
             b'unshare', b'setns', b'mount', b'move_mount', b'open_by_handle_at'):
    number = seccomp.seccomp_syscall_resolve_name(name)
    if number >= 0 and seccomp.seccomp_rule_add(filter_, 0x00050001, number, 0) != 0:
        raise SystemExit(75)
if seccomp.seccomp_load(filter_) != 0:
    raise SystemExit(75)
seccomp.seccomp_release(filter_)

job = json.load(sys.stdin)
try:
    sys.path[:0] = ['/sdk', '/plugin/src', *['/plugin/vendor/' + wheel for wheel in job['dependencies']]]
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        module, name = job['entry'].split(':')
        result = getattr(importlib.import_module(module), name)(job['request'])
        encoded = json.dumps({'result': result}, ensure_ascii=True, allow_nan=False)
    print(encoded)
except Exception:
    print('{"error":"Plugin failed while handling the request."}')
'''


def plugin_worker(directory, entry, dependencies, request, *, timeout=8):
    sandbox = Path("/usr/bin/bwrap")
    python = Path("/usr/bin/python3")
    sdk = Path(__file__).resolve().parents[1] / "arvex" / "plugin.py"
    if not sandbox.is_file() or not python.is_file():
        raise ArvexError("Python plugins require Linux Bubblewrap, the system Python, and libseccomp.")
    payload = json.dumps({"entry": entry, "dependencies": dependencies, "request": request}, allow_nan=False).encode()
    if len(payload) > 160_000:
        raise ArvexError("Plugin input exceeded its size limit.")
    command = [str(sandbox), "--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
               "--clearenv", "--setenv", "LANG", "C.UTF-8", "--setenv", "HOME", "/tmp",
               "--ro-bind", "/usr/lib", "/usr/lib", "--symlink", "usr/lib", "/lib",
               "--ro-bind-try", "/usr/lib64", "/usr/lib64", "--symlink", "usr/lib64", "/lib64",
               "--ro-bind", str(python.resolve()), "/usr/bin/python",
               "--ro-bind", str(sdk), "/sdk/arvex/plugin.py",
               "--ro-bind", str(directory), "/plugin", "--dev", "/dev", "--proc", "/proc",
               "--size", str(8 * 1024 * 1024), "--tmpfs", "/tmp",
               "--chdir", "/tmp", "--remount-ro", "/", "--", "/usr/bin/python", "-I", "-S", "-B", "-c", WORKER]
    with TemporaryFile() as stdin:
        stdin.write(payload)
        stdin.seek(0)
        result = run_process(command, timeout=min(8, timeout), stdin=stdin, env={}, output_limit=64_000)
    if result["timed_out"] or result["truncated"]:
        raise ArvexError("The isolated plugin exceeded its execution or output limit.")
    if result["exit_code"]:
        raise ArvexError("The isolated plugin worker could not start or complete. Check Bubblewrap and libseccomp.")
    try:
        value = parse_json(result["output"])
    except (ValueError, RecursionError):
        raise ArvexError("The isolated plugin returned an invalid response.") from None
    if not isinstance(value, dict) or set(value) != {"result"}:
        raise ArvexError("The plugin failed while handling the request.")
    return value["result"]


class PluginSet:
    def __init__(self, data, *, project, confirm=None, trace=None, check=None, definition=None, arguments=None):
        self.project, self.confirm, self.trace, self.check = project, confirm, trace, check
        self.enabled = {}
        self.local = {}
        self.arguments = arguments or {}
        self.registry = Registry()
        for name, binding in data.get("plugins", {}).items():
            directory = self.registry.locate("plugin", name, binding["version"])
            manifest = read_json(regular(directory / "plugin.json"))
            if manifest.get("api_version") != API_VERSION or manifest.get("name") != name or manifest.get("version") != binding["version"]:
                raise ArvexError(f"Installed plugin {name} has an incompatible or changed manifest.")
            check_activation(manifest)
            self.enabled[name] = (directory, manifest, binding.get("settings", {}))
        if definition is not None and data.get("studio_components"):
            from .studio import SECTIONS, active_components

            for item in active_components(definition, data):
                key = "studio-" + item["id"].replace(".", "-")
                stage = SECTIONS[item["section"]][1]
                manifest = {"entry_points": {stage: "studio_component:run"}, "dependencies": []}
                if stage == "tool":
                    manifest["tools"] = {"run": {"description": item["name"], "inputSchema": {
                        "type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"],
                        "additionalProperties": False}}}
                self.enabled[key] = (definition, manifest, item["settings"])
                self.local[key] = item["id"]

    def hosts(self, stage):
        return [name for name, (_, manifest, _) in self.enabled.items() if stage in manifest["entry_points"]]

    def invoke(self, name, stage, payload, *, timeout=None):
        if self.check:
            self.check()
        directory, manifest, settings = self.enabled[name]
        if stage not in manifest["entry_points"]:
            raise ArvexError(f"Plugin {name} does not implement {stage}.")
        started = time.monotonic()
        status = "failed"
        try:
            request = {"api_version": API_VERSION, "stage": stage, "settings": settings, "payload": payload,
                       "arguments": self.arguments}
            if name in self.local:
                from .studio import invoke_component

                result = invoke_component(directory, self.local[name], request, plugin_worker)
            else:
                options = {} if timeout is None else {"timeout": timeout}
                result = plugin_worker(directory, manifest["entry_points"][stage], manifest["dependencies"], request, **options)
            if self.check:
                self.check()
            status = "completed"
            return result
        finally:
            if self.trace is not None:
                self.trace.action(f"plugin:{name}:{stage}", status, time.monotonic() - started)

    def notify(self, stage, payload):
        for name in self.hosts(stage):
            result = self.invoke(name, stage, payload)
            if stage == "observe" and self.trace and name in self.local and isinstance(result, dict):
                label = result.get("label")
                if isinstance(label, str) and label.isprintable():
                    self.trace.action("annotation:" + label[:120], "completed", 0)

    def guard(self, stage, payload):
        for name in self.hosts(stage):
            decision = self.invoke(name, stage, payload)
            if isinstance(decision, dict) and decision.get("decision") == "allow":
                continue
            if isinstance(decision, dict) and decision.get("decision") == "approve":
                request = ApprovalRequest(f"plugin_{stage}", self.project, json.dumps(payload, ensure_ascii=False),
                                          f"Plugin {name} requests human review.")
                if self.confirm is not None and self.confirm(request) is True:
                    continue
            raise ArvexError(f"Plugin {name} blocked {stage}.")

    def tools(self):
        return {f"{name}/{tool}": definition for name in self.hosts("tool")
                for tool, definition in self.enabled[name][1]["tools"].items()}

    def call_tool(self, target, content):
        definition = self.tools().get(target)
        if definition is None:
            raise ArvexError("Choose a tool from the enabled plugin catalog.")
        try:
            arguments = parse_json(content)
        except (ValueError, RecursionError):
            raise ArvexError("Plugin tool arguments must be a JSON object.") from None
        if not isinstance(arguments, dict):
            raise ArvexError("Plugin tool arguments must be a JSON object.")
        validate_json(arguments, definition["inputSchema"], error="Plugin tool arguments do not match its schema.")
        name, _, tool = target.partition("/")
        return self.invoke(name, "tool", {"tool": tool, "arguments": arguments})

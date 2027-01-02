"""Run a portable agent's registered Python tools inside the workspace's local sandbox policy."""

from base64 import b64decode
from functools import lru_cache
from pathlib import Path

from arvex_clt.sandbox import ToolExecutor, load_config
from arvex_server.settings import ArvexError

from .tools import MAX_DIAGNOSTIC, tool_response


@lru_cache(maxsize=1)
def _runner():
    return Path(__file__).with_name("_tool_worker.py").read_text(encoding="utf-8")


def sandbox_policy(workspace):
    """Use the workspace's own policy, or the nearest project above it that enables one.

    A run inside a subfolder must not escape the sandbox its project asked for.
    """
    workspace = Path(workspace)
    for directory in (workspace, *workspace.parents):
        if (directory / ".arvex" / "sandbox.json").is_symlink() or (directory / ".arvex" / "sandbox.json").exists():
            return load_config(directory)
    return None


class ToolSandbox:
    """One lazily started container shared by a run, its tools and its subagents."""

    def __init__(self, workspace, config, *, confirm=None):
        self.workspace, self.config, self.confirm = workspace, config, confirm
        self.executor = None

    def _open(self):
        manager = self.executor.manager if self.executor is not None else None
        if manager is not None and (manager.closed or manager.expiring()):
            self.executor.close()
            self.executor = None
        if self.executor is None:
            try:
                self.executor = ToolExecutor(self.workspace, self.config, confirm=self.confirm)
            except OSError as error:
                raise ArvexError("Cannot securely prepare local sandbox state; the tool was not run.") from error
        return self.executor

    def invoke(self, tool, arguments, *, timeout, cancelled=None):
        """Return the same result shape as ``Tool.invoke``. Never falls back to the host."""
        try:
            reply = self._open().invoke({"runner": _runner(), "source": tool.source, "file": tool.entry.partition(":")[0],
                                         "function": tool.function, "arguments": arguments},
                                        timeout=max(.1, timeout), cancelled=cancelled)
            streams = {name: b64decode(reply[name], validate=True) for name in ("response", "stdout", "stderr")}
        except ArvexError as error:
            stopped = cancelled is not None and cancelled.is_set()
            return {"status": "tool_error", "error": "The run was interrupted." if stopped else str(error)}
        except (KeyError, TypeError, ValueError):
            return {"status": "tool_error", "error": "The sandbox returned an invalid tool response."}
        if reply.get("timed_out"):
            result = {"status": "tool_error", "error": "The tool exceeded its time limit."}
        else:
            result = tool_response(reply.get("exit_code"), streams["response"])
        for name in ("stdout", "stderr"):
            if contents := streams[name]:
                result[name] = contents[:MAX_DIAGNOSTIC].decode("utf-8", errors="replace")
                if len(contents) > MAX_DIAGNOSTIC:
                    result[name] += "\n[Output truncated]"
        return result

    def close(self):
        """Save the change set and remove the container. Return what there is to review."""
        if self.executor is None:
            return None
        manager = self.executor.manager
        self.executor.close()
        return {"session": manager.id, "changes": manager.change_count} if manager.change_count else None


def open_sandbox(workspace, *, confirm=None):
    if workspace is None:
        return None
    config = sandbox_policy(workspace)
    return ToolSandbox(workspace, config, confirm=confirm) if config is not None and config.enabled else None

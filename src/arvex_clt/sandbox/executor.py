"""Authorize on the host, execute in isolation, return structured results."""

from hashlib import sha256
import json
from threading import Event, Thread
import time

from ..errors import ArvexError
from .config import SandboxConfig
from .manager import SandboxManager
from .permissions import PermissionManager


class ToolExecutor:
    def __init__(self, project, config, *, config_dir=None, confirm=None, client=False, backend=None):
        self.config = SandboxConfig.parse(config.__dict__ if isinstance(config, SandboxConfig) else config)
        if not self.config.enabled:
            raise ArvexError("Sandbox execution requires an enabled local policy.")
        self.permissions = PermissionManager(project, self.config, config_dir=config_dir, confirm=confirm)
        self.manager = SandboxManager(self.permissions, client=client, backend=backend)

    def execute(self, operation, path, content="", *, file_access="write", terminal_access=True,
                approval_mode="ask", scope=None, check=None):
        """Structured API. The legacy adapters unwrap result or raise ArvexError."""
        started = time.monotonic()
        with self.manager.lock:
            try:
                if check is not None:
                    check()
                request = self.permissions.authorize(operation, path, content, file_access=file_access,
                                                     terminal_access=terminal_access, approval_mode=approval_mode, scope=scope)
                if check is not None:
                    check()
                levels = ("none", "read", "write")
                access = levels[min(levels.index(self.config.file_access), levels.index(file_access))]
                signature = sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
                self.manager.log("authorized", operation=operation, request_sha256=signature)
                self.manager.ensure(access, command=operation == "execute")
                if check is not None:
                    check()
                result = self.manager.backend.execute(request)
                if operation in ("execute", "create", "edit", "delete", "mkdir", "patch") and access == "write":
                    self.manager.dirty = True
                self.manager.log("result", operation=operation, duration=round(time.monotonic() - started, 4),
                                 exit_code=result.get("exit_code") if isinstance(result, dict) else None,
                                 timed_out=result.get("timed_out", False) if isinstance(result, dict) else False)
                if getattr(self.manager.backend, "closed", False):
                    self._lost(result)
                return {"ok": True, "result": result, "sandbox_id": self.manager.id}
            except (ArvexError, OSError, UnicodeError) as error:
                if not self.manager.closed:
                    self.manager.log("denied_or_failed", operation=str(operation)[:40], error_type=type(error).__name__)
                    if getattr(self.manager.backend, "closed", False):
                        self.manager.close(save=False)
                return {"ok": False, "error": str(error)[:12000], "sandbox_id": self.manager.id}

    def _lost(self, result):
        """The container is gone. Say so, instead of letting the agent rely on files that no longer exist."""
        if self.manager.dirty and isinstance(result, dict) and isinstance(result.get("output"), str):
            result["output"] += ("\n[The sandbox was restarted because a process could not be stopped. "
                                 "File changes since the last saved turn were lost; check your files.]")
        self.manager.close(save=False)

    def invoke(self, request, *, timeout, cancelled=None):
        """Run one registered Python function from ``request`` inside the project copy."""
        with self.manager.lock:
            finished = Event()
            try:
                if not self.config.terminal_access:
                    raise ArvexError("Code execution is disabled by the local sandbox policy.")
                self.manager.log("authorized", operation="tool",
                                 request_sha256=sha256(json.dumps(request, sort_keys=True).encode()).hexdigest())
                started = time.monotonic()
                self.manager.ensure(self.config.file_access)

                def watch():
                    # Stopping a run must also reach a tool that is still working in the container.
                    while not finished.wait(.2):
                        if cancelled.is_set():
                            self.manager.backend.terminate()
                            return

                if cancelled is not None:
                    Thread(target=watch, daemon=True).start()
                result = self.manager.backend.execute({**request, "operation": "tool", "timeout": timeout})
                self.manager.dirty = self.manager.access == "write"
                self.manager.log("result", operation="tool", duration=round(time.monotonic() - started, 4),
                                 exit_code=result.get("exit_code"), timed_out=result.get("timed_out", False))
                if getattr(self.manager.backend, "closed", False):
                    self._lost(result)
                return result
            except (ArvexError, OSError, UnicodeError):
                if getattr(self.manager.backend, "closed", False):
                    self.manager.close(save=False)
                raise
            finally:
                finished.set()

    def checkpoint(self):
        self.manager.checkpoint()

    def close(self):
        self.manager.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        if kind is not None:
            try:
                self.close()
            except (ArvexError, OSError):
                pass
        else:
            self.close()

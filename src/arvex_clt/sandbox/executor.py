"""Authorize on the host, execute in isolation, return structured results."""

from hashlib import sha256
import json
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
                if isinstance(result, dict) and result.get("timed_out"):
                    self.manager.close(save=False)
                return {"ok": True, "result": result, "sandbox_id": self.manager.id}
            except (ArvexError, OSError, UnicodeError) as error:
                if not self.manager.closed:
                    self.manager.log("denied_or_failed", operation=str(operation)[:40], error_type=type(error).__name__)
                    if getattr(self.manager.backend, "closed", False):
                        self.manager.close(save=False)
                return {"ok": False, "error": str(error)[:12000], "sandbox_id": self.manager.id}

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

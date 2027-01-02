"""Direct Python tools. This package never imports or starts MCP."""

from pathlib import Path
from dataclasses import replace
from threading import RLock

from ..errors import ArvexError
from .file_manager import FileManager
from .permissions import validate_approval_mode


class LocalTools:
    def __init__(self, directory, *, file_access="write", terminal_access=True, protected_directory=None,
                 confirm=None, approval_mode="ask", scratch=None, sandbox=None, sandbox_client=True, sandbox_policy_directory=None):
        self.directory = Path(directory).expanduser().resolve(strict=True)
        config_dir = (self.directory / ".arvexclient" if protected_directory is None
                      else Path(protected_directory).expanduser().resolve())
        validate_approval_mode(approval_mode)
        self.files = FileManager(self.directory, file_access, config_dir=config_dir, scratch=scratch, approval_mode=approval_mode)
        self.terminal_access = terminal_access
        self.confirm = confirm
        self.approval_mode = approval_mode
        self.sandbox_client = sandbox_client
        self.sandbox_config = sandbox
        self.sandbox_policy_directory = sandbox_policy_directory or self.directory
        self.sandbox = None
        self.lock = RLock()
        self.recheck = False

    def sandbox_policy(self):
        from ..sandbox import SandboxConfig, load_config
        if self.sandbox_config is None:
            return load_config(self.sandbox_policy_directory, client=self.sandbox_client)
        if isinstance(self.sandbox_config, SandboxConfig):
            return SandboxConfig.parse(self.sandbox_config.__dict__)
        return SandboxConfig.parse(self.sandbox_config)

    def _sandbox(self, internet_access=None):
        from ..sandbox import ToolExecutor
        config = self.sandbox_policy()
        if internet_access is not None:
            if type(internet_access) is not bool:
                raise ArvexError("internet_access must be a boolean.")
            if not internet_access:
                config = replace(config, network="none")
        # A new turn sees files the user edited or applied in the meantime, as host tools would.
        recheck, self.recheck = self.recheck, False
        if self.sandbox is not None and (config != self.sandbox.config or self.sandbox.manager.closed
                                         or self.sandbox.manager.expiring() or recheck and self.sandbox.manager.stale()):
            self.sandbox.close()
            self.sandbox = None
        if config.enabled and self.sandbox is None:
            try:
                self.sandbox = ToolExecutor(self.directory, config, config_dir=self.files.config_dir,
                                            confirm=self.confirm, client=self.sandbox_client)
            except OSError as error:
                raise ArvexError("Cannot securely prepare local sandbox state; tool execution was refused.") from error
        return self.sandbox if config.enabled else None

    def execute(self, operation, path, content="", *, approval_mode=None, scope=None, internet_access=None, check=None):
        with self.lock:
            return self._execute(operation, path, content, approval_mode=approval_mode, scope=scope,
                                 internet_access=internet_access, check=check)

    def _execute(self, operation, path, content="", *, approval_mode=None, scope=None, internet_access=None, check=None):
        from ..plugins import FilesystemPlugin, TerminalPlugin

        if check is not None:
            check()
        mode = self.approval_mode
        if approval_mode is not None:
            validate_approval_mode(approval_mode)
            if approval_mode == "ask":
                mode = "ask"
        sandbox = self._sandbox(internet_access)
        if sandbox is not None:
            sandbox.permissions.confirm = self.confirm
            reply = sandbox.execute(operation, path, content, file_access=self.files.access,
                                    terminal_access=self.terminal_access, approval_mode=mode, scope=scope, check=check)
            if not reply["ok"]:
                raise ArvexError(reply["error"])
            return reply["result"]
        if operation == "execute":
            if scope is not None:
                raise ArvexError("Subagents cannot execute terminal commands.")
            if not self.terminal_access:
                raise ArvexError("Terminal access is disabled in this client directory.")
            return TerminalPlugin(self.directory, confirm=self.confirm, approval_mode=mode).execute(content, path or ".", check=check)
        if scope is not None:
            from .scopes import ScopedFileManager
            from .permissions import ApprovalRequest
            if not isinstance(scope, dict) or set(scope) != {"paths", "access"} or scope["access"] not in ("none", "read", "write"):
                raise ArvexError("Invalid delegated file scope.")
            levels = ("none", "read", "write")
            access = levels[min(levels.index(self.files.access), levels.index(scope["access"]))]
            files = ScopedFileManager(self.directory, access, config_dir=self.files.config_dir, scope=scope["paths"],
                                      approval_mode=mode, check=check, confirm=lambda action, target: self.confirm is not None
                                      and self.confirm(ApprovalRequest(action, target, content)) is True)
            return files.execute(operation, path, content)
        files = FilesystemPlugin(self.directory, access=self.files.access, config_dir=self.files.config_dir,
                                 scratch=self.files.scratch, approval_mode=mode, confirm=self.confirm)
        return files.execute(operation, path, content, check=check)

    def checkpoint(self):
        with self.lock:
            if self.sandbox is not None:
                self.sandbox.checkpoint()
                self.recheck = True

    def close(self):
        with self.lock:
            if self.sandbox is not None:
                self.sandbox.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        self.close()

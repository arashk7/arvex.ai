"""Direct Python tools. This package never imports or starts MCP."""

from pathlib import Path

from ..errors import ArvexError
from .file_manager import FileManager
from .permissions import validate_approval_mode


class LocalTools:
    def __init__(self, directory, *, file_access="write", terminal_access=True, protected_directory=None,
                 confirm=None, approval_mode="ask"):
        self.directory = Path(directory).expanduser().resolve(strict=True)
        config_dir = (self.directory / ".arvexclient" if protected_directory is None
                      else Path(protected_directory).expanduser().resolve())
        validate_approval_mode(approval_mode)
        self.files = FileManager(self.directory, file_access, config_dir=config_dir, approval_mode=approval_mode)
        self.terminal_access = terminal_access
        self.confirm = confirm
        self.approval_mode = approval_mode

    def execute(self, operation, path, content="", *, approval_mode=None, scope=None):
        from ..plugins import FilesystemPlugin, TerminalPlugin

        mode = self.approval_mode
        if approval_mode is not None:
            validate_approval_mode(approval_mode)
            if approval_mode == "ask":
                mode = "ask"
        if operation == "execute":
            if scope is not None:
                raise ArvexError("Subagents cannot execute terminal commands.")
            if not self.terminal_access:
                raise ArvexError("Terminal access is disabled in this client directory.")
            return TerminalPlugin(self.directory, confirm=self.confirm, approval_mode=mode).execute(content, path or ".")
        if scope is not None:
            from .scopes import ScopedFileManager
            from .permissions import ApprovalRequest
            if not isinstance(scope, dict) or set(scope) != {"paths", "access"} or scope["access"] not in ("none", "read", "write"):
                raise ArvexError("Invalid delegated file scope.")
            levels = ("none", "read", "write")
            access = levels[min(levels.index(self.files.access), levels.index(scope["access"]))]
            files = ScopedFileManager(self.directory, access, config_dir=self.files.config_dir, scope=scope["paths"],
                                      approval_mode=mode, confirm=lambda action, target: self.confirm is not None
                                      and self.confirm(ApprovalRequest(action, target, content)) is True)
            return files.execute(operation, path, content)
        files = FilesystemPlugin(self.directory, access=self.files.access, config_dir=self.files.config_dir,
                                 approval_mode=mode, confirm=self.confirm)
        return files.execute(operation, path, content)

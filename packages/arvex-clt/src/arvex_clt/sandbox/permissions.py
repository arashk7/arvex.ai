"""Host-side validation and approval, independent of model/server instructions."""

from pathlib import Path

from ..errors import ArvexError
from ..tools.file_manager import FileManager, WRITE_OPERATIONS
from ..tools.permissions import ApprovalRequest, command_warning, validate_approval_mode
from ..tools.scopes import normalize_scope
from .config import relative_path


PRIVATE_PARTS = frozenset((".git", ".arvex", ".arvexclient", ".arvex-server", ".arvex-gui", ".arvex-sandbox",
                           "agents", ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".config", ".claude"))
SECRET_NAMES = frozenset((".npmrc", ".pypirc", ".netrc", ".git-credentials", ".bash_history", ".python_history",
                          "id_rsa", "id_ed25519", "id_ecdsa", "credentials", "credentials.json", "chatgpt.json", "secrets.json",
                          ".credentials.json", ".claude.json"))


class PermissionManager:
    def __init__(self, project, config, *, config_dir=None, confirm=None):
        self.project = Path(project).resolve(strict=True)
        self.config, self.confirm = config, confirm
        self.files = FileManager(self.project, config.file_access,
                                 config_dir=config_dir or self.project / ".arvex")
        self.private_roots = [*self.files.private_configs, *(path for path in self.project.glob(".*")
                              if path.is_dir() and (path / "agent.json").is_file())]

    def exposed(self, relative, *, ancestors=False):
        relative = relative_path(relative, root=True)
        if relative == ".":
            return True
        path = Path(relative)
        if (any(part in PRIVATE_PARTS or part.startswith(".env") or part in SECRET_NAMES for part in path.parts)
                or path.suffix.lower() in (".pem", ".key", ".p12", ".pfx")
                or any((self.project / path).is_relative_to(root) for root in self.private_roots)):
            return False
        if any(relative == item or relative.startswith(item + "/") for item in self.config.exclude):
            return False
        return not self.config.include or any(relative == item or relative.startswith(item + "/")
                                             or ancestors and item.startswith(relative + "/")
                                             for item in self.config.include)

    def traverse(self, relative):
        """Include ancestors of allowlisted paths while pruning excluded subtrees."""
        return self.exposed(relative, ancestors=True)

    def approve(self, operation, path, content="", *, reason="Sandbox operation requires explicit confirmation.", warning=None):
        request = ApprovalRequest(operation, self.project / path, content, reason, warning)
        if self.confirm is None or self.confirm(request) is not True:
            raise ArvexError(request.message + "\nSandbox operation denied; explicit confirmation was not provided.")

    def authorize(self, operation, path, content, *, file_access, terminal_access, approval_mode="ask", scope=None):
        from .router import ToolRouter
        if not isinstance(operation, str) or not isinstance(path, str):
            raise ArvexError("Sandbox tool operation and path must be strings.")
        ToolRouter().route(operation)
        validate_approval_mode(approval_mode)
        path = relative_path(path or ".", root=True)
        if not self.exposed(path):
            raise ArvexError("This path is excluded from the local sandbox.")
        if not isinstance(content, str) or len(content.encode("utf-8")) > 12000 or "\x00" in content:
            raise ArvexError("Sandbox tool content must be UTF-8 text of at most 12,000 bytes without NUL.")
        levels = ("none", "read", "write")
        if file_access not in levels:
            raise ArvexError("Invalid sandbox file access.")
        access = levels[min(levels.index(self.config.file_access), levels.index(file_access))]
        if scope is not None:
            if (not isinstance(scope, dict) or set(scope) != {"paths", "access"}
                    or scope["access"] not in levels):
                raise ArvexError("Invalid delegated file scope.")
            grants = normalize_scope(scope["paths"])
            if operation == "execute" or not any(path == grant["path"] or grant["kind"] == "directory"
                                                  and path.startswith(grant["path"] + "/") for grant in grants):
                raise ArvexError("This operation is outside the subagent's granted scope.")
            access = levels[min(levels.index(access), levels.index(scope["access"]))]
        mode = "ask" if "ask" in (self.config.approval_mode, approval_mode) else "always"
        if operation == "execute":
            if not self.config.terminal_access or terminal_access is not True:
                raise ArvexError("Terminal access is disabled by the local sandbox policy.")
            if not content.strip():
                raise ArvexError("Provide a nonempty sandbox command.")
            warning = command_warning(content)
            if mode == "ask" or warning:
                self.approve(operation, path, content, warning=warning)
        else:
            if access == "none" or operation in WRITE_OPERATIONS and access != "write":
                raise ArvexError("The local sandbox denies this file operation.")
            if operation == "delete" or operation in WRITE_OPERATIONS and mode == "ask":
                self.approve(operation, path, content)
        return {"operation": operation, "path": path, "content": content, "file_access": access, "scope": scope}

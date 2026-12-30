"""Hard file/directory grants for delegated tools, independent of model instructions."""

from pathlib import PurePosixPath

from ..errors import ArvexError
from .file_manager import FileManager, absolute_file_path


def normalize_scope(scope):
    if not isinstance(scope, list) or len(scope) > 8:
        raise ArvexError("Delegate at most eight explicit file or directory paths.")
    result = []
    for item in scope:
        if not isinstance(item, dict) or set(item) != {"path", "kind"}:
            raise ArvexError("Each scope needs path and kind (file or directory).")
        path = item["path"]
        if (not isinstance(path, str) or not path or len(path) > 1024 or "\x00" in path or "\\" in path
                or PurePosixPath(path).is_absolute() or any(part in ("", ".", "..") or part.startswith(".") for part in path.split("/"))
                or path.split("/")[0] == "agents" or item["kind"] not in ("file", "directory")):
            raise ArvexError("Subagents need explicit project-relative paths; root, traversal, hidden paths, and agents are forbidden.")
        normalized = {"path": PurePosixPath(path).as_posix(), "kind": item["kind"]}
        if normalized not in result:
            result.append(normalized)
    return result


class ScopedFileManager(FileManager):
    def __init__(self, *args, scope, **kwargs):
        super().__init__(*args, **kwargs)
        self.scope = normalize_scope(scope)

    def _granted(self, target):
        try:
            relative = target.relative_to(self.project)
        except ValueError:
            return False
        if (not relative.parts or any(part.startswith(".") for part in relative.parts) or relative.parts[0] == "agents"
                or relative.name in ("id_rsa", "id_ed25519", "credentials", "credentials.json")
                or relative.suffix.lower() in (".pem", ".key", ".p12", ".pfx")):
            return False
        return any(target == self.project / grant["path"] or (grant["kind"] == "directory"
                   and target.is_relative_to(self.project / grant["path"])) for grant in self.scope)

    def _private(self, target):
        return super()._private(target) or not self._granted(target)

    def execute(self, operation, path, content=""):
        if not isinstance(path, str) or not self._granted(absolute_file_path(self.project, path)):
            raise ArvexError("This path is outside the subagent's granted scope.")
        return super().execute(operation, path, content)

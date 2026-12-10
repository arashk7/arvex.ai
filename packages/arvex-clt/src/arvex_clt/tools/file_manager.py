"""Permission-checked text file operations."""

from contextlib import contextmanager
from itertools import islice
import json
import os
from pathlib import Path
import secrets
import stat

from ..errors import ArvexError
from .permissions import validate_approval_mode


FILE_ACCESS = ("none", "read", "write")
FILE_TOOLS = {"list": "list_directory", "read": "read_file", "create": "write_file",
              "edit": "edit_file", "delete": "delete_file", "mkdir": "create_directory"}
FILE_OPERATIONS = tuple(FILE_TOOLS)
WRITE_OPERATIONS = ("create", "edit", "delete", "mkdir")
_TEXT_LIMIT = 12_000
_LIST_LIMIT = 80


def validate_file_access(value):
    if value not in FILE_ACCESS:
        raise ArvexError("File access must be none, read, or write.")


def absolute_file_path(project, path):
    absolute = Path(os.path.abspath(project / path))
    return Path("/", *absolute.parts[1:])


class FileApprovalRequired(ArvexError):
    def __init__(self, path, reason="Writing files requires explicit confirmation."):
        super().__init__(reason)
        self.path = path


class OutsideFileAccess(FileApprovalRequired):
    def __init__(self, path):
        super().__init__(path, "Access outside the project requires explicit confirmation.")


@contextmanager
def _open_directory(path):
    # Walk from the filesystem root with directory descriptors so a link swap
    # after authorization cannot redirect an operation.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


class FileManager:
    def __init__(self, project, access, *, config_dir, confirm=None, scratch=None, approval_mode="ask"):
        validate_file_access(access)
        validate_approval_mode(approval_mode)
        self.project = Path(project).resolve(strict=True)
        self.access = access
        self.config_dir = Path(config_dir).resolve()
        self.confirm = confirm
        self.scratch = scratch
        self.approval_mode = approval_mode
        self.private_configs = [self.config_dir]
        agents = self.project / "agents"
        roots = list(agents.glob("*")) if agents.is_dir() and not agents.is_symlink() else []
        roots.extend(path for path in self.project.glob(".*") if path.is_dir() and not path.is_symlink())
        for root in roots:
            config = root / "agent.json"
            if root.is_symlink() or config.is_symlink() or not config.is_file() or config.stat().st_size > 64_000:
                continue
            try:
                data = json.loads(config.read_text(encoding="utf-8"))
                path = data.get("config_dir") if isinstance(data, dict) else None
                if isinstance(path, str) and Path(path).is_absolute():
                    self.private_configs.append(Path(path).resolve())
            except (OSError, ValueError):
                continue

    def _private(self, target):
        if any(target.is_relative_to(directory) for directory in self.private_configs):
            return True
        if self.scratch is not None and target.is_relative_to(self.scratch):
            return False
        agents = self.project / "agents"
        return (any(target.is_relative_to(self.project / name) for name in
                       (".arvex", ".arvexclient", ".arvex-server", ".arvex-gui"))
                or (target.is_relative_to(agents) and (self.scratch is not None or (agents / ".lock").is_file()))
                or any(target.is_relative_to(path) for path in self.project.glob(".*")
                       if path.is_dir() and (path / "agent.json").is_file()))

    def execute(self, operation, path, content=""):
        if (operation not in FILE_OPERATIONS or self.access == "none"
                or (operation in WRITE_OPERATIONS and self.access != "write")):
            raise ArvexError("The agent lacks permission for this file operation.")
        if not path or "\x00" in path or len(path) > 4096:
            raise ArvexError("Provide a valid relative or absolute file path.")
        if (not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY")
                or os.open not in os.supports_dir_fd or os.scandir not in os.supports_fd):
            raise ArvexError("Secure file operations are unavailable on this platform.")
        target = absolute_file_path(self.project, path)
        inside = target.is_relative_to(self.project)
        if self._private(target):
            raise ArvexError("The file manager cannot access private Arvex state.")
        sensitive = target.name.startswith(".env") or target.name in (".npmrc", ".pypirc", "id_rsa", "id_ed25519", "credentials", "credentials.json") or target.suffix.lower() in (".pem", ".key", ".p12", ".pfx") or any(
            part in (".ssh", ".aws", ".gnupg", ".azure", ".kube") for part in target.parts)
        if self.approval_mode != "always" and (not inside or sensitive or operation in WRITE_OPERATIONS):
            if self.confirm is None or self.confirm(operation, target) is not True:
                if sensitive and operation in ("read", "list"):
                    raise FileApprovalRequired(target, "Reading sensitive files requires explicit confirmation.")
                raise OutsideFileAccess(target) if not inside else FileApprovalRequired(target)
        if operation != "list" and target in (self.project, target.parent):
            raise ArvexError("Provide a file path for this operation.")

        try:
            if operation == "list":
                return self._list(target)
            with _open_directory(target.parent) as directory:
                if operation == "read":
                    return self._read(directory, target.name)
                if operation == "create":
                    self._create(directory, target.name, content)
                    return "File created."
                if operation == "mkdir":
                    os.mkdir(target.name, mode=0o700, dir_fd=directory)
                    return "Directory created."
                expected = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
                if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
                    raise ArvexError("Editing and deleting require a regular file with one hard link.")
                if operation == "delete":
                    os.unlink(target.name, dir_fd=directory)
                    return "File deleted."
                self._create(directory, target.name, content, replace=True, mode=stat.S_IMODE(expected.st_mode))
                return "File edited."
        except FileExistsError:
            raise ArvexError("A file or directory already exists at that path.") from None
        except UnicodeError:
            raise ArvexError("The file manager supports UTF-8 text files.") from None
        except OSError as error:
            raise ArvexError(error.strerror or "The file operation failed.") from None

    def _list(self, target):
        with _open_directory(target) as directory, os.scandir(directory) as entries:
            visible = (
                entry.name + ("/" if entry.is_dir(follow_symlinks=False) else "")
                for entry in entries if not entry.is_symlink()
                and not self._private(target / entry.name)
            )
            names = list(islice(visible, _LIST_LIMIT + 1))
        return {"entries": sorted(names[:_LIST_LIMIT]), "truncated": len(names) > _LIST_LIMIT}

    def _read(self, directory, name):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        expected = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(expected.st_mode) or expected.st_nlink != 1:
            raise ArvexError("File reads require a regular file with one hard link.")
        descriptor = os.open(name, flags, dir_fd=directory)
        try:
            information = os.fstat(descriptor)
            if not os.path.samestat(expected, information) or information.st_nlink != 1:
                raise ArvexError("The file changed while opening it.")
            with open(descriptor, "rb", closefd=False) as file:
                data = file.read(_TEXT_LIMIT + 1)
        finally:
            os.close(descriptor)
        if len(data) > _TEXT_LIMIT:
            raise ArvexError(f"File exceeds the {_TEXT_LIMIT:,}-byte read limit.")
        return data.decode("utf-8")

    def _create(self, directory, name, content, *, replace=False, mode=0o600):
        data = content.encode("utf-8")
        if len(data) > _TEXT_LIMIT:
            raise ArvexError(f"File content exceeds the {_TEXT_LIMIT:,}-byte limit.")
        if not {os.link, os.unlink}.issubset(os.supports_dir_fd):
            raise ArvexError("Secure file creation is unavailable on this platform.")
        temporary = ".arvex-" + secrets.token_hex(16)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        descriptor = os.open(temporary, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "wb") as file:
                file.write(data)
                os.fchmod(file.fileno(), mode)
            if replace:
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
                return
            # Publish the complete file without replacing an existing entry.
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

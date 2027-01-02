"""Permission-checked text files and bounded raster image previews."""

from contextlib import contextmanager
from base64 import b64encode
from hashlib import sha256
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
              "edit": "edit_file", "delete": "delete_file", "mkdir": "create_directory",
              "read_range": "read_file_range", "search": "search_text", "patch": "patch_file"}
LEGACY_FILE_OPERATIONS = ("list", "read", "create", "edit", "delete", "mkdir")
FILE_OPERATIONS = tuple(FILE_TOOLS)
WRITE_OPERATIONS = ("create", "edit", "delete", "mkdir", "patch")
# GUI-only read capability. Keep it out of portable manifests for clients that
# negotiate the existing text-file protocol.
SHOW_IMAGE = "show_image"
IMAGE_LIMIT = 2 * 1024 * 1024
_TEXT_LIMIT = 12_000
_LIST_LIMIT = 80
_SCAN_LIMIT = 1_000_000


def _options(content, allowed):
    try:
        value = json.loads(content or "{}")
    except ValueError:
        raise ArvexError("Tool content must be a JSON object.") from None
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ArvexError("Unknown or invalid file tool options.")
    return value


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ArvexError(f"Expected an integer between {low} and {high}.")
    return value


def _sensitive(target):
    return (any(part.startswith(".env") or part in (".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".config")
                for part in target.parts)
            or target.name in (".npmrc", ".pypirc", ".netrc", ".git-credentials", ".bash_history", ".python_history",
                               "id_rsa", "id_ed25519", "id_ecdsa", "credentials", "credentials.json", "secrets.json")
            or target.suffix.lower() in (".pem", ".key", ".p12", ".pfx"))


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
    def __init__(self, project, access, *, config_dir, confirm=None, scratch=None, approval_mode="ask", check=None):
        validate_file_access(access)
        validate_approval_mode(approval_mode)
        self.project = Path(project).resolve(strict=True)
        self.access = access
        self.config_dir = Path(config_dir).resolve()
        self.confirm = confirm
        self.check = check
        self.scratch = scratch
        self.approval_mode = approval_mode
        self.private_configs = [self.config_dir]
        # Native provider runtimes own these credentials, including when a user
        # places their configured storage inside the project being edited.
        self.private_configs.extend((
            Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))).expanduser().resolve(),
            Path(os.environ.get("ANTHROPIC_CONFIG_DIR", str(Path(os.environ.get("APPDATA", str(Path.home() / ".config"))) /
                 ("Anthropic" if os.name == "nt" else "anthropic")))).expanduser().resolve(),
            Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser().resolve() / "arvex" / "claude-accounts",
        ))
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
        if target.name in ("chatgpt.json", ".credentials.json", ".claude.json"):
            return True
        if any(target.is_relative_to(directory) for directory in self.private_configs):
            return True
        if self.config_dir.name == "provider" and (self.config_dir.parent / "registry.json").is_file() and target.is_relative_to(self.config_dir.parent):
            return True
        if (self.project / "agent.json").is_file() and (self.project / "instructions.md").is_file():
            if any(target.is_relative_to(self.project / name) for name in
                   ("agent.json", "instructions.md", "workflows", "evals", "skills", "memory", "state")):
                return True
        if self.scratch is not None and target.is_relative_to(self.scratch):
            return False
        agents = self.project / "agents"
        return (any(target.is_relative_to(self.project / name) for name in
                       (".arvex", ".arvexclient", ".arvex-server", ".arvex-gui", ".arvex-sandbox"))
                or (target.is_relative_to(agents) and (self.scratch is not None or (agents / ".lock").is_file()))
                or any(target.is_relative_to(path) for path in self.project.glob(".*")
                       if path.is_dir() and (path / "agent.json").is_file()))

    def execute(self, operation, path, content=""):
        if (operation not in (*FILE_OPERATIONS, SHOW_IMAGE) or self.access == "none"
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
        sensitive = _sensitive(target)
        if self.approval_mode != "always" and (not inside or sensitive or operation in WRITE_OPERATIONS):
            if self.confirm is None or self.confirm(operation, target) is not True:
                if sensitive and operation in ("read", "list", "read_range", "search", SHOW_IMAGE):
                    raise FileApprovalRequired(target, "Reading sensitive files requires explicit confirmation.")
                raise OutsideFileAccess(target) if not inside else FileApprovalRequired(target)
        if self.check is not None:
            self.check()
        if operation not in ("list", "search") and target in (self.project, target.parent):
            raise ArvexError("Provide a file path for this operation.")

        try:
            if operation == "list":
                return self._list(target, content)
            if operation == "search":
                return self._search(target, content)
            with _open_directory(target.parent) as directory:
                if operation == SHOW_IMAGE:
                    data = self._read_bytes(directory, target.name, limit=IMAGE_LIMIT)
                    media_type = ("image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else
                                  "image/jpeg" if data.startswith(b"\xff\xd8\xff") else
                                  "image/webp" if data.startswith(b"RIFF") and data[8:12] == b"WEBP" else None)
                    if media_type is None:
                        raise ArvexError("Choose a PNG, JPEG, or WebP image of at most 2 MiB.")
                    return {"name": target.name, "media_type": media_type, "data": b64encode(data).decode("ascii")}
                if operation == "read":
                    return self._read(directory, target.name)
                if operation == "read_range":
                    options = _options(content, {"start", "end"})
                    start = _integer(options.get("start", 1), 1, _SCAN_LIMIT)
                    end = _integer(options.get("end", start + 79), start, start + 199)
                    raw = self._read(directory, target.name, limit=_SCAN_LIMIT)
                    lines = raw.splitlines(keepends=True)
                    selected, size = [], 0
                    for line in lines[start - 1:end]:
                        size += len(line.encode("utf-8"))
                        if size > _TEXT_LIMIT:
                            raise ArvexError("Selected lines exceed 12,000 bytes; request a smaller range.")
                        selected.append(line)
                    return {"text": "".join(selected), "start": start, "end": start + len(selected) - 1,
                            "total_lines": len(lines), "sha256": sha256(raw.encode()).hexdigest()}
                if operation == "patch":
                    options = _options(content, {"sha256", "old", "new"})
                    if (set(options) != {"sha256", "old", "new"} or any(not isinstance(value, str) for value in options.values())
                            or not options["old"] or len(content.encode()) > _TEXT_LIMIT):
                        raise ArvexError("Patch needs sha256, a nonempty old string, and a new string, within 12,000 bytes.")
                    expected = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
                    raw = self._read(directory, target.name, limit=_SCAN_LIMIT)
                    if sha256(raw.encode()).hexdigest() != options["sha256"]:
                        raise ArvexError("File changed; read it again before patching.")
                    if raw.find(options["old"]) < 0 or raw.find(options["old"]) != raw.rfind(options["old"]):
                        raise ArvexError("Patch old text must match exactly once.")
                    updated = raw.replace(options["old"], options["new"], 1)
                    self._create(directory, target.name, updated, replace=True, mode=stat.S_IMODE(expected.st_mode),
                                 limit=_SCAN_LIMIT, expected=expected)
                    return {"sha256": sha256(updated.encode()).hexdigest(), "result": "File patched."}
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

    def _list(self, target, content=""):
        options = _options(content, {"after"})
        after = options.get("after", "")
        if not isinstance(after, str) or len(after) > 4096:
            raise ArvexError("Directory after must be a filename string.")
        with _open_directory(target) as directory, os.scandir(directory) as entries:
            visible = (
                entry.name + ("/" if entry.is_dir(follow_symlinks=False) else "")
                for entry in entries if not entry.is_symlink()
                and not self._private(target / entry.name)
            )
            names = list(islice(visible, 10_001))
        if len(names) > 10_000:
            raise ArvexError("Directory exceeds 10,000 entries; select a smaller directory.")
        names = sorted(name for name in names if name > after)
        result = {"entries": names[:_LIST_LIMIT], "truncated": len(names) > _LIST_LIMIT}
        if result["truncated"]:
            result["next_after"] = names[_LIST_LIMIT - 1]
        return result

    def _read(self, directory, name, *, limit=_TEXT_LIMIT):
        return self._read_bytes(directory, name, limit=limit).decode("utf-8")

    def _read_bytes(self, directory, name, *, limit=_TEXT_LIMIT):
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
                data = file.read(limit + 1)
                after = os.fstat(file.fileno())
                if (information.st_size, information.st_mtime_ns, information.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ArvexError("The file changed while reading it.")
        finally:
            os.close(descriptor)
        if len(data) > limit:
            raise ArvexError(f"File exceeds the {limit:,}-byte read limit.")
        return data

    def _search(self, target, content):
        options = _options(content, {"query", "offset", "limit"})
        query = options.get("query")
        if not isinstance(query, str) or not query or len(query) > 200 or "\x00" in query:
            raise ArvexError("Search needs a nonempty literal query of at most 200 characters.")
        offset = _integer(options.get("offset", 0), 0, 10_000)
        limit = _integer(options.get("limit", 30), 1, 50)
        matches, seen, visited, scanned, total, skipped = [], 0, 0, 0, 0, 0
        incomplete = False
        is_directory = target.is_dir()

        def scan(directory, name, path):
            nonlocal scanned, total, seen, skipped, incomplete
            if scanned >= 200 or total >= 8_000_000:
                incomplete = True
                return
            scanned += 1
            try:
                text = self._read(directory, name, limit=min(_SCAN_LIMIT, 8_000_000 - total))
            except (ArvexError, OSError, UnicodeError):
                skipped += 1
                return
            total += len(text.encode())
            digest = sha256(text.encode()).hexdigest()
            for number, line in enumerate(text.splitlines(), 1):
                column = line.find(query)
                if column < 0:
                    continue
                seen += 1
                if seen > offset:
                    # Keep snippets bounded even for minified files and enormous lines.
                    begin = max(0, column - 60)
                    matches.append({"path": str(path.relative_to(target) if is_directory else path.name),
                                    "line": number, "column": column + 1,
                                    "text": line[begin:begin + 160], "sha256": digest})
                if len(matches) > limit:
                    return

        def walk(directory, path, depth=0):
            nonlocal visited, incomplete
            if depth > 24:
                incomplete = True
                return
            with os.scandir(directory) as entries:
                names = sorted(entry.name for entry in islice(entries, 2001))
            if len(names) > 2000:
                incomplete = True
                names = names[:2000]
            for name in names:
                if len(matches) > limit:
                    return
                visited += 1
                if visited > 2000 or scanned >= 200 or total >= 8_000_000:
                    incomplete = True
                    return
                child = path / name
                if name in (".git", "node_modules", ".venv", "__pycache__") or self._private(child) or _sensitive(child):
                    continue
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                        try:
                            walk(child_fd, child, depth + 1)
                        finally:
                            os.close(child_fd)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        scan(directory, name, child)
                except OSError:
                    incomplete = True

        if is_directory:
            with _open_directory(target) as directory:
                walk(directory, target)
        else:
            with _open_directory(target.parent) as directory:
                scan(directory, target.name, target)
        result = {"matches": matches[:limit], "truncated": len(matches) > limit,
                  "incomplete": incomplete or skipped > 0, "files_scanned": scanned, "files_skipped": skipped}
        if result["truncated"]:
            result["next_offset"] = offset + limit
        return result

    def _create(self, directory, name, content, *, replace=False, mode=0o600, limit=_TEXT_LIMIT, expected=None):
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        if len(data) > limit:
            raise ArvexError(f"File content exceeds the {limit:,}-byte limit.")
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
                if expected is not None:
                    current = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if (not os.path.samestat(expected, current) or current.st_nlink != 1
                            or (expected.st_size, expected.st_mtime_ns, expected.st_ctime_ns) !=
                               (current.st_size, current.st_mtime_ns, current.st_ctime_ns)):
                        raise ArvexError("File changed while preparing the patch; nothing was applied.")
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
                return
            # Publish the complete file without replacing an existing entry.
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass

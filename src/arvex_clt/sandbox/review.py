"""Private host audit/review files and explicit, conflict-checked application."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from ..errors import ArvexError
from ..tools.file_manager import FileManager, _open_directory
from ..tools.permissions import ApprovalRequest
from .config import load_config, relative_path
from .permissions import PermissionManager


def state_directory(project, section):
    path = Path(project) / ".arvex-sandbox"
    for parent, component in ((project, ".arvex-sandbox"), (path, section)):
        with _open_directory(parent) as directory:
            try:
                os.mkdir(component, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                info = os.fstat(child)
                if info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ArvexError("Sandbox state directories must be owned by this user with mode 0700.")
            finally:
                os.close(child)
    return path / section


def write_private(path, data):
    encoded = json.dumps(data, ensure_ascii=True).encode()
    if len(encoded) > 4_000_000:
        raise ArvexError("Sandbox review bundle exceeds 4 MB; reduce the change set.")
    temporary = "." + uuid4().hex
    with _open_directory(path.parent) as directory:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(encoded)
            os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


def read_bundle(project, session):
    if not isinstance(session, str) or re.fullmatch(r"[a-f0-9]{32}", session) is None:
        raise ArvexError("Provide a sandbox session ID from sandbox list.")
    path = state_directory(project, "changes") / (session + ".json")
    with _open_directory(path.parent) as directory:
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4_000_000
                    or info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ArvexError("Invalid sandbox review file.")
            bundle = json.loads(stream.read(4_000_001))
    if (not isinstance(bundle, dict) or bundle.get("version") != 1 or bundle.get("project") != str(Path(project).resolve())
            or bundle.get("id") != session or not isinstance(bundle.get("changes"), list)
            or type(bundle.get("client")) is not bool or len(bundle["changes"]) > 10000):
        raise ArvexError("Invalid sandbox review bundle or project.")
    seen = set()
    for change in bundle["changes"]:
        if (not isinstance(change, dict) or change.keys() - {"path", "before", "after", "content", "unsupported"}
                or not isinstance(change.get("path"), str)):
            raise ArvexError("Invalid sandbox change record.")
        path = relative_path(change["path"])
        before, after = change.get("before"), change.get("after")
        if path in seen or before == after or any(value is not None and (not isinstance(value, str)
                   or re.fullmatch(r"[a-f0-9]{64}", value) is None) for value in (before, after)):
            raise ArvexError("Invalid or duplicated sandbox change path/digest.")
        seen.add(path)
        if "unsupported" in change and type(change["unsupported"]) is not bool:
            raise ArvexError("Invalid sandbox output type.")
        if after is not None and not change.get("unsupported"):
            content = change.get("content")
            if not isinstance(content, str) or len(content.encode()) > 12000 or sha256(content.encode()).hexdigest() != after:
                raise ArvexError("Sandbox change content does not match its digest or size limit.")
    return bundle


def apply_bundle(project, session, *, confirm, policy_directory=None):
    """Only a local user/API caller invokes this; no HTTP/model apply operation exists."""
    bundle = read_bundle(project, session)
    config = load_config(policy_directory or project, client=bundle["client"])
    permissions = PermissionManager(project, config, confirm=confirm)
    if not config.enabled or config.file_access != "write" or bundle.get("file_access") != "write":
        raise ArvexError("The local sandbox policy does not permit applying project changes.")
    files = FileManager(project, "write", config_dir=permissions.files.config_dir,
                        confirm=lambda operation, path: confirm is not None and confirm(
                            ApprovalRequest(
                                operation, path, reason="Apply reviewed sandbox changes?")) is True)
    planned = []
    for change in bundle["changes"]:
        if not isinstance(change, dict) or not isinstance(change.get("path"), str) or not permissions.exposed(change["path"]):
            raise ArvexError("Sandbox change targets an excluded path.")
        path, before, after = change["path"], change.get("before"), change.get("after")
        if change.get("unsupported"):
            raise ArvexError("Binary or large sandbox outputs need manual review and cannot be applied.")
        try:
            current = files.execute("read", path)
            digest = sha256(current.encode()).hexdigest()
        except ArvexError:
            target = Path(project) / path
            if target.exists() or target.is_symlink():
                raise
            digest = None
        if digest != before:
            raise ArvexError(f"Project file {path!r} changed since the sandbox copy; nothing was applied.")
        content = change.get("content", "")
        if (after is not None and (not isinstance(content, str) or len(content.encode()) > 12000
                                  or sha256(content.encode()).hexdigest() != after)):
            raise ArvexError("Sandbox change content does not match its digest or size limit.")
        planned.append(("delete" if after is None else "create" if before is None else "edit", path, content))
    # Validate all conflicts before starting. Individual writes still use FileManager's race/link guards.
    applied = []
    for operation, path, content in planned:
        parent = Path(path).parent
        for directory in reversed((parent, *parent.parents)):
            if directory == Path("."):
                continue
            target = Path(project) / directory
            if not target.exists():
                permissions.approve("mkdir", directory.as_posix(), reason="Apply sandbox output directory?")
                FileManager(project, "write", config_dir=permissions.files.config_dir,
                            approval_mode="always").execute("mkdir", directory.as_posix())
        permissions.approve(operation, path, content, reason="Apply this sandbox change to the original project?")
        FileManager(project, "write", config_dir=permissions.files.config_dir,
                    approval_mode="always").execute(operation, path, content)
        applied.append(path)
    return applied

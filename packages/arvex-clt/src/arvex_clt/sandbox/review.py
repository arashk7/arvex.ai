"""Private host audit/review files and explicit, conflict-checked application."""

import difflib
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from ..errors import ArvexError
from ..tools.file_manager import FileManager, _open_directory
from ..tools.permissions import ApprovalRequest
from .config import load_config, relative_path
from .permissions import PermissionManager


# One reviewed file. Larger outputs stay in the sandbox and are reported as unavailable.
OUTPUT_LIMIT = 16 * 1024 * 1024
_CHANGE_FIELDS = {"path", "before", "after", "content", "unsupported", "blob", "size", "executable", "link"}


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


def write_blob(project, data):
    """Keep binary or large output beside the review bundle, named by its digest."""
    digest = sha256(data).hexdigest()
    with _open_directory(state_directory(project, "blobs")) as directory:
        try:
            descriptor = os.open(digest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        except FileExistsError:
            os.utime(digest, dir_fd=directory, follow_symlinks=False)
            return digest
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
    return digest


def change_data(project, change):
    """Return the verified new bytes of a change, or None when the file was deleted."""
    if change["after"] is None:
        return None
    if not change.get("blob"):
        return change["content"].encode()
    with _open_directory(state_directory(project, "blobs")) as directory:
        try:
            descriptor = os.open(change["after"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            raise ArvexError(f"The saved output for {change['path']!r} is missing.") from None
        with os.fdopen(descriptor, "rb") as stream:
            data = stream.read(OUTPUT_LIMIT + 1) if stat.S_ISREG(os.fstat(stream.fileno()).st_mode) else b""
    if len(data) > OUTPUT_LIMIT or sha256(data).hexdigest() != change["after"]:
        raise ArvexError(f"The saved output for {change['path']!r} does not match its digest.")
    return data


def saved_bundles(project):
    """Read every valid change set, oldest first."""
    rows = []
    for path in state_directory(project, "changes").glob("*.json"):
        if re.fullmatch(r"[a-f0-9]{32}", path.stem):
            try:
                rows.append((path.stat().st_mtime_ns, read_bundle(project, path.stem)))
            except (ArvexError, OSError, ValueError):
                continue
    return [bundle for _, bundle in sorted(rows, key=lambda row: row[0])]


def pending_bundles(project, *, client):
    """Change sets whose files continue into the next sandbox: not yet applied, discarded, or replaced."""
    return [bundle for bundle in saved_bundles(project)
            if bundle["client"] is client and bundle.get("state") == "pending" and bundle["changes"]]


def discard_bundle(project, session):
    """Forget one change set. The project itself is not touched."""
    read_bundle(project, session)
    with _open_directory(state_directory(project, "changes")) as directory:
        os.unlink(session + ".json", dir_fd=directory)
    prune_blobs(project)


def prune_blobs(project):
    """Remove outputs no change set mentions. Recent ones may belong to a session that is still saving."""
    used = {change["after"] for bundle in saved_bundles(project) for change in bundle["changes"] if change.get("blob")}
    for path in state_directory(project, "blobs").iterdir():
        try:
            if path.name not in used and time.time() - path.lstat().st_mtime > 3600:
                path.unlink()
        except OSError:
            continue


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
            or bundle.get("state", "pending") not in ("pending", "applied", "replaced")
            or type(bundle.get("client")) is not bool or len(bundle["changes"]) > 10000):
        raise ArvexError("Invalid sandbox review bundle or project.")
    seen = set()
    for change in bundle["changes"]:
        if (not isinstance(change, dict) or change.keys() - _CHANGE_FIELDS
                or not isinstance(change.get("path"), str)):
            raise ArvexError("Invalid sandbox change record.")
        path = relative_path(change["path"])
        before, after = change.get("before"), change.get("after")
        if path in seen or before == after and (after is None or "executable" not in change) or any(value is not None and (not isinstance(value, str)
                   or re.fullmatch(r"[a-f0-9]{64}", value) is None) for value in (before, after)):
            raise ArvexError("Invalid or duplicated sandbox change path/digest.")
        seen.add(path)
        if any(key in change and type(change[key]) is not bool for key in ("unsupported", "blob", "executable", "link")):
            raise ArvexError("Invalid sandbox output type.")
        if after is not None and not change.get("unsupported") and not change.get("blob"):
            content = change.get("content")
            if not isinstance(content, str) or len(content.encode()) > 12000 or sha256(content.encode()).hexdigest() != after:
                raise ArvexError("Sandbox change content does not match its digest or size limit.")
    return bundle


def _current(project, path):
    """Return the digest and mode of a project file, or None for a missing one."""
    target = Path(project) / path
    try:
        with _open_directory(target.parent) as directory:
            info = os.stat(target.name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ArvexError(f"Project file {path!r} is not a regular file with one hard link.")
            descriptor = os.open(target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(descriptor, "rb") as stream:
                digest = sha256()
                while chunk := stream.read(1 << 20):
                    digest.update(chunk)
            return digest.hexdigest(), info
    except FileNotFoundError:
        return None, None


def apply_bundle(project, session, *, confirm, policy_directory=None):
    """Only a local user/API caller invokes this; no model or client-token route exists.

    Links and outputs that were too large to save are left out. ``skipped_changes`` lists them.
    """
    bundle = read_bundle(project, session)
    config = load_config(policy_directory or project, client=bundle["client"])
    permissions = PermissionManager(project, config, confirm=confirm)
    if not config.enabled or config.file_access != "write" or bundle.get("file_access") != "write":
        raise ArvexError("The local sandbox policy does not permit applying project changes.")
    planned = []
    for change in bundle["changes"]:
        path, before, after = change["path"], change.get("before"), change.get("after")
        if not permissions.exposed(path):
            raise ArvexError("Sandbox change targets an excluded path.")
        if change.get("unsupported"):
            continue
        digest, info = _current(project, path)
        executable = change.get("executable")
        if digest == after and (info is None or executable is None or bool(info.st_mode & 0o100) is executable):
            continue  # Already applied.
        if digest not in (before, after):
            raise ArvexError(f"Project file {path!r} changed since the sandbox copy; nothing was applied.")
        planned.append((change, change_data(project, change), info))
    # Validate all conflicts before starting. Individual writes still use FileManager's race/link guards.
    applied = []
    files = FileManager(project, "write", config_dir=permissions.files.config_dir, approval_mode="always")
    for change, data, info in planned:
        path = change["path"]
        target = Path(project) / path
        for directory in reversed(Path(path).parents):
            if directory != Path(".") and not (Path(project) / directory).exists():
                permissions.approve("mkdir", directory.as_posix(), reason="Apply sandbox output directory?")
                files.execute("mkdir", directory.as_posix())
        operation = "delete" if data is None else "create" if info is None else "edit"
        preview = change.get("content") or ("" if data is None else f"[{len(data):,} bytes]")
        permissions.approve(operation, path, preview, reason="Apply this sandbox change to the original project?")
        if data is None:
            files.execute("delete", path)
        else:
            mode = stat.S_IMODE(info.st_mode) if info is not None else 0o644
            if change.get("executable") is not None:
                mode = mode | (mode & 0o444) >> 2 if change["executable"] else mode & ~0o111
            with _open_directory(target.parent) as directory:
                files._create(directory, target.name, data, replace=info is not None, mode=mode,
                              limit=OUTPUT_LIMIT, expected=info)
        applied.append(path)
    write_private(state_directory(project, "changes") / (session + ".json"), {**bundle, "state": "applied"})
    return applied


def skipped_changes(bundle):
    return [change["path"] for change in bundle["changes"] if change.get("unsupported")]


def describe_changes(project, bundle):
    """Rows for a person: what happens to each file, with a text diff where one is useful."""
    rows = []
    for change in bundle["changes"]:
        before, after = change.get("before"), change.get("after")
        row = {"path": change["path"], "action": "delete" if after is None else "create" if before is None else "edit",
               "diff": "", "note": ""}
        if change.get("unsupported"):
            row["note"] = "Links are not applied." if change.get("link") else "Too large to save; it cannot be applied."
        elif change.get("blob"):
            row["note"] = f"Binary or large file, {change.get('size', 0):,} bytes."
        else:
            current = ""
            try:
                raw = (Path(project) / change["path"]).read_bytes() if before is not None else b""
                current = raw.decode("utf-8") if len(raw) <= 1_000_000 else ""
            except (OSError, UnicodeError):
                row["note"] = "The project file is not readable text."
            row["diff"] = "".join(difflib.unified_diff(
                current.splitlines(keepends=True), change.get("content", "").splitlines(keepends=True),
                fromfile="project/" + change["path"], tofile="sandbox/" + change["path"]))[:60_000]
        rows.append(row)
    return rows

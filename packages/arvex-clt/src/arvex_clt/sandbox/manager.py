"""Lazy session lifecycle, isolated copies, bounded audit logs and cleanup."""

import atexit
from base64 import b64decode
from hashlib import sha256
import json
import os
import re
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from threading import RLock
import time
import stat
from uuid import uuid4

from ..errors import ArvexError
from ..tools.file_manager import _open_directory
from .backend import DockerBackend
from .permissions import PRIVATE_PARTS
from .review import (OUTPUT_LIMIT, discard_bundle, pending_bundles, read_bundle, state_directory, write_blob,
                     write_private)
from .workspace import carry_changes, copy_project, fingerprint, writable_cleanup


BACKENDS = {"docker": DockerBackend}


def register_backend(name, factory):
    """Trusted extension point. Factories receive an immutable SandboxConfig."""
    if name in BACKENDS or not callable(factory):
        raise ArvexError("Sandbox backend is already registered or is not callable.")
    BACKENDS[name] = factory


def cleanup_stale(project):
    """Reclaim private snapshots after a crash or expired lease, on the next session."""
    directory = state_directory(project, "workspaces")
    removed = 0
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            with _open_directory(path) as root:
                descriptor = os.open("lease.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
                with os.fdopen(descriptor, "rb") as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1000:
                        continue
                    lease = json.loads(stream.read(1001))
            if (not isinstance(lease, dict) or type(lease.get("pid")) is not int or lease["pid"] <= 0
                    or not isinstance(lease.get("expires"), (int, float))):
                continue
            try:
                os.kill(lease["pid"], 0)
                alive = True
            except ProcessLookupError:
                alive = False
            except PermissionError:
                continue
            if alive and time.time() <= lease["expires"] + 30:
                continue
            rmtree(path, onerror=writable_cleanup)
            removed += 1
        except (OSError, ValueError, UnicodeError):
            continue
    return removed


class SandboxManager:
    def __init__(self, permissions, *, client=False, backend=None):
        self.permissions, self.config, self.client = permissions, permissions.config, client
        if self.config.backend not in BACKENDS and backend is None:
            raise ArvexError("This sandbox backend is not registered locally.")
        self.backend = backend or BACKENDS[self.config.backend](self.config)
        self.id = uuid4().hex
        self.lock = RLock()
        self.temporary = None
        self.baseline, self.executables = {}, set()
        self.fingerprint = None
        self.carried, self.conflicts = [], []
        self.change_count = 0
        self.started, self.closed, self.dirty = False, False, False
        self.access = None
        self.events = 0
        self.started_at = None
        self.audit_path = state_directory(permissions.project, "logs") / (self.id + ".jsonl")
        self.bundle_path = state_directory(permissions.project, "changes") / (self.id + ".json")
        cleanup_stale(permissions.project)
        atexit.register(self.close)

    def log(self, event, **metadata):
        if self.events >= 2000:
            raise ArvexError("Sandbox session reached its audit event limit; reopen the session.")
        row = {"time": time.time(), "session": self.id, "event": event, **metadata}
        data = (json.dumps(row, ensure_ascii=True) + "\n").encode()
        with _open_directory(self.audit_path.parent) as directory:
            descriptor = os.open(self.audit_path.name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 0o600, dir_fd=directory)
            with os.fdopen(descriptor, "wb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ArvexError("Sandbox audit file must be owned and cannot have hard links.")
                stream.write(data)
        self.events += 1

    def ensure(self, access, *, command=False):
        if self.closed:
            raise ArvexError("The sandbox session has closed. Reopen it before executing tools.")
        if self.started:
            if command and access != self.access or access == "write" and self.access != "write":
                raise ArvexError("Filesystem permissions changed. Reopen the sandbox session.")
            return
        if self.config.network != "none":
            self.permissions.approve("sandbox_network", ".", self.config.network,
                                     reason="Enable sandbox network access for this session?",
                                     warning="Network access can send project data outside this machine and reach network services.")
        self.temporary = TemporaryDirectory(prefix=self.id + "-", dir=state_directory(self.permissions.project, "workspaces"))
        root = Path(self.temporary.name)
        snapshot = root / "project"
        self.access = access
        try:
            write_private(root / "lease.json", {"pid": os.getpid(), "expires": time.time() + self.config.session_seconds})
            if access == "none":
                snapshot.mkdir(mode=0o555)
            else:
                self.fingerprint = fingerprint(self.permissions)
                self.baseline = copy_project(self.permissions, snapshot)
                self.executables = {path for path in self.baseline if (snapshot / path).stat().st_mode & 0o100}
                pending = pending_bundles(self.permissions.project, client=self.client)
                complete, self.conflicts = carry_changes(self.permissions, snapshot, self.baseline, pending)
                self.carried = [(bundle["id"], bundle["id"] in complete) for bundle in pending]
            self.log("create", backend=self.config.backend, access=access, network=self.config.network,
                     files=len(self.baseline), cpus=self.config.cpus, memory_mb=self.config.memory_mb)
            self.backend.start(snapshot, root, access == "write")
            self.started_at = time.monotonic()
            write_private(root / "lease.json", {"pid": os.getpid(), "expires": time.time() + self.config.session_seconds})
            self.started = True
        except BaseException:
            self.close(save=False)
            raise

    def expired(self):
        return self.started_at is not None and time.monotonic() >= self.started_at + self.config.session_seconds

    def expiring(self):
        """Renew before the lifetime limit so finished work is saved instead of lost with the container."""
        margin = min(self.config.timeout + 15, self.config.session_seconds / 2)
        return self.started_at is not None and time.monotonic() >= self.started_at + self.config.session_seconds - margin

    def stale(self):
        """Whether the project was edited, or changes were applied to it, since this copy was made."""
        return self.fingerprint is not None and fingerprint(self.permissions) != self.fingerprint

    def _export(self, changes):
        """Save complete binary and large outputs for review."""
        wanted = [row for row in changes if row.get("unsupported") and not row.get("link") and row["size"] <= OUTPUT_LIMIT]
        while wanted:
            batch, size = [], 0
            while wanted and (not batch or size + wanted[0]["size"] <= OUTPUT_LIMIT):
                size += wanted[0]["size"]
                batch.append(wanted.pop(0))
            reply = self.backend.execute({"operation": "export", "paths": [row["path"] for row in batch], "limit": OUTPUT_LIMIT})
            for row in batch:
                entry = reply.get(row["path"]) if isinstance(reply, dict) else None
                try:
                    data = b64decode(entry["data"], validate=True)
                except (KeyError, TypeError, ValueError):
                    continue
                if len(data) <= OUTPUT_LIMIT and sha256(data).hexdigest() == row["after"]:
                    write_blob(self.permissions.project, data)
                    del row["unsupported"]
                    row["blob"] = True

    def changes(self):
        if not self.started or self.closed or self.access != "write":
            return []
        current = self.backend.execute({"operation": "snapshot", "baseline": self.baseline,
                                        "names": sorted(PRIVATE_PARTS), "prefixes": list(self.config.exclude)})
        if not isinstance(current, dict) or len(current) > self.config.max_files:
            raise ArvexError("Invalid sandbox workspace snapshot.")
        changes = []
        for path in sorted(set(self.baseline) | set(current)):
            if not self.permissions.exposed(path):
                continue
            entry = current.get(path)
            before = self.baseline.get(path)
            after = entry.get("sha256") if isinstance(entry, dict) else None
            if entry is not None and (not isinstance(after, str) or re.fullmatch(r"[a-f0-9]{64}", after) is None):
                raise ArvexError("Invalid sandbox snapshot digest.")
            executable = entry.get("executable") if entry is not None else None
            mode_changed = isinstance(executable, bool) and executable is not (path in self.executables)
            if before == after and not mode_changed:
                continue
            row = {"path": path, "before": before, "after": after}
            if mode_changed:
                row["executable"] = executable
            if entry is not None:
                size = entry.get("size", 0)
                if type(size) is int and size >= 0:
                    row["size"] = size
                if entry.get("link") is True:
                    row["link"] = True
                if entry.get("unsupported") or "content" not in entry:
                    row["unsupported"] = True
                else:
                    content = entry["content"]
                    if not isinstance(content, str) or len(content.encode()) > 12000 or sha256(content.encode()).hexdigest() != after:
                        raise ArvexError("Invalid sandbox file content or digest.")
                    row["content"] = content
            changes.append(row)
        self._export(changes)
        return changes

    def checkpoint(self):
        with self.lock:
            if not self.dirty or self.closed:
                return
            changes = self.changes()
            write_private(self.bundle_path, {"version": 1, "id": self.id, "project": str(self.permissions.project),
                                           "client": self.client, "file_access": self.access, "changes": changes,
                                           "state": "pending"})
            self._replace_carried()
            self.change_count = len(changes)
            self.log("checkpoint", changes=len(changes))
            self.dirty = False

    def _replace_carried(self):
        """This change set now contains the earlier ones, so review shows one result instead of a chain."""
        for identifier, complete in self.carried:
            if identifier == self.id:
                continue
            try:
                if complete:
                    discard_bundle(self.permissions.project, identifier)
                else:  # Part of it conflicts with a later project edit. Keep it for the user, but stop repeating it.
                    path = state_directory(self.permissions.project, "changes") / (identifier + ".json")
                    write_private(path, {**read_bundle(self.permissions.project, identifier), "state": "replaced"})
            except (ArvexError, OSError, ValueError):
                continue
        self.carried = []

    def status(self):
        with self.lock:
            return {"id": self.id, "backend": self.config.backend, "started": self.started,
                    "closed": self.closed, "audit": str(self.audit_path), "review": str(self.bundle_path),
                    **(self.backend.status() if self.started else {"running": False})}

    def close(self, *, save=True):
        with self.lock:
            if self.closed:
                return
            try:
                if save and not self.expired():
                    self.checkpoint()
            finally:
                try:
                    self.backend.terminate()
                finally:
                    self.closed = True
                    atexit.unregister(self.close)
                    if self.temporary is not None:
                        rmtree(self.temporary.name, onerror=writable_cleanup)
                        self.temporary.cleanup()
                    if self.events < 2000:
                        self.log("close", cleanup_pending=getattr(self.backend, "cleanup_pending", False))

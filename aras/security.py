"""Trusted runtime identities and capability checks. Model output is never authority."""

from dataclasses import dataclass
import os
from pathlib import Path
import re
import tempfile
import json
import fcntl
from contextlib import contextmanager


class ArasError(Exception):
    pass


class Denied(ArasError):
    pass


CAPABILITIES = frozenset({"ai.invoke", "memory.read", "memory.write", "knowledge.read",
                          "knowledge.import", "telegram.reply"})
DEFAULT_CAPABILITIES = sorted(CAPABILITIES - {"telegram.reply"})


@dataclass(frozen=True)
class Context:
    principal: str
    channel: str
    audience: str
    owner: bool = False

    @classmethod
    def terminal(cls):
        return cls("owner", "terminal", "terminal:owner", True)

    @classmethod
    def telegram(cls, user_id: int, chat_id: int):
        # Construct only after the Telegram adapter validates the saved owner ID.
        return cls(f"telegram:{user_id}", "telegram", f"telegram:private:{chat_id}")


def require(agent, capability, context):
    if capability not in CAPABILITIES or capability not in agent["permissions"]:
        raise Denied(f"Agent '{agent['name']}' is not allowed to use {capability}.")
    if capability == "knowledge.import" and not context.owner:
        raise Denied("Knowledge import requires the local owner.")
    if capability == "telegram.reply" and context.channel != "telegram":
        raise Denied("Telegram replies require an authenticated Telegram conversation.")


def owner_only(context):
    if not context.owner or context.channel != "terminal":
        raise Denied("This operation requires the local terminal owner.")


def private_dir(path: Path):
    if path.is_symlink():
        raise Denied("Symbolic links are not allowed in platform storage.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)
    return path


def checked_path(root: Path, *parts):
    candidate = root.joinpath(*parts)
    # Check each component, including dangling links.
    current = candidate
    while current != root.parent:
        if current.is_symlink():
            raise Denied("Symbolic links are not allowed in platform storage.")
        if current == root:
            break
        current = current.parent
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise Denied("Path escapes platform storage.")
    return candidate


def identifier(value):
    if not re.fullmatch(r"[a-f0-9]{32}", value):
        raise Denied("Invalid internal identifier.")
    return value


def label(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", value):
        raise ArasError("Use a name of 1–48 letters, numbers, underscores, or hyphens.")
    return value


def atomic_json(path: Path, value):
    checked_path(path.parent, path.name)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def file_lock(path: Path, blocking=True):
    checked_path(path.parent, path.name)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ArasError("This operation is already running in another process.") from None
        yield
    finally:
        os.close(fd)

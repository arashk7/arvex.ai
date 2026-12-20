"""Strict, machine-local sandbox policy. Never populated from an HTTP tool call."""

from dataclasses import dataclass, fields
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import stat

from ..errors import ArvexError
from ..tools.file_manager import _open_directory, validate_file_access
from ..tools.permissions import validate_approval_mode


def relative_path(value, *, root=False):
    if root and value == ".":
        return value
    if (not isinstance(value, str) or not value or len(value) > 1024 or "\x00" in value or "\\" in value
            or PurePosixPath(value).is_absolute() or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ArvexError("Sandbox paths must be explicit project-relative paths without traversal.")
    return value


@dataclass(frozen=True)
class SandboxConfig:
    enabled: bool = False
    backend: str = "docker"
    image: str = "python:3.12-slim"
    network: str = "none"
    cpus: float = 1.0
    memory_mb: int = 512
    pids: int = 128
    timeout: float = 30
    session_seconds: int = 1800
    workspace_mb: int = 256
    project_mb: int = 128
    max_files: int = 10000
    file_access: str = "write"
    terminal_access: bool = True
    # Kept for existing policy files. Work inside the copy needs no per-action
    # approval; network access and applying output remain explicitly approved.
    approval_mode: str = "ask"
    include: tuple = ()
    exclude: tuple = ("node_modules", ".venv", "__pycache__", "dist")

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict) or data.keys() - {field.name for field in fields(cls)}:
            raise ArvexError("Unknown or invalid sandbox configuration fields.")
        values = dict(data)
        for key in ("include", "exclude"):
            if key in values:
                if not isinstance(values[key], (list, tuple)) or len(values[key]) > 128:
                    raise ArvexError(f"Sandbox {key} must contain at most 128 relative paths.")
                values[key] = tuple(relative_path(value) for value in values[key])
        config = cls(**values)
        if any(type(getattr(config, key)) is not bool for key in ("enabled", "terminal_access")):
            raise ArvexError("Sandbox enabled and terminal_access must be booleans.")
        if not isinstance(config.backend, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", config.backend) is None:
            raise ArvexError("Provide a registered sandbox backend name.")
        if (not isinstance(config.image, str) or len(config.image) > 256
                or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/:@-]*", config.image) is None):
            raise ArvexError("Provide a local trusted Docker image reference.")
        if config.network not in ("none", "bridge"):
            raise ArvexError("Sandbox network must be none or bridge; host networking is forbidden.")
        validate_file_access(config.file_access)
        validate_approval_mode(config.approval_mode)
        for key, minimum, maximum in (("cpus", .1, 16), ("timeout", .1, 120),
                                      ("memory_mb", 64, 16384), ("pids", 16, 1024),
                                      ("session_seconds", 1, 3600), ("workspace_mb", 16, 4096),
                                      ("project_mb", 1, 1024), ("max_files", 1, 10000)):
            value = getattr(config, key)
            integer = key not in ("cpus", "timeout")
            if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                    or not minimum <= value <= maximum or integer and not isinstance(value, int)):
                raise ArvexError(f"Sandbox {key} must be {'an integer' if integer else 'a number'} from {minimum} to {maximum}.")
        if config.project_mb > config.workspace_mb or config.workspace_mb >= config.memory_mb:
            raise ArvexError("Sandbox project_mb <= workspace_mb < memory_mb is required.")
        return config


def load_config(project, *, client=False):
    """Read only this machine's private project policy, without following links."""
    project = Path(project).resolve(strict=True)
    path = project / (".arvexclient" if client else ".arvex") / "sandbox.json"
    try:
        with _open_directory(path.parent) as directory:
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(descriptor, "rb") as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 64000
                        or info.st_uid != os.getuid() or info.st_mode & 0o022):
                    raise ArvexError("Sandbox policy must be a regular private JSON file under 64 KB.")
                data = json.loads(stream.read(64001))
    except FileNotFoundError:
        return SandboxConfig()
    except (OSError, ValueError, UnicodeError) as error:
        raise ArvexError("Cannot securely read the local sandbox policy.") from error
    return SandboxConfig.parse(data)

"""Live local measurements for a run and the processes it starts."""

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from threading import Lock, get_native_id
from time import monotonic


_current = ContextVar("agent_profile", default=None)
_lock = Lock()
_active = {}
_recent = OrderedDict()
_PROC = Path("/proc")
_MEMORY_BYTES = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") if (_PROC / "meminfo").is_file() else None


def _key(agent):
    return str(getattr(agent, "project", agent.path)), agent.name, str(agent.path)


def _ticks(entry):
    fields = (entry / "stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[19]), int(fields[11]) + int(fields[12]), int(fields[21])


def _measure(thread):
    try:
        started, ticks, _ = _ticks(thread)
    except (OSError, ValueError, IndexError):
        return None, None
    children = [thread]
    seen = set()
    samples = {(thread, started): ticks}
    rss = 0
    while children:
        entry = children.pop()
        try:
            if entry != thread:
                started, own_ticks, pages = _ticks(entry)
                samples[entry, started] = own_ticks
                rss += max(0, pages)
                tasks = (entry / "task").iterdir()
            else:
                tasks = (entry,)
            for task in tasks:
                for pid in (task / "children").read_text().split():
                    if pid not in seen:
                        seen.add(pid)
                        children.append(_PROC / pid)
        except (OSError, ValueError, IndexError):
            continue
    return samples, rss * os.sysconf("SC_PAGE_SIZE")


@contextmanager
def track(agent, mode):
    key = _key(agent)
    parent = _current.get()
    if parent and parent[0] == key:
        yield
        return
    thread = _PROC / "self/task" / str(get_native_id())
    ticks, _ = _measure(thread)
    profile = {"mode": mode, "stage": "Starting", "node": None, "context": None,
               "thread": thread, "sample": (monotonic(), ticks), "cpu": None, "waiting": False}
    token = _current.set((key, profile))
    with _lock:
        _active.setdefault(key, []).append(profile)
    try:
        yield
    finally:
        with _lock:
            _active[key].remove(profile)
            if not _active[key]:
                del _active[key]
            _recent[key] = {field: profile[field] for field in ("context", "stage", "mode", "node", "waiting")}
            _recent.move_to_end(key)
            if len(_recent) > 256:
                _recent.popitem(last=False)
        _current.reset(token)


def update(*, stage, node=None, context=None):
    current = _current.get()
    if current:
        with _lock:
            profile = current[1]
            profile.update(stage=stage, node=node)
            if context is not None:
                profile["context"] = context


def waiting():
    current = _current.get()
    if current:
        with _lock:
            current[1]["waiting"] = True


def snapshot(agent):
    key = _key(agent)
    with _lock:
        active = _active.get(key)
        if not active:
            previous = _recent.get(key) or {}
            status = {field: previous.get(field) for field in ("stage", "mode", "node")} if previous.get("waiting") else {"stage": "Idle", "mode": None, "node": None}
            return {"active": False, **status, "context": previous.get("context"),
                    "cpu_percent": None, "worker_memory_bytes": 0, "host_memory_bytes": _MEMORY_BYTES}
        profile = active[-1]
        now = monotonic()
        sampled, previous = profile["sample"]
        ticks, memory = _measure(profile["thread"])
        if now - sampled >= .5:
            if ticks is not None and previous is not None:
                used = sum(max(0, value - previous.get(process, 0)) for process, value in ticks.items())
                profile["cpu"] = round(used / os.sysconf("SC_CLK_TCK") / (now - sampled) * 100, 1)
            profile["sample"] = now, ticks
        return {"active": True, **{key: profile[key] for key in ("stage", "mode", "node", "context")},
                "cpu_percent": profile["cpu"], "worker_memory_bytes": memory, "host_memory_bytes": _MEMORY_BYTES}

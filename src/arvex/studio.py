"""Knowledge documents and test cases edited alongside an agent definition."""

from hashlib import sha256
from pathlib import Path
import re

from arvex_server.knowledge import DOCUMENT_TYPES
from arvex_server.registry import resource_files
from arvex_server.settings import ArvexError, write_text

from .config import definition_lock


MAX_TEXT = 12_000


def validate_cases(cases):
    if not isinstance(cases, list) or len(cases) > 24:
        raise ArvexError("Provide up to 24 evaluation cases.")
    names = set()
    for case in cases:
        if (not isinstance(case, dict) or set(case) != {"name", "message", "contains"}
                or any(not isinstance(case[key], str) or not case[key].strip() or len(case[key]) > limit
                       for key, limit in (("name", 80), ("message", 4000), ("contains", 1000)))):
            raise ArvexError("Each evaluation case needs a name, prompt, and expected text.")
        if case["name"] in names:
            raise ArvexError("Evaluation case names must be unique.")
        names.add(case["name"])
    return cases


def _documents(root):
    return {path.relative_to(root).as_posix(): path for path in resource_files(root) if path.suffix.lower() in DOCUMENT_TYPES}


def _preview(path):
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            body = stream.read(MAX_TEXT + 1)
    except UnicodeDecodeError:
        raise ArvexError("Knowledge documents must use UTF-8.") from None
    editable = len(body) <= MAX_TEXT
    return {"text": body[:MAX_TEXT], "revision": sha256(body.encode()).hexdigest() if editable else None}


def knowledge(agent, name=None):
    records = _documents(agent.path / "knowledge")
    if name is None:
        return {"documents": [{"name": key, "bytes": path.stat().st_size} for key, path in records.items()]}
    if not isinstance(name, str) or name not in records:
        raise ArvexError("Choose a knowledge document from this agent.")
    return {"name": name, **_preview(records[name])}


def save_document(agent, payload):
    name, body, revision = (payload.get(key) for key in ("name", "text", "revision"))
    if not isinstance(name, str) or not isinstance(body, str) or len(body) > MAX_TEXT:
        raise ArvexError("Enter a document name and up to 12,000 characters.")
    root = agent.path / "knowledge"
    with definition_lock(agent.path):
        documents = _documents(root)
        if revision is None:
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_. -]{0,119}", name)
                    or Path(name).suffix.lower() not in DOCUMENT_TYPES):
                raise ArvexError("Use a name ending in .txt, .md, .csv, .json, or .rst.")
            path = root / name
            if path.exists() or path.is_symlink():
                raise ArvexError("That file already exists. Open it to edit it.")
            root.mkdir(mode=0o700, exist_ok=True)
        else:
            if name not in documents or _preview(documents[name])["revision"] != revision:
                raise ArvexError("This document changed. Reopen it before saving.")
            path = documents[name]
        write_text(path, body)
    return knowledge(agent, name)

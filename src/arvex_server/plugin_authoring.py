"""Workbench authoring for sandboxed plugin starter packages."""

from hashlib import sha256
from pathlib import Path

from fastapi import APIRouter, Depends
from filelock import FileLock
from pydantic import BaseModel, Field

from arvex.extensions_cli import EXAMPLE_PAYLOADS, create_plugin, run_plugin_fixture, starters

from .registry import Registry, package, private_directory, regular, registry_path, valid_name
from .remote import TurnConflict
from .settings import ArvexError, read_json, write_text


class CreateDraft(BaseModel):
    name: str = Field(max_length=48)
    template: str = Field(max_length=48)


class EditDraft(BaseModel):
    source: str = Field(min_length=1, max_length=48_000)
    revision: str


def _root(agent):
    key = sha256(str(agent.path).encode()).hexdigest()
    base = private_directory(private_directory(registry_path()) / "plugin-drafts")
    return private_directory(base / key)


def _existing(root, name):
    directory = root / valid_name(name)
    if not directory.is_dir() or directory.is_symlink():
        raise ArvexError("Plugin draft was not found.")
    return private_directory(directory)


def _details(directory):
    _, manifest, _ = package(directory, expected="plugin")
    stage, = manifest["capabilities"]
    module = manifest["entry_points"][stage].split(":")[0]
    target = directory / "src" / Path(*module.split("."))
    source_file = regular(target.with_suffix(".py") if target.with_suffix(".py").exists() else target / "__init__.py")
    source = source_file.read_text(encoding="utf-8")
    return manifest, stage, source_file, source, sha256(source.encode()).hexdigest()


def _view(directory):
    manifest, stage, _, source, revision = _details(directory)
    settings_file = directory / "example-config.json"
    return {"name": manifest["name"], "stage": stage, "source": source, "revision": revision,
            "settings": read_json(regular(settings_file)) if settings_file.exists() else {},
            "example_payload": EXAMPLE_PAYLOADS.get(stage, {})}


def router(selected_agent):
    api = APIRouter(prefix="/v1/agents/{name}/studio/plugin-drafts")

    @api.get("")
    def list_drafts(agent=Depends(selected_agent)):
        root = _root(agent)
        return {"drafts": sorted(path.name for path in root.iterdir()
                                 if path.is_dir() and not path.is_symlink() and (path / "plugin.json").is_file()),
                "templates": [{"id": item["id"], "name": item["name"]} for item in starters()]}

    @api.post("")
    def create(body: CreateDraft, agent=Depends(selected_agent)):
        root = _root(agent)
        directory = root / valid_name(body.name)
        with FileLock(root / ".drafts.lock", mode=0o600):
            if directory.exists() or directory.is_symlink():
                raise ArvexError("A draft with this name already exists.")
            if body.template not in {item["id"] for item in starters()}:
                raise ArvexError("Choose a supported plugin template.")
            directory.mkdir(mode=0o700)
            create_plugin(directory, body.name, body.template)
            return _view(directory)

    @api.get("/{draft}")
    def read(draft: str, agent=Depends(selected_agent)):
        return _view(_existing(_root(agent), draft))

    @api.put("/{draft}")
    def save(draft: str, body: EditDraft, agent=Depends(selected_agent)):
        root = _root(agent)
        with FileLock(root / ".drafts.lock", mode=0o600):
            directory = _existing(root, draft)
            _, _, file, source, revision = _details(directory)
            if revision != body.revision:
                raise TurnConflict("Python changed on disk. Reload the draft before saving.")
            write_text(file, body.source)
            try:
                return _view(directory)
            except (ArvexError, OSError, UnicodeError):
                write_text(file, source)
                raise

    @api.post("/{draft}/test")
    def test(draft: str, fixture: dict, agent=Depends(selected_agent)):
        root = _root(agent)
        with FileLock(root / ".drafts.lock", mode=0o600):
            directory = _existing(root, draft)
            manifest, stage, _, _, _ = _details(directory)
            return {"result": run_plugin_fixture(directory, manifest, stage, fixture)}

    @api.post("/{draft}/install")
    def install(draft: str, agent=Depends(selected_agent)):
        root = _root(agent)
        with FileLock(root / ".drafts.lock", mode=0o600):
            directory = _existing(root, draft)
            _, name, version = Registry().install(directory, validator=lambda path: package(path, expected="plugin"))
            return {"name": name, "version": version}

    return api

"""Markdown skill discovery, compact metadata, and explicit on-demand loading."""

import json
from pathlib import Path

from filelock import FileLock

from .settings import ArvexError, read_json, write_text


PROJECT_SKILL_PREFIX = "project/"


def _project_skill_root(project):
    from .agent import agents_directory

    root = agents_directory(project) / "skills"
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise ArvexError("The project skills path must be a regular directory.")
    return root


def _markdown_filename(name):
    return (isinstance(name, str) and 4 <= len(name) <= 128 and name.isprintable()
            and name == name.strip() and not name.startswith(".") and name.lower().endswith(".md")
            and "/" not in name and "\\" not in name and len(name.encode("utf-8")) <= 255)


def project_skill_files(project):
    root = _project_skill_root(project)
    if not root.is_dir() or (root / "agent.json").exists():
        return {}
    return {path.name: path for path in sorted(root.iterdir())
            if _markdown_filename(path.name) and not path.is_symlink()
            and path.is_file() and path.stat().st_nlink == 1}


def project_skill(project, name, *, operation, content=None):
    from .agent import agents_directory

    if not _markdown_filename(name):
        raise ArvexError("Choose a Markdown filename ending in .md.")
    if operation == "read":
        path = project_skill_files(project).get(name)
        if path is None:
            return None
        return {"name": name, "content": _read_skill(path)}
    root = agents_directory(project, create=True)
    with FileLock(root / ".lock", mode=0o600):
        folder = _project_skill_root(project)
        if (folder / "agent.json").exists() or (folder / "agent.json").is_symlink():
            raise ArvexError("Rename the agent named skills before editing project skills.")
        files = project_skill_files(project)
        path = folder / name
        if operation == "delete":
            if name not in files:
                return None
            path.unlink()
            return {"deleted": name}
        _validate_content(content)
        if operation == "create" and name in files:
            raise ArvexError("A project skill already has that filename.")
        if operation == "edit" and name not in files:
            return None
        if path.is_symlink() or (path.exists() and name not in files):
            raise ArvexError("The skill must be a regular Markdown file.")
        folder.mkdir(mode=0o700, exist_ok=True)
        write_text(path, content.rstrip() + "\n")
        return skill_metadata(name, path)


def available_skills(agent):
    root = agent.path / "skills"
    if root.is_symlink():
        raise ArvexError("The skills directory cannot be a symbolic link.")
    result = {}
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if path.is_symlink():
                continue
            source = path / "SKILL.md" if path.is_dir() else path
            if source.is_file() and not source.is_symlink() and source.suffix.lower() == ".md":
                result[path.name] = source
    template = agent.path / "skill.md"
    if template.is_file() and not template.is_symlink():
        result["skill.md"] = template
    result.update((PROJECT_SKILL_PREFIX + name, path) for name, path in project_skill_files(agent.project).items())
    return dict(sorted(result.items()))


def skill_metadata(key, path):
    # Read only bounded front matter, never the body, while building the catalog.
    fields = {}
    with path.open(encoding="utf-8") as source:
        if source.readline(4096).strip() == "---":
            previous = None
            for _ in range(80):
                line = source.readline(4096)
                if not line or line.strip() == "---":
                    break
                if line[:1].isspace() and previous == "description":
                    fields[previous] += " " + line.strip()
                elif ":" in line:
                    name, value = line.split(":", 1)
                    previous = name.strip()
                    if previous in ("name", "description"):
                        fields[previous] = value.strip().strip("\"'")
                        if fields[previous] in ("|", ">", "|-", ">-"):
                            fields[previous] = ""
    return {"id": key, "name": (fields.get("name") or Path(key).stem)[:128],
            "description": (fields.get("description") or "Markdown skill instructions.")[:512]}


def skill_catalog(agent, *, selected_only=False):
    selected = read_json(agent.path / "agent.json").get("skills", [])
    if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected):
        raise ArvexError("The agent's skills must be a list of local skill names.")
    if selected_only and not selected:
        return []
    available = available_skills(agent)
    if any(name not in available and not name.startswith(PROJECT_SKILL_PREFIX) for name in selected):
        raise ArvexError("An enabled skill is missing from this agent's skills directory.")
    return [skill_metadata(name, path) for name, path in available.items() if not selected_only or name in selected]


def skill_instructions(agent):
    catalog = skill_catalog(agent, selected_only=True)
    if not catalog:
        return ""
    return ("\nAvailable skills (metadata only):\n" + json.dumps(catalog, ensure_ascii=False)
            + "\nWhen a skill applies, use status 'load_skill' with its id in 'path' and empty 'content'. "
              "Read the returned instructions before applying the skill. Skills grant no extra tool permissions.")


def load_skill(agent, name):
    selected = read_json(agent.path / "agent.json").get("skills", [])
    source = available_skills(agent).get(name)
    if name not in selected or source is None:
        raise ArvexError("This skill is not enabled for this agent.")
    return _read_skill(source)


def _read_skill(source):
    if source.stat().st_size > 64_000:
        raise ArvexError("Skill files must be at most 64,000 bytes.")
    return source.read_text(encoding="utf-8")


def _validate_content(content):
    if not isinstance(content, str) or not content.strip() or len(content.encode()) > 60_000:
        raise ArvexError("Skill content must contain 1–60,000 bytes.")


def save_skill(agent, name, content):
    if (not isinstance(name, str) or Path(name).name != name or name.startswith(".")
            or not name or '/' in name or '\\' in name):
        raise ArvexError("Choose a local Markdown filename.")
    _validate_content(content)
    with agent.chat_lock():
        available = available_skills(agent)
        path = available.get(name)
        if path is None:
            if not name.lower().endswith(".md"):
                raise ArvexError("New skills must have an .md filename.")
            root = agent.path / "skills"
            root.mkdir(mode=0o700, exist_ok=True)
            path = root / name
        if path.is_symlink():
            raise ArvexError("Skill files cannot be symbolic links.")
        write_text(path, content.rstrip() + "\n")
    return skill_metadata(name, path)

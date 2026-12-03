"""Project-local agents, memory, and the shared chat loop."""

from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path
import re
from shutil import rmtree
import sqlite3

from .provider import DemoProvider, OpenAIProvider
from .settings import ArvexError, config_directory, load_credentials, read_json, shared_settings, write_json


_TURN_LIMIT = 3
_MESSAGE_LIMIT = 12000
_INSTRUCTIONS = (
    "Answer the latest user message using the conversation. Return status 'continue' with a short draft "
    "when the answer needs another pass. Review and revise an existing draft when needed. Return status "
    "'final' with the user-facing answer when ready. Ask a direct question if more information is needed. "
    "Work with the information provided. You have no tools."
)


def validate_name(name):
    if not isinstance(name, str) or re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name) is None:
        raise ArvexError("Agent names must contain 1–48 letters, digits, underscores, or hyphens.")


def project_directory(directory):
    project = Path.cwd() if directory is None else Path(directory).expanduser().resolve()
    if not project.is_dir():
        raise ArvexError(f"Project directory does not exist: {project}")
    return project


@dataclass(frozen=True)
class Agent:
    name: str
    path: Path
    model: str
    instructions: str
    config_dir: Path

    def _connect(self):
        database = (self.path / "memory" / "chat.sqlite3").as_uri()
        return closing(sqlite3.connect(database + "?mode=rw", uri=True))

    def history(self) -> list[dict[str, str]]:
        """Return completed user and assistant messages in conversation order."""
        with self._connect() as db:
            turns = db.execute("SELECT message, answer FROM turns ORDER BY id").fetchall()
        return conversation(turns)

    def chat(self, message: str, *, demo: bool = False, message_id: str | None = None) -> str:
        """Run one turn and store the user message and final answer together."""
        if not isinstance(message, str) or not message.strip() or len(message) > _MESSAGE_LIMIT:
            raise ArvexError(f"Enter a message of 1–{_MESSAGE_LIMIT:,} characters.")
        if message_id is not None and (not isinstance(message_id, str) or not 1 <= len(message_id) <= 200):
            raise ArvexError("The message ID must contain 1–200 characters.")
        message = message.strip()

        with self._connect() as db, db:
            # Serialize writers so CLI and Python turns see the same ordered history.
            db.execute("BEGIN IMMEDIATE")
            if message_id is not None:
                db.execute("CREATE TABLE IF NOT EXISTS message_receipts "
                           "(message_id TEXT PRIMARY KEY, turn_id INTEGER NOT NULL REFERENCES turns(id))")
                receipt = db.execute("SELECT message, answer FROM message_receipts JOIN turns ON turns.id = turn_id "
                                     "WHERE message_id = ?", (message_id,)).fetchone()
                if receipt is not None:
                    if receipt[0] != message:
                        raise ArvexError("The message ID is already bound to another message.")
                    return receipt[1]
            provider = self._provider(demo)
            newest = db.execute("SELECT message, answer FROM turns ORDER BY id DESC LIMIT 10").fetchall()
            recent = []
            remaining = 20_000
            for previous, answer in newest:
                remaining -= len(previous) + len(answer)
                if remaining < 0:
                    break
                recent.append((previous, answer))
            messages = [*conversation(reversed(recent)), {"role": "user", "content": message}]
            answer = run_turn(provider, f"You are {self.name}.\n{self.instructions}\n{_INSTRUCTIONS}", messages)
            turn = db.execute("INSERT INTO turns(message, answer) VALUES (?, ?)", (message, answer))
            if message_id is not None:
                db.execute("INSERT INTO message_receipts VALUES (?, ?)", (message_id, turn.lastrowid))
        return answer

    def _provider(self, demo):
        if demo:
            return DemoProvider()
        settings = shared_settings(self.config_dir)
        if profile := settings.get("claude_profile"):
            from .claude import ClaudeProvider, DEFAULT_MODEL

            return ClaudeProvider(settings.get("claude_model", DEFAULT_MODEL), profile)
        if account := settings.get("chatgpt_account"):
            from .chatgpt import credentials

            token, model = credentials(self.config_dir, account)
            return OpenAIProvider(model, token, chatgpt=True)
        key = load_credentials(self.config_dir).get("openai_api_key", "").strip()
        if not key:
            raise ArvexError("Run arvex setup --chatgpt, arvex setup --claude, or configure an OpenAI API key.")
        return OpenAIProvider(self.model, key)


def conversation(turns):
    return [entry for message, answer in turns for entry in (
        {"role": "user", "content": message}, {"role": "assistant", "content": answer},
    )]


def run_turn(provider, instructions, messages):
    draft = None
    for _ in range(_TURN_LIMIT):
        step = provider.step(instructions, messages, draft)
        if (not isinstance(step, dict) or set(step) != {"status", "text"}
                or step["status"] not in ("continue", "final")
                or not isinstance(step["text"], str) or not step["text"].strip()
                or len(step["text"]) > _MESSAGE_LIMIT):
            raise ArvexError("The model returned an invalid chat step.")
        if step["status"] == "final":
            return step["text"].strip()
        draft = step["text"]
    raise ArvexError(f"The agent reached its {_TURN_LIMIT}-step limit before producing an answer.")


def create_agent(name: str, directory: str | Path | None = None, *,
                 config_dir: str | Path | None = None, model: str | None = None,
                 instructions: str = "Be helpful and clear.") -> Agent:
    """Create an agent in .NAME under the current working directory or a given project."""
    validate_name(name)
    project = project_directory(directory)
    destination = project / f".{name}"
    root = config_directory(config_dir)
    model = shared_settings(root)["model"] if model is None else model
    for setting in (model, instructions):
        if not isinstance(setting, str) or not setting.strip():
            raise ArvexError("The agent's model and instructions must be nonempty strings.")
    data = {"name": name, "model": model.strip(), "instructions": instructions,
            "config_dir": str(root), "active_channel": "terminal"}

    try:
        destination.mkdir(mode=0o700)
    except FileExistsError:
        raise ArvexError(f"{destination} already exists. Use load_agent() for an existing agent.") from None
    try:
        (destination / "skills").mkdir(mode=0o700)
        memory = destination / "memory"
        memory.mkdir(mode=0o700)
        database = memory / "chat.sqlite3"
        database.touch(mode=0o600, exist_ok=False)
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, message TEXT NOT NULL, answer TEXT NOT NULL)")
        write_json(destination / "agent.json", data)
    except BaseException:
        with suppress(OSError):
            rmtree(destination)
        raise
    return load_agent(name, project)


def is_agent_directory(path):
    return path.name.startswith(".") and not path.is_symlink() and (path / "agent.json").is_file()


def load_agent(name: str | None = None, directory: str | Path | None = None) -> Agent:
    """Load a project agent by name, or select it when the project has exactly one."""
    project = project_directory(directory)
    if name is None:
        choices = sorted(path.name[1:] for path in project.glob(".*") if is_agent_directory(path))
        if not choices:
            raise ArvexError(f"No agents exist in {project}. Create one with create_agent().")
        if len(choices) != 1:
            raise ArvexError("Choose an agent by name. Available agents: " + ", ".join(choices))
        name = choices[0]
    validate_name(name)
    path = project / f".{name}"
    if path.is_symlink() or (path / "agent.json").is_symlink():
        raise ArvexError("Agent directories and configuration files cannot be symbolic links.")
    try:
        data = read_json(path / "agent.json")
    except FileNotFoundError:
        raise ArvexError(f"No agent named {name} exists in {project}.") from None
    if (data.get("name") != name
            or any(not isinstance(data.get(key), str) or not data[key].strip()
                   for key in ("model", "instructions", "config_dir"))
            or not Path(data["config_dir"]).is_absolute()):
        raise ArvexError(f"Invalid agent configuration in {path}.")
    if not (path / "memory" / "chat.sqlite3").is_file():
        raise ArvexError(f"Agent memory is missing in {path}.")
    return Agent(name, path, data["model"], data["instructions"], Path(data["config_dir"]))

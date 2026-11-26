"""Per-agent databases; all content reads require the trusted audience context."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .security import (ArasError, Context, Denied, DEFAULT_CAPABILITIES, atomic_json,
                       checked_path, file_lock, identifier, label, owner_only, private_dir, require)


def uid():
    return uuid.uuid4().hex


class Platform:
    def __init__(self, root):
        # Reject linked roots before resolving them.
        original = Path(root).expanduser().absolute()
        for parent in [original, *original.parents]:
            if parent.is_symlink():
                raise Denied("Platform storage may not use symbolic links.")
        self.root = private_dir(original)
        self.agents_dir = private_dir(checked_path(self.root, "agents"))
        self.secrets = private_dir(checked_path(self.root, "credentials"))
        self.locks = private_dir(checked_path(self.root, "locks"))
        self.config_path = checked_path(self.root, "platform.json")
        with file_lock(checked_path(self.locks, "registry.lock")):
            if not self.config_path.exists():
                atomic_json(self.config_path, {"version": 1, "host_id": "urn:uuid:" + str(uuid.uuid4()),
                            "agents": {}, "telegram": {"installed": False, "enabled": False}})
        if not self.config()["agents"]:
            try:
                self.create_agent("aras")
            except ArasError:
                # A second process may have bootstrapped the registry first.
                if not self.config()["agents"]:
                    raise

    def config(self):
        return json.loads(checked_path(self.root, "platform.json").read_text())

    def update(self, function):
        with file_lock(checked_path(self.locks, "registry.lock")):
            value = self.config()
            result = function(value)
            atomic_json(self.config_path, value)
            return result

    def create_agent(self, name, role="A helpful general assistant.", context=None):
        owner_only(context or Context.terminal())
        label(name)
        def create(config):
            if any(a["name"].casefold() == name.casefold() for a in config["agents"].values()):
                raise ArasError("An agent with this name already exists.")
            agent_id = uid()
            agent = {"id": agent_id, "name": name, "role": role, "provider": "openai",
                     "connection": "default", "model": None, "permissions": DEFAULT_CAPABILITIES.copy(),
                     "semantic_model": None, "created_at": time.time()}
            directory = private_dir(checked_path(self.agents_dir, agent_id))
            for part in ("memory", "knowledge", "workspace", "artifacts"):
                private_dir(checked_path(directory, part))
            config["agents"][agent_id] = agent
            return agent
        return self.update(create)

    def agent(self, name):
        config = self.config()
        for agent in config["agents"].values():
            if agent["name"].casefold() == name.casefold() or agent["id"] == name:
                return agent
        raise ArasError(f"Unknown agent: {name}")

    def change_agent(self, name, values, context=None):
        owner_only(context or Context.terminal())
        agent_id = self.agent(name)["id"]
        allowed = {"name", "role", "provider", "connection", "model", "permissions", "semantic_model"}
        if set(values) - allowed:
            raise Denied("Unsupported agent setting.")
        if "name" in values:
            label(values["name"])
        if "permissions" in values:
            from .security import CAPABILITIES
            if set(values["permissions"]) - CAPABILITIES:
                raise Denied("Unknown capability.")
        def update(config):
            if "name" in values and any(a["name"].casefold() == values["name"].casefold()
                    and a["id"] != agent_id for a in config["agents"].values()):
                raise ArasError("An agent with this name already exists.")
            config["agents"][agent_id].update(values)
        self.update(update)

    def directory(self, agent):
        return checked_path(self.agents_dir, identifier(agent["id"]))

    def store(self, agent_name):
        return AgentStore(self, self.agent(agent_name))


class AgentStore:
    def __init__(self, platform, agent):
        self.platform, self.agent_id = platform, agent["id"]
        self.directory = platform.directory(agent)
        self.path = checked_path(self.directory, "memory", "state.sqlite")
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS notes (
                  id TEXT PRIMARY KEY, audience TEXT NOT NULL, kind TEXT NOT NULL,
                  text TEXT NOT NULL, source TEXT NOT NULL, created REAL NOT NULL,
                  embedding TEXT, embedding_model TEXT);
                CREATE INDEX IF NOT EXISTS notes_audience ON notes(audience, kind);
                CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(id UNINDEXED, text);
                CREATE TABLE IF NOT EXISTS sessions (
                  id TEXT PRIMARY KEY, audience TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS messages (
                  id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),
                  role TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),
                  state TEXT NOT NULL, error TEXT, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                  id INTEGER PRIMARY KEY, audience TEXT NOT NULL, event TEXT NOT NULL,
                  detail TEXT NOT NULL, created REAL NOT NULL);
                PRAGMA user_version=1;
            """)

    @property
    def agent(self):
        # Reload before every operation so revocation takes effect for existing objects.
        return self.platform.agent(self.agent_id)

    @contextmanager
    def db(self):
        checked_path(self.directory, "memory", "state.sqlite")
        for suffix in ("-wal", "-shm", "-journal"):
            checked_path(self.directory, "memory", "state.sqlite" + suffix)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        self.path.chmod(0o600)
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA secure_delete=ON")
        # DELETE journals avoid retaining deleted content in a WAL between commands.
        connection.execute("PRAGMA journal_mode=DELETE")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def audit(self, context, event, detail=""):
        with self.db() as db:
            db.execute("INSERT INTO audit(audience,event,detail,created) VALUES(?,?,?,?)",
                       (context.audience, event, detail, time.time()))

    def remember(self, context, text, kind="memory", source="explicit-owner-request", embedding=None,
                 embedding_model=None):
        with file_lock(checked_path(self.platform.locks, "agent-" + self.agent_id + ".lock"), blocking=False):
            return self._remember(context, text, kind, source, embedding, embedding_model)

    def _remember(self, context, text, kind, source, embedding, embedding_model):
        require(self.agent, "knowledge.import" if kind == "knowledge" else "memory.write", context)
        if kind not in {"memory", "knowledge"} or not text.strip() or len(text) > 20000:
            raise ArasError("Content must contain 1–20,000 characters and use a supported kind.")
        if embedding is None and self.agent.get("semantic_model"):
            from .retrieval import LocalEmbeddings
            embedder = LocalEmbeddings(self.agent["semantic_model"])
            embedding, embedding_model = embedder.encode(text), embedder.name
        note_id = uid()
        with self.db() as db:
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?,?,?,?)",
                       (note_id, context.audience, kind, text, source, time.time(),
                        json.dumps(embedding) if embedding is not None else None, embedding_model,))
            db.execute("INSERT INTO notes_fts(id,text) VALUES(?,?)", (note_id, text))
        self.audit(context, "knowledge.import" if kind == "knowledge" else "memory.remember", note_id)
        return note_id

    def notes(self, context, kind="memory"):
        require(self.agent, "knowledge.read" if kind == "knowledge" else "memory.read", context)
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM notes WHERE audience=? AND kind=? ORDER BY created DESC",
                (context.audience, kind))]

    def forget(self, context, note_id):
        with file_lock(checked_path(self.platform.locks, "agent-" + self.agent_id + ".lock"), blocking=False):
            return self._forget(context, note_id)

    def _forget(self, context, note_id):
        require(self.agent, "memory.write", context)
        with self.db() as db:
            row = db.execute("SELECT kind,source FROM notes WHERE id=? AND audience=?",
                             (note_id, context.audience)).fetchone()
            if not row:
                raise ArasError("No accessible memory or source has that ID.")
            if row["kind"] == "knowledge":
                require(self.agent, "knowledge.import", context)
            ids = [note_id]
            if row["kind"] == "knowledge":
                try:
                    source_path = json.loads(row["source"])["path"]
                    ids = [r["id"] for r in db.execute(
                        "SELECT id,source FROM notes WHERE audience=? AND kind='knowledge'", (context.audience,))
                        if json.loads(r["source"]).get("path") == source_path]
                except (ValueError, KeyError, TypeError):
                    raise ArasError("Source metadata is invalid; use memory clear to remove this audience.") from None
            for deleted_id in ids:
                db.execute("DELETE FROM notes_fts WHERE id=?", (deleted_id,))
                db.execute("DELETE FROM notes WHERE id=? AND audience=?", (deleted_id, context.audience))
            # FTS5 also needs its own secure deletion setting (SQLite >=3.42).
            db.execute("INSERT INTO notes_fts(notes_fts) VALUES('rebuild')")
        with self.db() as db:
            db.execute("VACUUM")
        self.audit(context, "memory.forget", note_id)

    def clear(self, context, include_history=False):
        owner_only(context)
        with self.db() as db:
            db.execute("DELETE FROM notes_fts WHERE id IN (SELECT id FROM notes WHERE audience=?)",
                       (context.audience,))
            db.execute("DELETE FROM notes WHERE audience=?", (context.audience,))
            db.execute("INSERT INTO notes_fts(notes_fts) VALUES('rebuild')")
            if include_history:
                db.execute("DELETE FROM messages WHERE session IN (SELECT id FROM sessions WHERE audience=?)",
                           (context.audience,))
                db.execute("DELETE FROM runs WHERE session IN (SELECT id FROM sessions WHERE audience=?)",
                           (context.audience,))
                db.execute("DELETE FROM sessions WHERE audience=?", (context.audience,))
        with self.db() as db:
            db.execute("VACUUM")
        self.audit(context, "memory.clear", "including history" if include_history else "notes only")

    def session(self, context, session_id=None):
        with self.db() as db:
            if session_id:
                row = db.execute("SELECT * FROM sessions WHERE id=? AND audience=?",
                                 (session_id, context.audience)).fetchone()
                if not row:
                    raise Denied("Session is unavailable in this audience.")
                return session_id
            session_id = uid()
            db.execute("INSERT INTO sessions VALUES(?,?,?)", (session_id, context.audience, time.time()))
            return session_id

    def latest_session(self, context):
        with self.db() as db:
            row = db.execute("SELECT id FROM sessions WHERE audience=? ORDER BY created DESC LIMIT 1",
                             (context.audience,)).fetchone()
        return row[0] if row else self.session(context)

    def history(self, context, session_id, limit=20):
        require(self.agent, "memory.read", context)
        self.session(context, session_id)
        with self.db() as db:
            rows = db.execute("SELECT role,text FROM messages WHERE session=? ORDER BY rowid DESC LIMIT ?",
                              (session_id, limit)).fetchall()
            return [dict(r) for r in reversed(rows)]

    def append(self, context, session_id, role, text):
        require(self.agent, "memory.write", context)
        self.session(context, session_id)
        with self.db() as db:
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?)", (uid(), session_id, role, text, time.time()))

    def start_run(self, context, session_id):
        self.session(context, session_id)
        run_id, now = uid(), time.time()
        with self.db() as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (run_id, session_id, "running", None, now, now))
        return run_id

    def recover_runs(self):
        # Called only while holding the exclusive agent execution lock.
        with self.db() as db:
            db.execute("UPDATE runs SET state='failed',error='InterruptedRun',updated=? WHERE state='running'",
                       (time.time(),))

    def finish_run(self, run_id, state, error=None):
        with self.db() as db:
            db.execute("UPDATE runs SET state=?,error=?,updated=? WHERE id=?",
                       (state, error, time.time(), run_id))

    def runs(self, context):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT runs.* FROM runs JOIN sessions ON runs.session=sessions.id "
                       "WHERE sessions.audience=? ORDER BY runs.created DESC LIMIT 30", (context.audience,))]

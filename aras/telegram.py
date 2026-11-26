"""Optional owner-paired Telegram channel with durable inbox and outbox states."""

import hashlib
import json
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager

from .network import json_request
from .runtime import Runtime
from .security import (ArasError, Context, Denied, atomic_json, checked_path, file_lock,
                       identifier, require)


class TelegramAPI:
    def __init__(self, token):
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
            raise ArasError("Invalid Telegram bot credential format.")
        self._token = token

    def call(self, method, payload=None):
        # Never include the request URL or API response body in an exception.
        data = json_request("https://api.telegram.org/bot" + self._token + "/" + method,
                            payload if payload is not None else {}, timeout=40)
        if not data.get("ok"):
            raise ArasError("Telegram rejected the request. Check bot configuration and rate limits.")
        return data["result"]

    def send(self, chat_id, text):
        return self.call("sendMessage", {"chat_id": chat_id, "text": text})


class Telegram:
    def __init__(self, platform, api=None, runtime=None):
        self.platform = platform
        self.path = checked_path(platform.root, "telegram.sqlite")
        self.token_path = checked_path(platform.secrets, "telegram.json")
        self.api = api
        self.runtime = runtime or Runtime(platform)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO meta VALUES('offset','0');
                CREATE TABLE IF NOT EXISTS inbox (
                  update_id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                  text TEXT NOT NULL, agent TEXT NOT NULL, state TEXT NOT NULL, answer TEXT,
                  next_part INTEGER NOT NULL DEFAULT 0, error TEXT, created REAL NOT NULL);
            """)

    @contextmanager
    def db(self):
        import os
        checked_path(self.platform.root, "telegram.sqlite")
        for suffix in ("-journal", "-wal", "-shm"):
            checked_path(self.platform.root, "telegram.sqlite" + suffix)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    @property
    def config(self):
        return self.platform.config()["telegram"]

    def update(self, **values):
        self.platform.update(lambda config: config["telegram"].update(values))

    def install(self):
        from importlib.resources import files
        manifest = json.loads(files("aras.plugins.telegram").joinpath("manifest.json").read_text())
        self.update(installed=True, version=manifest["version"])

    def configure(self, token, agent_name):
        if not self.config["installed"]:
            raise ArasError("Install the Telegram plugin first.")
        agent = self.platform.agent(agent_name)
        api = TelegramAPI(token)
        bot = api.call("getMe")
        if api.call("getWebhookInfo").get("url"):
            raise ArasError("This bot has a webhook. Remove it before enabling long polling.")
        # Never silently reuse another bot's owner pairing.
        if self.config.get("bot_id") not in (None, bot["id"]):
            raise ArasError("A different bot is configured. Uninstall Telegram before replacing the bot.")
        atomic_json(self.token_path, {"token": token})
        self.update(bot_id=bot["id"], username=bot.get("username"), agent=agent["id"], enabled=False)

    def client(self):
        if self.api:
            return self.api
        if not self.token_path.exists():
            raise ArasError("Telegram is not configured.")
        return TelegramAPI(json.loads(self.token_path.read_text())["token"])

    def pair(self):
        code = secrets.token_urlsafe(18)
        self.update(pair_hash=hashlib.sha256(code.encode()).hexdigest(), pair_expires=time.time()+300,
                    pending_owner=None)
        return code

    def approve(self, user_id):
        config = self.config
        pending = config.get("pending_owner")
        if (not pending or pending["user_id"] != user_id
                or config.get("pair_expires", 0) < time.time()):
            raise ArasError("No unexpired pairing request matches that user ID.")
        self.update(owner_id=user_id, owner_chat=pending["chat_id"], pending_owner=None,
                    pair_hash=None, pair_expires=0)

    def enable(self):
        config = self.config
        if not config.get("installed") or not self.token_path.exists() or not config.get("owner_id"):
            raise ArasError("Install, configure, and approve an owner before enabling Telegram.")
        agent = self.platform.agent(config["agent"])
        require(agent, "telegram.reply", Context.telegram(config["owner_id"], config["owner_chat"]))
        self.update(enabled=True)

    def uninstall(self):
        # Keep inbox history but remove credentials and all active authority.
        if self.token_path.exists():
            self.token_path.unlink()
        self.platform.update(lambda config: config.update(telegram={"installed": False, "enabled": False}))

    def ingest(self, updates):
        for update in sorted(updates, key=lambda u: u["update_id"]):
            update_id = update["update_id"]
            config = self.config
            message = update.get("message", {})
            chat, sender = message.get("chat", {}), message.get("from", {})
            text = message.get("text", "")
            valid_private = (chat.get("type") == "private" and isinstance(chat.get("id"), int)
                             and isinstance(sender.get("id"), int) and not sender.get("is_bot"))
            if valid_private and text.startswith("/pair ") and config.get("pair_hash"):
                digest = hashlib.sha256(text[6:].strip().encode()).hexdigest()
                if (time.time() < config.get("pair_expires", 0)
                        and secrets.compare_digest(digest, config["pair_hash"])
                        and not config.get("pending_owner")):
                    self.update(pending_owner={"user_id": sender["id"], "chat_id": chat["id"]}, pair_hash=None)
            authorized = (valid_private and config.get("enabled") and config.get("installed")
                          and sender["id"] == config.get("owner_id")
                          and chat["id"] == config.get("owner_chat") and not text.startswith("/pair"))
            with self.db() as db:
                if authorized and text:
                    db.execute("INSERT OR IGNORE INTO inbox(update_id,chat_id,user_id,text,agent,state,created) "
                               "VALUES(?,?,?,?,?,'pending',?)",
                               (update_id, chat["id"], sender["id"], text[:20000], config["agent"], time.time()))
                # Advance only after the authorized message is durably queued.
                db.execute("UPDATE meta SET value=CAST(MAX(CAST(value AS INTEGER), ?) AS TEXT) WHERE key='offset'",
                           (update_id+1,))

    def authorized(self, row):
        config = self.config
        if (not config.get("installed") or not config.get("enabled")
                or row["user_id"] != config.get("owner_id") or row["chat_id"] != config.get("owner_chat")):
            raise Denied("Telegram connection is disabled or the owner pairing has changed.")
        agent = self.platform.agent(row["agent"])
        context = Context.telegram(row["user_id"], row["chat_id"])
        require(agent, "telegram.reply", context)
        return agent, context

    def set_state(self, update_id, state, **values):
        allowed = {"answer", "error", "next_part", "agent"}
        if set(values) - allowed:
            raise ValueError("Unknown inbox field")
        fields = ["state=?"] + [f"{key}=?" for key in values]
        with self.db() as db:
            db.execute("UPDATE inbox SET " + ",".join(fields) + " WHERE update_id=?",
                       [state, *values.values(), update_id])

    def handle(self, row, agent, context):
        store = self.platform.store(agent["id"])
        text = row["text"]
        if text == "/help" or text == "/start":
            return "Commands: /agent [name], /new, /status, /remember TEXT, /memories, /forget ID, /help"
        if text.startswith("/agent"):
            name = text.partition(" ")[2].strip()
            if not name:
                return "Agents: " + ", ".join(a["name"] for a in self.platform.config()["agents"].values())
            selected = self.platform.agent(name)
            require(selected, "telegram.reply", context)
            self.update(agent=selected["id"])
            return "Selected agent: " + selected["name"] + ". Each agent has separate memory."
        if text == "/new":
            store.session(context)
            return "Started a new conversation. Saved memories remain available."
        if text == "/status":
            return "Agent: " + agent["name"] + "; AI: " + agent["connection"] + "; audience: private Telegram chat."
        if text.startswith("/remember "):
            return "Saved memory: " + store.remember(context, text[10:])
        if text == "/memories":
            return "\n".join(r["id"] + ": " + r["text"] for r in store.notes(context)) or "No saved memories."
        if text.startswith("/forget "):
            store.forget(context, text[8:].strip())
            return "Memory removed from active storage. Existing conversations may still contain independent mentions."
        if text.startswith("/"):
            return "Unknown command. Use /help."
        result = self.runtime.respond(agent["id"], context, text)
        answer = result["answer"]
        if result["sources"]:
            answer += "\n\nSources:\n" + "\n".join(f"[{s['citation']}] {s['source']} ({s['id']})" for s in result["sources"])
        return answer

    def process(self):
        with self.db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM inbox WHERE state IN ('pending','ready') ORDER BY update_id")]
        for row in rows:
            try:
                agent, context = self.authorized(row)
                if row["state"] == "pending":
                    self.set_state(row["update_id"], "processing")
                    answer = self.handle(row, agent, context)
                    self.set_state(row["update_id"], "ready", answer=answer)
                    row["answer"] = answer
                # Bound every segment by UTF-16 units, not Python codepoints.
                parts, part, units = [], "", 0
                for character in row["answer"]:
                    width = len(character.encode("utf-16-le")) // 2
                    if units + width > 3500:
                        parts.append(part)
                        part, units = "", 0
                    part += character
                    units += width
                if part:
                    parts.append(part)
                for index in range(row["next_part"], len(parts)):
                    self.authorized(row)  # Recheck grants/disable before each send.
                    self.set_state(row["update_id"], "sending")
                    self.client().send(row["chat_id"], parts[index])
                    self.set_state(row["update_id"], "ready", next_part=index+1)
                self.set_state(row["update_id"], "sent")
            except (ArasError, OSError, ValueError) as error:
                with self.db() as db:
                    state = db.execute("SELECT state FROM inbox WHERE update_id=?", (row["update_id"],)).fetchone()[0]
                self.set_state(row["update_id"], "uncertain" if state == "sending" else "failed",
                               error=type(error).__name__)

    def recover(self):
        with self.db() as db:
            db.execute("UPDATE inbox SET state='uncertain',error='InterruptedDelivery' WHERE state='sending'")
            db.execute("UPDATE inbox SET state='failed',error='InterruptedRun' WHERE state='processing'")

    def resolve(self, update_id, retry=False):
        with self.db() as db:
            row = db.execute("SELECT * FROM inbox WHERE update_id=?", (update_id,)).fetchone()
            if not row or row["state"] not in {"failed", "uncertain"}:
                raise ArasError("Only failed or uncertain deliveries can be resolved.")
            state = ("ready" if row["answer"] else "pending") if retry else "dismissed"
            db.execute("UPDATE inbox SET state=?,error=NULL WHERE update_id=?", (state, update_id))

    def clear_history(self, chat_id, agent_id):
        # Caller must hold the worker lock; keep the polling offset to prevent replay.
        with self.db() as db:
            db.execute("DELETE FROM inbox WHERE chat_id=? AND agent=?", (chat_id, agent_id))
        with self.db() as db:
            db.execute("VACUUM")

    def run(self, show=print):
        if not self.config.get("installed"):
            raise ArasError("Telegram is not installed.")
        with file_lock(checked_path(self.platform.locks, "telegram.lock"), blocking=False):
            api = self.client()
            if api.call("getWebhookInfo").get("url"):
                raise ArasError("Telegram polling is unavailable while a webhook is configured.")
            self.recover()
            show("Telegram worker running. Pairing requests require local approval. Ctrl-C stops this worker.")
            failures = 0
            while self.config.get("installed"):
                try:
                    self.process()
                    with self.db() as db:
                        offset = int(db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0])
                    self.ingest(api.call("getUpdates", {"offset": offset, "timeout": 25,
                                                       "allowed_updates": ["message"]}))
                    failures = 0
                except ArasError as error:
                    failures += 1
                    show(str(error))
                    time.sleep(min(2 ** min(failures, 5), 30))

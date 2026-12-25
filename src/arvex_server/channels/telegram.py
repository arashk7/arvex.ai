"""Telegram long polling for an explicitly paired private chat."""

from contextlib import contextmanager
import getpass
from functools import partial
import json
import os
import re
import secrets
import sys
from threading import Event
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from filelock import FileLock, Timeout

from arvex_clt import ClientError

from ..provider import NoRedirect
from ..settings import ArvexError, read_json, write_json


_PAIRING_SECONDS = 600
_OFFSET_IDLE_SECONDS = 6 * 24 * 60 * 60


class TelegramError(ArvexError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class TelegramAPI:
    def __init__(self, token):
        if not isinstance(token, str) or re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) is None:
            raise ArvexError("Enter the Telegram bot token issued by BotFather.")
        self._token = token

    def call(self, method, **payload):
        try:
            request = Request(f"https://api.telegram.org/bot{self._token}/{method}",
                              data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
            timeout = payload.get("timeout", 0) + 8 if method == "getUpdates" else 8
            with build_opener(NoRedirect).open(request, timeout=timeout) as response:
                body = response.read(2_000_001)
        except HTTPError as error:
            error.close()
            if error.code == 409:
                raise TelegramError("Telegram polling conflicts with another worker or a configured webhook.") from None
            raise TelegramError(f"Telegram {method} failed (HTTP {error.code}).",
                                retryable=error.code == 429 or error.code >= 500) from None
        except (URLError, OSError, ValueError):
            raise TelegramError("Could not reach Telegram.", retryable=True) from None
        try:
            result = json.loads(body) if len(body) <= 2_000_000 else None
            if isinstance(result, dict) and result.get("ok") is True:
                return result["result"]
        except (KeyError, ValueError):
            pass
        raise TelegramError(f"Telegram returned an invalid {method} response.")


def _bot_details(api, expected_id=None):
    bot = api.call("getMe")
    if (not isinstance(bot, dict) or type(bot.get("id")) is not int or bot["id"] <= 0
            or not isinstance(bot.get("username"), str) or not re.fullmatch(r"[A-Za-z0-9_]+", bot["username"])):
        raise ArvexError("Telegram did not return a valid bot identity.")
    if expected_id is not None and expected_id != bot["id"]:
        raise ArvexError("The bot token belongs to a different Telegram bot ID.")
    return bot["id"], bot["username"]


def _config_path(agent):
    return agent.state_dir / "telegram-settings.json" if agent.instance else agent.path / "agent.json"


def _config(agent):
    path = _config_path(agent)
    if path.is_symlink():
        raise ArvexError("Telegram settings cannot be a symbolic link.")
    try:
        data = read_json(path)
    except FileNotFoundError:
        if not agent.instance:
            raise
        data = {}
    channels = data.setdefault("channels", {})
    if not isinstance(channels, dict):
        raise ArvexError("The agent's channels setting must be an object.")
    return data, channels


def is_paired(settings):
    return isinstance(settings, dict) and all(
        type(settings.get(key)) is int and settings[key] > 0 for key in ("user_id", "chat_id")
    )


def _private_message(message):
    if not isinstance(message, dict) or not isinstance(message.get("text"), str) or not message["text"].strip():
        return None
    sender, chat = message.get("from"), message.get("chat")
    if (not isinstance(sender, dict) or sender.get("is_bot") is True or type(sender.get("id")) is not int
            or sender["id"] <= 0 or not isinstance(chat, dict) or chat.get("type") != "private"
            or type(chat.get("id")) is not int or chat["id"] <= 0):
        return None
    return sender["id"], chat["id"], message["text"].strip()


def _require_polling(api):
    webhook = api.call("getWebhookInfo")
    if isinstance(webhook, dict) and webhook.get("url"):
        raise ArvexError("The bot has a webhook configured. Use a bot available for long polling.")


def _setup_command(agent):
    return f"arvex channel add telegram --agent {agent.name}"


def _start_command(agent):
    return f"arvex channel start --agent {agent.name}"


def install(agent, token, bot_id=None, *, show=print, on_pairing=None, stop=None):
    """Wait for a private pairing and activate Telegram for this agent."""
    from ..agent import agent_names, agents_directory, load_agent
    from .catalog import change_channel

    api = TelegramAPI(token)
    stop = stop or Event()
    bot_id, username = _bot_details(api, bot_id)
    directory = agent.config_dir / "telegram"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with FileLock(agent.state_dir / "telegram.lock", timeout=0, mode=0o600), \
                FileLock(directory / f"{bot_id}.lock", timeout=0, mode=0o600):
            _require_polling(api)
            settings = {"bot_id": bot_id, "username": username}
            worker = TelegramWorker(agent, api, settings, show=show, stop=stop)
            code = secrets.token_urlsafe(16)
            if on_pairing is None:
                show(f"Send /pair {code} in a private chat with @{username} within ten minutes.")
                show("Waiting for Telegram pairing. Press Ctrl+C to cancel.")
            else:
                on_pairing(username, code)
            update_id, user_id, chat_id = worker.wait_for_pairing(code, poll_timeout=2 if on_pairing else 25)

            settings.update(user_id=user_id, chat_id=chat_id)
            with FileLock(agents_directory(agent.project, create=True) / ".lock", mode=0o600):
                if stop.is_set():
                    raise ArvexError("Telegram pairing stopped.")
                agent.check_identity()
                for name in agent_names(agent.project):
                    if name != agent.name:
                        _, other_channels = _config(load_agent(name, agent.project))
                        other_bot = other_channels.get("telegram")
                        if is_paired(other_bot) and other_bot.get("bot_id") == bot_id:
                            raise ArvexError(f"This Telegram bot is already paired with {name}.")
                data, channels = _config(agent)
                channels["telegram"] = settings
                if on_pairing is None:
                    data["active_channel"] = "telegram"
                write_json(directory / f"{bot_id}.json", {"token": token})
                write_json(_config_path(agent), data)
            worker._checkpoint(update_id)
            worker._send(chat_id, f"Paired with {agent.name}." if on_pairing else
                         f"Paired with {agent.name}. Run {_start_command(agent)} to begin chatting.")
    except Timeout:
        raise ArvexError("Stop the Telegram worker before configuring this channel.") from None
    change_channel(agent.project, "telegram", operation="ensure")
    if on_pairing is None:
        show(f"Telegram @{username} (bot ID {bot_id}) is paired and active for {agent.name}. Run {_start_command(agent)}.")


def remove(agent):
    """Detach Telegram from this agent and clear its pairing."""
    from ..agent import agents_directory

    try:
        with FileLock(agent.state_dir / "telegram.lock", timeout=0, mode=0o600), \
                FileLock(agents_directory(agent.project, create=True) / ".lock", mode=0o600):
            agent.check_identity()
            data, channels = _config(agent)
            active = data.get("active_channel")
            if "telegram" not in channels and active != "telegram":
                return False
            channels.pop("telegram", None)
            if not channels:
                del data["channels"]
            if active in (None, "telegram"):
                data["active_channel"] = "terminal"
            write_json(_config_path(agent), data)
            return True
    except Timeout:
        raise ArvexError("Stop the Telegram worker with Ctrl+C before removing this channel.") from None


class TelegramWorker:
    def __init__(self, agent, api, settings, *, show=print, chat=None, stop=None):
        self.agent, self.api, self.settings = agent, api, settings
        self.show, self.chat = show, chat
        self.stop = stop or Event()
        self.cursor_path = agent.memory_dir / "telegram.json"
        try:
            cursor = read_json(self.cursor_path)
        except FileNotFoundError:
            cursor = {}
        self.cursor = cursor if cursor.get("bot_id") == self.settings["bot_id"] else {}
        if self.cursor and (type(cursor.get("update_id")) is not int
                            or not isinstance(cursor.get("seen_at"), (int, float))):
            raise ArvexError("The Telegram update cursor is invalid.")

    def _updates(self, poll_timeout=25, *, allowed_updates=("message",)):
        if self.cursor and time.time() - self.cursor["seen_at"] >= _OFFSET_IDLE_SECONDS:
            # After a week without updates, Telegram can restart its sequence at a random ID.
            self.cursor = {}
        options = {"timeout": poll_timeout, "limit": 20, "allowed_updates": list(allowed_updates)}
        if self.cursor:
            options["offset"] = self.cursor["update_id"] + 1
        updates = self.api.call("getUpdates", **options)
        if not isinstance(updates, list):
            raise TelegramError("Telegram returned an invalid getUpdates response.")
        valid = [item for item in updates if isinstance(item, dict) and type(item.get("update_id")) is int
                 and item["update_id"] > 0]
        for update in sorted(valid, key=lambda item: item["update_id"]):
            if not self.cursor or update["update_id"] > self.cursor["update_id"]:
                yield update

    def _cursor_for(self, update_id):
        return {"bot_id": self.settings["bot_id"], "update_id": update_id, "seen_at": time.time()}

    def _checkpoint(self, update_id):
        cursor = self._cursor_for(update_id)
        write_json(self.cursor_path, cursor)
        self.cursor = cursor

    def wait_for_pairing(self, code, *, poll_timeout=25):
        deadline = time.monotonic() + _PAIRING_SECONDS
        expired = f"Telegram pairing expired. Run {_setup_command(self.agent)} again."
        while not self.stop.is_set() and (remaining := deadline - time.monotonic()) > 0:
            try:
                for update in self._updates(min(poll_timeout, max(1, int(remaining)))):
                    if self.stop.is_set():
                        raise ArvexError("Telegram pairing stopped.")
                    if time.monotonic() >= deadline:
                        raise ArvexError(expired)
                    if identity := _private_message(update.get("message")):
                        user_id, chat_id, text = identity
                        command, *value = text.split(maxsplit=1)
                        if (command.split("@", 1)[0] == "/pair" and value
                                and secrets.compare_digest(value[0].encode(), code.encode())):
                            return update["update_id"], user_id, chat_id
                    # Setup skips chat messages and checkpoints only after pairing succeeds.
                    self.cursor = self._cursor_for(update["update_id"])
            except TelegramError as error:
                if not error.retryable:
                    raise
                self.show(f"{error} Retrying Telegram pairing.")
                self.stop.wait(min(5, max(0, deadline - time.monotonic())))
        if self.stop.is_set():
            raise ArvexError("Telegram pairing stopped.")
        raise ArvexError(expired)

    def poll(self, poll_timeout=25):
        for update in self._updates(poll_timeout):
            if self.stop.is_set():
                return
            reply = self._reply(update.get("message"))
            # Never replay a delivery with an unknown outcome. Agent chat keeps
            # its own receipt if a crash happens before this checkpoint.
            self._checkpoint(update["update_id"])
            if reply is not None and not self.stop.is_set():
                self._send(*reply)

    def _send(self, chat_id, text):
        try:
            # Each Python character uses at most two UTF-16 units.
            for start in range(0, len(text), 2048):
                if self.stop.is_set():
                    return
                self.api.call("sendMessage", chat_id=chat_id, text=text[start:start + 2048])
        except TelegramError:
            self.show("Telegram delivery could not be confirmed.")

    def _paired_message(self, message):
        identity = _private_message(message)
        if identity is None:
            return None
        user_id, chat_id, _ = identity
        if (self.settings.get("user_id") != user_id or self.settings.get("chat_id") != chat_id
                or type(message.get("message_id")) is not int):
            return None
        return identity

    def _reply(self, message):
        if (identity := self._paired_message(message)) is None:
            return None
        _, chat_id, text = identity
        command = text.split(maxsplit=1)[0].split("@", 1)[0]
        if command == "/pair":
            return None
        if command == "/start":
            return chat_id, f"Send {self.agent.name} a text message to chat."
        key = f"telegram:{self.settings['bot_id']}:{chat_id}:{message['message_id']}"
        try:
            return chat_id, self.chat(text, message_id=key)
        except (ArvexError, ClientError, OSError) as error:
            self.show(f"Arvex could not answer a Telegram message ({type(error).__name__}).")
            return chat_id, "Arvex could not answer. Check the terminal and try again."

@contextmanager
def polling_connection(agent):
    from .catalog import require_channel

    require_channel(agent, "telegram")
    try:
        with FileLock(agent.state_dir / "telegram.lock", timeout=0, mode=0o600):
            agent.check_identity()
            data, channels = _config(agent)
            settings = channels.get("telegram")
            if not is_paired(settings) or type(settings.get("bot_id")) is not int or settings["bot_id"] <= 0:
                raise ArvexError(f"Pair Telegram with {_setup_command(agent)} first.")
            bot_id = settings["bot_id"]
            directory = agent.config_dir / "telegram"
            missing_token = f"The Telegram bot token is missing. Run {_setup_command(agent)} again."
            if not directory.is_dir():
                raise ArvexError(missing_token)
            with FileLock(directory / f"{bot_id}.lock", timeout=0, mode=0o600):
                try:
                    api = TelegramAPI(read_json(directory / f"{bot_id}.json").get("token"))
                except FileNotFoundError:
                    raise ArvexError(missing_token) from None
                _, username = _bot_details(api, bot_id)
                _require_polling(api)
                yield api, data, settings, username
    except Timeout:
        raise ArvexError("A Telegram worker is already running for this agent or bot.") from None


def listen(worker, *, poll_timeout=25):
    from .catalog import require_channel

    while not worker.stop.is_set():
        require_channel(worker.agent, "telegram")
        try:
            worker.poll(poll_timeout)
        except TelegramError as error:
            if not error.retryable:
                raise
            worker.show(f"{error} Retrying in five seconds.")
            worker.stop.wait(5)


def run(agent, *, show=print):
    """Listen for messages until the user stops the worker."""
    from ..server import project_client

    try:
        with polling_connection(agent) as (api, data, settings, username):
            with project_client(agent.project, file_access=data.get("file_access", "none"),
                                terminal_access=data.get("terminal_access") is True,
                                protected_directory=agent.config_dir,
                                approval_mode=data.get("approval_mode", "ask"), channel="telegram") as client:
                client.agents()
                worker = TelegramWorker(agent, api, settings, show=show, chat=partial(client.chat, agent.name))
                show(f"Telegram @{username} is listening for {agent.name}. Press Ctrl+C to stop.")
                listen(worker)
    except ClientError as error:
        raise ArvexError(str(error)) from error


def register_commands(add):
    parser = add.add_parser("telegram", help="Configure and pair a Telegram bot for an agent")
    parser.add_argument("--agent", required=True, help="Agent name")
    parser.add_argument("--bot-id", type=int, help="Expected numeric bot ID from Telegram")
    parser.set_defaults(channel_handler=_install_command)


def _install_command(agent, args):
    token = os.environ.get("ARVEX_TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        if not sys.stdin.isatty():
            raise ArvexError("Set ARVEX_TELEGRAM_BOT_TOKEN or run setup in an interactive terminal.")
        token = getpass.getpass("Telegram bot token: ").strip()
    install(agent, token, args.bot_id, show=lambda message: print(message, flush=True))

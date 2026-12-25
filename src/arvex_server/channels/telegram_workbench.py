"""Lifecycle for Telegram bots managed by the workbench."""

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
import time
from uuid import uuid4

from ..agent_graph import AgentGraph, workflow_settings
from ..settings import ArvexError, read_json
from .catalog import agent_disabled_channels, project_channels, require_channel
from .telegram import TelegramError, TelegramWorker, _config, install, is_paired, listen, polling_connection, remove


@dataclass
class TelegramApproval:
    text: str
    deadline: float = field(default_factory=lambda: time.monotonic() + 600)
    result: Future = field(default_factory=Future)


class WorkbenchTelegramWorker(TelegramWorker):
    """Keep long polling responsive while a turn waits for an inline approval."""

    def __init__(self, *args, executor, **kwargs):
        super().__init__(*args, **kwargs)
        self.executor = executor
        self.turn = None
        self.messages = deque(maxlen=20)
        self.approvals = SimpleQueue()
        self.pending = {}

    def confirm(self, request):
        approval = TelegramApproval(request.message)
        self.approvals.put(approval)
        while not self.stop.is_set() and time.monotonic() < approval.deadline:
            try:
                allowed = approval.result.result(timeout=.2)
            except TimeoutError:
                continue
            if allowed and not self.stop.is_set():
                require_channel(self.agent, "telegram")
                return True
            return False
        return False

    def publish_approvals(self):
        self.pending = {token: (approval, message_id) for token, (approval, message_id) in self.pending.items()
                        if time.monotonic() < approval.deadline}
        while not self.stop.is_set():
            try:
                approval = self.approvals.get_nowait()
            except Empty:
                return
            if time.monotonic() >= approval.deadline:
                continue
            token = uuid4().hex
            buttons = [[{"text": label, "callback_data": f"{action}:{token}"}
                        for label, action in (("Allow once", "allow"), ("Deny", "deny"))]]
            chunks = [approval.text[i:i + 2048] for i in range(0, len(approval.text), 2048)]
            chat_id = self.settings["chat_id"]
            try:
                for chunk in chunks[:-1]:
                    if self.stop.is_set():
                        return
                    self.api.call("sendMessage", chat_id=chat_id, text=chunk)
                if self.stop.is_set():
                    return
                sent = self.api.call("sendMessage", chat_id=chat_id, text=chunks[-1],
                                     reply_markup={"inline_keyboard": buttons})
                if not isinstance(sent, dict) or type(sent.get("message_id")) is not int:
                    raise TelegramError("Telegram did not return an approval message ID.")
                self.pending[token] = approval, sent["message_id"]
            except TelegramError:
                approval.result.set_result(False)
                self.show("The Telegram approval could not be delivered.")

    def answer_approval(self, query):
        if not isinstance(query, dict) or not isinstance(query.get("id"), str):
            return
        sender, message, data = query.get("from"), query.get("message"), query.get("data")
        if not isinstance(sender, dict) or not isinstance(message, dict) or not isinstance(data, str):
            return
        chat = message.get("chat")
        if (sender.get("id") != self.settings["user_id"] or not isinstance(chat, dict)
                or chat.get("type") != "private" or chat.get("id") != self.settings["chat_id"]):
            return
        action, _, token = data.partition(":")
        status = "This approval is no longer available."
        if action in ("allow", "deny") and token in self.pending:
            approval, message_id = self.pending[token]
            if message.get("message_id") == message_id and time.monotonic() < approval.deadline:
                del self.pending[token]
                approval.result.set_result(action == "allow")
                status = "Allowed once." if action == "allow" else "Denied."
        try:
            self.api.call("answerCallbackQuery", callback_query_id=query["id"], text=status)
        except TelegramError:
            self.show("Could not acknowledge the Telegram approval.")

    def poll(self, poll_timeout=2):
        if self.turn is not None and self.turn.done():
            finished, self.turn = self.turn, None
            if reply := finished.result():
                self._send(*reply)
        if self.turn is None and self.messages and not self.stop.is_set():
            self.turn = self.executor.submit(self._reply, self.messages.popleft())
        self.publish_approvals()
        for update in self._updates(poll_timeout, allowed_updates=("message", "callback_query")):
            if self.stop.is_set():
                return
            # Keep polling approvals without redelivering accepted turns.
            self._checkpoint(update["update_id"])
            if "callback_query" in update:
                self.answer_approval(update["callback_query"])
            elif identity := self._paired_message(update.get("message")):
                if len(self.messages) < self.messages.maxlen:
                    self.messages.append(update["message"])
                else:
                    self._send(identity[1], "Arvex’s message queue is full. Please try again shortly.")


class TelegramWorkbench:
    def __init__(self, runtime):
        self.runtime = runtime
        self.lock = Lock()
        self.jobs = {}
        self.closed = False

    def status(self, agent):
        with self.lock:
            _, channels = _config(agent)
            settings = channels.get("telegram")
            paired = is_paired(settings)
            _, _, state = self.jobs.get(agent.runtime_key, (None, None, {}))
            return {"paired": paired, "username": settings.get("username") if paired else None,
                    "enabled": ("telegram" in project_channels(agent.project)
                                and "telegram" not in agent_disabled_channels(agent)), "status": "idle", **state}

    def start(self, agent, token=None):
        data = read_json(agent.path / "agent.json")
        if "telegram" in agent_disabled_channels(agent):
            raise ArvexError("Enable Telegram in the agent's Configuration first.")
        if token is None:
            require_channel(agent, "telegram")
        if not AgentGraph(workflow_settings(agent, data)).accepts("telegram"):
            raise ArvexError("Connect Telegram to Model in this agent's workflow first.")
        with self.lock:
            if self.closed:
                raise ArvexError("The workbench is shutting down.")
            job = self.jobs.get(agent.runtime_key)
            if job and job[0].is_alive():
                raise ArvexError("Stop the current Telegram worker before starting another.")
            stop = Event()
            state = {"status": "connecting"}

            def update(**fields):
                with self.lock:
                    state.clear()
                    state.update(fields)

            def work():
                worker = None

                def chat(message, message_id):
                    if stop.is_set():
                        raise ArvexError("Telegram stopped.")
                    return self.runtime.runtime(agent).message(
                        message, message_id, channel="telegram", stop=stop, confirm_tool_access=worker.confirm)

                try:
                    if token is not None:
                        install(agent, token, stop=stop, show=lambda _: None, on_pairing=lambda username, code: update(
                            status="pairing", pairing_username=username, pairing_code=code))
                    if not stop.is_set():
                        with polling_connection(agent) as (api, _, settings, _):
                            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="telegram-turn") as executor:
                                worker = WorkbenchTelegramWorker(
                                    agent, api, settings, stop=stop, chat=chat, executor=executor,
                                    show=lambda message: update(status="listening", notice=message))
                                update(status="listening")
                                try:
                                    listen(worker, poll_timeout=2)
                                except BaseException:
                                    # Cancel any in-flight turn before the executor joins.
                                    worker.stop.set()
                                    raise
                except ArvexError as error:
                    if worker is not None or not stop.is_set():
                        update(status="error", error=str(error))
                except OSError:
                    update(status="error", error="Could not read or save Telegram settings.")
                finally:
                    with self.lock:
                        if state["status"] != "error":
                            state.clear()
                            state["status"] = "idle"

            thread = Thread(target=work, daemon=True, name=f"telegram-{agent.name}")
            self.jobs[agent.runtime_key] = thread, stop, state
            thread.start()
        return self.status(agent)

    def stop(self, agent):
        with self.lock:
            if job := self.jobs.get(agent.runtime_key):
                thread, stop, state = job
                if thread.is_alive():
                    stop.set()
                    if state["status"] != "idle":
                        state.clear()
                        state["status"] = "stopping"
        return self.status(agent)

    def disconnect(self, agent):
        with self.lock:
            if job := self.jobs.get(agent.runtime_key):
                if job[0].is_alive():
                    raise ArvexError("Stop Telegram before disconnecting the bot.")
                del self.jobs[agent.runtime_key]
            remove(agent)
        return self.status(agent)

    def close(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
            for _, stop, _ in jobs:
                stop.set()
        for thread, _, _ in jobs:
            thread.join(timeout=3)

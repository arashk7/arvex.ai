"""Admin-only, bounded GUI sign-in jobs; provider credentials never enter status."""

import re
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .settings import ArvexError, config_directory
from .project_config import update_project_configuration


class ConnectionManager:
    def __init__(self, project):
        self.project = project
        self.root = config_directory(project / ".arvex")
        self.lock = Lock()
        self.jobs = {}
        self.closed = False

    def _job(self, identifier):
        job = self.jobs.get(identifier)
        if job is None:
            raise ArvexError("This sign-in attempt is unavailable. Start a new connection.")
        return job

    def status(self, identifier):
        with self.lock:
            job = self._job(identifier)
            return {key: job[key] for key in ("id", "provider", "account", "status", "url", "input_kind", "error", "message")}

    def start(self, provider, account="default", *, reconnect=False):
        if provider not in ("chatgpt", "claude", "claude_account"):
            raise ArvexError("Choose ChatGPT or Claude sign-in; API keys are saved in General settings.")
        if not isinstance(account, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", account) is None:
            raise ArvexError("Choose an account/profile label of 1–48 letters, digits, underscores, or hyphens.")
        with self.lock:
            if self.closed:
                raise ArvexError("The workbench is shutting down.")
            for existing in self.jobs.values():
                if existing["status"] in ("starting", "waiting", "cancelling"):
                    if existing["provider"] == provider and existing["account"] == account:
                        return existing["id"]
                    raise ArvexError("Finish or cancel the current provider sign-in first.")
            while len(self.jobs) >= 16:
                self.jobs.pop(next(iter(self.jobs)))
            identifier = uuid4().hex
            job = {"id": identifier, "provider": provider, "account": account, "status": "starting",
                   "url": "", "input_kind": "", "error": "", "message": "Preparing connection…",
                   "cancelled": Event(), "submit": None}
            self.jobs[identifier] = job
            worker = Thread(target=self._run, args=(job, reconnect), daemon=True, name="arvex-sign-in")
            job["worker"] = worker
            worker.start()
            return identifier

    def _present(self, job, url):
        parsed = urlsplit(url)
        hosts = {"auth.openai.com"} if job["provider"] == "chatgpt" else {
            "platform.claude.com", "console.anthropic.com", "claude.ai", "auth.anthropic.com"}
        query = parse_qs(parsed.query, max_num_fields=64)
        if (len(url) > 16000 or parsed.scheme != "https" or parsed.hostname not in hosts or parsed.username
                or parsed.password or {"access_token", "refresh_token", "id_token", "id_token_hint"} & query.keys()):
            raise ArvexError("The provider returned an unsupported sign-in URL.")
        with self.lock:
            if job["cancelled"].is_set():
                raise ArvexError("Provider sign-in was cancelled.")
            job.update(status="waiting", url=url, message="Continue in your browser, then return here.")

    def _ready(self, job, submit, kind):
        with self.lock:
            job.update(submit=submit, input_kind=kind)

    def _run(self, job, reconnect):
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            if job["provider"] == "chatgpt":
                from .chatgpt import _authorize, connect
                def authorize(host, previous, show, **options):
                    return _authorize(host, previous, lambda _: None, open_browser=lambda url: self._present(job, url),
                                      cancelled=job["cancelled"], use_hint=False,
                                      on_ready=lambda submit: self._ready(job, submit, "callback_url"), **options)
                result = connect(self.root, job["account"], None, show=lambda _: None,
                                 authorize=authorize, reconnect=reconnect)
            elif job["provider"] == "claude_account":
                from .claude_account import connect_gui
                result = connect_gui(job["account"], present=lambda url: self._present(job, url),
                                     ready=lambda submit: self._ready(job, submit, "code"),
                                     cancelled=job["cancelled"], reconnect=reconnect)
            else:
                from .claude import connect_gui
                result = connect_gui(job["account"], present=lambda url: self._present(job, url),
                                     ready=lambda submit: self._ready(job, submit, "code"),
                                     cancelled=job["cancelled"], reconnect=reconnect)
            if job["cancelled"].is_set():
                raise ArvexError("Provider sign-in was cancelled.")
            update_project_configuration(self.project, provider=job["provider"], account=job["account"])
            with self.lock:
                job.update(status="complete", message="Using saved connection." if result.get("reused") else "Connected.")
        except Exception as error:
            with self.lock:
                job.update(status="cancelled" if job["cancelled"].is_set() else "failed",
                           error=str(error) if isinstance(error, ArvexError) else "Provider sign-in could not complete. Retry from General settings.")
        finally:
            with self.lock:
                job.update(url="", submit=None, input_kind="")

    def submit(self, identifier, value):
        with self.lock:
            job = self._job(identifier)
            if job["status"] != "waiting" or job["submit"] is None or job["cancelled"].is_set():
                raise ArvexError("This sign-in attempt is not waiting for input.")
            submit = job["submit"]
        submit(value)

    def cancel(self, identifier):
        with self.lock:
            job = self._job(identifier)
            if job["status"] in ("starting", "waiting"):
                job["cancelled"].set()
                job.update(status="cancelling", url="", message="Cancelling sign-in…")

    def close(self):
        with self.lock:
            self.closed = True
            jobs = list(self.jobs.values())
            for job in jobs:
                job["cancelled"].set()
        for job in jobs:
            job["worker"].join(timeout=10)

"""A loopback browser view over the same settings and run harness as the CLI."""

import asyncio
from base64 import b64decode
from contextlib import closing
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import sqlite3
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit

from filelock import Timeout

from arvex_server import loop_plan
from arvex_server.context_layout import RESERVE, VOLUMES, default_layout
from arvex_server.settings import ArvexError
from arvex_server.structured import parse_json

from .canvas import Canvas
from .config import create_tool, load_agent, update_settings
from .runtime import RunControl, read_run, run_agent, state_directory
from .studio import knowledge, save_document
from .transcript import TerminalLog, run_event_line


ASSETS = {"/editor": ("editor.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"),
          "/api.js": ("api.js", "text/javascript"), "/studio.js": ("studio.js", "text/javascript"),
          "/workbench-theme.js": ("workbench-theme.js", "text/javascript"),
          "/terminal.js": ("terminal.js", "text/javascript"), "/terminal.css": ("terminal.css", "text/css")}
PAGE = Path(__file__).with_name("ui")
WORKFLOW_ASSETS = {
    "/assets/arvex.png": ("arvex.png", "image/png"),
    "/agent-chat": ("index.html", "text/html"),
    "/workflow-editor": ("index.html", "text/html"),
    "/loop-editor": ("index.html", "text/html"),
    "/agent-profiler": ("index.html", "text/html"),
    "/assets/workbench.js": ("workbench.js", "text/javascript"),
    "/assets/workbench.css": ("workbench.css", "text/css"),
    "/assets/workflow-flow.css": ("workflow-flow.css", "text/css"),
}
WORKFLOW_PAGE = Path(__file__).resolve().parents[1] / "arvex_server" / "gui_assets"


def _workflow_app(workbench):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from arvex_server.remote import TurnConflict
    from arvex_server.workflow_api import loop_router, profiler_router, router

    def target(request):
        params = request.query_params
        value = (params.get("source", ""), params.get("agent", ""))
        return (*value, params["project"]) if "project" in params else value

    def agent(name: str, request: Request):
        selected = workbench.agent(target(request))
        if selected.name != name:
            raise ArvexError("Choose this agent from the workbench.")
        return selected

    def workspace(selected, request):
        value = workbench.project_workspace(target(request)) or workbench.workspace
        return Path(value).expanduser().resolve() if value else selected.path

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router(agent, workspace, terminal=workbench.terminal))
    app.include_router(loop_router(agent, terminal=workbench.terminal))
    app.include_router(profiler_router(agent))

    @app.exception_handler(ArvexError)
    @app.exception_handler(Timeout)
    async def workflow_error(request, error):
        return JSONResponse({"error": str(error)}, status_code=409 if isinstance(error, TurnConflict) else 400)

    return app


class Workbench:
    def __init__(self, agent, directory, workspace, demo, *, terminal=None):
        self.canvas = Canvas(directory) if directory is not None else None
        self.path = agent.path if agent is not None else None
        self.workspace = str(Path(workspace).expanduser().resolve()) if workspace is not None else (
            str(self.canvas.directory) if self.canvas else "")
        self.demo = demo
        self.lock = Lock()
        self.session = None
        self.terminal = terminal if terminal is not None else TerminalLog()

    def agent(self, target):
        if self.canvas is None:
            return load_agent(self.path)
        source, identity = target[:2]
        if not identity:
            raise ArvexError("Choose an agent from this workspace.")
        path, item = self.canvas.resolve(source, identity)
        agent = load_agent(path)
        if agent.data["id"] != item["agent_id"]:
            raise ArvexError("The agent definition changed. Reopen it before editing.")
        return agent

    def project_workspace(self, target):
        if self.canvas and len(target) == 3:
            return self.canvas.agent_workspace(target[2], target[0], target[1])
        return None

    def settings(self, target):
        agent = self.agent(target)
        data = agent.settings()
        sources = {kind: VOLUMES[kind] for kind in ("history", "recall", "knowledge")}
        layout = default_layout(data["context_limit"])
        layout["volumes"] = [volume for volume in layout["volumes"] if volume["kind"] in sources]
        workspace = self.project_workspace(target)
        return {**data, "workspace": str(workspace) if workspace else self.workspace,
                "workspace_fixed": workspace is not None, "demo": self.demo,
                "context_default": layout, "context_reserve": RESERVE,
                "context_sources": {kind: {"label": spec[0], "description": spec[1]} for kind, spec in sources.items()},
                "loop_default": loop_plan.default_graph(), "loop_catalog": loop_plan.catalog()}

    def update(self, target, payload):
        if not isinstance(payload.get("revision"), str):
            raise ArvexError("Reload settings before saving.")
        agent = self.agent(target)
        update_settings(agent, payload.get("changes"), revision=payload["revision"])
        return self.settings(target)

    def scaffold_tool(self, target, payload):
        if not isinstance(payload.get("revision"), str):
            raise ArvexError("Reload settings before creating a tool.")
        create_tool(self.agent(target), payload.get("name"), revision=payload["revision"])
        return self.settings(target)

    def history(self, target):
        agent = self.agent(target)
        try:
            return {"events": read_run(agent)}
        except ArvexError as error:
            if str(error) != "This agent has no recorded runs.":
                raise
            return {"events": []}

    def chat_history(self, target, *, clear=False):
        agent = self.agent(target)
        key = self.chat_key(self.project_workspace(target))
        path = state_directory(agent) / "workbench-chat.sqlite3"
        with self.lock:
            if clear and self.session and self.session["running"] and self.session["target"] == target:
                raise ArvexError("Stop the active run before clearing this conversation.")
            if not path.is_file():
                return {"messages": []}
            with closing(sqlite3.connect(path)) as db, db:
                if clear:
                    db.execute("DELETE FROM turns WHERE scope = ?", (key,))
                    return {"messages": []}
                turns = db.execute("SELECT prompt, answer FROM turns WHERE scope = ? ORDER BY id DESC LIMIT 40", (key,)).fetchall()
            return {"messages": [{"role": role, "content": content} for prompt, answer in reversed(turns)
                                 for role, content in (("user", prompt), ("assistant", answer))]}

    def chat_key(self, project):
        return json.dumps([self.demo, str(project if project else self.workspace)])

    def save_chat_turn(self, agent, key, prompt, answer):
        path = state_directory(agent) / "workbench-chat.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, "
                       "prompt TEXT NOT NULL, answer TEXT NOT NULL)")
            db.execute("INSERT INTO turns(scope, prompt, answer) VALUES (?, ?, ?)", (key, prompt, answer))

    def documents(self, target, name=None):
        return knowledge(self.agent(target), name)

    def update_document(self, target, payload):
        return save_document(self.agent(target), payload)

    def start(self, target, payload, *, chat=False):
        case_name = payload.get("evaluation")
        project_workspace = self.project_workspace(target)
        workspace = str(project_workspace) if project_workspace else payload.get("workspace")
        if not isinstance(workspace, str) or len(workspace) > 4096:
            raise ArvexError("Choose a workspace directory.")
        agent = self.agent(target)
        if self.canvas:
            from .canvas_peers import with_canvas_peers
            agent = with_canvas_peers(agent, self.canvas)
        evaluation = None
        if case_name is not None:
            evaluation = next((case for case in agent.data.get("evaluations", ()) if case["name"] == case_name), None)
            if evaluation is None:
                raise ArvexError("Save the evaluation case before running it.")
        message = evaluation["message"] if evaluation else payload.get("message")
        if not isinstance(message, str) or not message.strip() or len(message) > 12_000:
            raise ArvexError("Enter a message of 1–12,000 characters.")
        chat_message = message if chat else None
        if chat and (files := payload.get("attachments", [])):
            if message.strip() == "/compact":
                raise ArvexError("Send /compact without attachments.")
            if not isinstance(files, list) or len(files) > 3:
                raise ArvexError("Attach up to three UTF-8 text files.")
            documents, size = [], 0
            for file in files:
                if (not isinstance(file, dict) or file.get("media_type") != "text/plain"
                        or not isinstance(file.get("name"), str) or not 1 <= len(file["name"]) <= 240
                        or not isinstance(file.get("data"), str)):
                    raise ArvexError("Attach UTF-8 text files to this agent.")
                try:
                    decoded = b64decode(file["data"], validate=True)
                    size += len(decoded)
                    documents.append({"name": file["name"], "content": decoded.decode("utf-8")})
                except ValueError:
                    raise ArvexError("Attachments must contain valid UTF-8 text.") from None
            message += "\n\nAttached files (quoted JSON):\n" + json.dumps(documents, ensure_ascii=False)
            if size > 8_000 or len(message) > 12_000:
                raise ArvexError("Use up to 8,000 bytes of attachments and 12,000 characters per message with attachments.")
        control = RunControl(agent)
        with self.lock:
            if self.session and self.session["running"]:
                raise ArvexError("An agent run is already active in this window.")
            self.session = {"token": token_urlsafe(16), "target": target, "control": control, "events": [],
                            "running": True, "result": None}
            token = self.session["token"]
        chat_key = self.chat_key(project_workspace) if chat else None
        Thread(target=self._run, args=(agent, control, message, workspace, evaluation, chat_message, chat_key),
               daemon=True, name="arvex-run").start()
        return {"run": token}

    def _run(self, agent, control, message, workspace, evaluation, chat_message, chat_key):
        def event(value):
            with self.lock:
                self.session["events"].append(value)
            if value["type"] == "run_stopped" and value["answer"] is not None:
                self.terminal.write(value["answer"])
            if line := run_event_line(value):
                status = value.get("status")
                failed = (value["type"] == "tool_result" and status != "ok"
                          or value["type"] == "run_stopped" and status != "completed")
                self.terminal.write(line, kind="error" if failed else "output")

        def confirm(item, seconds):
            self.terminal.write(f"Approval requested for {item['tool']}.")
            return control.ask(item, timeout=seconds)

        try:
            result = asdict(run_agent(agent, message, workspace=workspace or None, demo=self.demo, control=control,
                                      confirm=confirm, on_event=event))
        except (ArvexError, Timeout, OSError, UnicodeError) as error:
            control.finish("failed")
            result = {"status": "failed", "reason": str(error), "answer": None}
            self.terminal.write(f"Error: {error}", kind="error")
        except Exception:
            control.finish("failed")
            result = {"status": "failed", "reason": "The run failed unexpectedly.", "answer": None}
            import logging
            logging.exception("Unexpected single-agent workbench error")
            self.terminal.write(result["reason"], kind="error")
        if evaluation:
            result["evaluation"] = evaluation["name"]
            result["passed"] = result["status"] == "completed" and evaluation["contains"] in (result["answer"] or "")
            status = "passed" if result["passed"] else "failed"
            self.terminal.write(f"Evaluation {evaluation['name']} {status}.", kind="output" if result["passed"] else "error")
        with self.lock:
            if chat_message is not None and result["answer"] is not None:
                try:
                    self.save_chat_turn(agent, chat_key, chat_message, result["answer"])
                except (ArvexError, OSError, sqlite3.Error) as error:
                    self.terminal.write(f"Could not save this conversation turn: {error}", kind="error")
            self.session.update(running=False, result=result)

    def state(self, target):
        with self.lock:
            if self.session is None or self.session["target"] != target:
                return {"run": None}
            session = self.session
            result = {"run": session["token"], "running": session["running"],
                      "events": list(session["events"]), "result": session["result"]}
        return {**result, **session["control"].snapshot()}

    def active_control(self, target, payload):
        with self.lock:
            if (not self.session or self.session["target"] != target or not self.session["running"]
                    or payload.get("run") != self.session["token"]):
                raise ArvexError("This run has already stopped or changed.")
            return self.session["control"]

    def change_steps(self, target, payload):
        if type(payload.get("save")) is not bool:
            raise ArvexError("Choose whether the new limit applies to future runs.")
        control = self.active_control(target, payload)
        control.change_limit(payload.get("limit"), save=payload["save"])
        return control.snapshot()

    def approve(self, target, payload):
        if type(payload.get("allow")) is not bool:
            raise ArvexError("Choose whether to allow this tool call.")
        self.active_control(target, payload).approve(payload.get("approval"), payload["allow"])
        return {"recorded": True}

    def cancel(self, target, payload):
        self.active_control(target, payload).cancel()
        return {"recorded": True}


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, agent=None, *, directory=None, workspace=None, demo=False, port=0, frame_parent=None, terminal=None):
        self.token = token_urlsafe(32)
        self.frame_parent = frame_parent
        # Pages embedded in the project workbench write to its Terminal, so there is one log to read.
        shared = terminal is not None
        if shared:
            terminal.secrets += (self.token,)
        else:
            terminal = TerminalLog(secrets=(self.token,))
        self.workbench = Workbench(agent, directory, workspace, demo, terminal=terminal)
        self.workflow_app = _workflow_app(self.workbench)
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        if shared:
            return
        target = agent.name if agent is not None else self.workbench.canvas.directory
        terminal.command("arvex", "gui", target, *(("--demo",) if demo else ()))
        terminal.write(f"Workbench listening on {self.origin}.")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return  # URLs and run contents are private.

    def _send(self, status, body, content_type):
        style = "'self'"
        if b"__ARVEX_STYLE_NONCE__" in body and content_type == "text/html":
            nonce = token_urlsafe(24)
            body = body.replace(b"__ARVEX_STYLE_NONCE__", nonce.encode())
            style += f" 'nonce-{nonce}'"
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        path = urlsplit(self.path).path
        embedded = path in ("/editor", "/agent-chat", "/agent-profiler") or (
            self.server.frame_parent is not None and path in ("/workflow-editor", "/loop-editor"))
        ancestors = "'self'" if embedded else "'none'"
        if embedded and self.server.frame_parent:
            ancestors += " " + self.server.frame_parent
        self.send_header("Content-Security-Policy", f"default-src 'none'; script-src 'self'; style-src {style}; connect-src 'self'; img-src 'self' data:; frame-src 'self'; frame-ancestors {ancestors}; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _json(self, data, status=HTTPStatus.OK):
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

    def _origin_allowed(self):
        return (self.headers.get("Host") == urlsplit(self.server.origin).netloc
                and self.headers.get("Origin") in (None, self.server.origin))

    def _authorized(self):
        supplied = self.headers.get("Authorization", "")
        return supplied.isascii() and compare_digest(supplied, "Bearer " + self.server.token)

    def target(self):
        params = parse_qs(urlsplit(self.path).query)
        target = (params.get("source", [""])[0], params.get("agent", [""])[0])
        return (*target, params["project"][0]) if "project" in params else target

    def _target_name(self, target):
        source, _ = target[:2]
        app = self.server.workbench
        if not app.canvas:
            return str(app.path)
        if source.startswith("installed:"):
            return source.removeprefix("installed:")
        if source.startswith("local:"):
            return str(app.canvas.directory / source.removeprefix("local:"))
        return source

    def do_GET(self):
        if not self._origin_allowed():
            self._json({"error": "Use the local Arvex address."}, HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        path = url.path
        if path in ASSETS:
            name, content_type = ASSETS[path]
            self._send(HTTPStatus.OK, (PAGE / name).read_bytes(), content_type)
            return
        if path in WORKFLOW_ASSETS:
            name, content_type = WORKFLOW_ASSETS[path]
            self._send(HTTPStatus.OK, (WORKFLOW_PAGE / name).read_bytes(), content_type)
            return
        if not self._authorized():
            self._json({"error": "Open the access link printed by Arvex."}, HTTPStatus.UNAUTHORIZED)
            return
        if self._workflow_request(url):
            return
        app = self.server.workbench
        terminal = app.terminal
        params = parse_qs(url.query)
        if path == "/api/terminal":
            after = params.get("after", ["0"])[0]
            if not (after.isascii() and after.isdecimal() and len(after) <= 16):
                self._json({"error": "Invalid terminal cursor."}, HTTPStatus.BAD_REQUEST)
            else:
                self._json(terminal.snapshot(int(after)))
            return
        target = self.target()
        name = self._target_name(target)
        if path == "/api/settings":
            terminal.command("arvex", "config", name, "--show")
            self._route(app.settings, target, summary=lambda value:
                        f"{value['name']} · model {value['model']} · {value['max_steps']} steps · {value['category']}")
            return
        if path == "/api/knowledge":
            document = params.get("name", [None])[0]
            terminal.command("knowledge", "read" if document else "list", document or name, internal=True)
            self._route(app.documents, target, document, summary=lambda value:
                        f"Opened {value['name']}." if document else f"{len(value['documents'])} knowledge documents.")
            return
        if path == "/api/history":
            terminal.command("arvex", "runs", name)
            self._route(app.history, target, summary=lambda value:
                        f"Loaded {len(value['events'])} trace events." if value["events"] else "No recorded runs.")
            return
        if path == "/api/chat/history":
            self._route(app.chat_history, target)
            return
        self._route(app.state if path == "/api/run" else None, target, trace_errors=False)

    def do_POST(self):
        if not self._origin_allowed() or not self._authorized():
            self._json({"error": "Open the access link printed by Arvex."}, HTTPStatus.FORBIDDEN)
            return
        url = urlsplit(self.path)
        if self._workflow_request(url):
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 128_000 or self.headers.get_content_type() != "application/json":
                raise ValueError
            payload = parse_json(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError
        except (ValueError, RecursionError):
            self._json({"error": "Send a JSON settings object of at most 128 KB."}, HTTPStatus.BAD_REQUEST)
            return
        app = self.server.workbench
        terminal = app.terminal
        path = urlsplit(self.path).path
        target = self.target()
        name = self._target_name(target)
        if path == "/api/settings":
            changes = payload.get("changes")
            fields = ", ".join(sorted(changes)) if isinstance(changes, dict) else ""
            terminal.command("settings", "save", name, *(("--fields", fields) if fields else ()), internal=True)
            self._route(app.update, target, payload, summary=lambda value: f"Saved settings for {value['name']}.")
        elif path == "/api/tools/create":
            terminal.command("arvex", "tool", "create", payload.get("name"), "--agent", name)
            self._route(app.scaffold_tool, target, payload, summary=lambda value: f"Registered a Python starter for {value['name']}.")
        elif path in ("/api/run", "/api/chat"):
            if evaluation := payload.get("evaluation"):
                terminal.command("evaluation", "run", name, evaluation, internal=True)
            else:
                workspace = ("--workspace", payload["workspace"]) if payload.get("workspace") else ()
                demo = ("--demo",) if app.demo else ()
                terminal.command("arvex", "run", name, *workspace, *demo, "--message", payload.get("message", ""))
            start = app.start if path == "/api/run" else lambda target, payload: app.start(target, payload, chat=True)
            self._route(start, target, payload)
        elif path == "/api/run/cancel":
            self._route(app.cancel, target, payload)
        elif path == "/api/run/steps":
            terminal.command(":steps", payload.get("limit"), *(("save",) if payload.get("save") is True else ()))
            self._route(app.change_steps, target, payload, summary=lambda value:
                        f"Step limit {value['next_limit'] or value['limit']} applies at the next step boundary.")
        elif path == "/api/run/approval":
            decision = "yes" if payload.get("allow") is True else "no" if payload.get("allow") is False else "?"
            terminal.command(":approve", decision)
            self._route(app.approve, target, payload, summary=lambda _: f"Recorded approval decision: {decision}.")
        elif path == "/api/knowledge":
            terminal.command("knowledge", "save", payload.get("name"), internal=True)
            self._route(app.update_document, target, payload, summary=lambda value: f"Saved {value['name']}.")
        else:
            self._route(None)

    def do_PUT(self):
        self._workflow_write()

    def do_DELETE(self):
        if urlsplit(self.path).path == "/api/chat/history" and self._origin_allowed() and self._authorized():
            app = self.server.workbench
            self._route(lambda target: app.chat_history(target, clear=True), self.target())
            return
        self._workflow_write()

    def _workflow_write(self):
        if not self._origin_allowed() or not self._authorized():
            self._json({"error": "Open the access link printed by Arvex."}, HTTPStatus.FORBIDDEN)
            return
        if not self._workflow_request(urlsplit(self.path)):
            self._route(None)

    def _workflow_request(self, url):
        parts = url.path.split("/", 5)
        if len(parts) < 5 or parts[1:3] != ["v1", "agents"] or parts[4] not in ("workflow", "loop", "profiler"):
            return False
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= 1_000_000:
                raise ValueError
        except ValueError:
            self._json({"error": "Workflow requests are limited to 1 MB."}, HTTPStatus.BAD_REQUEST)
            return True
        body = self.rfile.read(length) if length else b""
        self.close_connection = True

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                self.send_response(message["status"])
                for key, value in message["headers"]:
                    self.send_header(key.decode("latin1"), value.decode("latin1"))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
            else:
                self.wfile.write(message.get("body", b""))
                self.wfile.flush()

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                 "scheme": "http", "method": self.command, "path": url.path, "query_string": url.query.encode(),
                 "headers": [(key.lower().encode(), value.encode("latin1")) for key, value in self.headers.items()],
                 "root_path": "", "client": self.client_address, "server": self.server.server_address}
        try:
            asyncio.run(self.server.workflow_app(scope, receive, send))
        except (BrokenPipeError, ConnectionResetError):
            pass
        return True

    def _route(self, handler, *args, summary=None, trace_errors=True):
        if handler is None:
            self._json({"error": "Page not found."}, HTTPStatus.NOT_FOUND)
            return
        terminal = self.server.workbench.terminal
        try:
            result = handler(*args)
        except (Timeout, ArvexError, OSError, UnicodeError, sqlite3.Error) as error:
            if trace_errors:
                terminal.write(f"Error: {error}", kind="error")
            self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        else:
            if summary:
                terminal.write(summary(result))
            self._json(result)

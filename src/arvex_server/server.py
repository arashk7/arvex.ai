"""Project HTTP API and session-scoped service lifecycle."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager
import errno
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
from threading import Condition, Lock
import time
from typing import Annotated, Any, Literal
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener
import webbrowser

from filelock import FileLock, Timeout
from anyio import to_thread
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Request as APIRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from arvex_clt import Client
from arvex_clt.tools.file_manager import FILE_TOOLS, LEGACY_FILE_OPERATIONS, WRITE_OPERATIONS
from arvex_clt.tools.permissions import validate_approval_mode

from .agent import agent_names, create_agent, load_agent, project_directory, validate_name
from .configuration import configuration, update_configuration
from .project_config import (available_models, project_configuration, update_project_configuration,
                             sandbox_configuration, update_sandbox_configuration)
from .connections import ConnectionManager
from .skills import available_skills, save_skill
from .tools.plugins import internet_access
from .settings import ArvexError, read_json, write_json
from .remote import RemoteTurn, TurnConflict
from .workflow import MAX_SUBAGENTS, WorkflowStore, project_subagents
from .execution import execution_report
from .delegation import WorkSession, cancel_project_subagents, cancel_subagent, message_subagent


_BODY_LIMIT = 64_000
_OPENER = build_opener(ProxyHandler({}))
_GUI_ASSETS = Path(__file__).with_name("gui_assets")


class AgentRuntime:
    """Keep a session and its MCP connections on one thread; serialize that agent's turns."""

    def __init__(self, agent, demo, *, interactive=False):
        self.agent, self.demo = agent, demo
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"arvex-{agent.name}")
        self.context = ExitStack()
        self.settings = None
        self.chat = None
        self.client_turns = {}
        self.turn_lock = Lock()
        self.closed = False
        self.interactive = interactive
        self.approval_condition = Condition()
        self.pending_approval = None
        self.approval_answer = None
        self.local_message_id = None
        self.history_revision = agent.history_revision()

    def request_approval(self, request):
        with self.approval_condition:
            if self.closed or self.local_message_id is None:
                return False
            self.approval_answer = None
            self.pending_approval = {"id": secrets.token_hex(16), "message_id": self.local_message_id,
                                     "message": request.message}
            deadline = time.monotonic() + 600
            try:
                while self.approval_answer is None and not self.closed:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self.approval_condition.wait(remaining)
                return self.approval_answer is True and not self.closed
            finally:
                self.pending_approval = None
                self.approval_answer = None

    def approvals(self, message_id):
        with self.approval_condition:
            request = self.pending_approval
            return {"approvals": [dict(request)] if request and request["message_id"] == message_id else []}

    def approve(self, approval_id, body):
        with self.approval_condition:
            request = self.pending_approval
            if (request is None or request["id"] != approval_id or request["message_id"] != body.message_id
                    or self.approval_answer is not None):
                raise TurnConflict("This approval is no longer pending for this message.")
            self.approval_answer = body.approved
            self.approval_condition.notify_all()
        return {"status": "recorded"}

    def _initialize(self):
        self.agent.check_identity()
        agent = load_agent(self.agent.name, self.agent.project)
        settings = {**read_json(agent.path / "agent.json"), "instructions": agent.instructions}
        if settings != self.settings:
            self.context.close()
            self.settings = None
            self.chat = self.context.enter_context(agent.chat_session(
                demo=self.demo, confirm_tool_access=self.request_approval if self.interactive else None))
            self.settings = settings

    def initialize(self):
        self.executor.submit(self._initialize).result()

    def clear_history(self):
        with self.turn_lock:
            if self.closed:
                raise TurnConflict("The agent has been renamed. Select it again.")
            if any(not turn.finished for turn in self.client_turns.values()):
                raise TurnConflict("Wait for the current client chat turn to finish before clearing history.")
            removed = self.agent.clear_history()
            # Completed HTTP turns cache answers and tool results for retries.
            # A cleared conversation must not replay those cached answers.
            self.client_turns.clear()
            self.history_revision = self.agent.history_revision()
        return {"agent": self.agent.name, "cleared_turns": removed, "memory_preserved": True}

    def refresh_history_revision(self):
        revision = self.agent.history_revision()
        if revision != self.history_revision:
            self.client_turns = {key: turn for key, turn in self.client_turns.items() if not turn.finished}
            self.history_revision = revision

    def message(self, message, message_id):
        def turn():
            if self.closed:
                raise TurnConflict("The agent session has closed.")
            self._initialize()
            self.local_message_id = message_id
            try:
                return self.chat(message, message_id=message_id)
            finally:
                self.local_message_id = None

        with self.turn_lock:
            if self.closed:
                raise TurnConflict("The agent has been renamed. Select it again.")
            future = self.executor.submit(turn)
        return future.result()

    def cancel_client_turns(self):
        with self.turn_lock:
            self.closed = True
            if self.chat is not None:
                files = getattr(self.chat, "keywords", {}).get("files")
                if files is not None:
                    files.cancelled = True
            for turn in self.client_turns.values():
                turn.cancel()
        with self.approval_condition:
            self.approval_condition.notify_all()

    def close(self):
        self.cancel_client_turns()
        try:
            self.executor.submit(self.context.close).result()
        finally:
            self.executor.shutdown(wait=True)

    def client_message(self, body):
        with self.turn_lock:
            if self.closed:
                raise TurnConflict("The agent has been renamed. Select it again.")
            self.refresh_history_revision()
            if body.message_id in self.client_turns:
                turn = self.client_turns[body.message_id]
                if (turn.message, turn.file_access, turn.terminal_access, turn.file_operations) != (
                        body.message, body.file_access, body.terminal_access,
                        tuple(LEGACY_FILE_OPERATIONS if body.file_operations is None else body.file_operations)):
                    raise TurnConflict("This message ID is already bound to another client request.")
            else:
                for key, old in list(self.client_turns.items()):
                    if old.finished and (time.monotonic() - old.created > 300 or len(self.client_turns) >= 100):
                        del self.client_turns[key]
                if len(self.client_turns) >= 100:
                    raise TurnConflict("Too many client turns are pending for this agent.")
                turn = RemoteTurn(self.agent, body.message, body.message_id,
                                  body.file_access, body.terminal_access, self.demo, file_operations=body.file_operations)
                self.client_turns[body.message_id] = turn
                self.executor.submit(turn.run)
        return turn.response()

    def client_result(self, turn_id, body):
        with self.turn_lock:
            self.refresh_history_revision()
            turn = next((turn for turn in self.client_turns.values() if turn.id == turn_id), None)
        if turn is None:
            raise HTTPException(404, "No pending client turn with that ID exists for this agent.")
        payload = {"error": body.error} if body.error is not None else {"result": body.result}
        return turn.submit(body.call_id, payload)


class ProjectRuntime:
    def __init__(self, project, demo=False, *, interactive=False):
        self.project, self.demo = project, demo
        self.runtimes = {}
        self.runtime_lock = Lock()
        self.stopping = False
        self.interactive = interactive

    def runtime(self, agent):
        previous = None
        with self.runtime_lock:
            if self.stopping:
                raise ArvexError("The project API is shutting down.")
            worker = self.runtimes.get(agent.identity)
            if worker is None or worker.agent.name != agent.name:
                previous = worker
                worker = AgentRuntime(agent, self.demo, interactive=self.interactive)
                self.runtimes[agent.identity] = worker
        if previous is not None:
            previous.close()
        return worker

    def initialize(self):
        # Discovery must work before credentials or external services are available.
        # Each agent opens its connections on its first local chat turn.
        for name in agent_names(self.project):
            load_agent(name, self.project)

    def cancel_client_turns(self):
        with self.runtime_lock:
            self.stopping = True
            for worker in self.runtimes.values():
                worker.cancel_client_turns()

    def close(self):
        cancel_project_subagents(self.project)
        for runtime in self.runtimes.values():
            runtime.close()
        self.runtimes.clear()


class ChatRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    message: str = Field(min_length=1, max_length=12_000)
    message_id: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("message")
    @classmethod
    def nonblank_message(cls, value):
        if not value.strip():
            raise ValueError("Enter a nonempty message.")
        return value


class ChatResponse(BaseModel):
    agent: str
    answer: str


class ClientChatRequest(ChatRequest):
    message_id: str = Field(min_length=1, max_length=200)
    file_access: Literal["none", "read", "write"] = "read"
    terminal_access: bool = False
    file_operations: list[Literal["list", "read", "create", "edit", "delete", "mkdir", "read_range", "search", "patch"]] | None = Field(default=None, max_length=9)


class ClientToolResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    call_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    result: str | dict[str, Any] | None = None
    error: str | None = Field(default=None, max_length=12_000)

    @model_validator(mode="after")
    def one_result(self):
        if (self.result is None) == (self.error is None):
            raise ValueError("Provide exactly one result or error.")
        return self


class ClientToolCall(BaseModel):
    id: str
    operation: Literal["list", "read", "create", "edit", "delete", "mkdir", "read_range", "search", "patch", "execute"]
    path: str
    content: str
    approval_mode: Literal["ask", "always"] = "ask"
    internet_access: bool = False
    scope: dict[str, Any] | None = None


class ClientToolResponse(BaseModel):
    turn_id: str
    status: Literal["tool"]
    tool_call: ClientToolCall


class ClientFinalResponse(BaseModel):
    turn_id: str
    status: Literal["final"]
    answer: str


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    instance: str
    project: str
    demo: bool


class AgentsResponse(BaseModel):
    agents: list[str]


class HistoryResponse(BaseModel):
    agent: str
    messages: list[dict[str, str]]


class ErrorResponse(BaseModel):
    error: str


class AgentCreate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str


class ToolApproval(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    message_id: str = Field(min_length=1, max_length=200)
    approved: bool


class AgentUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str | None = None
    model: str | None = None
    model_source: Literal["shared", "agent"] | None = None
    model_tier: Literal["fast", "balanced", "advanced"] | None = None
    instructions: str | None = None
    config_dir: str | None = None
    file_access: Literal["none", "read", "write"] | None = None
    approval_mode: Literal["ask", "always"] | None = None
    internet_access: bool | None = None
    active_channel: Literal["terminal", "telegram"] | None = None
    tools: list[Literal["filesystem", "terminal"]] | None = None
    skills: list[str] | None = None
    mcp_servers: dict[str, dict[str, Any]] | None = None
    planning_enabled: bool | None = None
    subagents_enabled: bool | None = None
    subagent_access: Literal["none", "read", "write"] | None = None
    max_subagents: int | None = Field(default=None, ge=1, le=MAX_SUBAGENTS)
    context_limit: int | None = Field(default=None, ge=16000, le=256000)
    max_model_calls: int | None = Field(default=None, ge=1, le=32)


class SubagentTask(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    task: str = Field(min_length=1, max_length=8000)
    template: str | None = None
    name: str = "task"
    model_tier: Literal["fast", "balanced", "advanced"] = "balanced"
    access: Literal["none", "read", "write"] = "read"
    scope: list[dict[str, str]] = Field(default_factory=list, max_length=8)
    request_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,128}$")


class SubagentMessage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    message: str = Field(min_length=1, max_length=4000)


class SubagentReview(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    verified: bool | None = None
    evidence: str = Field(default="", max_length=2000)
    clear_history: bool = False


class ProjectUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    theme: Literal["light", "dark"] | None = None
    provider: Literal["openai", "chatgpt", "claude", "claude_account"] | None = None
    account: str | None = None
    model: str | None = None
    model_tiers: dict[Literal["fast", "balanced", "advanced"], str] | None = None
    api_key: str | None = None


class ConnectionStart(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    provider: Literal["chatgpt", "claude", "claude_account"]
    account: str = Field(default="default", pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
    reconnect: bool = False


class ConnectionInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    value: str = Field(min_length=1, max_length=16000)


class SkillUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    content: str = Field(min_length=1, max_length=60_000)


def create_app(project, token, instance, *, demo=False, on_shutdown=None, client_token=None, gui=False):
    """Build the project's FastAPI application; lifespan owns agent/MCP sessions."""
    project = project_directory(project).resolve()
    runtime = ProjectRuntime(project, demo, interactive=gui)
    connections = ConnectionManager(project)
    security = HTTPBearer(auto_error=False)
    show_api_docs = not gui or client_token is not None

    def authorization_error(header, path):
        actual = (header or "").encode()
        if hmac.compare_digest(actual, ("Bearer " + token).encode()):
            return None
        if client_token and hmac.compare_digest(actual, ("Bearer " + client_token).encode()):
            if path == "/health" or path.startswith("/v1/client/"):
                return None
            return 403, "Client tokens cannot access agent administration or server-side tools."
        return 401, "A valid Bearer API token is required."

    def authenticate(request: APIRequest,
                     credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)]):
        header = f"{credentials.scheme} {credentials.credentials}" if credentials else None
        if error := authorization_error(header, request.url.path):
            raise HTTPException(*error, headers={"WWW-Authenticate": "Bearer"})

    @asynccontextmanager
    async def lifespan(app):
        try:
            await to_thread.run_sync(runtime.initialize)
            yield
        finally:
            await to_thread.run_sync(connections.close)
            await to_thread.run_sync(runtime.close)

    app = FastAPI(title="Arvex project API", version="1", lifespan=lifespan,
                  openapi_url="/openapi.json" if show_api_docs else None,
                  dependencies=[Depends(authenticate)],
                  responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                             404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}})
    app.state.runtime = runtime
    app.state.connections = connections

    @app.middleware("http")
    async def guard_requests(request: APIRequest, call_next):
        # Schema and documentation contain no project data; the API requires a token.
        path = request.url.path
        is_gui_asset = gui and (path == "/" or path.startswith("/assets/"))
        is_public_doc = show_api_docs and path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json")
        if not is_gui_asset and not is_public_doc:
            if error := authorization_error(request.headers.get("Authorization"), request.url.path):
                return JSONResponse({"error": error[1]}, status_code=error[0],
                                    headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        if (request.method == "PATCH" and path == "/v1/sandbox") or (
            request.method == "POST" and (path == "/v1/connections" or path.startswith("/v1/connections/") and path.endswith("/input"))
        ) or (
            request.method == "PATCH" and path.endswith("/config")
        ) or (
            request.method == "PUT" and "/skills/" in path
        ) or (
            request.method == "POST" and path.rstrip("/").endswith(("/chat", "/results", "/agents", "/subagents", "/messages", "/review"))
        ) or (
            request.method == "POST" and "/approvals/" in path
        ):
            error = None
            if request.headers.get("transfer-encoding"):
                error = "Use a JSON request with Content-Length."
            elif request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                error = "Use Content-Type: application/json."
            else:
                try:
                    size = int(request.headers.get("content-length", "0"))
                except ValueError:
                    size = 0
                if not 0 < size <= _BODY_LIMIT:
                    error = f"JSON request bodies must contain 1–{_BODY_LIMIT:,} bytes."
            if error:
                return JSONResponse({"error": error}, status_code=400, headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        if is_gui_asset:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            )
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(ArvexError)
    async def agent_error(request, error):
        return JSONResponse({"error": str(error)}, status_code=400)

    @app.exception_handler(TurnConflict)
    async def turn_conflict(request, error):
        return JSONResponse({"error": str(error)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        details = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors())
        return JSONResponse({"error": "Invalid request: " + details}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, error):
        return JSONResponse({"error": str(error.detail)}, status_code=error.status_code, headers=error.headers)

    async def unavailable(request, error):
        logging.error("Agent request failed", exc_info=error)
        return JSONResponse({"error": "The agent is temporarily unavailable. See the server log."}, status_code=503)

    app.add_exception_handler(OSError, unavailable)
    app.add_exception_handler(sqlite3.Error, unavailable)

    @app.exception_handler(Exception)
    async def unexpected_error(request, error):
        logging.error("Unhandled API request error", exc_info=error)
        return JSONResponse({"error": "The request failed. See the server log."}, status_code=500)

    def selected_agent(name: str):
        validate_name(name)
        if name not in agent_names(project):
            raise HTTPException(404, f"No agent named {name} exists in this project.")
        return load_agent(name, project)

    @app.get("/health", response_model=HealthResponse)
    def health():
        return {"status": "ok", "instance": instance, "project": str(project), "demo": demo}

    @app.post("/_shutdown", status_code=202, include_in_schema=False)
    def shutdown(request: APIRequest, tasks: BackgroundTasks):
        if request.headers.get("X-Arvex-Instance") != instance:
            raise HTTPException(409, "The server instance changed.")
        if on_shutdown is None:
            raise HTTPException(503, "Shutdown is managed by the application's host.")
        tasks.add_task(on_shutdown)
        return {"status": "stopping"}

    @app.get("/v1/agents", response_model=AgentsResponse)
    def list_agents():
        return {"agents": agent_names(project)}

    @app.get("/v1/workbench")
    def workbench_state():
        states = [WorkflowStore(load_agent(name, project)).snapshot() for name in agent_names(project)]
        for state in states:
            state["subagents"] = [{key: task[key] for key in ("id", "name", "status", "activity", "tier", "template", "review_status", "history_cleared")} for task in state["subagents"]]
        return {"agents": states}

    @app.get("/v1/agents/{name}/work")
    def agent_work(agent=Depends(selected_agent)):
        return WorkflowStore(agent).snapshot()

    @app.get("/v1/agents/{name}/execution")
    def agent_execution(agent=Depends(selected_agent)):
        return execution_report(agent)

    @app.post("/v1/agents/{name}/subagents", status_code=201)
    def delegate_task(body: SubagentTask, agent=Depends(selected_agent)):
        # Admin requests explicitly grant this task's paths. Client chat still
        # approves every protected operation on its own machine.
        session = WorkSession(agent, None, confirm=lambda request: True)
        return session.spawn(body.model_dump(exclude_none=True))

    @app.get("/v1/agents/{name}/subagents/{task_id}")
    def subagent_details(task_id: str, agent=Depends(selected_agent)):
        store = WorkflowStore(agent)
        task = store.task(task_id)
        if task is None:
            raise HTTPException(404, "No subagent with that ID belongs to this agent.")
        with store.connect() as db:
            task["messages"] = [dict(row) for row in db.execute("SELECT sender, text FROM messages WHERE task_id = ? ORDER BY id LIMIT 32", (task["id"],))]
        task["history"] = store.history(task_id)
        return task

    @app.post("/v1/agents/{name}/subagents/{task_id}/review")
    def review_subagent(task_id: str, body: SubagentReview, agent=Depends(selected_agent)):
        return WorkflowStore(agent).review(task_id, **body.model_dump())

    @app.post("/v1/agents/{name}/subagents/{task_id}/messages")
    def tell_subagent(task_id: str, body: SubagentMessage, agent=Depends(selected_agent)):
        return message_subagent(agent, task_id, body.message)

    @app.post("/v1/agents/{name}/subagents/{task_id}/cancel")
    def stop_subagent(task_id: str, agent=Depends(selected_agent)):
        return cancel_subagent(agent, task_id)

    @app.get("/v1/config")
    def general_config():
        return project_configuration(project)

    @app.patch("/v1/config")
    def edit_general_config(body: ProjectUpdate):
        changes = body.model_dump(exclude_unset=True)
        if any(value is None for value in changes.values()):
            raise ArvexError("Provide a value for each setting you change.")
        return update_project_configuration(project, **changes)

    @app.get("/v1/models")
    def project_models():
        return available_models(project / ".arvex")

    @app.get("/v1/sandbox")
    def sandbox_config():
        return sandbox_configuration(project)

    @app.patch("/v1/sandbox")
    def edit_sandbox(body: dict[str, Any]):
        return update_sandbox_configuration(project, body)

    @app.get("/v1/connections")
    def saved_connections():
        from .chatgpt import saved_accounts
        from .claude import saved_profiles
        from .claude_account import saved_accounts as claude_accounts
        return {"chatgpt": saved_accounts(project / ".arvex"), "claude": saved_profiles(), "claude_account": claude_accounts()}

    @app.post("/v1/connections", status_code=202)
    def connect_provider(body: ConnectionStart):
        identifier = connections.start(body.provider, body.account, reconnect=body.reconnect)
        return connections.status(identifier)

    @app.get("/v1/connections/{identifier}")
    def connection_status(identifier: str):
        return connections.status(identifier)

    @app.post("/v1/connections/{identifier}/input")
    def complete_connection(identifier: str, body: ConnectionInput):
        connections.submit(identifier, body.value)
        return connections.status(identifier)

    @app.delete("/v1/connections/{identifier}")
    def cancel_connection(identifier: str):
        connections.cancel(identifier)
        return connections.status(identifier)

    @app.get("/v1/agents/{name}/models")
    def agent_models(agent=Depends(selected_agent)):
        return available_models(agent.config_dir)

    @app.get("/v1/agents/{name}/skills/{skill}")
    def read_agent_skill(skill: str, agent=Depends(selected_agent)):
        source = available_skills(agent).get(skill)
        if source is None:
            raise HTTPException(404, "No skill with that name exists.")
        if source.stat().st_size > 64_000:
            raise ArvexError("Skill files must be at most 64,000 bytes.")
        return {"name": skill, "content": source.read_text(encoding="utf-8")}

    @app.put("/v1/agents/{name}/skills/{skill}")
    def edit_agent_skill(skill: str, body: SkillUpdate, agent=Depends(selected_agent)):
        return save_skill(agent, skill, body.content)

    @app.post("/v1/agents", status_code=201)
    def new_agent(body: AgentCreate):
        return configuration(create_agent(body.name, project))

    @app.get("/v1/agents/{name}", response_model=dict[str, Any], include_in_schema=False)
    @app.get("/v1/agents/{name}/config", response_model=dict[str, Any])
    def agent_config(agent=Depends(selected_agent)):
        return configuration(agent)

    @app.patch("/v1/agents/{name}/config", response_model=dict[str, Any])
    def edit_agent(body: AgentUpdate, agent=Depends(selected_agent)):
        changes = body.model_dump(exclude_unset=True)
        if any(value is None for value in changes.values()):
            raise ArvexError("Provide a value for each setting you change.")
        return configuration(update_configuration(agent, **changes))

    @app.get("/v1/agents/{name}/history", response_model=HistoryResponse)
    def history(agent=Depends(selected_agent)):
        return {"agent": agent.name, "messages": agent.history()}

    @app.delete("/v1/agents/{name}/history")
    def clear_agent_history(agent=Depends(selected_agent)):
        return runtime.runtime(agent).clear_history()

    @app.post("/v1/agents/{name}/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, agent=Depends(selected_agent)):
        answer = runtime.runtime(agent).message(body.message, body.message_id)
        return {"agent": agent.name, "answer": answer}

    @app.get("/v1/agents/{name}/approvals")
    def approvals(message_id: str, agent=Depends(selected_agent)):
        return runtime.runtime(agent).approvals(message_id)

    @app.post("/v1/agents/{name}/approvals/{approval_id}")
    def approve(approval_id: str, body: ToolApproval, agent=Depends(selected_agent)):
        return runtime.runtime(agent).approve(approval_id, body)

    client_api = APIRouter(prefix="/v1/client")

    @client_api.get("/agents", response_model=AgentsResponse)
    def client_agents():
        return {"agents": agent_names(project)}

    @client_api.get("/agents/{name}/work")
    def client_work(agent=Depends(selected_agent)):
        return WorkflowStore(agent).snapshot()

    @client_api.get("/agents/{name}/history", response_model=HistoryResponse)
    def client_history(agent=Depends(selected_agent)):
        return {"agent": agent.name, "messages": agent.history()}

    @client_api.delete("/agents/{name}/history")
    def clear_client_history(agent=Depends(selected_agent)):
        return runtime.runtime(agent).clear_history()

    @client_api.get("/agents/{name}/tools")
    def client_tools(file_tools: str = "legacy", agent=Depends(selected_agent)):
        # Only portable tool definitions cross this boundary, never server paths,
        # MCP launch commands, instructions, or credentials.
        data = read_json(agent.path / "agent.json")
        access = agent._file_access()
        mode = data.get("approval_mode", "ask")
        validate_approval_mode(mode)
        tools = []
        if access != "none":
            tools.append({"name": "filesystem", "executor": "builtin", "version": 1,
                          "operations": [op for op in (FILE_TOOLS if file_tools == "precise" else LEGACY_FILE_OPERATIONS)
                                         if op not in WRITE_OPERATIONS or access == "write"]})
        if data.get("terminal_access") is True:
            tools.append({"name": "terminal", "executor": "builtin", "version": 1, "operations": ["execute"]})
        return {"protocol_version": 1, "execution": "client", "tools": tools,
                "file_tools": "precise" if file_tools == "precise" else "legacy",
                "file_access": access, "terminal_access": data.get("terminal_access") is True,
                "approval_mode": mode, "internet_access": internet_access(data)}

    @client_api.post("/agents/{name}/chat", response_model=ClientToolResponse | ClientFinalResponse)
    def client_chat(body: ClientChatRequest, agent=Depends(selected_agent)):
        return runtime.runtime(agent).client_message(body)

    @client_api.post("/agents/{name}/turns/{turn_id}/results",
                     response_model=ClientToolResponse | ClientFinalResponse)
    def client_result(turn_id: str, body: ClientToolResult, agent=Depends(selected_agent)):
        return runtime.runtime(agent).client_result(turn_id, body)

    if client_token is not None:
        app.include_router(client_api)
    if gui:
        app.mount("/assets", StaticFiles(directory=_GUI_ASSETS), name="assets")
        app.mount("/", StaticFiles(directory=_GUI_ASSETS, html=True), name="workbench")

    return app


def _directory(project, *, gui=False, create=True):
    directory = project / (".arvex-gui" if gui else ".arvex-server")
    if directory.is_symlink():
        raise ArvexError("The server directory cannot be a symbolic link.")
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    return directory


def _token(directory, filename="token"):
    path = directory / filename
    if path.is_symlink():
        raise ArvexError("The server token cannot be a symbolic link.")
    try:
        with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as stream:
            stream.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        raise ArvexError(f"The API token is empty in {path}.")
    return token


def _running(directory):
    lock = FileLock(directory / "run.lock", timeout=0, mode=0o600)
    try:
        with lock:
            return False
    except Timeout:
        return True


@contextmanager
def _control(directory):
    try:
        with FileLock(directory / "control.lock", timeout=30, mode=0o600):
            yield
    except Timeout:
        raise ArvexError("Another server command is in progress for this project. Try again shortly.") from None


def _local_url(state):
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(state["host"], state["host"])
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{state['port']}"


def project_client(project=None, *, file_access="read", terminal_access=False, protected_directory=None,
                   approval_mode="ask", confirm_tool_access=None):
    """Use a running project API with the local project as the client directory."""
    project = project_directory(project)
    for gui in (False, True):
        directory = _directory(project, gui=gui, create=False)
        try:
            if directory.is_dir() and _running(directory):
                state = read_json(directory / "server.json")
                if state.get("network", True):
                    return Client(_local_url(state), _token(directory, "client-token"), project,
                                  file_access=file_access, terminal_access=terminal_access,
                                  protected_directory=protected_directory, approval_mode=approval_mode,
                                  confirm_tool_access=confirm_tool_access)
        except FileNotFoundError:
            continue
    raise ArvexError("Run arvex --server or arvex gui --server in this project first.")


def _request(state, token, path="/health", method="GET"):
    request = Request(f"{_local_url(state)}{path}", method=method,
                      headers={"Authorization": "Bearer " + token, "X-Arvex-Instance": state["instance"]})
    with _OPENER.open(request, timeout=1) as response:
        return json.load(response)


def _print_addresses(state, *, label, output):
    print(f"Project: {state['project']}", file=output)
    host, port = state["host"], state["port"]
    if host == "0.0.0.0":
        print(f"Local {label}: http://127.0.0.1:{port}", file=output)
        try:
            addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(socket.gethostname(), port, socket.AF_INET)})
        except OSError:
            addresses = []
        for address in addresses:
            if not address.startswith("127."):
                print(f"Network {label}: http://{address}:{port}", file=output)
        if not any(not address.startswith("127.") for address in addresses):
            print(f"Network {label}: http://<this-computer's-LAN-IP>:{port}", file=output)
    else:
        print(f"{label}: {_local_url(state)}", file=output)


@contextmanager
def serve_project(project=None, *, host=None, port=None, demo=False, gui=False, network=True, output=None):
    """Keep the project listener running until the foreground session exits."""
    project = project_directory(project).resolve()
    if not network:
        if not gui:
            raise ArvexError("A local listener is only used by the browser workbench.")
        host = "127.0.0.1"
    elif host is None:
        host = "0.0.0.0"
    automatic = port is None
    if automatic:
        port = 9000 if gui else 8000
    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise ArvexError("Server port must be between 0 and 65535.")
    if gui and not (_GUI_ASSETS / "index.html").is_file():
        raise ArvexError("Browser assets are missing. Run npm --prefix web run build from the Arvex checkout.")
    directory = _directory(project, gui=gui)
    service = "web workbench" if gui else "API server"
    state_path = directory / "server.json"
    log_path = directory / "server.log"
    with ExitStack() as session:
        with _control(directory):
            if _running(directory):
                raise ArvexError(f"This project's {service} is already running. Press Ctrl+C in its terminal to stop it.")
            token = _token(directory)
            client_token = _token(directory, "client-token") if network else None
            instance = secrets.token_hex(16)
            state_path.unlink(missing_ok=True)
            command = [sys.executable, "-P", "-m", "arvex_server.server", "--project", str(project),
                       "--host", host, "--port", str(port), "--instance", instance]
            command.extend(flag for enabled, flag in ((demo, "--demo"), (gui, "--gui"), (network, "--server"),
                                                       (automatic, "--next-port")) if enabled)
            with open(log_path, "ab", opener=lambda p, flags: os.open(p, flags, 0o600)) as log:
                process = subprocess.Popen(command, cwd=project, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            session.callback(_stop_worker, process, directory, token, instance)
            state = _wait_for_worker(process, state_path, token, instance, service, log_path)

        _print_addresses(state, label="Workbench" if gui else "API", output=output)
        print(f"{'Workbench' if gui else 'API'} token: {token}", file=output)
        if client_token is not None:
            print(f"Client API token: {client_token}", file=output)
        print(f"Log: {log_path}", file=output)
        print("Press Ctrl+C to stop the service.", file=output, flush=True)
        yield state, process


def _worker_state(path, instance):
    try:
        state = read_json(path)
    except FileNotFoundError:
        return None
    return state if state.get("instance") == instance else None


def _wait_for_worker(process, path, token, instance, service, log_path):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ArvexError(f"The {service} could not start. See {log_path}.")
        state = _worker_state(path, instance)
        if state is not None:
            try:
                if _request(state, token).get("instance") == instance:
                    return state
            except (URLError, OSError, ValueError):
                pass
        time.sleep(0.1)
    raise ArvexError(f"The {service} did not become ready in 30 seconds. See {log_path}.")


def _stop_worker(process, directory, token, instance):
    path = directory / "server.json"
    if process.poll() is None:
        try:
            if (state := _worker_state(path, instance)) is not None:
                _request(state, token, "/_shutdown", "POST")
            else:
                process.terminate()
        except (ArvexError, URLError, OSError, ValueError):
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    with _control(directory):
        if _worker_state(path, instance) is not None:
            path.unlink()


def serve_gui(*, host, port, demo, open_browser, network):
    with serve_project(host=host, port=port, demo=demo, gui=True, network=network) as (state, process):
        if open_browser:
            token = _token(_directory(Path.cwd(), gui=True))
            webbrowser.open(_local_url(state) + "/#token=" + quote(token, safe=""))
        if process.wait():
            raise ArvexError("The workbench exited unexpectedly. Check its server.log.")


def bind_listener(host, port, next_port):
    family, kind, protocol, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
    for candidate in range(port, 65536 if next_port else port + 1):
        listener = socket.socket(family, kind, protocol)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((address[0], candidate, *address[2:]))
            listener.listen()
            return listener
        except OSError as error:
            listener.close()
            if not next_port or error.errno != errno.EADDRINUSE:
                raise
    raise ArvexError(f"No port is available starting at {port}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Internal Arvex API server worker.")
    parser.add_argument("--project", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--server", action="store_true")
    parser.add_argument("--next-port", action="store_true")
    args = parser.parse_args(argv)
    if not args.server and (not args.gui or args.host != "127.0.0.1"):
        parser.error("A local GUI listener uses 127.0.0.1. Network access requires --server.")
    project = project_directory(args.project).resolve()
    directory = _directory(project, gui=args.gui)
    with FileLock(directory / "run.lock", timeout=0, mode=0o600):
        state_path = directory / "server.json"
        def shutdown():
            app.state.runtime.cancel_client_turns()
            server.should_exit = True

        app = create_app(project, _token(directory), args.instance, demo=args.demo, on_shutdown=shutdown,
                         client_token=_token(directory, "client-token") if args.server else None, gui=args.gui)
        config = uvicorn.Config(app, host=args.host, port=args.port, timeout_keep_alive=15)
        server = uvicorn.Server(config)
        with bind_listener(args.host, args.port, args.next_port) as listener:
            write_json(state_path, {"project": str(project), "host": args.host, "port": listener.getsockname()[1],
                                    "instance": args.instance, "pid": os.getpid(), "demo": args.demo,
                                    "network": args.server})
            try:
                server.run(sockets=[listener])
            finally:
                state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

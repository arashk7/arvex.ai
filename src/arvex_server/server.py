"""Project HTTP API and session-scoped service lifecycle."""

import argparse
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager
import errno
import hmac
from http import HTTPStatus
import json
import logging
import os
from pathlib import Path
from queue import SimpleQueue
import re
import secrets
import socket
import sqlite3
import subprocess
import sys
from threading import Condition, Event, Lock, Thread
import time
from typing import Annotated, Any, Literal
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from filelock import FileLock, Timeout
from anyio import to_thread
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request as APIRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from arvex_clt import Client
from arvex_clt.tools.file_manager import FILE_TOOLS, LEGACY_FILE_OPERATIONS, WRITE_OPERATIONS
from arvex_clt.tools.permissions import validate_approval_mode
from arvex_clt.tools.project_files import ProjectFiles
from arvex.workspace_commands import execute as execute_workspace

from . import endpoints
from .agent import agent_names, create_agent, is_agent_directory, load_agent, project_directory, validate_name
from .attachments import ATTACHMENT_LIMIT, AttachmentInput, decode_attachments
from .channels.catalog import CHANNELS, agent_disabled_channels, channel_options, project_channels, require_channel
from .configuration import configuration
from .project_config import (available_models, project_configuration, provider_root, update_project_configuration,
                             review_sandbox_changes, sandbox_changes, sandbox_configuration, update_sandbox_configuration)
from .connections import ConnectionManager
from .endpoints import PRESETS, PROTOCOLS
from .models import model_tiers
from .skills import available_skills, project_skill, project_skill_files, save_skill, skill_catalog, skill_metadata
from .tools.plugins import internet_access
from .settings import ArvexError, DEFAULT_MODEL, read_json, shared_settings, write_json
from .remote import RemoteTurn, TurnConflict
from .workflow import MAX_SUBAGENTS, WorkflowStore, project_subagents
from .execution import execution_report, project_token_usage, recent_runs
from .agent_graph import AgentGraph, CAPABILITIES, catalog as graph_catalog, graph_checks, read_graph, save_graph, workflow_settings
from .project_directory import canvas_lock, definition_positions, project_marker, project_settings, workspace_project_nodes
from .registry import API_VERSION, Registry, set_plugin
from .channels.telegram_workbench import TelegramWorkbench
from .delegation import WorkSession, cancel_project_subagents, cancel_subagent, delete_subagent, message_subagent
from .workbench import ClientConnections, reported_client_directory


_BODY_LIMIT = 64_000
_CHAT_BODY_LIMIT = _BODY_LIMIT + 4 * (ATTACHMENT_LIMIT + 2) // 3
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
        self.pending_approvals = {}
        self.local_message_id = None
        self.local_stop = None
        self.history_revision = agent.history_revision()

    def request_approval(self, request):
        with self.approval_condition:
            if self.closed or self.local_message_id is None:
                return False
            approval_id = secrets.token_hex(16)
            approval = {"message_id": self.local_message_id, "message": request.message, "answer": None}
            self.pending_approvals[approval_id] = approval
            deadline = time.monotonic() + 600
            try:
                while (approval["answer"] is None and not self.closed and self.local_message_id == approval["message_id"]
                       and (self.local_stop is None or not self.local_stop.is_set())):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self.approval_condition.wait(remaining)
                return (approval["answer"] is True and not self.closed and self.local_message_id == approval["message_id"]
                        and (self.local_stop is None or not self.local_stop.is_set()))
            finally:
                self.pending_approvals.pop(approval_id, None)

    def approvals(self, message_id):
        with self.approval_condition:
            return {"approvals": [
                {"id": approval_id, "message_id": message_id, "message": approval["message"]}
                for approval_id, approval in self.pending_approvals.items()
                if message_id == self.local_message_id == approval["message_id"] and approval["answer"] is None
            ]}

    def approve(self, approval_id, body):
        with self.approval_condition:
            approval = self.pending_approvals.get(approval_id)
            if (approval is None or body.message_id != self.local_message_id or approval["message_id"] != body.message_id
                    or approval["answer"] is not None):
                raise TurnConflict("This approval is no longer pending for this message.")
            approval["answer"] = body.approved
            self.approval_condition.notify_all()
        return {"status": "recorded"}

    def _initialize(self):
        self.agent.check_identity()
        agent = load_agent(self.agent.name, self.agent.project)
        settings = {**workflow_settings(agent), "instructions": agent.instructions, "connection_path": str(agent.config_dir)}
        if agent.instance:
            settings["project_instance"] = {key: agent.instance.get(key) for key in ("model", "arguments", "disabled_channels")}
        settings["work_directory"] = str(agent.work_directory)
        settings.pop("graph_checks", None)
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

    def message(self, message, message_id, attachments=(), *, channel="chat", stop=None, confirm_tool_access=None,
                on_event=None, on_tool_result=None):
        def turn():
            if self.closed:
                raise TurnConflict("The agent session has closed.")
            if channel == "telegram":
                agent = load_agent(self.agent.name, self.agent.project)
                self.agent.check_identity()
                require_channel(agent, channel)
                with agent.chat_session(demo=self.demo, channel=channel, confirm_tool_access=confirm_tool_access) as chat:
                    return chat(message, message_id=message_id, stop=stop)
            self._initialize()
            local_stop = Event()
            with self.approval_condition:
                self.local_message_id = message_id
                self.local_stop = local_stop
            try:
                return self.chat(message, message_id=message_id,
                                 **({"stop": local_stop} if self.interactive else {}),
                                 **({"on_event": on_event} if on_event else {}),
                                 **({"on_tool_result": on_tool_result} if on_tool_result else {}),
                                 **({"attachments": attachments} if attachments else {}))
            finally:
                with self.approval_condition:
                    self.local_message_id = None
                    self.local_stop = None
                    self.approval_condition.notify_all()

        with self.turn_lock:
            if self.closed:
                raise TurnConflict("The agent has been renamed. Select it again.")
            future = self.executor.submit(turn)
        return future.result()

    def cancel_message(self, message_id):
        with self.approval_condition:
            if self.local_message_id != message_id or self.local_stop is None:
                raise TurnConflict("This chat turn is no longer active.")
            self.local_stop.set()
            self.approval_condition.notify_all()
        return {"status": "cancelling"}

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

    def client_message(self, body, client=None, *, channel="client"):
        with self.turn_lock:
            if self.closed:
                raise TurnConflict("The agent has been renamed. Select it again.")
            self.refresh_history_revision()
            if body.message_id in self.client_turns:
                turn = self.client_turns[body.message_id]
                if turn.channel != channel or (turn.message, turn.file_access, turn.terminal_access, turn.file_operations) != (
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
                                  body.file_access, body.terminal_access, self.demo, file_operations=body.file_operations,
                                  client=client, channel=channel)
                self.client_turns[body.message_id] = turn
                if client is not None:
                    client.start(turn.id)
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
            worker = self.runtimes.get(agent.runtime_key)
            if worker is None or worker.agent.name != agent.name:
                previous = worker
                worker = AgentRuntime(agent, self.demo, interactive=self.interactive)
                self.runtimes[agent.runtime_key] = worker
        if previous is not None:
            previous.close()
        return worker

    def initialize(self):
        # Discovery must work before credentials or external services are available.
        # Each agent opens its connections on its first local chat turn.
        from .project_agents import instances

        deployments = instances(self.project)
        for name in agent_names(self.project):
            if name not in deployments:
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


class ChatFields(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    message: str = Field(min_length=1, max_length=12_000)
    message_id: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("message")
    @classmethod
    def nonblank_message(cls, value):
        if not value.strip():
            raise ValueError("Enter a nonempty message.")
        return value


class ChatImage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    name: str
    media_type: Literal["image/png", "image/jpeg", "image/webp"]


class ChatResponse(BaseModel):
    agent: str
    answer: str
    attachments: list[ChatImage] = Field(default_factory=list)


class ChatRequest(ChatFields):
    attachments: list[AttachmentInput] = Field(default_factory=list, max_length=3)


class ClientChatRequest(ChatFields):
    message_id: str = Field(min_length=1, max_length=200)
    file_access: Literal["none", "read", "write"] = "read"
    terminal_access: bool = False
    file_operations: list[Literal["list", "read", "create", "edit", "delete", "mkdir", "read_range", "search", "patch"]] | None = Field(default=None, max_length=9)


class ClientDirectoryResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    entries: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(default_factory=list, max_length=80)
    truncated: bool = False
    error: str | None = Field(default=None, min_length=1, max_length=1024)

    @model_validator(mode="after")
    def valid_page(self):
        if self.truncated and not self.entries or self.error and (self.entries or self.truncated):
            raise ValueError("Provide a directory page or an error.")
        if any(not (name := entry.removesuffix("/")) or name in (".", "..") or "/" in name or "\x00" in name
               for entry in self.entries):
            raise ValueError("Directory entries must be filenames.")
        return self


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
    messages: list[dict[str, Any]]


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
    public_properties: list[str] | None = Field(default=None, max_length=3)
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
    desktop_access: bool | None = None
    active_channel: Literal["terminal", "telegram"] | None = None
    disabled_channels: list[str] | None = Field(default=None, max_length=len(CHANNELS))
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
    provider: Literal["openai", "chatgpt", "claude", "claude_account", "endpoint"] | None = None
    account: str | None = None
    model: str | None = None
    model_tiers: dict[Literal["fast", "balanced", "advanced"], str] | None = None
    api_key: str | None = None


class EndpointDetails(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    preset: Literal[tuple(PRESETS)]
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
    url: str | None = Field(default=None, max_length=500)
    protocol: Literal[PROTOCOLS] | None = None
    api_key: str | None = Field(default=None, max_length=4096)


class EndpointConnect(EndpointDetails):
    model: str | None = Field(default=None, max_length=200)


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


class ProjectSkillCreate(SkillUpdate):
    name: str = Field(min_length=4, max_length=128)


class ChannelUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=80)


class ChannelCreate(ChannelUpdate):
    id: Literal["terminal", "workbench", "client", "telegram"]


class GraphSave(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    graph: dict[str, Any]
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class GraphCase(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    trigger: Literal["chat", "telegram"]
    enabled: bool
    capabilities: list[Literal["memory", "skills", "filesystem", "terminal", "mcp", "planning", "delegation"]] = Field(max_length=len(CAPABILITIES))


class GraphEvaluation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    cases: list[GraphCase] = Field(min_length=1, max_length=30)


class GraphChecks(GraphEvaluation):
    cases: list[GraphCase] = Field(max_length=30)


class TelegramPair(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    token: str = Field(min_length=3, max_length=200)


class PluginActivation(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    enabled: bool
    version: str | None = None
    settings: dict[str, Any] | None = None


class StoredDecision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    approved: bool


class StudioComponentUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str | None = Field(default=None, max_length=80)
    settings: dict[str, Any] | None = None
    active: bool | None = None
    source: str | None = Field(default=None, max_length=48000)
    revision: str | None = Field(default=None, max_length=64)


class StudioArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    arguments: dict[str, Any]


class StudioRuntimeUpdate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    layout: dict[str, Any] | None = None
    limits: dict[str, int] | None = None
    record_actions: bool | None = None


class StudioLoopGraph(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    graph: dict[str, Any]
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class StudioKnowledgeDocument(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=4096)
    text: str = Field(max_length=12000)
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class StudioEvaluationCases(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    cases: list[dict[str, str]] = Field(max_length=40)


class AgentFolder(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(min_length=1, max_length=4096)


class ProjectPosition(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    x: float = Field(ge=-20000, le=20000)
    y: float = Field(ge=-20000, le=20000)


class ProjectDetails(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(max_length=4000)
    requirements: str = Field(max_length=16000)
    structure: str = Field(max_length=16000)


class ProjectPlacement(ProjectPosition):
    source: str = Field(min_length=1, max_length=100)


class ProjectProperties(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    model: str | None = Field(default=None, max_length=200)
    model_tier: str | None = Field(default=None, max_length=16)
    arguments: dict[str, Any] | None = None
    disabled_channels: list[str] | None = Field(default=None, max_length=4)


def _telegram_client_token(admin_token):
    return hmac.digest(admin_token.encode(), b"arvex-telegram-client", "sha256").hex()


def create_app(project, token, instance, *, demo=False, on_shutdown=None, client_token=None, gui=False,
               project_view=False, terminal=None, gui_frame_origin=None):
    """Build the project's FastAPI application; lifespan owns agent/MCP sessions."""
    project = project_directory(project).resolve()
    if gui and terminal is None:
        from arvex.transcript import TerminalLog

        terminal = TerminalLog(secrets=(token, client_token))
        terminal.write("Workbench ready.")
    runtime = ProjectRuntime(project, demo, interactive=gui)
    connections = ConnectionManager(project)
    telegram = TelegramWorkbench(runtime)
    clients = ClientConnections()
    security = HTTPBearer(auto_error=False)
    show_api_docs = not gui or client_token is not None
    telegram_auth = ("Bearer " + _telegram_client_token(token)).encode() if client_token else None

    def authorization_error(header, path):
        actual = (header or "").encode()
        if hmac.compare_digest(actual, ("Bearer " + token).encode()):
            return None
        if client_token and (hmac.compare_digest(actual, ("Bearer " + client_token).encode())
                             or hmac.compare_digest(actual, telegram_auth)):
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
            await to_thread.run_sync(runtime.cancel_client_turns)
            await to_thread.run_sync(telegram.close)
            await to_thread.run_sync(connections.close)
            await to_thread.run_sync(runtime.close)

    app = FastAPI(title="Arvex project API", version="1", lifespan=lifespan,
                  openapi_url="/openapi.json" if show_api_docs else None,
                  dependencies=[Depends(authenticate)],
                  responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                             404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}})
    app.state.runtime = runtime
    app.state.connections = connections

    def terminal_progress(agent, event):
        prefix = f"{project.name}/{agent.name}"
        if event.get("stage") == "context_compacted":
            terminal.write(f"{prefix} · Context compacted.")
            return
        action = event.get("operation", "model call")
        terminal.write(f"{prefix} · Step {event['step']} · {action}")

    def terminal_tool_result(agent, operation, target, content, result):
        prefix = f"{project.name}/{agent.name}"
        if "error" in result:
            terminal.write(f"{prefix} · {operation} {target}: {result['error']}", kind="error")
        elif operation == "execute":
            output = result["result"]
            terminal.write(content, kind="command")
            status = "Timed out" if output.get("timed_out") else f"Exit {output['exit_code']}"
            suffix = "\n[Output truncated]" if output.get("truncated") else ""
            terminal.write(f"{prefix} · {target} · {status}\n{output['output']}{suffix}",
                           kind="error" if output["exit_code"] else "output")
        else:
            terminal.write(f"{prefix} · {operation} {target} · Completed")

    def terminal_tools(agent):
        if terminal is not None:
            return lambda *args: terminal_tool_result(agent, *args)
        return None

    def workspace_action(request: APIRequest):
        def execute(action, *, run=None, **arguments):
            request.state.workspace_command = True
            return execute_workspace(project, action, arguments, terminal=terminal, run=run)
        return execute

    @app.middleware("http")
    async def guard_requests(request: APIRequest, call_next):
        # Schema and documentation contain no project data; the API requires a token.
        path = request.url.path
        if gui and path == "/" and request.method == "GET":
            from fastapi.responses import HTMLResponse

            nonce = secrets.token_urlsafe(24)
            page = (_GUI_ASSETS / "index.html").read_text(encoding="utf-8").replace("__ARVEX_STYLE_NONCE__", nonce)
            frame_origin = gui_frame_origin() if gui_frame_origin else None
            frame_policy = f"; frame-src 'self' {frame_origin}" if frame_origin else ""
            headers = {"Content-Security-Policy": f"default-src 'self'; style-src 'self' 'nonce-{nonce}'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'{frame_policy}",
                       "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
            return HTMLResponse(page, headers=headers)
        is_gui_asset = gui and (path == "/" or path.startswith("/assets/"))
        is_public_doc = show_api_docs and path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json")
        if not is_gui_asset and not is_public_doc:
            if error := authorization_error(request.headers.get("Authorization"), request.url.path):
                return JSONResponse({"error": error[1]}, status_code=error[0],
                                    headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        method = request.method
        recorded = terminal is not None and path.startswith("/v1/") and (
            method in {"POST", "PUT", "PATCH", "DELETE"}
            or method == "GET" and (
                path in {"/v1/workbench/file", "/v1/workbench/files", "/v1/workbench/project/details"}
                or re.fullmatch(r"/v1/agents/[^/]+/(?:studio(?:/.*)?|properties)", path)
            )
        )
        def finish_operation(response):
            if recorded and not getattr(request.state, "workspace_command", False):
                scope = ("--project", project.name) if project_view else ()
                terminal.command("workbench", method, path, *scope, internal=True)
                status = response.status_code
                label = HTTPStatus(status).phrase
                detail = getattr(request.state, "terminal_error", "")
                terminal.write(f"{method} {path} · {status} {label}" + (f" · {detail}" if detail else ""),
                               kind="error" if status >= 400 else "output")
            return response
        if method in {"POST", "PUT"} and re.fullmatch(r"/v1/agents/[^/]+/(?:workflow|loop|studio/plugin-drafts)(?:/.*)?", path):
            length = request.headers.get("content-length", "")
            if request.headers.get("transfer-encoding") or not length.isascii() or not length.isdecimal() or len(length) > 7 or int(length) > 1_000_000:
                return finish_operation(JSONResponse({"error": "Workflow requests are limited to 1 MB."}, status_code=400))
        if (request.method == "PATCH" and path == "/v1/sandbox") or (
            request.method == "POST" and (path in ("/v1/connections", "/v1/client/presence/files", "/v1/project/channels", "/v1/project/skills") or path.startswith("/v1/connections/") and path.endswith("/input"))
        ) or (
            request.method == "PATCH" and (path.endswith("/config") or path.startswith("/v1/project/channels/"))
        ) or (
            request.method == "PUT" and ("/skills/" in path or path.endswith(("/graph", "/graph/checks", "/placement", "/project/details")))
        ) or (
            request.method == "POST" and path.rstrip("/").endswith(("/chat", "/results", "/agents", "/subagents", "/messages", "/review",
                                                                  "/graph/evaluate", "/telegram/pair"))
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
                limit = _CHAT_BODY_LIMIT if request.method == "POST" and re.fullmatch(r"/v1/agents/[^/]+/chat(?:/stream)?", path) else _BODY_LIMIT
                if not 0 < size <= limit:
                    error = f"JSON request bodies must contain 1–{limit:,} bytes."
            if error:
                request.state.terminal_error = error
                return finish_operation(JSONResponse({"error": error}, status_code=400, headers={"Cache-Control": "no-store"}))
        is_client = client_token is not None and path.startswith("/v1/client/")
        if is_client:
            identity = request.headers.get("X-Arvex-Client", "")
            peer = request.client.host if request.client else ""
            request.state.client_key = ("client", identity) if re.fullmatch(r"[a-f0-9]{32}", identity) else ("peer", peer)
            if request.method != "DELETE" or path != "/v1/client/presence":
                identified = request.state.client_key[0] == "client"
                directory = reported_client_directory(request.headers.get("X-Arvex-Client-Directory")) if identified else None
                can_browse = identified and request.headers.get("X-Arvex-Client-Browse") == "1"
                request.state.client_connection = clients.touch(request.state.client_key, directory, can_browse)
        try:
            response = finish_operation(await call_next(request))
        except Exception:
            if recorded:
                terminal.write(f"{method} {path} · 500 Internal Server Error", kind="error")
            raise
        response.headers["Cache-Control"] = "no-store"
        if is_client:
            response.headers["X-Arvex-Client-Presence"] = "1"
            response.headers["X-Arvex-Client-Browse"] = "1"
        if is_gui_asset:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
            )
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(ArvexError)
    async def agent_error(request, error):
        request.state.terminal_error = str(error)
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

    from .plugin_authoring import router as plugin_authoring_router

    app.include_router(plugin_authoring_router(selected_agent))
    from .workflow_api import loop_router, profiler_router, router as workflow_router

    app.include_router(workflow_router(selected_agent, terminal=terminal))
    app.include_router(loop_router(selected_agent, terminal=terminal))
    app.include_router(profiler_router(selected_agent))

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

    @app.get("/v1/workbench/project")
    def canvas_project():
        return {"project": project_settings(project),
                "projects": [] if project_view else workspace_project_nodes(project)}

    @app.get("/v1/workbench/project/details")
    def get_project_details(command=Depends(workspace_action)):
        return command("project-details")

    @app.put("/v1/workbench/project/details")
    def edit_project_details(body: ProjectDetails, command=Depends(workspace_action)):
        return command("project-details", settings=body.model_dump())

    if terminal is not None:
        @app.get("/v1/workbench/terminal", include_in_schema=False)
        def workbench_terminal(after: Annotated[int, Query(ge=0)] = 0):
            return terminal.snapshot(after)

    @app.post("/v1/workbench/project", status_code=201)
    def create_canvas_project(body: AgentCreate, command=Depends(workspace_action)):
        if project_view:
            raise ArvexError("Create projects from the workspace canvas.")
        return command("create-project", name=body.name)

    @app.put("/v1/workbench/project/placement")
    def move_canvas_project(body: ProjectPosition, command=Depends(workspace_action)):
        return command("move-project", **body.model_dump())

    @app.put("/v1/workbench/project/{identifier}/placement")
    def move_workspace_project(identifier: str, body: ProjectPosition, command=Depends(workspace_action)):
        if project_view:
            raise ArvexError("Move this project from the workspace canvas.")
        return command("move-project", identifier=identifier, **body.model_dump())

    @app.delete("/v1/workbench/project/{identifier}")
    def delete_workspace_project(identifier: str, command=Depends(workspace_action)):
        if project_view:
            raise ArvexError("Remove projects from the workspace canvas.")
        return command("delete-project", identifier=identifier)

    @app.delete("/v1/workbench/project")
    def delete_canvas_project():
        if project_view:
            raise ArvexError("Remove projects from the workspace canvas.")
        path = project_marker(project)
        if path.exists():
            with canvas_lock(path):
                path.unlink(missing_ok=True)
        return {"project": None}

    @app.delete("/v1/workbench/agents/{name}")
    def delete_canvas_agent(name: str, command=Depends(workspace_action)):
        if name not in agent_names(project):
            raise HTTPException(404, "This agent is no longer on the canvas.")
        try:
            return command("delete-agent", name=name)
        except Timeout:
            raise TurnConflict("Finish the agent's active chat or stop its Telegram session before deleting it.") from None

    @app.get("/v1/agents", response_model=AgentsResponse)
    def list_agents():
        return {"agents": agent_names(project)}

    @app.get("/v1/workbench/mode")
    def workbench_mode():
        if is_agent_directory(project):
            manifest = read_json(project / "agent.json")
            if manifest.get("schema_version") == API_VERSION:
                return {"mode": "studio", "agent": manifest.get("name", project.name)}
        return {"mode": "project"}

    @app.get("/v1/workbench/agent-library")
    def agent_library(command=Depends(workspace_action)):
        return command("agent-library")

    @app.post("/v1/workbench/agent-library/folders")
    def add_agent_folder(body: AgentFolder, command=Depends(workspace_action)):
        return command("add-agent-directory", path=body.path)

    @app.post("/v1/workbench/placements", status_code=201)
    def deploy_agent(body: ProjectPlacement, command=Depends(workspace_action)):
        return command("deploy-agent", **body.model_dump())

    @app.put("/v1/agents/{name}/placement")
    def move_agent(body: ProjectPosition, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("move-agent", name=agent.name, **body.model_dump())

    @app.get("/v1/agents/{name}/properties")
    def project_properties(agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-properties", name=agent.name)

    @app.put("/v1/agents/{name}/properties")
    def edit_project_properties(body: ProjectProperties, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-properties", name=agent.name, settings=body.model_dump())

    @app.get("/v1/agents/{name}/studio")
    def agent_studio(agent=Depends(selected_agent)):
        from .studio import studio_state

        return studio_state(agent)

    @app.get("/v1/agents/{name}/studio/components/{identifier}")
    def read_component(identifier: str, agent=Depends(selected_agent)):
        from .studio import studio_source

        return studio_source(agent, identifier)

    @app.put("/v1/agents/{name}/studio/components/{identifier}")
    def save_component(identifier: str, body: StudioComponentUpdate, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="component", identifier=identifier, settings=body.model_dump())

    @app.put("/v1/agents/{name}/studio/arguments")
    def publish_arguments(body: StudioArguments, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="arguments", settings=body.model_dump())

    @app.put("/v1/agents/{name}/studio/runtime")
    def update_studio_runtime(body: StudioRuntimeUpdate, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="runtime", settings=body.model_dump())

    @app.put("/v1/agents/{name}/studio/loop")
    def update_studio_loop(body: StudioLoopGraph, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="loop", settings=body.model_dump())

    @app.get("/v1/agents/{name}/studio/knowledge")
    def read_studio_knowledge(document: str | None = None, agent=Depends(selected_agent)):
        from .studio import studio_knowledge

        return studio_knowledge(agent, document)

    @app.put("/v1/agents/{name}/studio/knowledge")
    def write_studio_knowledge(body: StudioKnowledgeDocument, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="knowledge", settings=body.model_dump())

    @app.get("/v1/agents/{name}/studio/evaluations")
    def get_studio_evaluations(agent=Depends(selected_agent)):
        from .platform_eval import cases_path, validate_cases

        try:
            return {"cases": validate_cases(read_json(cases_path(agent)).get("cases"), allow_empty=True)}
        except FileNotFoundError:
            return {"cases": []}

    @app.put("/v1/agents/{name}/studio/evaluations")
    def set_studio_evaluations(body: StudioEvaluationCases, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-studio", name=agent.name, section="evaluations", settings=body.model_dump())

    @app.post("/v1/agents/{name}/studio/evaluations/run")
    def run_studio_evaluations(agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("evaluate", name=agent.name, demo=demo)

    @app.get("/v1/workbench")
    def workbench_state():
        from .project_agents import instances

        states = []
        catalog = project_channels(project)
        deployments = instances(project)
        positions = definition_positions(project)
        for name in agent_names(project):
            try:
                agent = load_agent(name, project)
            except (ArvexError, OSError):
                if name not in deployments:
                    raise
                states.append({"agent": name, "status": "disconnected", "packaged": True, "instance": True,
                               "placement": {axis: deployments[name][axis] for axis in ("x", "y")},
                               "subagents": [], "channels": [], "skills": []})
                continue
            state = WorkflowStore(agent).snapshot()
            state["packaged"] = agent.packaged
            if agent.instance:
                state["placement"] = {axis: agent.instance[axis] for axis in ("x", "y")}
                state["instance"] = True
            elif name in positions:
                state["placement"] = positions[name]
            disabled = agent_disabled_channels(agent)
            state["channels"] = [channel for channel in catalog if channel not in disabled]
            state["subagents"] = [{key: task[key] for key in ("id", "name", "status", "activity", "tier", "template", "review_status", "history_cleared")} for task in state["subagents"]]
            try:
                state["skills"] = [{"id": skill["id"], "name": skill["name"]}
                                   for skill in skill_catalog(agent, selected_only=True)]
            except (ArvexError, OSError, UnicodeError):
                state["skills"] = []
            states.append(state)
        return {"agents": states, "clients": clients.snapshot()}

    @app.get("/v1/workbench/files")
    def workbench_files(path: Annotated[str, Query(max_length=4096)] = ".", after: Annotated[str, Query(max_length=4096)] = "",
                        command=Depends(workspace_action)):
        return command("list-files", path=path, after=after)

    @app.get("/v1/workbench/file")
    def workbench_file(path: Annotated[str, Query(min_length=1, max_length=4096)], command=Depends(workspace_action)):
        return command("read-file", path=path)

    @app.get("/v1/workbench/clients/{client_id}/files")
    async def workbench_client_files(client_id: int,
                                     path: Annotated[str, Query(min_length=1, max_length=4096)] = ".",
                                     after: Annotated[str, Query(max_length=4096)] = ""):
        ProjectFiles.relative(path)
        client = clients.get(client_id)
        if client is None:
            raise HTTPException(404, "The client is no longer connected.")
        if not client.can_browse:
            raise ArvexError("This client does not provide directory listings.")
        return await client.list_directory(path, after)

    @app.get("/v1/workbench/usage")
    def workbench_token_usage():
        return project_token_usage(project)

    @app.get("/v1/agents/{name}/work")
    def agent_work(include_archived: bool = False, agent=Depends(selected_agent)):
        return WorkflowStore(agent).snapshot(include_archived=include_archived)

    @app.get("/v1/agents/{name}/execution")
    def agent_execution(agent=Depends(selected_agent)):
        return execution_report(agent)

    @app.get("/v1/agents/{name}/runs")
    def agent_runs(agent=Depends(selected_agent)):
        return {"runs": recent_runs(agent)}

    @app.get("/v1/workbench/graph-components")
    def graph_components():
        return graph_catalog()

    @app.get("/v1/agents/{name}/graph")
    def agent_graph(agent=Depends(selected_agent)):
        return read_graph(agent)

    @app.put("/v1/agents/{name}/graph")
    def update_graph(body: GraphSave, agent=Depends(selected_agent)):
        return save_graph(agent, body.graph, body.revision)

    @app.post("/v1/agents/{name}/graph/evaluate")
    def evaluate_graph(body: GraphEvaluation, agent=Depends(selected_agent)):
        return AgentGraph(workflow_settings(agent)).evaluate([case.model_dump() for case in body.cases])

    @app.get("/v1/agents/{name}/graph/checks")
    def saved_graph_checks(agent=Depends(selected_agent)):
        return {"cases": graph_checks(agent)}

    @app.put("/v1/agents/{name}/graph/checks")
    def save_graph_checks(body: GraphChecks, agent=Depends(selected_agent)):
        return {"cases": graph_checks(agent, [case.model_dump() for case in body.cases])}

    if gui:
        @app.get("/v1/agents/{name}/telegram")
        def telegram_status(agent=Depends(selected_agent)):
            return telegram.status(agent)

        @app.post("/v1/agents/{name}/telegram/pair", status_code=202)
        def pair_telegram(body: TelegramPair, agent=Depends(selected_agent)):
            return telegram.start(agent, body.token.strip())

        @app.post("/v1/agents/{name}/telegram/start", status_code=202)
        def start_telegram(agent=Depends(selected_agent)):
            return telegram.start(agent)

        @app.post("/v1/agents/{name}/telegram/stop")
        def stop_telegram(agent=Depends(selected_agent)):
            return telegram.stop(agent)

        @app.delete("/v1/agents/{name}/telegram")
        def disconnect_telegram(agent=Depends(selected_agent)):
            return telegram.disconnect(agent)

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

    @app.delete("/v1/agents/{name}/subagents/{task_id}")
    def remove_subagent(task_id: str, agent=Depends(selected_agent)):
        deleted = delete_subagent(agent, task_id)
        if deleted is None:
            raise HTTPException(404, "No subagent with that ID belongs to this agent.")
        return {"deleted": deleted}

    @app.get("/v1/config")
    def general_config():
        return project_configuration(project)

    @app.get("/v1/project/channels")
    def list_project_channels():
        return {"channels": channel_options(project_channels(project)), "supported": channel_options(CHANNELS)}

    @app.post("/v1/project/channels", status_code=201)
    def add_project_channel(body: ChannelCreate, command=Depends(workspace_action)):
        return command("channel", operation="add", key=body.id, name=body.name)

    @app.patch("/v1/project/channels/{channel}")
    def edit_project_channel(channel: str, body: ChannelUpdate, command=Depends(workspace_action)):
        return command("channel", operation="edit", key=channel, name=body.name)

    @app.delete("/v1/project/channels/{channel}")
    def delete_project_channel(channel: str, command=Depends(workspace_action)):
        return command("channel", operation="delete", key=channel)

    @app.get("/v1/project/skills")
    def list_project_skills():
        return {"skills": [skill_metadata(name, path) for name, path in project_skill_files(project).items()]}

    @app.post("/v1/project/skills", status_code=201)
    def create_project_skill(body: ProjectSkillCreate):
        return project_skill(project, body.name, operation="create", content=body.content)

    @app.get("/v1/project/skills/{skill}")
    def read_project_skill(skill: str):
        value = project_skill(project, skill, operation="read")
        if value is None:
            raise HTTPException(404, "No project skill with that name exists.")
        return value

    @app.put("/v1/project/skills/{skill}")
    def write_project_skill(skill: str, body: SkillUpdate):
        value = project_skill(project, skill, operation="edit", content=body.content)
        if value is None:
            raise HTTPException(404, "No project skill with that name exists.")
        return value

    @app.delete("/v1/project/skills/{skill}")
    def delete_project_skill(skill: str):
        value = project_skill(project, skill, operation="delete")
        if value is None:
            raise HTTPException(404, "No project skill with that name exists.")
        return value

    @app.patch("/v1/config")
    def edit_general_config(body: ProjectUpdate):
        changes = body.model_dump(exclude_unset=True)
        if any(value is None for value in changes.values()):
            raise ArvexError("Provide a value for each setting you change.")
        return update_project_configuration(project, **changes)

    @app.get("/v1/models")
    def project_models():
        return available_models(provider_root(project))

    @app.get("/v1/sandbox")
    def sandbox_config():
        return sandbox_configuration(project)

    @app.patch("/v1/sandbox")
    def edit_sandbox(body: dict[str, Any]):
        return update_sandbox_configuration(project, body)

    @app.get("/v1/sandbox/changes")
    def list_sandbox_changes():
        return {"changes": sandbox_changes(project)}

    @app.post("/v1/sandbox/changes/{session}/{action}")
    def decide_sandbox_changes(session: str, action: Literal["apply", "discard"]):
        return review_sandbox_changes(project, session, action)

    @app.get("/v1/llm")
    def llm_connections():
        return {"presets": endpoints.presets(), "saved": endpoints.saved_endpoints(provider_root(project))}

    @app.post("/v1/llm")
    def connect_llm(body: EndpointConnect):
        endpoints.connect(provider_root(project), **body.model_dump())
        return project_configuration(project)

    @app.post("/v1/llm/models")
    def discover_llm_models(body: EndpointDetails):
        models = endpoints.discover(shared_settings(provider_root(project)), **body.model_dump())[3]
        return {"models": models or [], "listed": models is not None}

    @app.post("/v1/llm/check")
    def check_llm():
        data = shared_settings(provider_root(project))
        if not data.get("endpoint"):
            raise ArvexError("Connect a local model or LLM API first.")
        provider = endpoints.provider_for(data, data["endpoint"], model_tiers(provider_root(project), data)["balanced"])
        started = time.monotonic()
        endpoints.check(provider)
        return {"model": provider.model, "seconds": round(time.monotonic() - started, 1)}

    @app.delete("/v1/llm/{name}")
    def remove_llm(name: str):
        endpoints.remove(provider_root(project), name)
        return project_configuration(project)

    @app.get("/v1/connections")
    def saved_connections():
        from .chatgpt import saved_accounts
        from .claude import saved_profiles
        from .claude_account import saved_accounts as claude_accounts
        return {"chatgpt": saved_accounts(provider_root(project)), "claude": saved_profiles(), "claude_account": claude_accounts()}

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
    def new_agent(body: AgentCreate, command=Depends(workspace_action)):
        if gui:
            return command("create-agent", name=body.name)
        return configuration(create_agent(body.name, project))

    @app.get("/v1/agents/{name}/plugins")
    def agent_plugins(agent=Depends(selected_agent)):
        registry = Registry()
        installed = []
        for plugin, entry in sorted(registry.entries()["plugin"].items()):
            manifest = read_json(registry.locate("plugin", plugin) / "plugin.json")
            installed.append({"name": plugin, "version": entry["active"], "versions": list(entry["versions"]),
                              "capabilities": manifest["capabilities"], "permissions": manifest["permissions"]})
        return {"enabled": read_json(agent.path / "agent.json").get("plugins", {}), "installed": installed}

    @app.put("/v1/agents/{name}/plugins/{plugin}")
    def update_plugin(plugin: str, body: PluginActivation, agent=Depends(selected_agent)):
        return {"enabled": set_plugin(agent, plugin, **body.model_dump())}

    @app.get("/v1/agents/{name}/pending-approvals")
    def pending_approvals(agent=Depends(selected_agent)):
        from .approval_store import ApprovalStore

        return {"approvals": ApprovalStore(agent).pending() if agent.packaged else []}

    @app.post("/v1/agents/{name}/pending-approvals/{identifier}")
    def decide_pending_approval(identifier: str, body: StoredDecision, agent=Depends(selected_agent)):
        from .approval_store import ApprovalStore

        if not agent.packaged:
            raise ArvexError("Stored approvals require a portable agent.")
        ApprovalStore(agent).decide(identifier, body.approved)
        return {"status": "recorded"}

    @app.get("/v1/agents/{name}", response_model=dict[str, Any], include_in_schema=False)
    @app.get("/v1/agents/{name}/config", response_model=dict[str, Any])
    def agent_config(agent=Depends(selected_agent)):
        return configuration(agent)

    @app.patch("/v1/agents/{name}/config", response_model=dict[str, Any])
    def edit_agent(body: AgentUpdate, agent=Depends(selected_agent), command=Depends(workspace_action)):
        return command("agent-config", name=agent.name, settings=body.model_dump(exclude_unset=True))

    @app.get("/v1/agents/{name}/history", response_model=HistoryResponse)
    def history(agent=Depends(selected_agent)):
        return {"agent": agent.name, "messages": agent.history(include_attachments=True)}

    @app.get("/v1/agents/{name}/attachments/{attachment_id}")
    def chat_attachment(attachment_id: str, agent=Depends(selected_agent)):
        item = agent.chat_attachment(attachment_id) if re.fullmatch(r"[a-f0-9]{32}", attachment_id) else None
        if item is None:
            raise HTTPException(404, "Chat attachment not found.")
        return {"name": item.name, "media_type": item.media_type, "data": b64encode(item.data).decode("ascii")}

    @app.delete("/v1/agents/{name}/history")
    def clear_agent_history(agent=Depends(selected_agent)):
        return runtime.runtime(agent).clear_history()

    @app.post("/v1/agents/{name}/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, agent=Depends(selected_agent), command=Depends(workspace_action)):
        require_channel(agent, "workbench")
        message_id = body.message_id or secrets.token_hex(16)
        callback = (lambda event: terminal_progress(agent, event)) if terminal is not None else None
        attachments = decode_attachments(body.attachments)

        def turn():
            return runtime.runtime(agent).message(body.message, message_id, attachments,
                                                  on_event=callback, on_tool_result=terminal_tools(agent))

        answer = turn() if attachments else command("chat", name=agent.name, message=body.message,
                                                     message_id=message_id, demo=demo, run=turn)
        return {"agent": agent.name, "answer": answer, "attachments": agent.output_images(message_id)}

    @app.post("/v1/agents/{name}/chat/stream")
    def stream_chat(body: ChatRequest, request: APIRequest, agent=Depends(selected_agent), command=Depends(workspace_action)):
        require_channel(agent, "workbench")
        attachments = decode_attachments(body.attachments)
        message_id = body.message_id or secrets.token_hex(16)
        events = SimpleQueue()
        request.state.workspace_command = not attachments

        def on_event(event):
            events.put(event)
            if terminal is not None:
                terminal_progress(agent, event)

        def turn():
            return runtime.runtime(agent).message(body.message, message_id, attachments, on_event=on_event,
                                                  on_tool_result=terminal_tools(agent))

        def work():
            try:
                answer = turn() if attachments else command("chat", name=agent.name, message=body.message,
                                                             message_id=message_id, demo=demo, run=turn)
                events.put({"type": "final", "agent": agent.name, "answer": answer, "attachments": agent.output_images(message_id)})
                if terminal is not None and attachments:
                    terminal.write(f"{project.name}/{agent.name} · Run finished.")
            except ArvexError as error:
                events.put({"type": "error", "error": str(error)})
                if terminal is not None and attachments:
                    terminal.write(f"{project.name}/{agent.name} · {error}", kind="error")
            except Exception:
                logging.exception("Streaming chat failed")
                events.put({"type": "error", "error": "The run failed. See the server log."})
                if terminal is not None:
                    terminal.write(f"{project.name}/{agent.name} · The run failed. See the server log.", kind="error")
            finally:
                events.put(None)

        def stream():
            Thread(target=work, daemon=True, name="arvex-chat-stream").start()
            for event in iter(events.get, None):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})

    @app.post("/v1/agents/{name}/chat/{message_id}/cancel")
    def cancel_chat(message_id: str, agent=Depends(selected_agent)):
        return runtime.runtime(agent).cancel_message(message_id)

    @app.get("/v1/agents/{name}/approvals")
    def approvals(message_id: str, agent=Depends(selected_agent)):
        return runtime.runtime(agent).approvals(message_id)

    @app.post("/v1/agents/{name}/approvals/{approval_id}")
    def approve(approval_id: str, body: ToolApproval, agent=Depends(selected_agent)):
        return runtime.runtime(agent).approve(approval_id, body)

    client_api = APIRouter(prefix="/v1/client")

    @client_api.get("/presence")
    async def client_heartbeat(request: APIRequest):
        client = request.state.client_connection
        directory_request = client.next_directory() if client is not None else None
        return {"status": "connected", **({"directory_request": directory_request} if directory_request else {})}

    @client_api.post("/presence/files")
    async def client_directory_result(request: APIRequest, body: ClientDirectoryResult):
        client = request.state.client_connection
        if client is not None:
            result = {"error": body.error} if body.error else {"entries": body.entries, "truncated": body.truncated}
            if body.truncated:
                result["next_after"] = body.entries[-1]
            client.submit_directory(body.request_id, result)
        return {"status": "received"}

    @client_api.delete("/presence")
    async def client_disconnect(request: APIRequest):
        if client := clients.disconnect(request.state.client_key):
            client.cancel_directories()
        return {"status": "disconnected"}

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
    def client_chat(request: APIRequest, body: ClientChatRequest, agent=Depends(selected_agent)):
        authorization = request.headers.get("Authorization", "").encode()
        channel = "telegram" if telegram_auth and hmac.compare_digest(authorization, telegram_auth) else "client"
        require_channel(agent, channel)
        return runtime.runtime(agent).client_message(body, request.state.client_connection, channel=channel)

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


def _directory(project, *, create=True):
    from .agent import is_agent_directory, load_package_agent

    if is_agent_directory(project) and read_json(project / "agent.json").get("schema_version") == API_VERSION:
        project = load_package_agent(project).control_dir
    directory = project / ".arvex-server"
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
                   approval_mode="ask", confirm_tool_access=None, channel="client"):
    """Use a running project API with the local project as the client directory."""
    project = project_directory(project)
    directory = _directory(project, create=False)
    try:
        if directory.is_dir() and _running(directory):
            state = read_json(directory / "server.json")
            credential = (_telegram_client_token(_token(directory)) if channel == "telegram"
                          else _token(directory, "client-token"))
            return Client(_local_url(state), credential, project,
                          file_access=file_access, terminal_access=terminal_access,
                          protected_directory=protected_directory, approval_mode=approval_mode,
                          confirm_tool_access=confirm_tool_access)
    except FileNotFoundError:
        pass
    raise ArvexError("Run python -m arvex_server --server in this project first.")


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
def serve_project(project=None, *, host=None, port=None, demo=False, output=None):
    """Keep the project listener running until the foreground session exits."""
    project = project_directory(project).resolve()
    if host is None:
        host = "0.0.0.0"
    automatic = port is None
    if automatic:
        port = 8000
    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise ArvexError("Server port must be between 0 and 65535.")
    directory = _directory(project)
    service = "API server"
    state_path = directory / "server.json"
    log_path = directory / "server.log"
    with ExitStack() as session:
        with _control(directory):
            if _running(directory):
                raise ArvexError(f"This project's {service} is already running. Press Ctrl+C in its terminal to stop it.")
            token = _token(directory)
            client_token = _token(directory, "client-token")
            instance = secrets.token_hex(16)
            state_path.unlink(missing_ok=True)
            command = [sys.executable, "-P", "-m", "arvex_server.server", "--project", str(project),
                       "--host", host, "--port", str(port), "--instance", instance, "--server"]
            command.extend(flag for enabled, flag in ((demo, "--demo"), (automatic, "--next-port")) if enabled)
            with open(log_path, "ab", opener=lambda p, flags: os.open(p, flags, 0o600)) as log:
                process = subprocess.Popen(command, cwd=project, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
            session.callback(_stop_worker, process, directory, token, instance)
            state = _wait_for_worker(process, state_path, token, instance, service, log_path)

        _print_addresses(state, label="API", output=output)
        print(f"API token: {token}", file=output)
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
    parser.add_argument("--server", action="store_true", required=True)
    parser.add_argument("--next-port", action="store_true")
    args = parser.parse_args(argv)
    project = project_directory(args.project).resolve()
    directory = _directory(project)
    with FileLock(directory / "run.lock", timeout=0, mode=0o600):
        state_path = directory / "server.json"
        def shutdown():
            app.state.runtime.cancel_client_turns()
            server.should_exit = True

        app = create_app(project, _token(directory), args.instance, demo=args.demo, on_shutdown=shutdown,
                         client_token=_token(directory, "client-token"))
        config = uvicorn.Config(app, host=args.host, port=args.port, timeout_keep_alive=15)
        server = uvicorn.Server(config)
        with bind_listener(args.host, args.port, args.next_port) as listener:
            write_json(state_path, {"project": str(project), "host": args.host, "port": listener.getsockname()[1],
                                    "instance": args.instance, "pid": os.getpid(), "demo": args.demo,
                                    "network": True})
            try:
                server.run(sockets=[listener])
            finally:
                state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

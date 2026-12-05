"""Project-scoped background HTTP API and its lifecycle commands."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager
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
from threading import Lock
import time
from typing import Annotated, Any, Literal
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from filelock import FileLock, Timeout
from anyio import to_thread
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request as APIRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from .agent import is_agent_directory, load_agent, project_directory, validate_name
from .configuration import configuration
from .settings import ArvexError, read_json, write_json
from .remote import RemoteTurn, TurnConflict


_BODY_LIMIT = 64_000
_OPENER = build_opener(ProxyHandler({}))


def agent_names(project):
    return sorted(path.name[1:] for path in project.glob(".*") if is_agent_directory(path))


class AgentRuntime:
    """Keep a session and its MCP connections on one thread; serialize that agent's turns."""

    def __init__(self, project, name, demo):
        self.project, self.name, self.demo = project, name, demo
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"arvex-{name}")
        self.context = ExitStack()
        self.settings = None
        self.chat = None
        self.client_turns = {}
        self.turn_lock = Lock()

    def _initialize(self):
        agent = load_agent(self.name, self.project)
        settings = read_json(agent.path / "agent.json")
        if settings != self.settings:
            self.context.close()
            self.settings = None
            self.chat = self.context.enter_context(agent.chat_session(demo=self.demo))
            self.settings = settings

    def initialize(self):
        self.executor.submit(self._initialize).result()

    def message(self, message, message_id):
        def turn():
            self._initialize()
            return self.chat(message, message_id=message_id)

        return self.executor.submit(turn).result()

    def close(self):
        for turn in self.client_turns.values():
            turn.cancel()
        try:
            self.executor.submit(self.context.close).result()
        finally:
            self.executor.shutdown(wait=True)

    def client_message(self, body):
        with self.turn_lock:
            if body.message_id in self.client_turns:
                turn = self.client_turns[body.message_id]
                if (turn.message, turn.file_access, turn.terminal_access) != (
                        body.message, body.file_access, body.terminal_access):
                    raise TurnConflict("This message ID is already bound to another client request.")
            else:
                for key, old in list(self.client_turns.items()):
                    if old.finished and (time.monotonic() - old.created > 300 or len(self.client_turns) >= 100):
                        del self.client_turns[key]
                if len(self.client_turns) >= 100:
                    raise TurnConflict("Too many client turns are pending for this agent.")
                turn = RemoteTurn(self.project, self.name, body.message, body.message_id,
                                  body.file_access, body.terminal_access, self.demo)
                self.client_turns[body.message_id] = turn
                self.executor.submit(turn.run)
        return turn.response()

    def client_result(self, turn_id, body):
        with self.turn_lock:
            turn = next((turn for turn in self.client_turns.values() if turn.id == turn_id), None)
        if turn is None:
            raise HTTPException(404, "No pending client turn with that ID exists for this agent.")
        payload = {"error": body.error} if body.error is not None else {"result": body.result}
        return turn.submit(body.call_id, payload)


class ProjectRuntime:
    def __init__(self, project, demo=False):
        self.project, self.demo = project, demo
        self.runtimes = {}
        self.runtime_lock = Lock()

    def runtime(self, name):
        # Validate before allocating a worker; never allow requests outside this project.
        load_agent(name, self.project)
        with self.runtime_lock:
            if name not in self.runtimes:
                self.runtimes[name] = AgentRuntime(self.project, name, self.demo)
            return self.runtimes[name]

    def initialize(self):
        for name in agent_names(self.project):
            self.runtime(name).initialize()

    def close(self):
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
    operation: Literal["list", "read", "create", "execute"]
    path: str
    content: str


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


def create_app(project, token, instance, *, demo=False, on_shutdown=None, client_token=None):
    """Build the project's FastAPI application; lifespan owns agent/MCP sessions."""
    project = project_directory(project).resolve()
    runtime = ProjectRuntime(project, demo)
    security = HTTPBearer(auto_error=False)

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
            await to_thread.run_sync(runtime.close)

    app = FastAPI(title="Arvex project API", version="1", lifespan=lifespan,
                  dependencies=[Depends(authenticate)],
                  responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                             404: {"model": ErrorResponse}, 503: {"model": ErrorResponse}})
    app.state.runtime = runtime

    @app.middleware("http")
    async def guard_requests(request: APIRequest, call_next):
        # Schema and documentation contain no project data; the API requires a token.
        if request.url.path not in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
            if error := authorization_error(request.headers.get("Authorization"), request.url.path):
                return JSONResponse({"error": error[1]}, status_code=error[0],
                                    headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        if request.method == "POST" and request.url.path.rstrip("/").endswith(("/chat", "/results")):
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

    @app.get("/v1/agents/{name}", response_model=dict[str, Any], include_in_schema=False)
    @app.get("/v1/agents/{name}/config", response_model=dict[str, Any])
    def agent_config(agent=Depends(selected_agent)):
        return configuration(agent)

    @app.get("/v1/agents/{name}/history", response_model=HistoryResponse)
    def history(agent=Depends(selected_agent)):
        return {"agent": agent.name, "messages": agent.history()}

    @app.post("/v1/agents/{name}/chat", response_model=ChatResponse)
    def chat(body: ChatRequest, agent=Depends(selected_agent)):
        answer = runtime.runtime(agent.name).message(body.message, body.message_id)
        return {"agent": agent.name, "answer": answer}

    @app.get("/v1/client/agents", response_model=AgentsResponse)
    def client_agents():
        return {"agents": agent_names(project)}

    @app.get("/v1/client/agents/{name}/history", response_model=HistoryResponse)
    def client_history(agent=Depends(selected_agent)):
        return {"agent": agent.name, "messages": agent.history()}

    @app.post("/v1/client/agents/{name}/chat", response_model=ClientToolResponse | ClientFinalResponse)
    def client_chat(body: ClientChatRequest, agent=Depends(selected_agent)):
        return runtime.runtime(agent.name).client_message(body)

    @app.post("/v1/client/agents/{name}/turns/{turn_id}/results",
              response_model=ClientToolResponse | ClientFinalResponse)
    def client_result(turn_id: str, body: ClientToolResult, agent=Depends(selected_agent)):
        return runtime.runtime(agent.name).client_result(turn_id, body)

    return app


def _directory(project):
    directory = project / ".arvex-server"
    if directory.is_symlink():
        raise ArvexError("The server directory cannot be a symbolic link.")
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


def _request(state, token, path="/health", method="GET"):
    host = "127.0.0.1" if state["host"] == "0.0.0.0" else state["host"]
    request = Request(f"http://{host}:{state['port']}{path}", method=method,
                      headers={"Authorization": "Bearer " + token, "X-Arvex-Instance": state["instance"]})
    with _OPENER.open(request, timeout=1) as response:
        return json.load(response)


def _print_addresses(state):
    print(f"Project: {state['project']}")
    host, port = state["host"], state["port"]
    if host == "0.0.0.0":
        print(f"Local API: http://127.0.0.1:{port}")
        try:
            addresses = sorted({entry[4][0] for entry in socket.getaddrinfo(socket.gethostname(), port, socket.AF_INET)})
        except OSError:
            addresses = []
        for address in addresses:
            if not address.startswith("127."):
                print(f"Network API: http://{address}:{port}")
        if not any(not address.startswith("127.") for address in addresses):
            print(f"Network API: http://<this-computer's-LAN-IP>:{port}")
    else:
        print(f"API: http://{host}:{port}")


def start_server(project=None, *, host="0.0.0.0", port=8000, demo=False):
    project = project_directory(project).resolve()
    if not isinstance(port, int) or not 0 <= port <= 65535:
        raise ArvexError("Server port must be between 0 and 65535.")
    directory = _directory(project)
    with _control(directory):
        if _running(directory):
            raise ArvexError("This project's API server is already running. Use arvex server status or stop.")
        token = _token(directory)
        client_token = _token(directory, "client-token")
        instance = secrets.token_hex(16)
        state_path = directory / "server.json"
        state_path.unlink(missing_ok=True)
        log_path = directory / "server.log"
        with open(log_path, "ab", opener=lambda p, flags: os.open(p, flags, 0o600)) as log:
            process = subprocess.Popen(
                [sys.executable, "-P", "-m", "arvex.ai.server", "--project", str(project),
                 "--host", host, "--port", str(port), "--instance", instance, *(["--demo"] if demo else [])],
                cwd=project, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise ArvexError(f"The API server could not start. See {log_path}.")
                if state_path.exists():
                    state = read_json(state_path)
                    try:
                        if state.get("instance") == instance and _request(state, token).get("instance") == instance:
                            print("Arvex server started in the background.")
                            _print_addresses(state)
                            print(f"API token: {token}")
                            print(f"Client API token: {client_token}")
                            print(f"Log: {log_path}")
                            return state
                    except (URLError, OSError, ValueError):
                        pass
                time.sleep(0.1)
            raise ArvexError(f"The API server did not become ready in 30 seconds. See {log_path}.")
        except BaseException:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            raise


def stop_server(project=None):
    project = project_directory(project).resolve()
    directory = _directory(project)
    with _control(directory):
        if not _running(directory):
            (directory / "server.json").unlink(missing_ok=True)
            print("This project's API server is not running.")
            return
        state = read_json(directory / "server.json")
        try:
            _request(state, _token(directory), "/_shutdown", "POST")
        except (URLError, OSError, ValueError) as error:
            raise ArvexError("Could not contact this project's API server to stop it.") from error
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if not _running(directory):
                print("Arvex server stopped.")
                return
            time.sleep(0.1)
        raise ArvexError("The API server is still finishing active requests. Check arvex server status shortly.")


def server_command(args):
    if args.server_action == "start":
        start_server(host=args.host, port=args.port, demo=args.demo)
    elif args.server_action == "stop":
        stop_server()
    else:
        directory = _directory(Path.cwd())
        if not _running(directory):
            print("This project's API server is not running.")
        else:
            state = read_json(directory / "server.json")
            try:
                if _request(state, _token(directory)).get("instance") != state["instance"]:
                    raise ArvexError("The server instance changed.")
            except (URLError, OSError, ValueError):
                raise ArvexError("The API server is starting or stopping. Check its server.log.") from None
            print("Arvex server is running.")
            _print_addresses(state)
            print(f"API token file: {directory / 'token'}")
            print(f"Client API token file: {directory / 'client-token'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Internal Arvex API server worker.")
    parser.add_argument("--project", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    project = project_directory(args.project).resolve()
    directory = _directory(project)
    with FileLock(directory / "run.lock", timeout=0, mode=0o600):
        state_path = directory / "server.json"
        def shutdown():
            server.should_exit = True

        app = create_app(project, _token(directory), args.instance, demo=args.demo, on_shutdown=shutdown,
                         client_token=_token(directory, "client-token"))
        config = uvicorn.Config(app, host=args.host, port=args.port, timeout_keep_alive=15)
        server = uvicorn.Server(config)
        with config.bind_socket() as listener:
            write_json(state_path, {"project": str(project), "host": args.host, "port": listener.getsockname()[1],
                                    "instance": args.instance, "pid": os.getpid(), "demo": args.demo})
            try:
                server.run(sockets=[listener])
            finally:
                state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

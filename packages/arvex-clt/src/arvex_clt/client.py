"""HTTP-only access to remote agents, with tools executed in a local directory."""

from contextlib import suppress
from base64 import urlsafe_b64encode
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Event, Lock, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from .errors import ArvexError, ClientError
from .tools import LocalTools
from .tools.file_manager import FILE_OPERATIONS
from .tools.project_files import ProjectFiles


_PRESENCE_PATH = "/v1/client/presence"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _name(name):
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name) is None:
        raise ClientError("Choose a valid agent name from client.agents().")
    return quote(name, safe="")


class Client:
    """Use a server's agents. No agent creation, editing, or server tool execution API is exposed."""

    def __init__(self, server, token, directory=None, *, file_access="write", terminal_access=True,
                 protected_directory=None, confirm_tool_access=None, approval_mode="ask", sandbox=None):
        if not isinstance(server, str):
            raise ClientError("Provide an http:// or https:// server address.")
        parsed = urlsplit(server)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ClientError("Provide an http:// or https:// server address without credentials or a query.")
        if not isinstance(token, str) or not token.strip() or any(char in token for char in "\r\n"):
            raise ClientError("Provide a client API token.")
        if not isinstance(terminal_access, bool):
            raise ClientError("terminal_access must be a boolean.")
        self.server = server.rstrip("/")
        self.token = token.strip()
        self.directory = (Path.cwd() if directory is None else Path(directory).expanduser()).resolve(strict=True)
        if not self.directory.is_dir():
            raise ClientError("Initialize the client in an existing directory.")
        self.file_access = file_access
        self.terminal_access = terminal_access
        self.tools = LocalTools(self.directory, file_access=file_access, terminal_access=terminal_access,
                                protected_directory=protected_directory, confirm=confirm_tool_access,
                                approval_mode=approval_mode, sandbox=sandbox)
        self.approval_mode = approval_mode
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self._presence_id = uuid4().hex
        directory_bytes = str(self.directory).encode("utf-8", errors="replace")
        self._presence_directory = urlsafe_b64encode(directory_bytes).decode("ascii") if len(directory_bytes) <= 4096 else ""
        self._presence_stop = Event()
        self._presence_lock = Lock()
        self._presence_thread = None

    @classmethod
    def from_directory(cls, directory=None, *, confirm_tool_access=None):
        root = (Path.cwd() if directory is None else Path(directory).expanduser()).resolve(strict=True)
        path = root / ".arvexclient" / "config.json"
        if path.parent.is_symlink() or path.is_symlink():
            raise ClientError("Client configuration cannot be a symbolic link.")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ClientError("Run arvex-clt init SERVER in this directory first.") from None
        except (ValueError, UnicodeError):
            raise ClientError(f"Invalid client configuration in {path}.") from None
        if not isinstance(data, dict):
            raise ClientError(f"Invalid client configuration in {path}.")
        return cls(data.get("server"), data.get("token"), root,
                   file_access=data.get("file_access", "write"), terminal_access=data.get("terminal_access", True),
                   approval_mode=data.get("approval_mode", "ask"), confirm_tool_access=confirm_tool_access)

    def _request(self, path, body=None, *, retry=False, method=None, timeout=300):
        encoded = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                   "X-Arvex-Client": self._presence_id}
        if path.startswith("/v1/client/"):
            if self._presence_directory:
                headers["X-Arvex-Client-Directory"] = self._presence_directory
            if self.tools.files.access != "none":
                headers["X-Arvex-Client-Browse"] = "1"
        for attempt in range(3 if retry else 1):
            request = Request(self.server + path, data=encoded, method=method, headers=headers)
            try:
                with self.opener.open(request, timeout=timeout) as response:
                    raw = response.read(2_000_001)
                    response_headers = getattr(response, "headers", {})
                    presence = response_headers.get("X-Arvex-Client-Presence") == "1"
                    can_browse = ("X-Arvex-Client-Browse" in headers
                                  and response_headers.get("X-Arvex-Client-Browse") == "1")
                if len(raw) > 2_000_000:
                    raise ClientError("The server response exceeded the client size limit.")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ClientError("The server returned an invalid response.")
                if presence and not path.startswith(_PRESENCE_PATH):
                    self._start_presence(can_browse)
                return result
            except HTTPError as error:
                with error:
                    try:
                        detail = json.loads(error.read(64_000)).get("error", "Request rejected")
                    except (ValueError, AttributeError):
                        detail = "Request rejected"
                raise ClientError(f"Server HTTP {error.code}: {str(detail)[:1000]}") from None
            except (URLError, OSError):
                if retry and attempt < 2:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise ClientError("Could not reach the Arvex server.") from None
            except (ValueError, UnicodeError):
                raise ClientError("The server returned invalid JSON.") from None

    def agents(self):
        """List available agent names without accessing their configuration."""
        return self._request("/v1/client/agents")["agents"]

    def history(self, agent):
        return self._request(f"/v1/client/agents/{_name(agent)}/history")["messages"]

    def work(self, agent):
        """Read the selected agent's plan and delegated-task progress with a client token."""
        return self._request(f"/v1/client/agents/{_name(agent)}/work")

    def clear_history(self, agent):
        """Clear the agent's shared transcript while retaining its saved memory."""
        return self._request(f"/v1/client/agents/{_name(agent)}/history", method="DELETE")

    def agent_tools(self, agent):
        """Obtain portable tool definitions; execute only supported local implementations."""
        manifest = self._request(f"/v1/client/agents/{_name(agent)}/tools?file_tools=precise")
        if (manifest.get("protocol_version") != 1 or manifest.get("execution") != "client"
                or manifest.get("file_access") not in ("none", "read", "write")
                or not isinstance(manifest.get("terminal_access"), bool)
                or type(manifest.get("internet_access", False)) is not bool
                or manifest.get("approval_mode") not in ("ask", "always")
                or not isinstance(manifest.get("tools"), list)):
            raise ClientError("The server returned an incompatible client tool manifest.")
        known = {"filesystem": set(FILE_OPERATIONS), "terminal": {"execute"}}
        names = set()
        for tool in manifest["tools"]:
            if (not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or tool.get("name") not in known
                    or tool.get("name") in names or tool.get("executor") != "builtin" or tool.get("version") != 1
                    or not isinstance(tool.get("operations"), list)
                    or any(not isinstance(op, str) or op not in known[tool["name"]] for op in tool["operations"])):
                raise ClientError("The agent requires unsupported tools. Update arvex-clt to a compatible version.")
            names.add(tool["name"])
        return manifest

    def chat(self, agent, message, *, message_id=None):
        """Chat and fulfill the agent's tool requests directly on this machine."""
        try:
            return self._chat(agent, message, message_id=message_id)
        finally:
            self.tools.checkpoint()

    def _chat(self, agent, message, *, message_id=None):
        if not isinstance(message, str) or not message.strip() or len(message) > 12_000:
            raise ClientError("Enter a message of 1–12,000 characters.")
        name = _name(agent)
        manifest = self.agent_tools(agent)
        levels = ("none", "read", "write")
        access = levels[min(levels.index(self.file_access), levels.index(manifest["file_access"]))]
        operations = {op for tool in manifest["tools"] for op in tool["operations"]}
        request = {
            "message": message, "message_id": message_id or uuid4().hex,
            "file_access": access, "terminal_access": self.terminal_access and manifest["terminal_access"],
        }
        if manifest.get("file_tools") == "precise":
            request["file_operations"] = list(FILE_OPERATIONS)
        response = self._request(f"/v1/client/agents/{name}/chat", request, retry=True)
        results = {}
        turn_id = response.get("turn_id")
        if not isinstance(turn_id, str) or re.fullmatch(r"[a-f0-9]{32}", turn_id) is None:
            raise ClientError("The server returned an invalid turn ID.")
        for _ in range(160):
            if response.get("status") == "final" and isinstance(response.get("answer"), str):
                return response["answer"]
            call = response.get("tool_call")
            if (response.get("status") != "tool" or not isinstance(call, dict)
                    or any(not isinstance(call.get(key), str) for key in ("id", "operation", "path", "content"))
                    or re.fullmatch(r"[a-f0-9]{32}", call["id"]) is None
                    or call["operation"] not in operations
                    or call.get("approval_mode", "ask") not in ("ask", "always")
                    or type(call.get("internet_access", False)) is not bool
                    or len(call["path"]) > 4096 or len(call["content"]) > 12_000):
                raise ClientError("The server returned an invalid tool request.")
            scope = call.get("scope")
            signature = (call["operation"], call["path"], call["content"], call.get("approval_mode", "ask"),
                         json.dumps(scope, sort_keys=True), call.get("internet_access", False))
            if call["id"] in results:
                previous, result = results[call["id"]]
                if previous != signature:
                    raise ClientError("The server changed a previously executed tool request.")
            else:
                try:
                    mode = "ask" if manifest["approval_mode"] == "ask" else signature[3]
                    local_policy = (self.file_access, self.terminal_access, self.tools.files.access,
                                    self.tools.terminal_access, self.tools.approval_mode, self.tools.sandbox_policy())
                    def revalidate():
                        current = self.agent_tools(agent)
                        keys = ("file_access", "terminal_access", "approval_mode", "internet_access", "tools")
                        if (any(current.get(key) != manifest.get(key) for key in keys)
                                or local_policy != (self.file_access, self.terminal_access, self.tools.files.access,
                                                    self.tools.terminal_access, self.tools.approval_mode, self.tools.sandbox_policy())):
                            raise ClientError("Tool permissions changed while the operation was pending.")
                    result = {"call_id": call["id"], "result": self.tools.execute(
                        *signature[:3], approval_mode=mode, scope=scope,
                        internet_access=manifest.get("internet_access", False) and signature[5], check=revalidate)}
                except (ArvexError, OSError, UnicodeError) as error:
                    result = {"call_id": call["id"], "error": str(error)[:12_000]}
                results[call["id"]] = (signature, result)
            response = self._request(f"/v1/client/agents/{name}/turns/{turn_id}/results", result, retry=True)
            if response.get("turn_id") != turn_id:
                raise ClientError("The server changed the active turn ID.")
        raise ClientError("The server exceeded the client tool request limit.")

    def _start_presence(self, can_browse):
        with self._presence_lock:
            if self._presence_stop.is_set() or self._presence_thread is not None and self._presence_thread.is_alive():
                return
            self._presence_thread = Thread(target=self._heartbeat, args=(can_browse,),
                                           name="arvex-client-presence", daemon=True)
            self._presence_thread.start()

    def _heartbeat(self, can_browse):
        failures = 0
        delay = 0 if can_browse else 15
        while not self._presence_stop.wait(delay):
            delay = 2 if can_browse else 15
            try:
                response = self._request(_PRESENCE_PATH, timeout=3)
                if can_browse and self._reply_directory(response.get("directory_request")):
                    delay = 0
                failures = 0
            except ClientError:
                failures += 1
                if failures >= 3:
                    return

    def _reply_directory(self, request):
        if not isinstance(request, dict):
            return False
        request_id = request.get("id")
        if not isinstance(request_id, str) or re.fullmatch(r"[a-f0-9]{32}", request_id) is None:
            return False
        reply = {"request_id": request_id}
        try:
            try:
                root = self.directory.resolve(strict=True)
            except (OSError, RuntimeError):
                raise ArvexError("The client project directory is unavailable.") from None
            if root != self.directory:
                raise ArvexError("The client project directory has moved.")
            policy = self.tools.sandbox_policy()
            if self.tools.files.access == "none" or (policy.enabled and policy.file_access == "none"):
                raise ArvexError("File access is disabled on this client.")
            visible = None
            config_dir = self.tools.files.config_dir
            if policy.enabled:
                from .sandbox.permissions import PermissionManager
                visible = PermissionManager(self.directory, policy, config_dir=config_dir).traverse
            files = ProjectFiles(self.directory, config_dir=config_dir, visible=visible)
            if files.project != self.directory:
                raise ArvexError("The client project directory has moved.")
            page = files.list_directory(request.get("path"), request.get("after", ""))
            reply.update(entries=page["entries"], truncated=page["truncated"])
        except (ArvexError, OSError, UnicodeError) as error:
            reply["error"] = str(error)[:1024] or "The client could not list this folder."
        if self._presence_stop.is_set():
            return False
        self._request(_PRESENCE_PATH + "/files", reply, timeout=3)
        return True

    def close(self):
        with self._presence_lock:
            heartbeat = None if self._presence_stop.is_set() else self._presence_thread
            self._presence_stop.set()
        if heartbeat is not None:
            heartbeat.join(timeout=3.5)
            with suppress(ClientError):
                self._request(_PRESENCE_PATH, method="DELETE", timeout=3)
        self.tools.close()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        self.close()


def initialize(server, token, directory=None, *, file_access="write", terminal_access=True,
               approval_mode="ask", confirm_tool_access=None):
    """Check the connection and record credentials and tool permissions in exactly this directory."""
    client = Client(server, token, directory, file_access=file_access, terminal_access=terminal_access,
                    approval_mode=approval_mode, confirm_tool_access=confirm_tool_access)
    client.agents()
    config = client.directory / ".arvexclient"
    if config.is_symlink():
        raise ClientError("The client configuration directory cannot be a symbolic link.")
    config.mkdir(mode=0o700, exist_ok=True)
    data = {"server": client.server, "token": client.token, "file_access": file_access,
            "terminal_access": terminal_access, "approval_mode": approval_mode}
    with NamedTemporaryFile(dir=config, mode="w", encoding="utf-8", delete=False) as stream:
        path = Path(stream.name)
        try:
            json.dump(data, stream, indent=2)
            stream.close()
            path.replace(config / "config.json")
        finally:
            path.unlink(missing_ok=True)
    return client

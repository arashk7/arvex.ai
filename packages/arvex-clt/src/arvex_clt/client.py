"""HTTP-only access to remote agents, with tools executed in a local directory."""

import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from .errors import ArvexError, ClientError
from .tools import LocalTools


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _name(name):
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name) is None:
        raise ClientError("Choose a valid agent name from client.agents().")
    return quote(name, safe="")


class Client:
    """Use a server's agents. No agent creation, editing, or server tool execution API is exposed."""

    def __init__(self, server, token, directory=None, *, file_access="read", terminal_access=False,
                 protected_directory=None):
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
                                protected_directory=protected_directory)
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    @classmethod
    def from_directory(cls, directory=None):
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
                   file_access=data.get("file_access", "read"), terminal_access=data.get("terminal_access", False))

    def _request(self, path, body=None, *, retry=False):
        encoded = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        for attempt in range(3 if retry else 1):
            request = Request(self.server + path, data=encoded,
                              headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
            try:
                with self.opener.open(request, timeout=300) as response:
                    raw = response.read(2_000_001)
                if len(raw) > 2_000_000:
                    raise ClientError("The server response exceeded the client size limit.")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ClientError("The server returned an invalid response.")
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

    def chat(self, agent, message, *, message_id=None):
        """Chat and fulfill the agent's tool requests directly on this machine."""
        if not isinstance(message, str) or not message.strip() or len(message) > 12_000:
            raise ClientError("Enter a message of 1–12,000 characters.")
        name = _name(agent)
        response = self._request(f"/v1/client/agents/{name}/chat", {
            "message": message, "message_id": message_id or uuid4().hex,
            "file_access": self.file_access, "terminal_access": self.terminal_access,
        }, retry=True)
        results = {}
        turn_id = response.get("turn_id")
        if not isinstance(turn_id, str) or re.fullmatch(r"[a-f0-9]{32}", turn_id) is None:
            raise ClientError("The server returned an invalid turn ID.")
        for _ in range(12):
            if response.get("status") == "final" and isinstance(response.get("answer"), str):
                return response["answer"]
            call = response.get("tool_call")
            if (response.get("status") != "tool" or not isinstance(call, dict)
                    or any(not isinstance(call.get(key), str) for key in ("id", "operation", "path", "content"))
                    or call["operation"] not in ("list", "read", "create", "execute")
                    or len(call["path"]) > 4096 or len(call["content"]) > 12_000):
                raise ClientError("The server returned an invalid tool request.")
            signature = (call["operation"], call["path"], call["content"])
            if call["id"] in results:
                previous, result = results[call["id"]]
                if previous != signature:
                    raise ClientError("The server changed a previously executed tool request.")
            else:
                try:
                    result = {"call_id": call["id"], "result": self.tools.execute(*signature)}
                except (ArvexError, OSError, UnicodeError) as error:
                    result = {"call_id": call["id"], "error": str(error)[:12_000]}
                results[call["id"]] = (signature, result)
            response = self._request(f"/v1/client/agents/{name}/turns/{turn_id}/results", result, retry=True)
            if response.get("turn_id") != turn_id:
                raise ClientError("The server changed the active turn ID.")
        raise ClientError("The server exceeded the client tool request limit.")


def initialize(server, token, directory=None, *, file_access="read", terminal_access=False):
    """Check the connection and record credentials and tool permissions in exactly this directory."""
    client = Client(server, token, directory, file_access=file_access, terminal_access=terminal_access)
    client.agents()
    config = client.directory / ".arvexclient"
    if config.is_symlink():
        raise ClientError("The client configuration directory cannot be a symbolic link.")
    config.mkdir(mode=0o700, exist_ok=True)
    data = {"server": client.server, "token": client.token, "file_access": file_access,
            "terminal_access": terminal_access}
    with NamedTemporaryFile(dir=config, mode="w", encoding="utf-8", delete=False) as stream:
        path = Path(stream.name)
        try:
            json.dump(data, stream, indent=2)
            stream.close()
            path.replace(config / "config.json")
        finally:
            path.unlink(missing_ok=True)
    return client

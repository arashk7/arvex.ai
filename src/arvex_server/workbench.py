"""Remote client presence and directory requests for the workbench."""

import asyncio
from base64 import b64decode
from threading import Lock
import time
from uuid import uuid4

from .execution import _empty_token_usage, _add_token_usage
from .settings import ArvexError


def reported_client_directory(header):
    """Decode bounded display metadata from the client without opening the path."""
    if not header or len(header) > 5464:
        return None
    try:
        raw = b64decode(header, altchars=b"-_", validate=True)
        path = raw.decode("utf-8")
    except ValueError:
        return None
    return path if len(raw) <= 4096 and path.isprintable() and path.strip() else None


class ClientConnection:
    def __init__(self, number):
        self.number = number
        self.lock = Lock()
        self.last_seen = time.monotonic()
        self.active = set()
        self.usage = _empty_token_usage()
        self.directory = None
        self.can_browse = False
        # Directory requests are accessed by async HTTP routes on the server's event loop.
        self.directory_requests = {}

    def touch(self, directory=None, can_browse=False):
        with self.lock:
            self.last_seen = time.monotonic()
            if directory is not None:
                self.directory = directory
            self.can_browse = self.can_browse or can_browse

    def start(self, turn_id):
        with self.lock:
            self.active.add(turn_id)

    def finish(self, turn_id):
        with self.lock:
            self.active.discard(turn_id)

    def record_usage(self, usage):
        with self.lock:
            _add_token_usage(self.usage, usage)

    def snapshot(self, now):
        with self.lock:
            if not self.active and now - self.last_seen > 45:
                return None
            return {"id": self.number, "name": f"Client {self.number}", "status": "running" if self.active else "connected",
                    "usage": dict(self.usage), "directory": self.directory, "can_browse": self.can_browse}

    async def list_directory(self, path, after):
        if len(self.directory_requests) >= 8:
            raise ArvexError("Too many client folders are loading. Try again shortly.")
        request_id = uuid4().hex
        result = asyncio.get_running_loop().create_future()
        self.directory_requests[request_id] = ({"id": request_id, "path": path, "after": after}, result)
        try:
            reply = await asyncio.wait_for(result, timeout=10)
        except TimeoutError:
            raise ArvexError("The client did not respond to the directory request.") from None
        finally:
            self.directory_requests.pop(request_id, None)
        if "error" in reply:
            raise ArvexError(reply["error"])
        return reply

    def next_directory(self):
        return next((request for request, result in self.directory_requests.values() if not result.done()), None)

    def submit_directory(self, request_id, reply):
        pending = self.directory_requests.get(request_id)
        if pending and not pending[1].done():
            pending[1].set_result(reply)

    def cancel_directories(self):
        for request_id in self.directory_requests:
            self.submit_directory(request_id, {"error": "The client disconnected."})


class ClientConnections:
    def __init__(self):
        self.connections = {}
        self.lock = Lock()
        self.number = 0

    def _prune(self):
        now = time.monotonic()
        states = []
        for key, connection in list(self.connections.items()):
            state = connection.snapshot(now)
            if state is None:
                del self.connections[key]
            else:
                states.append(state)
        return states

    def touch(self, key, directory=None, can_browse=False):
        with self.lock:
            self._prune()
            connection = self.connections.get(key)
            if connection is None and len(self.connections) < 128:
                self.number += 1
                connection = self.connections[key] = ClientConnection(self.number)
            if connection is not None:
                connection.touch(directory, can_browse)
            return connection

    def get(self, number):
        with self.lock:
            self._prune()
            return next((client for client in self.connections.values() if client.number == number), None)

    def disconnect(self, key):
        with self.lock:
            return self.connections.pop(key, None)

    def snapshot(self):
        with self.lock:
            return self._prune()

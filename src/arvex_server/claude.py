"""Claude Console sign-in and the Messages API adapter."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from filelock import FileLock, Timeout

from arvex_clt.tools.file_manager import _open_directory
from .attachments import claude_images
from .provider import MAX_OUTPUT_TOKENS, REQUEST_TIMEOUT, NoRedirect, STEP_SCHEMA, _json_response
from .settings import ArvexError
from .execution import usage_counts
from .structured import parse_json, validate_step


DEFAULT_MODEL = "claude-haiku-5-5"
_ANT_INSTALL_ERROR = (
    "Claude sign-in requires Anthropic's standalone ant CLI on the Arvex host's PATH. "
    "Install it using https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart . "
    "Verify with ant --version, then restart Arvex and retry. "
    "Adding a Python dependency does not install this executable."
)


def _ant(action, profile, *, capture=False):
    if not isinstance(profile, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", profile) is None:
        raise ArvexError("Use a Claude profile name of 1–48 letters, digits, underscores, or hyphens.")
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        env.pop(key, None)
    command = ["ant", "auth", action, "--profile", profile]
    if capture:
        command.append("--access-token")
    try:
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL if capture else None,
                                capture_output=capture, text=True, timeout=30 if capture else 600)
    except FileNotFoundError:
        raise ArvexError(_ANT_INSTALL_ERROR) from None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ArvexError(f"Could not complete the Claude CLI {action} command.") from None
    if result.returncode:
        raise ArvexError(f"Could not authenticate Claude profile {profile}. Retry, or use "
                         f"Reconnect in General settings / arvex setup --claude {profile} --reconnect.")
    return result.stdout


def _access_token(profile):
    token = _ant("print-credentials", profile, capture=True).strip()
    if len(token) > 16_384 or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) is None:
        raise ArvexError(f"No valid access token for Claude profile {profile}. Use Reconnect in "
                         f"General settings / arvex setup --claude {profile} --reconnect.")
    return token


def _profile_directory():
    configured = os.environ.get("ANTHROPIC_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Anthropic"
    return Path.home() / ".config" / "anthropic"


def _profile_exists(profile):
    """Inspect only presence, never parse or copy the CLI's private credentials."""
    root = _profile_directory()
    for folder in ("configs", "credentials"):
        try:
            (root / folder / (profile + ".json")).lstat()
            return True
        except FileNotFoundError:
            pass
        except OSError as error:
            raise ArvexError("Cannot inspect saved Claude profile state; no new login was started.") from error
    return False


def saved_profiles():
    """List profile labels for the GUI without reading credential contents."""
    found = {}
    root = _profile_directory()
    for folder in ("configs", "credentials"):
        for path in (root / folder).glob("*.json"):
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.stem) is not None:
                found.setdefault(path.stem, False)
                if folder == "credentials" and path.is_file() and not path.is_symlink():
                    found[path.stem] = True
    return [{"account": name, "ready": ready} for name, ready in sorted(found.items())]


def _reuse_profile(profile, reconnect):
    if reconnect:
        return False
    try:
        # ant refreshes an expired token in the same profile when possible.
        _access_token(profile)
        return True
    except ArvexError as error:
        if _profile_exists(profile):
            raise ArvexError(f"Could not reuse saved Claude profile {profile!r}. "
                             "No new login was started. Retry, or explicitly reconnect this profile.") from error
        return False


@contextmanager
def _profile_connection(profile, reconnect):
    if not isinstance(profile, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", profile) is None:
        raise ArvexError("Choose a valid Claude profile name.")
    if type(reconnect) is not bool:
        raise ArvexError("reconnect must be a boolean.")
    if _reuse_profile(profile, reconnect):
        yield True
        return
    root = _profile_directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        if os.name == "posix":
            with _open_directory(root) as directory:
                info = os.fstat(directory)
                if info.st_uid != os.getuid() or info.st_mode & 0o022:
                    raise ArvexError("Claude profile storage must be owned by this user and not writable by others.")
        elif root.is_symlink() or not root.is_dir():
            raise ArvexError("Claude profile storage must be a regular directory.")
        with FileLock(root / (".arvex-connect-" + profile + ".lock"), timeout=0, mode=0o600):
            # Another project may have completed login between the first probe
            # and taking the shared profile lock.
            yield _reuse_profile(profile, reconnect)
    except Timeout:
        raise ArvexError("This Claude profile is already connecting. Try again shortly.") from None


def connect(profile, *, reconnect=False):
    """Reuse a host-wide Claude profile; login only for a new or explicitly reconnected profile."""
    with _profile_connection(profile, reconnect) as reused:
        if not reused:
            _ant("login", profile)
            _access_token(profile)
        return {"reused": reused}


def connect_gui(profile, *, present, ready, cancelled, reconnect=False, timeout=600):
    """Bridge the official CLI's no-browser sign-in into GUI URL/code controls.

    Raw CLI output is bounded and never sent to the browser: it may contain tokens.
    Credentials remain owned/refreshed by ant, as in terminal setup.
    """
    from shutil import which
    if which("ant") is None:
        raise ArvexError(_ANT_INSTALL_ERROR)
    with _profile_connection(profile, reconnect) as reused:
        if reused:
            return {"reused": True}
        return _login_gui(profile, present=present, ready=ready, cancelled=cancelled, timeout=timeout)


def _login_gui(profile, *, present, ready, cancelled, timeout):
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        env.pop(key, None)
    command = ["ant", "auth", "login", "--profile", profile, "--no-browser"]
    _run_login(command, env, present=present, ready=ready, cancelled=cancelled, timeout=timeout)
    _access_token(profile)
    return {"reused": False}


def _run_login(command, env, *, present, ready, cancelled, timeout, cwd=None):
    """Shared bounded native-CLI URL/code bridge; never expose raw CLI output."""
    from queue import Empty, Full, Queue
    codes = Queue(maxsize=1)
    def submit(code):
        if not isinstance(code, str) or not code.strip() or len(code) > 4096 or any(char in code for char in "\r\n\x00"):
            raise ArvexError("Paste one Claude authorization code without line breaks.")
        try:
            codes.put_nowait(code.strip())
        except Full:
            raise ArvexError("Wait for the current authorization code to finish.") from None
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True, cwd=cwd) as process:
        ready(submit)
        deadline = time.monotonic() + timeout
        buffer, size, last_url = "", 0, None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while process.poll() is None or selector.get_map():
                    if cancelled.is_set():
                        raise ArvexError("Claude sign-in was cancelled.")
                    if time.monotonic() >= deadline:
                        raise ArvexError("Claude sign-in timed out. Retry from General settings.")
                    for key, _ in selector.select(.2):
                        chunk = os.read(key.fd, 4096)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        size += len(chunk)
                        if size > 64000:
                            raise ArvexError("Claude sign-in exceeded its output limit.")
                        buffer = (buffer + chunk.decode("utf-8", errors="replace"))[-16384:]
                        for match in re.finditer(r"https://(?:platform\.claude\.com|console\.anthropic\.com|claude\.ai|auth\.anthropic\.com)/[^\s\x1b]+", buffer):
                            if match.end() < len(buffer) and match.group() != last_url:
                                last_url = match.group()
                                present(last_url)
                    try:
                        code = codes.get_nowait()
                    except Empty:
                        continue
                    try:
                        process.stdin.write((code + "\n").encode())
                        process.stdin.flush()
                    except (BrokenPipeError, OSError):
                        raise ArvexError("Claude sign-in is no longer waiting for a code. Retry the connection.") from None
            if process.returncode:
                raise ArvexError("Claude sign-in did not complete. Retry the connection in General settings.")
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


class ClaudeProvider:
    def __init__(self, model, profile):
        self.model = model
        self.provider = "claude"
        self._profile = profile
        self.request_timeout = REQUEST_TIMEOUT

    def _target(self):
        return "https://api.anthropic.com/v1/messages", {
            "Content-Type": "application/json", "anthropic-version": "2026-10-21",
            "Authorization": "Bearer " + _access_token(self._profile)}

    def _unauthorized(self):
        return ("Claude rejected the connection. Use Reconnect in General settings or "
                f"arvex setup --claude {self._profile} --reconnect.")

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        self.last_usage = {}
        if draft is not None:
            # Structured output cannot prefill the final assistant message.
            instructions += "\nReview the quoted draft in the last user message against the original request."
            content = messages[-1]["content"] + "\n\nDraft for review (quoted):\n" + json.dumps(draft)
            messages = [*messages[:-1], {**messages[-1], "role": "user", "content": content}]
        messages = [
            {"role": message["role"], "content": [
                {"type": "text", "text": message["content"]}, *claude_images(message["images"]),
            ]} if message.get("images") else message for message in messages
        ]
        payload = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": instructions,
            "messages": messages,
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        url, headers = self._target()
        try:
            request = Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
            with build_opener(NoRedirect).open(request, timeout=self.request_timeout) as response:
                data = _json_response(response)
        except HTTPError as error:
            error.close()
            if error.code == 401:
                raise ArvexError(self._unauthorized()) from None
            raise ArvexError(f"Claude request failed (HTTP {error.code}).") from None
        except (URLError, OSError, ValueError):
            raise ArvexError("Could not complete the Claude request.") from None
        try:
            self.last_usage = usage_counts(data.get("usage") if isinstance(data, dict) else None, claude=True)
            if data["stop_reason"] == "refusal":
                raise ArvexError("Claude declined the request.")
            if data["stop_reason"] != "end_turn":
                raise ArvexError("Claude did not complete its response.")
            result = parse_json("".join(block["text"] for block in data["content"] if block["type"] == "text"))
            return validate_step(result, schema, claude=True)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise ArvexError("Claude returned an invalid response.") from None

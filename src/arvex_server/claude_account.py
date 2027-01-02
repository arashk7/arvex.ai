"""Claude plan access through the official Claude Code runtime, with no native tools."""

from contextlib import contextmanager
from importlib.metadata import distribution, PackageNotFoundError
import json
import os
from pathlib import Path
import re
import subprocess
from shutil import which
from tempfile import TemporaryDirectory, TemporaryFile

from filelock import FileLock, Timeout

from arvex_clt.tools.file_manager import _open_directory
from arvex_clt.tools.terminal import run_process
from .attachments import claude_images
from .execution import usage_counts
from .provider import STEP_SCHEMA
from .settings import ArvexError
from .structured import parse_json, validate_step


DEFAULT_MODEL = "sonnet"
MODEL_ALIASES = ("haiku", "sonnet", "opus")
_ENV_KEYS = frozenset(("PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME",
                       "XDG_DATA_HOME", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
                       "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"))


def cli_path():
    try:
        sdk = distribution("claude-agent-sdk")
    except PackageNotFoundError:
        sdk = None
    if sdk:
        path = Path(sdk.locate_file("claude_agent_sdk/_bundled/" + ("claude.exe" if os.name == "nt" else "claude")))
        if path.is_file() and not path.is_symlink():
            return str(path)
    if installed := which("claude"):
        if Path(installed).suffix.lower() not in (".bat", ".cmd"):
            return installed
    if bundled := _editor_cli():
        return bundled
    raise ArvexError("Install Claude account support with uv sync --extra claude-account "
                     "or pip install 'arvex[claude-account]', then restart Arvex. "
                     "An existing native Claude Code installation on PATH also works; ant is only for Claude Console.")


def _editor_cli():
    """The Claude Code extension of VS Code and its variants brings its own program, but not on PATH."""
    name = "claude.exe" if os.name == "nt" else "claude"
    found = []
    for editor in (".vscode", ".vscode-insiders", ".vscode-server", ".cursor", ".windsurf", ".vscode-oss"):
        for path in (Path.home() / editor / "extensions").glob("anthropic.claude-code-*/resources/native-binary/" + name):
            version = re.match(r"anthropic\.claude-code-(\d+)\.(\d+)\.(\d+)", path.parents[2].name)
            if version and path.is_file() and not path.is_symlink() and os.access(path, os.X_OK):
                found.append((tuple(map(int, version.groups())), str(path)))
    return max(found)[1] if found else None


def account_directory(account="default"):
    if not isinstance(account, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", account) is None:
        raise ArvexError("Choose a valid Claude account label.")
    # Reuse the native host login by default; named accounts are shared across projects.
    if account == "default":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))).expanduser().resolve()
    root = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return root.expanduser().resolve() / "arvex" / "claude-accounts" / account


def environment(account="default"):
    env = {key: value for key, value in os.environ.items() if key in _ENV_KEYS}
    env.update(CLAUDE_CONFIG_DIR=str(account_directory(account)), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
               CLAUDE_CODE_SKIP_PROMPT_HISTORY="1")
    return env


def _json_command(arguments, account="default", *, stdin=None, cwd=None, timeout=30, stream=False):
    try:
        reply = run_process([cli_path(), *arguments], env=environment(account), cwd=cwd, stdin=stdin,
                            timeout=timeout, output_limit=1_000_000)
    except (OSError, ValueError):
        raise ArvexError("Could not start the official Claude Code runtime. Reinstall Claude account support.") from None
    if reply["timed_out"] or reply["truncated"]:
        raise ArvexError("Claude Code exceeded its response size or execution-time limit.")
    try:
        if stream:
            data = next((event for event in (parse_json(line) for line in reversed(reply["output"].splitlines())
                                             if line.lstrip().startswith("{")) if event.get("type") == "result"), None)
        else:
            # Warnings share this stream, so start at the line that opens the JSON object.
            output = reply["output"]
            start = re.search(r"^\s*\{", output, re.MULTILINE)
            data = json.JSONDecoder().raw_decode(output[start.start():].lstrip())[0] if start else parse_json(output)
    except (ValueError, RecursionError):
        raise ArvexError("Claude Code returned an invalid response. Check its installation or reconnect in General settings.") from None
    if not isinstance(data, dict):
        raise ArvexError("Claude Code returned an invalid response.")
    return reply["exit_code"], data


def account_status(account="default"):
    with TemporaryDirectory(prefix="arvex-claude-status-") as temporary:
        code, data = _json_command(["auth", "status"], account, cwd=temporary)
    if code in (0, 1) and data.get("loggedIn") is False:
        return {"ready": False}
    if code != 0:
        raise ArvexError("Could not inspect the saved Claude account. No new login was started; use Reconnect explicitly.")
    if data.get("loggedIn") is not True or data.get("authMethod") != "claude.ai":
        raise ArvexError("This Claude Code login is not a Claude account login. Choose Claude Console for API billing, "
                         "or explicitly reconnect Claude account with your Claude plan.")
    if data.get("apiProvider", "firstParty") != "firstParty":
        raise ArvexError("Claude account requires first-party Claude plan authentication.")
    return {"ready": True}


@contextmanager
def _login_lock(account):
    root = account_directory(account)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        with _open_directory(root) as directory:
            info = os.fstat(directory)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ArvexError("Claude account storage must be owned by this user and not writable by others.")
    elif root.is_symlink() or not root.is_dir():
        raise ArvexError("Claude account storage must be a regular directory.")
    try:
        with FileLock(root / ".arvex-login.lock", timeout=0, mode=0o600):
            yield
    except Timeout:
        raise ArvexError("This Claude account is already connecting. Try again shortly.") from None


def connect_gui(account="default", *, present, ready, cancelled, reconnect=False, timeout=600):
    from .claude import _run_login
    cli = cli_path()
    with _login_lock(account):
        if not reconnect and account_status(account)["ready"]:
            return {"reused": True}
        if not reconnect and (account_directory(account) / ".credentials.json").exists():
            raise ArvexError("Saved Claude credentials could not be reused. No new login was started; use Reconnect explicitly.")
        with TemporaryDirectory(prefix="arvex-claude-login-") as temporary:
            _run_login([cli, "auth", "login", "--claudeai"], environment(account), present=present, ready=ready,
                       cancelled=cancelled, timeout=timeout, cwd=temporary)
        if cancelled.is_set():
            raise ArvexError("Claude account sign-in was cancelled.")
        if not account_status(account)["ready"]:
            raise ArvexError("Claude account sign-in did not complete.")
    return {"reused": False}


def connect(account="default", *, reconnect=False):
    cli = cli_path()
    with _login_lock(account):
        if not reconnect and account_status(account)["ready"]:
            return {"reused": True}
        if not reconnect and (account_directory(account) / ".credentials.json").exists():
            raise ArvexError("Saved Claude credentials could not be reused. No new login was started; use Reconnect explicitly.")
        try:
            with TemporaryDirectory(prefix="arvex-claude-login-") as temporary:
                reply = subprocess.run([cli, "auth", "login", "--claudeai"], env=environment(account), cwd=temporary, timeout=600)
        except (OSError, subprocess.TimeoutExpired):
            raise ArvexError("Could not complete Claude account sign-in.") from None
        if reply.returncode or not account_status(account)["ready"]:
            raise ArvexError("Claude account sign-in did not complete.")
    return {"reused": False}


def saved_accounts():
    # Status is probed on Connect, not while polling settings. No credentials are read here.
    labels = ["default"]
    root = account_directory("named").parent
    if root.is_dir():
        labels.extend(path.name for path in root.iterdir() if path.is_dir() and not path.is_symlink()
                      and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", path.name))
    return [{"account": label, "ready": False} for label in sorted(set(labels))]


class ClaudeAccountProvider:
    def __init__(self, model=DEFAULT_MODEL, account="default"):
        self.model, self.account, self.provider = model, account, "claude_account"
        self.request_timeout = 120

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        self.last_usage = {}
        if not account_status(self.account)["ready"]:
            raise ArvexError("Connect your Claude account in General settings. No Console/API fallback was used.")
        if draft is not None:
            messages = [*messages, {"role": "assistant", "content": draft}]
            instructions += "\nReview the last assistant message as a draft for the current request."
        with TemporaryDirectory(prefix="arvex-claude-model-") as temporary, TemporaryFile() as prompt:
            directory = Path(temporary)
            system = directory / "instructions.txt"
            system.write_text(instructions, encoding="utf-8")
            system.chmod(0o600)
            text = json.dumps({"conversation": [{key: value for key, value in message.items() if key != "images"}
                                                  for message in messages]}, ensure_ascii=True)
            images = [image for message in messages for image in message.get("images", [])]
            flags = ["--output-format", "json"]
            if images:
                flags = ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
                text = json.dumps({"type": "user", "parent_tool_use_id": None,
                                   "message": {"role": "user", "content": [
                                       {"type": "text", "text": text}, *claude_images(images),
                                   ]}}) + "\n"
            prompt.write(text.encode())
            prompt.seek(0)
            code, data = _json_command([
                "-p", *flags, "--model", self.model, "--json-schema", json.dumps(schema),
                "--system-prompt-file", str(system), "--tools", "", "--disallowedTools", "mcp__*",
                "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "",
                "--settings", '{"disableAllHooks":true,"forceLoginMethod":"claudeai","enableAllProjectMcpServers":false}',
                "--disable-slash-commands", "--no-chrome", "--permission-mode", "dontAsk",
                "--no-session-persistence", "--max-turns", "3",
            ], self.account, stdin=prompt, cwd=directory, timeout=self.request_timeout, stream=bool(images))
        self.last_usage = usage_counts(data.get("usage"), claude=True)
        if code != 0 or data.get("is_error") or data.get("subtype") != "success":
            raise ArvexError("Claude account request did not complete. Check your plan's usage or reconnect. "
                             "No API-key or Console fallback was used.")
        result = data.get("structured_output")
        if not isinstance(result, dict):
            raise ArvexError("Claude Code returned no structured output. Update Claude account support and retry.")
        return validate_step(result, schema, claude=True)

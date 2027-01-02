"""Security boundaries run without Docker; opt-in runtime tests require rootless Docker."""

from base64 import b64encode
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

from arvex_clt import Client
from arvex_clt.errors import ArvexError
from arvex_clt.sandbox import SandboxConfig, ToolExecutor, PermissionManager, ToolRouter, load_config
from arvex_clt.sandbox.backend import DockerBackend, keeper_script, worker_script
from arvex_clt.sandbox.manager import cleanup_stale
from arvex_clt.sandbox.review import apply_bundle, read_bundle, saved_bundles, state_directory, write_blob, write_private
from arvex_clt.sandbox.workspace import copy_project, writable_cleanup
from arvex_clt.tools import LocalTools
from arvex_clt.tools.file_manager import FileManager
from arvex_server import create_agent
from arvex_server.configuration import configuration, update_configuration
from arvex_server.delegation import WorkSession
from arvex_server.remote import RemoteTurn
from arvex_server.tools.mcp_client import MCPConnection, ToolConnections, validate_mcp_servers


class FakeBackend:
    """Orchestration fixture only; deliberately never executes commands on the host."""
    def __init__(self, config):
        self.config, self.closed, self.starts = config, False, 0
        self.requests = []

    def start(self, snapshot, directory, writable):
        self.starts += 1
        self.workspace = Path(directory) / "fixture"
        shutil.copytree(snapshot, self.workspace)
        self.workspace.chmod(0o700)
        for root, dirs, names in os.walk(self.workspace):
            for name in dirs:
                (Path(root) / name).chmod(0o700)
            for name in names:
                (Path(root) / name).chmod(0o600)

    def execute(self, request):
        self.requests.append(dict(request))
        if request["operation"] == "snapshot":
            entries = {}
            for path in self.workspace.rglob("*"):
                if path.is_file():
                    data = path.read_bytes()
                    entry = {"sha256": sha256(data).hexdigest(), "size": len(data)}
                    try:
                        entry["content"] = data.decode("utf-8")
                    except UnicodeError:
                        entry["unsupported"] = True
                    entries[path.relative_to(self.workspace).as_posix()] = entry
            return entries
        if request["operation"] == "export":
            return {path: {"data": b64encode((self.workspace / path).read_bytes()).decode()} for path in request["paths"]}
        if request["operation"] == "execute":
            return {"output": "fixture: command was isolated", "exit_code": 0, "timed_out": False, "truncated": False}
        return FileManager(self.workspace, request["file_access"], config_dir=self.workspace / ".arvex",
                           approval_mode="always").execute(request["operation"], request["path"], request["content"])

    def status(self):
        return {"running": not self.closed}

    def terminate(self):
        self.closed = True


class SandboxFixture(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "notes.txt").write_text("original")
        self.config = SandboxConfig.parse({"enabled": True})
        self.approve = Mock(return_value=True)

    def permissions(self, **values):
        return PermissionManager(self.project, replace(self.config, **values), confirm=self.approve)

    def executor(self, **values):
        config = replace(self.config, **values)
        backend = FakeBackend(config)
        result = ToolExecutor(self.project, config, confirm=self.approve, backend=backend)
        self.addCleanup(result.close)
        return result

    def policy(self, *, client=False, **values):
        directory = self.project / (".arvexclient" if client else ".arvex")
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / "sandbox.json"
        path.write_text(json.dumps({"enabled": True, **values}))
        path.chmod(0o600)
        return path


class SandboxTests(SandboxFixture):
    def test_strict_configuration_and_network_defaults(self):
        self.assertFalse(load_config(self.project).enabled)
        self.assertEqual(self.config.network, "none")
        for values in ({"enabled": "true"}, {"cpus": float("nan")}, {"memory_mb": True}, {"timeout": 121},
                       {"network": "host"}, {"image": "--privileged"}, {"mounts": ["/:/host"]},
                       {"include": ["../"]}, {"exclude": "/"}, {"project_mb": 512}, {"pids": 0}):
            with self.subTest(values=values), self.assertRaises(ArvexError):
                SandboxConfig.parse(values)
        with self.assertRaises(ArvexError):
            ToolExecutor(self.project, replace(self.config, enabled=False))

    def test_policy_links_invalid_json_and_writable_files_fail_closed(self):
        path = self.policy()
        path.write_text("{")
        with self.assertRaises(ArvexError):
            load_config(self.project)
        path.unlink()
        path.symlink_to(self.project / "notes.txt")
        with self.assertRaises(ArvexError):
            load_config(self.project)
        path.unlink()
        path.write_text('{"enabled":true}')
        path.chmod(0o666)
        with self.assertRaises(ArvexError):
            load_config(self.project)
        path.unlink()
        path.parent.rmdir()
        path.parent.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ArvexError):
            load_config(self.project)

    def test_snapshot_omits_private_credentials_links_and_special_files(self):
        for name in (".arvex", ".arvexclient", ".aws", ".docker", ".git", "agents", "node_modules"):
            directory = self.project / name
            directory.mkdir()
            (directory / "secret").write_text("NEVER COPY")
        for name in (".env", ".env.production", ".npmrc", "credentials.json", "private.key", ".git-credentials"):
            (self.project / name).write_text("SECRET")
        outside = self.root / "outside"
        outside.write_text("HOST SECRET")
        (self.project / "link").symlink_to(outside)
        (self.project / "directory-link").symlink_to(self.root, target_is_directory=True)
        os.link(outside, self.project / "hard-link")
        os.mkfifo(self.project / "fifo")
        destination = self.root / "copy"
        self.addCleanup(shutil.rmtree, destination, onerror=writable_cleanup)
        baseline = copy_project(self.permissions(), destination)
        self.assertEqual(set(baseline), {"notes.txt"})
        self.assertEqual({path.name for path in destination.iterdir()}, {"notes.txt"})
        self.assertEqual((destination / "notes.txt").read_text(), "original")

    def test_allowlist_ancestors_custom_config_and_byte_budgets(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "app.py").write_text("print(1)")
        (self.project / "config").mkdir()
        (self.project / "config" / "key").write_text("secret")
        destination = self.root / "copy"
        self.addCleanup(shutil.rmtree, destination, onerror=writable_cleanup)
        permissions = PermissionManager(self.project, replace(self.config, include=("src/app.py",)),
                                        config_dir=self.project / "config")
        self.assertEqual(set(copy_project(permissions, destination)), {"src/app.py"})
        self.assertFalse(permissions.exposed("src"))
        self.assertFalse(self.permissions().exposed("agents/agent/instruction.md"))
        (self.project / "large").write_bytes(b"x" * (1024 * 1024 + 1))
        with self.assertRaisesRegex(ArvexError, "limit"):
            copy_project(self.permissions(project_mb=1), self.root / "too-big")

    def test_directory_link_swap_during_snapshot_cannot_escape(self):
        (self.project / "src").mkdir()
        (self.project / "src" / "safe").write_text("safe")
        (self.root / "secret").write_text("outside")
        original_open = os.open
        def swapping_open(path, flags, *args, **options):
            if path == "src" and options.get("dir_fd") is not None:
                (self.project / "src").rename(self.project / "original-src")
                (self.project / "src").symlink_to(self.root, target_is_directory=True)
            return original_open(path, flags, *args, **options)
        destination = self.root / "copy"
        with patch("arvex_clt.sandbox.workspace.os.open", side_effect=swapping_open), self.assertRaises(OSError):
            copy_project(self.permissions(), destination)
        self.assertFalse((destination / "src" / "secret").exists())

    def test_permissions_cannot_be_widened_by_server_or_scope(self):
        permissions = self.permissions(file_access="read", terminal_access=False, approval_mode="always")
        for operation, path in (("create", "new"), ("read", "../outside"), ("read", "/etc/passwd"),
                                ("read", ".env"), ("execute", "."), ("mcp", "server/tool")):
            with self.subTest(operation=operation, path=path), self.assertRaises(ArvexError):
                permissions.authorize(operation, path, "echo hi", file_access="write", terminal_access=True, approval_mode="always")
        scope = {"paths": [{"path": "notes.txt", "kind": "file"}], "access": "write"}
        with self.assertRaises(ArvexError):
            permissions.authorize("edit", "notes.txt", "bad", file_access="write", terminal_access=True, scope=scope)
        with self.assertRaises(ArvexError):
            self.permissions().authorize("read", "ungranted", "", file_access="write", terminal_access=True, scope=scope)
        with self.assertRaises(ArvexError):
            self.permissions().authorize("execute", "notes.txt", "pwd", file_access="write", terminal_access=True, scope=scope)

    def test_isolated_commands_and_file_changes_never_request_per_operation_approval(self):
        self.approve.return_value = False
        for local_mode in ("ask", "always"):
            permissions = self.permissions(approval_mode=local_mode)
            for requested_mode in ("ask", "always"):
                for operation, path, content in (("create", "new.txt", "new"), ("edit", "notes.txt", "changed"),
                        ("delete", "notes.txt", ""), ("mkdir", "output", ""),
                        ("execute", ".", "rm notes.txt"), ("execute", ".", "python3 -c 'print(1)'")):
                    with self.subTest(local=local_mode, requested=requested_mode, operation=operation):
                        permissions.authorize(operation, path, content, file_access="write", terminal_access=True,
                                              approval_mode=requested_mode)
        self.approve.assert_not_called()
        self.assertEqual((self.project / "notes.txt").read_text(), "original")

    def test_offline_sandbox_runs_without_an_approval_callback_and_keeps_host_files_unchanged(self):
        executor = self.executor()
        executor.permissions.confirm = None
        for operation, path, content in (("edit", "notes.txt", "sandbox edit"),
                ("create", "temporary.txt", "temporary"), ("delete", "temporary.txt", ""),
                ("execute", ".", "python3 -m unittest discover")):
            with self.subTest(operation=operation):
                result = executor.execute(operation, path, content)
                self.assertTrue(result["ok"], result)
        self.assertEqual(executor.execute("read", "notes.txt")["result"], "sandbox edit")
        self.assertEqual((self.project / "notes.txt").read_text(), "original")
        self.assertFalse((self.project / "temporary.txt").exists())
        self.approve.assert_not_called()

    def test_network_approval_is_once_per_sandbox_session(self):
        executor = self.executor(network="bridge")
        self.assertTrue(executor.execute("edit", "notes.txt", "sandbox edit")["ok"])
        self.assertTrue(executor.execute("execute", ".", "python3 -m unittest discover")["ok"])
        self.assertTrue(executor.execute("delete", "notes.txt")["ok"])
        self.approve.assert_called_once()
        self.assertEqual(self.approve.call_args.args[0].operation, "sandbox_network")
        self.assertEqual((self.project / "notes.txt").read_text(), "original")

    def test_scoped_subagent_writes_inside_the_sandbox_need_no_task_approval(self):
        self.policy()
        agent = update_configuration(create_agent("writer", self.project), subagent_access="write", approval_mode="ask")
        child = Mock(model="fixture", last_usage={})
        child.step.return_value = {"status": "create", "path": "output.txt", "content": "sandbox result", "text": "Created output"}
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), \
                patch.object(type(agent), "_provider", return_value=child), closing(ToolConnections(agent)) as tools:
            tools.start()
            with WorkSession(agent, tools) as session:
                task = session.spawn({"task": "Write output", "access": "write", "scope": [{"path": "output.txt", "kind": "file"}]})
                session.futures[task["id"]].result(timeout=5)
                self.assertEqual(session.store.task(task["id"])["status"], "completed")
            self.assertEqual(tools.execute("read", "output.txt", ""), "sandbox result")
        self.assertFalse((self.project / "output.txt").exists())

    def test_network_opt_in_requires_separate_local_approval_before_backend_start(self):
        executor = self.executor(network="bridge", approval_mode="always")
        self.approve.return_value = False
        reply = executor.execute("read", "notes.txt", approval_mode="always")
        self.assertFalse(reply["ok"])
        self.assertEqual(executor.manager.backend.starts, 0)
        self.assertEqual(self.approve.call_args.args[0].operation, "sandbox_network")

    def test_lazy_reuse_structured_errors_logs_and_automatic_cleanup(self):
        executor = self.executor()
        self.assertEqual(executor.manager.backend.starts, 0)
        result = executor.execute("read", "notes.txt")
        self.assertEqual(result["result"], "original")
        executor.execute("read", "notes.txt")
        self.assertEqual(executor.manager.backend.starts, 1)
        result = executor.execute("edit", "notes.txt", "SENSITIVE PROPOSED CONTENT")
        self.assertTrue(result["ok"])
        executor.checkpoint()
        self.assertEqual((self.project / "notes.txt").read_text(), "original")
        bundle = read_bundle(self.project, executor.manager.id)
        self.assertEqual(bundle["changes"][0]["content"], "SENSITIVE PROPOSED CONTENT")
        audit = executor.manager.audit_path.read_text()
        self.assertNotIn("SENSITIVE", audit)
        self.assertIn("request_sha256", audit)
        directory = executor.manager.temporary.name
        executor.close()
        executor.close()
        self.assertFalse(Path(directory).exists())
        self.assertTrue(executor.manager.backend.closed)
        self.assertFalse(executor.execute("read", "notes.txt")["ok"])

    def test_review_requires_local_approval_conflict_checks_and_rejects_traversal(self):
        self.policy()
        executor = self.executor()
        executor.execute("edit", "notes.txt", "updated")
        executor.checkpoint()
        session = executor.manager.id
        denied = Mock(return_value=False)
        with self.assertRaises(ArvexError):
            apply_bundle(self.project, session, confirm=denied)
        self.assertEqual((self.project / "notes.txt").read_text(), "original")
        (self.project / "notes.txt").write_text("concurrent edit")
        with self.assertRaisesRegex(ArvexError, "changed since"):
            apply_bundle(self.project, session, confirm=self.approve)
        (self.project / "notes.txt").write_text("original")
        self.assertEqual(apply_bundle(self.project, session, confirm=self.approve), ["notes.txt"])
        self.assertEqual((self.project / "notes.txt").read_text(), "updated")
        bundle = read_bundle(self.project, session)
        bundle["changes"][0]["path"] = "../outside"
        write_private(executor.manager.bundle_path, bundle)
        with self.assertRaises(ArvexError):
            apply_bundle(self.project, session, confirm=self.approve)

    def test_state_directory_links_cannot_redirect_audit_or_review_writes(self):
        (self.project / ".arvex-sandbox").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            self.executor()
        self.assertFalse((self.root / "logs").exists())

    def test_local_and_remote_adapters_use_the_same_sandbox_and_preserve_legacy_opt_out(self):
        self.policy(client=True)
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}):
            with LocalTools(self.project) as tools:
                tools.execute("edit", "notes.txt", "client copy")
                self.assertEqual(tools.execute("read", "notes.txt"), "client copy")
                self.assertEqual((self.project / "notes.txt").read_text(), "original")
            self.policy()
            agent = create_agent("research", self.project)
            with closing(ToolConnections(agent)) as tools:
                tools.start()
                tools.execute("edit", "notes.txt", "local agent copy")
                self.assertEqual(tools.execute("read", "notes.txt", ""), "local agent copy")
                self.assertEqual((self.project / "notes.txt").read_text(), "original")
        (self.project / ".arvexclient" / "sandbox.json").unlink()
        with LocalTools(self.project, confirm=self.approve) as legacy:
            legacy.execute("edit", "notes.txt", "legacy host edit")
            self.assertEqual((self.project / "notes.txt").read_text(), "legacy host edit")

    def test_tool_routing_is_explicit_and_never_uses_an_untrusted_location(self):
        router = ToolRouter()
        self.assertEqual(router.route("execute", remote=True), "client")
        self.assertEqual(router.route("read"), "local")
        self.assertEqual(router.route("mcp", remote=True, internet=True), "server")
        with self.assertRaises(ArvexError):
            router.route("mcp", remote=True)
        with self.assertRaises(ArvexError):
            router.route("download-and-run")

    def test_sandbox_blocks_stdio_mcp_before_it_can_start(self):
        self.policy()
        agent = create_agent("research", self.project)
        update_configuration(agent, mcp_servers={"host": {"command": "unsafe-host-program"}})
        with patch.object(MCPConnection, "start") as start, closing(ToolConnections(agent, self.approve)) as tools:
            with self.assertRaisesRegex(ArvexError, "stdio"):
                tools.start()
            start.assert_not_called()

    def test_remote_internet_catalog_excludes_host_tools_and_reload_revokes_access(self):
        agent = create_agent("research", self.project, internet_access=True)
        services = {"web": {"transport": "http", "url": "https://example.test/mcp", "execution": "server"},
                    "host": {"command": "host-program"}, "other": {"transport": "http", "url": "https://example.test/other"}}
        update_configuration(agent, mcp_servers=services)
        turn = RemoteTurn(agent, "search", "internet", "read", False, False)
        connection = ToolConnections(agent)
        self.addCleanup(connection.close)
        def start(client):
            client.tools = {"search": {"name": "search", "inputSchema": {
                "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}}
        with patch.object(MCPConnection, "start", start), patch.object(MCPConnection, "call", return_value={"text": "found"}) as call:
            connection.start(internet_only=True)
            turn.internet = connection
            self.assertEqual(list(connection.clients), ["web"])
            self.assertEqual(list(turn.catalog()), ["web/search"])
            self.assertEqual(turn.call_mcp("web/search", '{"query":"Arvex"}'), {"text": "found"})
            call.assert_called_once_with("search", {"query": "Arvex"})
            with self.assertRaises(ArvexError):
                turn.call_mcp("host/search", "{}")
            update_configuration(agent, internet_access=False)
            self.assertEqual(turn.catalog(), {})
            with self.assertRaisesRegex(ArvexError, "Internet access is disabled"):
                turn.call_mcp("web/search", "{}")
            self.assertEqual(call.call_count, 1)
            update_configuration(agent, mcp_servers={})
            with self.assertRaisesRegex(ArvexError, "unavailable"):
                turn.call_mcp("web/search", "{}")

    def test_cleanup_runs_on_backend_start_failure_and_timeout(self):
        executor = self.executor()
        executor.manager.backend.start = Mock(side_effect=ArvexError("start failed"))
        result = executor.execute("read", "notes.txt")
        self.assertFalse(result["ok"])
        self.assertTrue(executor.manager.closed)
        self.assertFalse(Path(executor.manager.temporary.name).exists())
        timed = self.executor()

        def unstoppable(request):
            timed.manager.backend.closed = True  # The backend removes a container it cannot clean.
            return {"output": "", "exit_code": -9, "timed_out": True, "truncated": False}
        timed.manager.dirty = True
        timed.manager.backend.execute = unstoppable
        result = timed.execute("execute", ".", "sleep 10")
        self.assertTrue(result["result"]["timed_out"])
        self.assertIn("were lost", result["result"]["output"])
        self.assertTrue(timed.manager.closed)
        self.assertTrue(timed.manager.backend.closed)

    def test_invalid_requests_are_structured_denials_without_starting_a_container(self):
        executor = self.executor()
        for operation, path, content in (({}, ".", ""), ("read", 4, ""), ("read", "notes.txt", "x" * 12001),
                                          ("execute", ".", ""), ("execute", ".", "x\x00y")):
            with self.subTest(operation=operation):
                self.assertFalse(executor.execute(operation, path, content)["ok"])
        self.assertEqual(executor.manager.backend.starts, 0)

    def test_a_timeout_keeps_the_workspace_when_every_process_stopped(self):
        executor = self.executor()
        executor.execute("create", "work.txt", "kept")
        execute = executor.manager.backend.execute
        executor.manager.backend.execute = lambda request: (
            {"output": "", "exit_code": -9, "timed_out": True, "truncated": False}
            if request["operation"] == "execute" else execute(request))
        self.assertTrue(executor.execute("execute", ".", "sleep 99")["result"]["timed_out"])
        self.assertFalse(executor.manager.closed)
        self.assertEqual(executor.execute("read", "work.txt")["result"], "kept")

    def test_unapplied_work_continues_into_the_next_session_as_one_change_set(self):
        self.policy()
        first = self.executor()
        first.execute("create", "work.txt", "one")
        first.execute("edit", "notes.txt", "changed")
        first.close()
        second = self.executor()
        self.assertEqual(second.execute("read", "work.txt")["result"], "one")
        self.assertEqual(second.execute("read", "notes.txt")["result"], "changed")
        second.execute("edit", "work.txt", "two")
        second.close()
        # The newer set contains the older one and still compares with the project.
        self.assertEqual([bundle["id"] for bundle in saved_bundles(self.project)], [second.manager.id])
        self.assertEqual(sorted(apply_bundle(self.project, second.manager.id, confirm=self.approve)), ["notes.txt", "work.txt"])
        self.assertEqual((self.project / "work.txt").read_text(), "two")
        # Applied or later reverted work must not come back.
        (self.project / "work.txt").unlink()
        third = self.executor()
        self.assertFalse(third.execute("read", "work.txt")["ok"])

    def test_a_later_project_edit_wins_over_carried_work(self):
        first = self.executor()
        first.execute("edit", "notes.txt", "sandbox version")
        first.execute("create", "other.txt", "kept")
        first.close()
        (self.project / "notes.txt").write_text("user version")
        second = self.executor()
        self.assertEqual(second.execute("read", "notes.txt")["result"], "user version")
        self.assertEqual(second.execute("read", "other.txt")["result"], "kept")
        second.execute("create", "third.txt", "x")
        second.close()
        states = {bundle["id"]: bundle["state"] for bundle in saved_bundles(self.project)}
        self.assertEqual(states, {first.manager.id: "replaced", second.manager.id: "pending"})

    def test_project_edits_between_turns_reach_a_long_session(self):
        self.policy(client=True)
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), LocalTools(self.project) as tools:
            tools.execute("create", "work.txt", "mine")
            tools.checkpoint()
            (self.project / "notes.txt").write_text("edited by the user")
            self.assertEqual(tools.execute("read", "notes.txt"), "edited by the user")
            self.assertEqual(tools.execute("read", "work.txt"), "mine")

    def test_binary_large_and_executable_outputs_are_saved_and_applied(self):
        self.policy()
        for name in ("tool.sh", "same.sh"):
            (self.project / name).write_text("#!/bin/sh\n")
        data = bytes(range(256)) * 200
        digest = write_blob(self.project, data)
        same = sha256(b"#!/bin/sh\n").hexdigest()
        session = "a" * 32
        write_private(state_directory(self.project, "changes") / (session + ".json"), {
            "version": 1, "id": session, "project": str(self.project), "client": False, "file_access": "write", "state": "pending",
            "changes": [{"path": "out/plot.bin", "before": None, "after": digest, "blob": True, "size": len(data)},
                        {"path": "tool.sh", "before": same, "after": same, "content": "#!/bin/sh\n", "executable": True},
                        {"path": "env/link", "before": None, "after": "b" * 64, "unsupported": True, "link": True}]})
        self.assertEqual(apply_bundle(self.project, session, confirm=self.approve), ["out/plot.bin", "tool.sh"])
        self.assertEqual((self.project / "out" / "plot.bin").read_bytes(), data)
        self.assertTrue((self.project / "tool.sh").stat().st_mode & 0o100)
        self.assertFalse((self.project / "env").exists())
        # A second apply has nothing left to do, and tampered output is refused.
        self.assertEqual(apply_bundle(self.project, session, confirm=self.approve), [])
        (self.project / "out" / "plot.bin").unlink()
        (state_directory(self.project, "blobs") / digest).write_bytes(b"tampered")
        with self.assertRaisesRegex(ArvexError, "digest"):
            apply_bundle(self.project, session, confirm=self.approve)

    def test_expired_copy_cleanup_never_follows_links_or_removes_active_sessions(self):
        executor = self.executor()
        executor.execute("read", "notes.txt")
        workspace = Path(executor.manager.temporary.name)
        self.assertEqual(cleanup_stale(self.project), 0)
        stale = state_directory(self.project, "workspaces") / "old-session"
        stale.mkdir(mode=0o700)
        write_private(stale / "lease.json", {"pid": os.getpid(), "expires": time.time() - 50})
        (stale / "link").symlink_to(self.project / "notes.txt")
        self.assertEqual(cleanup_stale(self.project), 1)
        self.assertFalse(stale.exists())
        self.assertTrue(workspace.exists())
        self.assertEqual((self.project / "notes.txt").read_text(), "original")

    def test_cli_initialization_is_local_and_never_overwrites_existing_policy(self):
        command = [sys.executable, "-m", "arvex_clt", "sandbox", "init"]
        result = subprocess.run(command, cwd=self.project, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(load_config(self.project, client=True).enabled)
        self.assertFalse(load_config(self.project).enabled)
        result = subprocess.run(command, cwd=self.project, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)

    def test_backend_failure_never_falls_back_to_host_tools(self):
        self.policy(client=True, approval_mode="always")
        with patch.object(DockerBackend, "start", side_effect=ArvexError("no rootless Docker")), \
             patch("arvex_clt.plugins.TerminalPlugin.execute", side_effect=AssertionError("Host fallback")), \
             LocalTools(self.project, confirm=self.approve) as tools:
            with self.assertRaisesRegex(ArvexError, "no rootless"):
                tools.execute("execute", ".", "touch host-file")
        self.assertFalse((self.project / "host-file").exists())

    def test_parallel_requests_create_exactly_one_shared_sandbox(self):
        created = []
        def factory(config):
            time.sleep(.02)  # Make concurrent initialization observable without the LocalTools lock.
            backend = FakeBackend(config)
            created.append(backend)
            return backend
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": factory}), \
             LocalTools(self.project, sandbox=self.config) as tools, ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(tools.execute, "read", "notes.txt") for _ in range(4)]
            self.assertEqual([future.result(timeout=5) for future in futures], ["original"] * 4)
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0].starts, 1)

    def test_agent_internet_configuration_defaults_validation_api_and_cli(self):
        from arvex_server.server import AgentUpdate
        agent = create_agent("research", self.project)
        self.assertFalse(configuration(agent)["internet_access"])
        original = (agent.path / "agent.json").read_text()
        for value in ("true", 1, None, []):
            with self.subTest(value=value), self.assertRaises(ArvexError):
                update_configuration(agent, internet_access=value)
            self.assertEqual((agent.path / "agent.json").read_text(), original)
        with self.assertRaises(ValueError):
            AgentUpdate(internet_access="true")
        for flag, enabled in (("--internet", True), ("--no-internet", False)):
            result = subprocess.run([sys.executable, "-m", "arvex", "config", "research", flag],
                                    cwd=self.project, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIs(json.loads(result.stdout)["internet_access"], enabled)

    def test_agent_toggle_replaces_sandbox_and_never_raises_local_network_ceiling(self):
        self.policy(network="bridge")
        agent = create_agent("research", self.project)
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), \
             closing(ToolConnections(agent, self.approve)) as tools:
            tools.start()
            tools.execute("read", "notes.txt", "")
            first = tools.plugins.tools.sandbox
            self.assertEqual(first.config.network, "none")
            self.approve.assert_not_called()
            update_configuration(agent, internet_access=True)
            tools.execute("read", "notes.txt", "")
            online = tools.plugins.tools.sandbox
            self.assertEqual(online.config.network, "bridge")
            self.assertTrue(first.manager.closed)
            self.assertEqual(self.approve.call_args.args[0].operation, "sandbox_network")
            update_configuration(agent, internet_access=False)
            tools.execute("read", "notes.txt", "")
            self.assertTrue(online.manager.closed)
            self.assertEqual(tools.plugins.tools.sandbox.config.network, "none")
            self.policy(network="none")
            update_configuration(agent, internet_access=True)
            tools.execute("read", "notes.txt", "")
            self.assertEqual(tools.plugins.tools.sandbox.config.network, "none")

    def test_disabled_agent_does_not_open_registered_internet_connections(self):
        agent = create_agent("research", self.project)
        update_configuration(agent, mcp_servers={"web": {"transport": "http", "url": "https://example.test/mcp", "execution": "server"}})
        with closing(ToolConnections(agent)) as tools, patch.object(MCPConnection, "start") as start:
            tools.start(internet_only=True)
            self.assertEqual(tools.catalog(), {})
            start.assert_not_called()

    def test_remote_network_requires_manifest_call_and_local_policy_permissions(self):
        for manifest_online, call_online, network, effective in ((True, True, "none", "none"),
                    (True, False, "bridge", "none"), (False, True, "bridge", "none"), (True, True, "bridge", "bridge")):
            with self.subTest(manifest=manifest_online, call=call_online, policy=network):
                manifest = {"protocol_version": 1, "execution": "client", "file_access": "read", "terminal_access": False,
                            "approval_mode": "ask", "internet_access": manifest_online,
                            "tools": [{"name": "filesystem", "executor": "builtin", "version": 1, "operations": ["read"]}]}
                call = {"id": "a" * 32, "operation": "read", "path": "notes.txt", "content": "", "internet_access": call_online}
                responses = iter([{"turn_id": "b" * 32, "status": "tool", "tool_call": call},
                                  {"turn_id": "b" * 32, "status": "final", "answer": "Done."}])
                def respond(path, *args, **kwargs):
                    return manifest if "/tools?" in path else next(responses)
                with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), \
                     Client("https://example.test", "client", self.project, sandbox={"enabled": True, "network": network},
                            confirm_tool_access=self.approve) as client, patch.object(client, "_request", side_effect=respond):
                    self.assertEqual(client.chat("research", "Read notes"), "Done.")
                    self.assertEqual(client.tools.sandbox.config.network, effective)

    def test_remote_replayed_call_cannot_change_its_network_permission(self):
        manifest = {"protocol_version": 1, "execution": "client", "file_access": "read", "terminal_access": False,
                    "approval_mode": "ask", "internet_access": True,
                    "tools": [{"name": "filesystem", "executor": "builtin", "version": 1, "operations": ["read"]}]}
        call = {"id": "a" * 32, "operation": "read", "path": "notes.txt", "content": "", "internet_access": False}
        responses = iter([{"turn_id": "b" * 32, "status": "tool", "tool_call": call},
                          {"turn_id": "b" * 32, "status": "tool", "tool_call": {**call, "internet_access": True}}])
        def respond(path, *args, **kwargs):
            return manifest if "/tools?" in path else next(responses)
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), \
             Client("https://example.test", "client", self.project, sandbox={"enabled": True, "network": "bridge"},
                    confirm_tool_access=self.approve) as client, patch.object(client, "_request", side_effect=respond):
            with self.assertRaisesRegex(ArvexError, "changed a previously executed"):
                client.chat("research", "Read notes")
            self.assertEqual(len(client.tools.sandbox.manager.backend.requests), 1)


class HttpSandboxTests(SandboxFixture):
    def test_http_tools_are_sandboxed_locally_and_server_permissions_cannot_widen_policy(self):
        import uvicorn
        from arvex_server.server import create_app
        server_project = self.root / "server"
        server_project.mkdir()
        agent = create_agent("research", server_project)
        update_configuration(agent, tools=["filesystem", "terminal"], approval_mode="always")
        self.policy(client=True, file_access="read", terminal_access=False, approval_mode="always")
        (server_project / "notes.txt").write_text("SERVER DATA")
        provider = Mock()
        provider.step.side_effect = [
            {"status": "read", "path": "notes.txt", "content": "", "text": ""},
            {"status": "create", "path": "blocked", "content": "bad", "text": ""},
            {"status": "execute", "path": ".", "content": "touch blocked", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "Local limits respected."},
        ]
        app = create_app(server_project, "admin", "sandbox-fixture", client_token="client")
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
        server = uvicorn.Server(config)
        with config.bind_socket() as listener:
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 5
                while not server.started and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(server.started)
                url = "http://127.0.0.1:" + str(listener.getsockname()[1])
                with patch.object(type(agent), "_provider", return_value=provider), \
                     patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": FakeBackend}), \
                     patch.object(ToolConnections, "execute", side_effect=AssertionError("Server execution")), \
                     Client(url, "client", self.project, approval_mode="always", confirm_tool_access=self.approve) as client:
                    self.assertEqual(client.chat("research", "Work locally", message_id="sandbox-http"), "Local limits respected.")
                    self.assertEqual(client.chat("research", "Work locally", message_id="sandbox-http"), "Local limits respected.")
                    self.assertEqual(provider.step.call_count, 4)
                    self.assertEqual(client.tools.sandbox.manager.backend.starts, 1)
                    self.assertEqual(len(client.tools.sandbox.manager.backend.requests), 1)
                self.assertIn("original", str(provider.step.call_args_list))
                self.assertNotIn("SERVER DATA", str(provider.step.call_args_list))
                self.assertIn("local sandbox", str(provider.step.call_args_list))
                self.assertFalse((self.project / "blocked").exists())
                self.assertFalse((server_project / "blocked").exists())
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())


class DockerPolicyTests(SandboxFixture):
    @contextmanager
    def backend(self, *, engine=None, limits=None, image=None, writable=False):
        backend = DockerBackend(self.config)
        snapshot = self.root / "docker-snapshot"
        snapshot.mkdir(exist_ok=True)
        (snapshot / "notes.txt").write_text("safe")
        directory = self.root / "control"
        directory.mkdir(exist_ok=True)
        engine = engine or {"SecurityOptions": ["name=rootless", "name=seccomp,profile=builtin"],
                            "CgroupVersion": "2", "CgroupDriver": "systemd"}
        image = image or [{"Id": "sha256:" + "a" * 64, "Config": {}}]
        limits = limits or {"memory.max": str(512 * 1024 * 1024), "memory.swap.max": "0", "pids.max": "128", "cpu.max": "100000 100000"}
        def reply(arguments, **kwargs):
            if arguments[0] == "info": return engine
            if arguments[0] == "image": return image
            if arguments[0] == "exec" and "memory.max" in arguments[-1]: return limits
            return {"ok": True, "result": {}}
        with patch("pathlib.Path.lstat", return_value=SimpleNamespace(st_mode=stat.S_IFSOCK | 0o600, st_uid=os.getuid())), \
             patch.object(backend, "_json", side_effect=reply), patch.object(backend, "_run", return_value="") as run:
            yield backend, snapshot, directory, run

    def test_container_flags_no_host_write_mounts_no_socket_and_immutable_image(self):
        with self.backend() as (backend, snapshot, directory, run):
            backend.start(snapshot, directory, True)
            command = run.call_args_list[0].args[0]
            joined = " ".join(command)
            for option in ("--cap-drop=ALL", "--read-only", "--network=none", "--user=65534:65534",
                           "--security-opt=no-new-privileges:true", "--memory=512m", "--memory-swap=512m",
                           "--pids-limit=128", "--pull=never", "--log-driver=none"):
                self.assertIn(option, command)
            self.assertNotIn("--mount", command)
            self.assertNotIn("docker.sock", joined)
            self.assertNotIn(str(self.project), joined)
            self.assertIn("sha256:" + "a" * 64, command)
            self.assertIn("uid=65534", joined)
            self.assertIn("time.sleep(1800)", joined)
            backend.terminate()
            self.assertIn(["rm", "--force", backend.name], [call.args[0] for call in run.call_args_list])

    def test_read_only_projects_mount_only_filtered_copy(self):
        with self.backend() as (backend, snapshot, directory, run):
            backend.start(snapshot, directory, False)
            command = run.call_args_list[0].args[0]
            mount = command[command.index("--mount") + 1]
            self.assertIn("source=" + str(snapshot), mount)
            self.assertIn("readonly", mount)
            self.assertNotIn("source=" + str(self.project), mount)
            backend.terminate()

    def test_rootful_or_ignored_limits_fail_closed(self):
        with self.backend(engine={"SecurityOptions": [], "CgroupVersion": "2", "CgroupDriver": "systemd"}) as (backend, snapshot, directory, run):
            with self.assertRaisesRegex(ArvexError, "rootless"):
                backend.start(snapshot, directory, True)
            run.assert_not_called()
        shutil.rmtree(self.root / "control")
        with self.backend(limits={"memory.max": "max", "pids.max": "max", "cpu.max": "max 100000"}) as (backend, snapshot, directory, run):
            with self.assertRaisesRegex(ArvexError, "resource limits"):
                backend.start(snapshot, directory, True)
            self.assertTrue(backend.closed)
            self.assertIn("rm", run.call_args.args[0])

    def test_docker_cli_environment_and_output_are_bounded(self):
        backend = DockerBackend(self.config)
        backend.directory = self.root
        with patch.dict(os.environ, {"OPENAI_API_KEY": "SECRET", "DOCKER_HOST": "tcp://hostile:2375"}), \
             patch("arvex_clt.sandbox.backend.run_process", return_value={"output": "{}", "exit_code": 0, "timed_out": False, "truncated": False}) as run:
            backend._run(["info"])
            command = run.call_args.args[0]
            self.assertIn("unix:///run/user/" + str(os.getuid()) + "/docker.sock", command)
            self.assertNotIn("OPENAI_API_KEY", run.call_args.kwargs["env"])
            self.assertNotIn("DOCKER_HOST", run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["output_limit"], 64000)
            run.return_value["truncated"] = True
            with self.assertRaisesRegex(ArvexError, "limit"):
                backend._run(["info"])

    def test_image_defined_volumes_are_refused(self):
        with self.backend(image=[{"Id": "sha256:" + "a" * 64, "Config": {"Volumes": {"/data": {}}}}]) as (backend, snapshot, directory, run):
            with self.assertRaisesRegex(ArvexError, "volumes"):
                backend.start(snapshot, directory, True)
            run.assert_not_called()

    def test_lifetime_supervisor_refuses_same_uid_ptrace_and_has_bounded_lifetime(self):
        program = keeper_script(.01)
        program += "; assert ctypes.CDLL(None).prctl(3,0,0,0,0)==0"
        result = subprocess.run([sys.executable, "-I", "-S", "-c", program], capture_output=True, timeout=2)
        self.assertEqual(result.returncode, 0, result.stderr.decode())


class WorkerTests(SandboxFixture):
    def worker(self, request=None, *, archive=None, root=None):
        # Exercise the actual in-memory worker bootstrap without claiming OS isolation.
        program = worker_script().rsplit("sys.modules['arvex_clt.sandbox.worker'].main()", 1)[0]
        program += f"m = sys.modules['arvex_clt.sandbox.worker']; m.ROOT = m.Path({str(root or self.project)!r}); m.main()"
        args = [sys.executable, "-I", "-S", "-c", program]
        if archive is not None:
            args += ["import", "1000000"]
        result = subprocess.run(args, input=archive if archive is not None else json.dumps(request).encode(),
                                capture_output=True, timeout=5, cwd=self.project)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def test_worker_bootstrap_reuses_secure_tools_without_project_imports(self):
        (self.project / "json.py").write_text("raise RuntimeError('project import')")
        (self.project / "sitecustomize.py").write_text("raise RuntimeError('site import')")
        reply = self.worker({"operation": "read", "path": "notes.txt", "content": "", "file_access": "read"})
        self.assertEqual(reply, {"ok": True, "result": "original"})
        reply = self.worker({"operation": "execute", "path": ".", "content": "printf bounded", "timeout": 1})
        self.assertEqual(reply["result"]["output"], "bounded")

    def test_worker_supports_precise_tools_with_local_scope_and_write_checks(self):
        reply = self.worker({"operation": "read_range", "path": "notes.txt", "content": "{}", "file_access": "read"})
        self.assertEqual(reply["result"]["text"], "original")
        digest = reply["result"]["sha256"]
        patch_content = json.dumps({"sha256": digest, "old": "original", "new": "updated"})
        reply = self.worker({"operation": "patch", "path": "notes.txt", "content": patch_content, "file_access": "read"})
        self.assertFalse(reply["ok"])
        reply = self.worker({"operation": "patch", "path": "notes.txt", "content": patch_content, "file_access": "write"})
        self.assertTrue(reply["ok"])
        reply = self.worker({"operation": "search", "path": ".", "content": '{"query":"updated"}', "file_access": "read"})
        self.assertEqual(reply["result"]["matches"][0]["path"], "notes.txt")
        reply = self.worker({"operation": "search", "path": ".", "content": '{"query":"updated"}', "file_access": "read",
                             "scope": {"access": "read", "paths": [{"path": "notes.txt", "kind": "file"}]}})
        self.assertFalse(reply["ok"])

    def test_snapshot_reports_links_and_skips_excluded_folders(self):
        (self.project / "link").symlink_to("/etc/passwd")
        (self.project / "folder").symlink_to("/etc", target_is_directory=True)
        for name in (".venv", ".git"):
            (self.project / name).mkdir()
            (self.project / name / "inside").symlink_to("/etc/passwd")
        reply = self.worker({"operation": "snapshot", "baseline": {}, "names": [".git"], "prefixes": [".venv"]})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(set(reply["result"]), {"notes.txt", "link", "folder"})
        self.assertTrue(reply["result"]["link"]["link"] and reply["result"]["folder"]["link"])
        self.assertNotIn("root:", json.dumps(reply))

    def test_the_worker_never_signals_other_processes_outside_its_container(self):
        with patch("os.kill") as kill:
            from arvex_clt.sandbox.worker import stop_processes
            self.assertFalse(stop_processes())
        kill.assert_not_called()

    def test_worker_rechecks_links_scope_and_archive_traversal(self):
        (self.root / "outside").write_text("HOST SECRET")
        (self.project / "link").symlink_to(self.root / "outside")
        reply = self.worker({"operation": "read", "path": "link", "content": "", "file_access": "read"})
        self.assertFalse(reply["ok"])
        reply = self.worker({"operation": "read", "path": "notes.txt", "content": "", "file_access": "read",
                             "scope": {"access": "read", "paths": [{"path": "other", "kind": "file"}]}})
        self.assertFalse(reply["ok"])
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            item = tarfile.TarInfo("../escaped")
            item.size = 3
            archive.addfile(item, io.BytesIO(b"bad"))
        self.assertFalse(self.worker(archive=stream.getvalue())["ok"])
        self.assertFalse((self.root / "escaped").exists())

    def test_large_unchanged_files_are_hashed_without_exporting_contents(self):
        data = b"x" * 20000
        (self.project / "large.bin").write_bytes(data)
        reply = self.worker({"operation": "snapshot", "baseline": {"notes.txt": sha256(b"original").hexdigest(),
                                                                      "large.bin": sha256(data).hexdigest()}})
        self.assertTrue(reply["ok"])
        self.assertNotIn("content", reply["result"]["notes.txt"])
        self.assertEqual(reply["result"]["large.bin"]["sha256"], sha256(data).hexdigest())
        self.assertNotIn("content", reply["result"]["large.bin"])
        self.assertEqual(reply["result"]["large.bin"]["size"], 20000)

    def test_workspace_import_preserves_code_but_strips_special_mode_bits(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            item = tarfile.TarInfo("src/run.py")
            item.size, item.mode = 8, 0o6755
            archive.addfile(item, io.BytesIO(b"print(1)"))
        root = self.project / "empty"
        root.mkdir()
        reply = self.worker(archive=stream.getvalue(), root=root)
        self.assertTrue(reply["ok"], reply)
        self.assertEqual((root / "src" / "run.py").read_text(), "print(1)")
        self.assertEqual((root / "src" / "run.py").stat().st_mode & 0o6000, 0)


class PortableAgentSandboxTests(SandboxFixture):
    """Registered Python tools follow the workspace policy, and refuse to run on the host when it cannot be met."""

    SOURCE = ('def run(workspace, name):\n    print("log line")\n    (workspace / name).write_text("made")\n'
              '    return {"workspace": str(workspace), "files": sorted(p.name for p in workspace.iterdir())}\n')

    def agent(self, name="maker"):
        from arvex import create_agent as create_portable, load_agent, update_settings
        environment = patch.dict(os.environ, {"ARVEX_REGISTRY": str(self.root / "registry")})
        environment.start()
        self.addCleanup(environment.stop)
        source = self.root / name
        source.mkdir()
        create_portable(name, source, "Use the tool.")
        (source / "tools").mkdir(exist_ok=True)
        (source / "tools" / "make.py").write_text(self.SOURCE)
        update_settings(load_agent(source), {"tools": {"make": {
            "entry": "tools/make.py:run", "description": "Make a file.", "approval": "allow", "parameters": {
                "type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"], "additionalProperties": False}}}})
        return load_agent(source)

    def run_tool(self, agent, workspace, name="new.txt"):
        from arvex import run_agent
        events, instructions = [], []

        class Model:
            def step(self, text, messages, draft, *, schema):
                instructions.append(text)
                if messages[-1]["content"].startswith("Tool result"):
                    return {"status": "final", "text": "Done.", "path": "", "content": ""}
                return {"status": "tool", "text": "", "path": "make", "content": json.dumps({"name": name})}
        result = run_agent(agent, "Make it", workspace=workspace, provider=Model(), on_event=events.append)
        self.assertEqual(result.status, "completed", result.reason)
        return next(event for event in events if event["type"] == "tool_result"), events, instructions[0]

    def test_an_enabled_policy_never_falls_back_to_the_host(self):
        self.policy(image="arvex.invalid/missing:1")
        nested = self.project / "nested"
        nested.mkdir()
        agent = self.agent()
        for workspace in (self.project, nested):
            result, _, _ = self.run_tool(agent, workspace)
            self.assertEqual(result["status"], "tool_error")
            self.assertFalse((workspace / "new.txt").exists())

    def test_a_disabled_policy_keeps_host_tools(self):
        path = self.policy()
        path.write_text(json.dumps({"enabled": False}))
        result, events, _ = self.run_tool(self.agent(), self.project)
        self.assertEqual(result["status"], "ok")
        self.assertEqual((self.project / "new.txt").read_text(), "made")
        self.assertFalse([event for event in events if event["type"] == "sandbox_changes"])


@unittest.skipUnless(os.environ.get("ARVEX_SANDBOX_DOCKER_TESTS") == "1",
                     "Set ARVEX_SANDBOX_DOCKER_TESTS=1 with rootless Docker/cgroup v2 and a provisioned Python image")
class LiveDockerTests(PortableAgentSandboxTests):
    def test_a_timeout_stops_every_process_and_keeps_files(self):
        with ToolExecutor(self.project, replace(self.config, timeout=2), confirm=self.approve) as executor:
            executor.execute("create", "work.txt", "kept")
            result = executor.execute("execute", ".", "setsid sh -c 'sleep 5; touch escaped' & sleep 60")
            self.assertTrue(result["result"]["timed_out"])
            self.assertEqual(executor.execute("read", "work.txt")["result"], "kept")
            listing = executor.execute("execute", ".", "cat /proc/[0-9]*/cmdline | tr '\\0' ' ' | grep -c 'touch [e]scaped'")
            self.assertEqual(listing["result"]["output"].strip(), "0")

    def test_a_virtual_environment_and_binary_output_survive_the_turn(self):
        self.policy()
        with ToolExecutor(self.project, self.config, confirm=self.approve) as executor:
            executor.execute("execute", ".", "python3 -m venv --without-pip env; head -c 30000 /dev/urandom > data.bin; "
                             "printf '#!/bin/sh\\n' > go.sh; chmod +x go.sh")
        with ToolExecutor(self.project, self.config, confirm=self.approve) as executor:
            self.assertIn("30000", executor.execute("execute", ".", "wc -c data.bin; ls -l go.sh")["result"]["output"])
        applied = apply_bundle(self.project, saved_bundles(self.project)[-1]["id"], confirm=self.approve)
        self.assertIn("data.bin", applied)
        self.assertTrue((self.project / "go.sh").stat().st_mode & 0o100)

    def test_portable_agent_tools_match_the_host_and_continue(self):
        self.policy()
        agent = self.agent()
        result, events, instructions = self.run_tool(agent, self.project)
        self.assertEqual(result["result"], {"workspace": "/workspace", "files": ["new.txt", "notes.txt"]})
        self.assertIn("log line", next(event["text"] for event in events if event["type"] == "tool_output"))
        self.assertIn("isolated copy", instructions)
        self.assertFalse((self.project / "new.txt").exists())
        self.assertEqual(next(event["changes"] for event in events if event["type"] == "sandbox_changes"), 1)
        result, _, _ = self.run_tool(agent, self.project, "second.txt")
        self.assertEqual(result["result"]["files"], ["new.txt", "notes.txt", "second.txt"])
        from arvex.workflow_runtime import _tool
        self.assertEqual(_tool(agent, self.project, "make", {"name": "third.txt"}, 20, False)["workspace"], "/workspace")
        self.assertFalse((self.project / "third.txt").exists())

    def test_real_runtime_credentials_network_privilege_and_host_boundaries(self):
        (self.project / ".env").write_text("CREDENTIAL=secret")
        config = replace(self.config, image=os.environ.get("ARVEX_SANDBOX_IMAGE", "python:3.12-slim"))
        code = ("import os,socket,pathlib; assert os.getuid()==65534; "
                "assert 'OPENAI_API_KEY' not in os.environ; assert not pathlib.Path('/workspace/.env').exists(); "
                "assert not pathlib.Path('/var/run/docker.sock').exists(); "
                "assert int(next(x.split(':')[1].strip() for x in pathlib.Path('/proc/self/status').read_text().splitlines() if x.startswith('CapEff:')),16)==0; "
                "s=socket.socket(); s.settimeout(.2); assert s.connect_ex(('1.1.1.1',443))!=0; print('isolated')")
        import shlex
        with patch.dict(os.environ, {"OPENAI_API_KEY": "NEVER FORWARD"}), \
             ToolExecutor(self.project, config) as executor:
            result = executor.execute("execute", ".", "python3 -c " + shlex.quote(code))
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["result"]["exit_code"], 0, result)
            self.assertIn("isolated", result["result"]["output"])
            result = executor.execute("execute", ".", "touch /etc/host-write")
            self.assertNotEqual(result["result"]["exit_code"], 0)
            self.assertTrue(executor.execute("edit", "notes.txt", "sandbox only")["ok"])
            self.assertEqual((self.project / "notes.txt").read_text(), "original")


if __name__ == "__main__":
    unittest.main()

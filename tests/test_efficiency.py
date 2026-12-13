from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from arvex_server import ArvexError, create_agent
from arvex_server.agent import run_turn
from arvex_server.configuration import configuration, update_configuration
from arvex_server.delegation import WorkSession
from arvex_server.execution import ContextBuilder, ExecutionTrace, execution_report, project_token_usage, usage_counts
from arvex_server.provider import OpenAIProvider
from arvex_server.claude import ClaudeProvider
from arvex_server.tools.mcp_client import ToolConnections
from arvex_server.workflow import WorkflowStore
from arvex_clt.sandbox import SandboxConfig, PermissionManager, ToolRouter
from arvex_clt.tools.file_manager import FileManager
from arvex_clt.tools.scopes import ScopedFileManager


def step(status, path="", content="", text=""):
    return {"status": status, "path": path, "content": content, "text": text}


class EfficiencyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("worker", self.project)
        self.files = FileManager(self.project, "write", config_dir=self.agent.config_dir,
                                 confirm=Mock(return_value=True))
        (self.project / "src").mkdir()
        self.source = self.project / "src" / "code.py"
        self.source.write_text("".join(f"line {number}\n" for number in range(1, 2001)))

    def test_ranges_read_large_files_and_provide_patch_digest(self):
        with self.assertRaisesRegex(ArvexError, "read limit"):
            self.files.execute("read", "src/code.py")
        result = self.files.execute("read_range", "src/code.py", '{"start":1500,"end":1502}')
        self.assertEqual(result["text"], "line 1500\nline 1501\nline 1502\n")
        self.assertEqual(result["total_lines"], 2000)
        updated = self.files.execute("patch", "src/code.py", json.dumps({"sha256": result["sha256"], "old": "line 1501\n", "new": "updated\n"}))
        self.assertIn("updated\n", self.source.read_text())
        self.assertEqual(updated["sha256"], sha256(self.source.read_bytes()).hexdigest())

    def test_patch_rejects_stale_ambiguous_and_unapproved_changes(self):
        digest = sha256(self.source.read_bytes()).hexdigest()
        for before, old in (("0" * 64, "line 1\n"), (digest, "line"), (digest, "missing")):
            with self.subTest(old=old), self.assertRaises(ArvexError):
                self.files.execute("patch", "src/code.py", json.dumps({"sha256": before, "old": old, "new": "x"}))
        denied = FileManager(self.project, "write", config_dir=self.agent.config_dir)
        with self.assertRaisesRegex(ArvexError, "confirmation"):
            denied.execute("patch", "src/code.py", json.dumps({"sha256": digest, "old": "line 1\n", "new": "x"}))
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(), digest)
        self.source.write_text("aaaa")
        with self.assertRaisesRegex(ArvexError, "exactly once"):
            self.files.execute("patch", "src/code.py", json.dumps({"sha256": sha256(b"aaaa").hexdigest(), "old": "aaa", "new": "x"}))

    def test_patch_detects_file_change_before_publication(self):
        original_create = self.files._create
        def change_before_create(*args, **kwargs):
            self.source.write_text("other writer")
            return original_create(*args, **kwargs)
        with patch.object(self.files, "_create", side_effect=change_before_create), self.assertRaisesRegex(ArvexError, "changed"):
            self.files.execute("patch", "src/code.py", json.dumps({"sha256": sha256(self.source.read_bytes()).hexdigest(), "old": "line 1\n", "new": "x"}))
        self.assertEqual(self.source.read_text(), "other writer")

    def test_search_is_literal_paginated_and_excludes_private_state_and_links(self):
        for name in (".env", "credentials.json", ".npmrc"):
            (self.project / name).write_text("NEEDLE SECRET")
        (self.agent.config_dir).mkdir(exist_ok=True)
        (self.agent.config_dir / "secret").write_text("NEEDLE SECRET")
        (self.project / ".config" / "provider").mkdir(parents=True)
        (self.project / ".config" / "provider" / "tokens.json").write_text("NEEDLE SECRET")
        (self.project / "src" / "found.txt").write_text("NEEDLE one\nNEEDLE two\nNEEDLE three\n")
        (self.project / "src" / "linked.txt").symlink_to(self.project / ".env")
        os.link(self.project / ".env", self.project / "hardlinked.txt")
        result = self.files.execute("search", ".", '{"query":"NEEDLE","limit":2}')
        self.assertEqual([match["line"] for match in result["matches"]], [1, 2])
        self.assertTrue(result["truncated"])
        self.assertEqual({match["path"] for match in result["matches"]}, {"src/found.txt"})
        page = self.files.execute("search", ".", json.dumps({"query": "NEEDLE", "offset": result["next_offset"]}))
        self.assertEqual([match["line"] for match in page["matches"]], [3])
        self.assertFalse(page["truncated"])
        self.assertNotIn("SECRET", str(result) + str(page))
        self.assertEqual(self.files.execute("search", "src", '{"query":"[a-z]+"}')["matches"], [])

    def test_directory_pages_are_sorted_and_have_no_gaps(self):
        for number in range(90):
            (self.project / "src" / f"item-{number:03}").touch()
        first = self.files.execute("list", "src")
        second = self.files.execute("list", "src", json.dumps({"after": first["next_after"]}))
        names = first["entries"] + second["entries"]
        self.assertEqual(names, sorted(path.name for path in (self.project / "src").iterdir()))
        self.assertFalse(second["truncated"])

    def test_precise_tools_obey_scopes_permissions_and_sandbox_routes(self):
        scoped = ScopedFileManager(self.project, "read", config_dir=self.agent.config_dir,
                                   scope=[{"path": "src/code.py", "kind": "file"}])
        for operation, path in (("read_range", "../outside"), ("search", "."), ("patch", "src/code.py")):
            with self.subTest(operation=operation), self.assertRaises(ArvexError):
                scoped.execute(operation, path, "{}")
        for operation in ("read_range", "search", "patch"):
            self.assertEqual(ToolRouter().route(operation, remote=True), "client")
        permissions = PermissionManager(self.project, SandboxConfig.parse({"enabled": True, "file_access": "read"}))
        with self.assertRaises(ArvexError):
            permissions.authorize("patch", "src/code.py", "{}", file_access="write", terminal_access=False)
        for path in (".env", "../outside", "/etc/passwd"):
            with self.assertRaises(ArvexError):
                permissions.authorize("search", path, '{"query":"x"}', file_access="read", terminal_access=False)

    def test_malformed_and_oversized_file_requests_fail(self):
        for content in ('{"start":true}', '{"start":0}', '{"end":9999}', '[]', '{"unknown":1}'):
            with self.subTest(content=content), self.assertRaises(ArvexError):
                self.files.execute("read_range", "src/code.py", content)
        self.source.write_text("x" * 1_000_001)
        with self.assertRaisesRegex(ArvexError, "read limit"):
            self.files.execute("read_range", "src/code.py", "{}")

    def test_context_retains_request_skills_and_latest_evidence(self):
        builder = ContextBuilder([{"role": "user", "content": "earlier" * 1000}, {"role": "user", "content": "CURRENT REQUEST"}], 16000)
        builder.append({"role": "user", "content": "PINNED SKILL"}, pinned=True)
        for number in range(8):
            builder.append({"role": "user", "content": str(number) + "x" * 4000}, artifact=f"artifact-{number}")
        messages, stats = builder.build("MANDATORY RULES")
        self.assertIn("CURRENT REQUEST", str(messages))
        self.assertIn("PINNED SKILL", str(messages))
        self.assertIn("7" + "x" * 4000, str(messages))
        self.assertGreater(stats["omitted_messages"], 0)
        self.assertLessEqual(len(json.dumps(messages)) + len("MANDATORY RULES"), 16000)

    def test_context_fails_explicitly_when_required_instructions_do_not_fit(self):
        builder = ContextBuilder([{"role": "user", "content": "request"}], 16000)
        with self.assertRaisesRegex(ArvexError, "mandatory instructions were preserved"):
            builder.build("x" * 17000)

    def test_artifacts_are_bounded_private_to_turn_and_worker_and_expire(self):
        trace = ExecutionTrace(self.agent)
        identifier, original = trace.artifact("read", {"result": "z" * 150000})
        result = trace.read(identifier, '{"start":127990}')
        self.assertEqual(len(result["text"]), 10)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["sha256"], sha256(original.encode()).hexdigest())
        with self.assertRaises(ArvexError):
            ExecutionTrace(self.agent).read(identifier, "")
        other = ExecutionTrace(self.agent, worker="child")
        other.id = trace.id
        with self.assertRaises(ArvexError):
            other.read(identifier, "")
        with trace.store.connect() as db:
            db.execute("UPDATE tool_artifacts SET created = 0")
        with self.assertRaises(ArvexError):
            trace.read(identifier, "")

    def test_artifact_retention_and_history_stay_separate(self):
        trace = ExecutionTrace(self.agent)
        first, _ = trace.artifact("read", {"result": "private output"})
        for number in range(128):
            trace.artifact("read", {"result": number})
        with self.assertRaises(ArvexError):
            trace.read(first, "")
        self.assertEqual(self.agent.history(), [])
        with self.assertRaisesRegex(ArvexError, "private"):
            self.files.execute("search", "agents/worker", '{"query":"private"}')

    def test_model_usage_and_failures_are_recorded_without_prompt_or_credentials(self):
        provider = Mock(model="fixture", last_usage={"input_tokens": 30, "output_tokens": 4})
        provider.step.side_effect = [step("final", text="Done"), ArvexError("provider failure")]
        trace = ExecutionTrace(self.agent)
        for failed in (False, True):
            if failed:
                with self.assertRaises(ArvexError):
                    trace.call(provider, "PRIVATE PROMPT", [], None, context={})
            else:
                trace.call(provider, "PRIVATE PROMPT", [], None, context={})
        report = execution_report(self.agent)
        self.assertEqual(report["totals"]["calls"], 2)
        self.assertEqual(report["calls"][0]["status"], "failed")
        self.assertNotIn("PRIVATE PROMPT", str(report))
        self.assertNotIn("provider failure", str(report))

    def test_project_token_totals_survive_pruning_and_worker_deletion(self):
        store = WorkflowStore(self.agent)
        other = create_agent("other", self.project)
        now = time.time()
        with store.connect() as db:
            db.execute("""INSERT INTO tasks(id, name, template, task, tier, scope, access, status, pid, deadline, created, updated)
                VALUES ('child-id', 'sub_child', 'worker', 'Task', 'fast', '[]', 'none', 'completed', ?, ?, ?, ?)""",
                       (os.getpid(), now, now, now))
            for worker, provider, usage in (
                ("main", "openai", {"input_tokens": 40, "output_tokens": 10, "cached_input_tokens": 20}),
                ("main", "chatgpt", {}),
                ("child-id", "claude", {"input_tokens": 8, "output_tokens": 3, "cached_input_tokens": 10, "cache_creation_input_tokens": 4}),
            ):
                db.execute("INSERT INTO model_calls(run_id, worker, created, value) VALUES (?, ?, ?, ?)",
                           ("legacy", worker, now, json.dumps({"provider": provider, "usage": usage, "duration_seconds": 0})))
        provider = Mock(provider="openai", last_usage={"input_tokens": 6, "output_tokens": 1})
        ExecutionTrace(other).call(provider, "", [], None, context={})
        initial = project_token_usage(self.project)
        self.assertEqual(initial["total"], {"total_tokens": 82, "calls": 4, "usage_reported_calls": 3})
        self.assertEqual(initial, project_token_usage(self.project))
        self.assertEqual(initial["agents"]["worker"]["own"]["total_tokens"], 50)
        self.assertEqual(initial["agents"]["worker"]["workers"]["child-id"]["total_tokens"], 25)

        with store.connect() as db:
            db.execute("UPDATE model_calls SET created = 0")
        provider.last_usage = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 13}
        ExecutionTrace(self.agent).call(provider, "", [], None, context={})
        self.assertEqual(execution_report(self.agent)["totals"]["calls"], 1)
        self.assertEqual([task["id"] for task in store.tasks(archived=True)], ["child-id"])
        self.assertIn("child-id", project_token_usage(self.project)["agents"]["worker"]["workers"])
        store.delete_task("child-id")
        final = project_token_usage(self.project)
        self.assertEqual(final["total"], {"total_tokens": 95, "calls": 5, "usage_reported_calls": 4})
        self.assertEqual(final["agents"]["worker"]["total"]["total_tokens"], 88)
        self.assertEqual(final["agents"]["worker"]["subagents"]["total_tokens"], 25)
        self.assertEqual(final["agents"]["worker"]["workers"], {})

    def test_provider_usage_counters_and_missing_usage(self):
        self.assertEqual(usage_counts({"input_tokens": True, "output_tokens": -1}), {})
        self.assertEqual(usage_counts(None), {})
        data = {"status": "completed", "usage": {"input_tokens": 50, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 20}},
                "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"status":"final","text":"ok"}'}]}]}
        provider = OpenAIProvider("fixture", "PRIVATE TOKEN")
        with patch("arvex_server.provider.build_opener"), patch("arvex_server.provider._json_response", return_value=data):
            provider.step("prompt", [], None)
        self.assertEqual(provider.last_usage, {"input_tokens": 50, "output_tokens": 5, "cached_input_tokens": 20})
        with patch("arvex_server.provider.build_opener", side_effect=URLError("fixture")), self.assertRaises(ArvexError):
            provider.step("prompt", [], None)
        self.assertEqual(provider.last_usage, {})
        data = {"stop_reason": "end_turn", "content": [{"type": "text", "text": '{"status":"final","text":"ok"}'}],
                "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 20}}
        claude = ClaudeProvider("fixture", "profile")
        with patch("arvex_server.claude._access_token", return_value="PRIVATE TOKEN"), patch("arvex_server.claude.build_opener"), patch("arvex_server.claude._json_response", return_value=data):
            claude.step("prompt", [], None)
        self.assertEqual(claude.last_usage, {"input_tokens": 10, "output_tokens": 2, "cached_input_tokens": 100, "cache_creation_input_tokens": 20})

    def test_mcp_schema_discovery_excludes_full_schema_from_initial_prompt(self):
        provider = Mock()
        provider.step.side_effect = [step("describe_tool", "service/search"), step("final", text="Done")]
        files = Mock()
        schema = {"description": "Search documents", "inputSchema": {"private_marker": "large schema details" * 200}}
        files.describe_mcp.return_value = schema
        run_turn(provider, "instructions", [{"role": "user", "content": "search"}], file_access="none", files=files,
                 mcp_tools={"service/search": schema})
        self.assertNotIn("private_marker", provider.step.call_args_list[0].args[0])
        self.assertIn("private_marker", str(provider.step.call_args_list[1].args[1]))
        files.describe_mcp.assert_called_once_with("service/search")

    def test_schema_discovery_rechecks_revoked_connections(self):
        agent = update_configuration(self.agent, internet_access=True,
                                     mcp_servers={"web": {"transport": "http", "url": "https://example.test/mcp", "execution": "server"}})
        tools = ToolConnections(agent)
        self.addCleanup(tools.close)
        client = Mock(config={"transport": "http", "url": "https://example.test/mcp", "execution": "server"},
                      tools={"search": {"inputSchema": {}}})
        tools.clients["web"] = client
        self.assertEqual(tools.describe_mcp("web/search"), {"inputSchema": {}})
        update_configuration(agent, internet_access=False)
        with self.assertRaisesRegex(ArvexError, "disabled"):
            tools.describe_mcp("web/search")

    def test_tool_compaction_and_retrieval_do_not_repeat_the_tool(self):
        trace = ExecutionTrace(self.agent)
        files, provider = Mock(), Mock()
        files.execute.return_value = {"output": "A" * 9000 + "TAIL", "exit_code": 0}
        def respond(instructions, messages, draft, **options):
            if provider.step.call_count == 1:
                return step("execute", ".", "fixture")
            if provider.step.call_count == 2:
                result = json.loads(messages[-1]["content"].split("\n", 1)[1])
                return step("read_artifact", result["artifact"], '{"start":8000,"length":2000}')
            self.assertIn("TAIL", messages[-1]["content"])
            return step("final", text="Done")
        provider.step.side_effect = respond
        self.assertEqual(run_turn(provider, "instructions", [{"role": "user", "content": "request"}],
                                  file_access="none", terminal_access=True, files=files, trace=trace), "Done")
        files.execute.assert_called_once_with("execute", ".", "fixture")

    def test_configuration_limits_are_validated_and_call_budget_is_enforced(self):
        for key, value in (("context_limit", True), ("context_limit", 15999), ("max_model_calls", 33), ("max_model_calls", 0)):
            with self.subTest(key=key, value=value), self.assertRaises(ArvexError):
                update_configuration(self.agent, **{key: value})
        agent = update_configuration(self.agent, context_limit=18000, max_model_calls=2)
        self.assertEqual(configuration(agent)["context_limit"], 18000)
        provider = Mock()
        provider.step.return_value = {"status": "continue", "text": "draft"}
        with self.assertRaisesRegex(ArvexError, "2-step limit"):
            run_turn(provider, "instructions", [{"role": "user", "content": "request"}], file_access="none", files=None, max_model_calls=2)
        self.assertEqual(provider.step.call_count, 2)

    def test_memory_recap_calls_share_budget_and_one_call_uses_local_fallback(self):
        for budget in (1, 2):
            with self.subTest(budget=budget):
                agent = create_agent(f"budget{budget}", self.project)
                agent = update_configuration(agent, max_model_calls=budget, subagents_enabled=False)
                with agent._connect() as db, db:
                    db.executemany("INSERT INTO turns(message, answer) VALUES (?, ?)", [("Earlier question", "Earlier answer")] * 20)
                provider = Mock(model="fixture", last_usage={"input_tokens": 1})
                provider.step.return_value = step("final", text="Done")
                with patch.object(type(agent), "_provider", return_value=provider):
                    self.assertEqual(agent.chat("Newest request"), "Done")
                self.assertEqual(provider.step.call_count, budget)
                self.assertEqual(execution_report(agent)["totals"]["calls"], budget)

    def test_subagent_request_retries_reuse_task_and_conflicts_are_rejected(self):
        child, release = Mock(), Event()
        child.step.side_effect = lambda *a, **k: (release.wait(5), step("final", text="Done"))[1]
        request = {"task": "Explain this algorithm", "request_id": "same-request"}
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            first = session.spawn(request)
            try:
                second = WorkSession(self.agent, None).spawn(request)
                self.assertEqual(first["id"], second["id"])
                with self.assertRaisesRegex(ArvexError, "already bound"):
                    session.spawn({**request, "task": "Different task"})
            finally:
                release.set()
            session.futures[first["id"]].result(timeout=5)
            self.assertEqual(WorkSession(self.agent, None).spawn(request)["id"], first["id"])
            self.assertEqual(child.step.call_count, 1)

    def test_identical_active_readonly_assignments_reuse_worker(self):
        child, release = Mock(), Event()
        child.step.side_effect = lambda *a, **k: (release.wait(5), step("final", text="Done"))[1]
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            first = session.spawn({"task": "Explain the task"})
            try:
                self.assertEqual(session.spawn({"task": "Explain the task"})["id"], first["id"])
            finally:
                release.set()
            session.futures[first["id"]].result(timeout=5)
        self.assertEqual(child.step.call_count, 1)


if __name__ == "__main__":
    unittest.main()

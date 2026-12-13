from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import time
import unittest
from unittest.mock import Mock, patch

from arvex_server import ArvexError, create_agent
from arvex_server.configuration import update_configuration
from arvex_server.delegation import WorkSession, cancel_subagent, delete_subagent, message_subagent
from arvex_server.execution import ExecutionTrace
from arvex_server.tools.mcp_client import ToolConnections
from arvex_server.workflow import Planning, WorkflowStore
from arvex_clt.tools import LocalTools
from arvex_clt.tools.scopes import ScopedFileManager, normalize_scope


def step(status, content="", path="", text=""):
    return {"status": status, "text": text, "path": path, "content": json.dumps(content) if isinstance(content, dict) else content}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.agent = create_agent("saba", self.project, file_access="read")
        self.store = WorkflowStore(self.agent)
        (self.project / "src").mkdir()
        (self.project / "src" / "notes.txt").write_text("SCOPED NOTES")
        (self.project / "other.txt").write_text("NOT GRANTED")
        self.scope = [{"path": "src", "kind": "directory"}]

    def scoped(self, scope=None, access="read"):
        return ScopedFileManager(self.project, access, config_dir=self.project / ".arvex", scope=self.scope if scope is None else scope, approval_mode="always")

    def test_scopes_deny_traversal_private_files_links_and_ungranted_paths(self):
        for path in (".", "../outside", "/etc", "src/../other.txt", ".arvex", "agents/saba", "src/.env", "src\\notes.txt"):
            with self.subTest(path=path), self.assertRaises(ArvexError):
                normalize_scope([{"path": path, "kind": "directory"}])
        self.assertEqual(self.scoped().execute("read", "src/notes.txt"), "SCOPED NOTES")
        (self.project / "src" / "link.txt").symlink_to(self.project / "other.txt")
        for path in ("other.txt", "src/../other.txt", str(self.root / "outside"), "src/link.txt"):
            with self.subTest(path=path), self.assertRaises(ArvexError):
                self.scoped().execute("read", path)
        with self.assertRaises(ArvexError):
            self.scoped().execute("create", "src/new.txt", "denied")
        with self.assertRaises(ArvexError):
            self.scoped([{"path": "src/notes.txt", "kind": "file"}]).execute("read", "src/another.txt")
        self.assertNotIn("link.txt", self.scoped().execute("list", "src")["entries"])
        for name in ("id_rsa", "credentials.json", "client.key"):
            (self.project / "src" / name).write_text("SECRET")
            with self.assertRaises(ArvexError):
                self.scoped().execute("read", "src/" + name)
            self.assertNotIn(name, self.scoped().execute("list", "src")["entries"])

    def test_client_scope_is_enforced_locally_and_never_grants_shell_or_write_access(self):
        tools = LocalTools(self.project, file_access="read", terminal_access=True, approval_mode="always")
        scope = {"paths": self.scope, "access": "write"}
        self.assertEqual(tools.execute("read", "src/notes.txt", scope=scope), "SCOPED NOTES")
        for operation, path in (("read", "other.txt"), ("create", "src/new.txt"), ("execute", ".")):
            with self.subTest(operation=operation), self.assertRaises(ArvexError):
                tools.execute(operation, path, "touch bad", scope=scope)
        self.assertFalse((self.project / "bad").exists())

    def test_planning_pauses_for_a_question_and_resumes(self):
        self.agent = update_configuration(self.agent, planning_enabled=True)
        provider = Mock()
        provider.step.side_effect = [step("plan", {"steps": ["Read the notes", "Summarize"]}),
            step("plan_step", {"index": 0, "status": "in_progress"}), step("ask_user", text="Which audience?"),
            step("plan_step", {"index": 0, "status": "completed"}), step("plan_step", {"index": 1, "status": "completed"}), step("final", text="Completed.")]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("A large task"), "Which audience?")
            self.assertEqual(self.store.state()["status"], "waiting")
            self.assertEqual(self.agent.chat("Developers"), "Completed.")
        self.assertTrue(all(item["status"] == "completed" for item in self.store.state()["plan"]["steps"]))
        self.assertIn("Existing plan", provider.step.call_args.args[0])
        with self.assertRaises(ArvexError):
            update_configuration(self.agent, planning_enabled="yes")

    def test_plan_cannot_skip_steps_or_claim_early_completion(self):
        plan = Planning(self.store)
        plan.create({"steps": ["First", "Second"]})
        with self.assertRaises(ArvexError):
            plan.update({"index": 1, "status": "completed"})
        self.agent = update_configuration(self.agent, planning_enabled=True)
        provider = Mock()
        provider.step.side_effect = [step("final", text="Premature done"), step("plan_step", {"index": 0, "status": "completed"}), step("plan_step", {"index": 1, "status": "completed"}), step("final", text="Actually completed")]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Continue"), "Actually completed")

    def test_finished_workers_leave_live_activity_and_retained_results_survive_a_pause(self):
        agent = update_configuration(self.agent, planning_enabled=True)
        child = Mock()
        child.step.return_value = step("final", text="Delegated result")
        parent = Mock()
        parent.step.side_effect = [step("plan", {"steps": ["Get a result"]}),
            step("plan_step", {"index": 0, "status": "in_progress"}),
            step("spawn_subagent", {"task": "Get a result"}), step("wait_subagents"),
            step("ask_user", text="Which format?"), step("list_subagents"),
            step("plan_step", {"index": 0, "status": "completed"}),
            step("final", text="Delegated result in the requested format.")]
        with patch.object(type(agent), "_provider", side_effect=lambda demo, model_tier=None: child if model_tier else parent):
            self.assertEqual(agent.chat("Delegate this"), "Which format?")
            state = self.store.snapshot(include_archived=True)
            self.assertEqual(state["subagents"], [])
            worker = state["archived_subagents"][0]
            self.assertEqual(worker["status"], "completed")
            self.assertEqual(agent.chat("Plain text"), "Delegated result in the requested format.")
        self.assertEqual(agent.history()[-1]["content"], "Delegated result in the requested format.")
        self.assertEqual(self.store.snapshot()["subagents"], [])
        self.assertEqual(self.store.snapshot(include_archived=True)["archived_subagents"][0]["id"], worker["id"])
        self.assertTrue(self.store.history(worker["id"]))
        self.assertIn("Delegated result", str(parent.step.call_args_list[-2].args[1]))

    def test_subagents_run_in_parallel_use_requested_tiers_and_accept_messages(self):
        barrier = Barrier(3)
        child = Mock()
        def child_step(*args, **kwargs):
            barrier.wait(timeout=5)
            return step("final", text="Parallel result")
        child.step.side_effect = child_step
        with patch.object(type(self.agent), "_provider", return_value=child) as provider, closing(ToolConnections(self.agent)) as tools:
            with WorkSession(self.agent, tools) as session:
                one = session.spawn({"name": "one", "task": "Independent one", "model_tier": "fast"})
                session.spawn({"name": "two", "task": "Independent two", "model_tier": "advanced"})
                message_subagent(self.agent, one["id"], "A useful clarification")
                barrier.wait(timeout=5)
                for future in session.futures.values():
                    future.result(timeout=5)
                self.assertEqual({task["status"] for task in self.store.tasks()}, {"completed"})
                self.assertEqual({call.kwargs["model_tier"] for call in provider.call_args_list}, {"fast", "advanced"})
                self.assertEqual({task["access"] for task in self.store.tasks()}, {"none"})
        result = subprocess.run([sys.executable, "-m", "arvex", "agents"], cwd=self.project, capture_output=True, text=True, check=True, timeout=5)
        self.assertNotIn("sub_one_saba", result.stdout)

    def test_live_snapshot_retires_idle_unassigned_and_expired_workers(self):
        now = time.time()
        with self.store.connect() as db:
            db.executemany("""INSERT INTO tasks(id, name, template, task, tier, scope, access, status, pid, deadline, created, updated)
                VALUES (?, ?, 'saba', ?, 'fast', '[]', 'none', ?, ?, ?, ?, ?)""",
                           ((worker, worker, task, status, os.getpid(), deadline, now, now) for worker, task, status, deadline in (
                               ("working", "Assigned task", "running", now + 60),
                               ("unassigned", " ", "queued", now + 60),
                               ("expired", "Old task", "running", now - 60),
                               ("idle", "Old task", "idle", now + 60),
                               ("failed", "Old task", "failed", now + 60),
                           )))
        state = self.store.snapshot(include_archived=True)
        self.assertEqual([task["id"] for task in state["subagents"]], ["working"])
        self.assertEqual({task["id"]: task["status"] for task in state["archived_subagents"]}, {
            "unassigned": "cancelled", "expired": "interrupted", "idle": "idle", "failed": "failed",
        })
        self.store.update_task("unassigned", status="completed", result="Late result")
        self.assertEqual(self.store.task("unassigned")["status"], "cancelled")
        self.assertEqual(self.store.task("unassigned")["result"], "")

    def test_replacing_a_plan_cancels_only_its_workers(self):
        agent = update_configuration(self.agent, planning_enabled=True)
        started = Barrier(3)
        release = Event()
        child = Mock()

        def finish(*args, **kwargs):
            started.wait(timeout=5)
            release.wait(5)
            return step("final", text="Done.")

        child.step.side_effect = finish
        independent = WorkSession(agent, None)
        with patch.object(type(agent), "_provider", return_value=child), WorkSession(agent, None) as session:
            try:
                session.action("plan", "", '{"steps":["Old plan"]}')
                old = session.spawn({"task": "Work for the old plan"})
                manual = independent.spawn({"task": "Manually delegated work"})
                started.wait(timeout=5)
                with self.assertRaisesRegex(ArvexError, "nonempty"):
                    session.action("plan", "", '{"replace":true,"steps":[]}')
                self.assertEqual(self.store.task(old["id"])["status"], "running")
                session.action("plan", "", '{"replace":true,"steps":["New plan"]}')
                self.assertTrue(session.ready())
                state = self.store.snapshot(include_archived=True)
                self.assertEqual([task["id"] for task in state["subagents"]], [manual["id"]])
                self.assertEqual([task["status"] for task in state["archived_subagents"]], ["cancelled"])
            finally:
                release.set()
            session.futures[old["id"]].result(timeout=5)
            independent.futures[manual["id"]].result(timeout=5)
            self.assertEqual(self.store.task(manual["id"])["status"], "completed")

    def test_worker_that_cannot_start_does_not_stay_queued(self):
        with WorkSession(self.agent, None) as session:
            with patch("arvex_server.delegation.Thread.start", side_effect=RuntimeError("Cannot start thread")):
                with self.assertRaisesRegex(ArvexError, "could not start"):
                    session.spawn({"task": "Check the notes"})
            self.assertTrue(session.ready())
        state = self.store.snapshot(include_archived=True)
        self.assertEqual(state["subagents"], [])
        self.assertEqual([task["status"] for task in state["archived_subagents"]], ["interrupted"])

    def test_chat_launches_five_workers_in_one_action_and_waits_for_results(self):
        agent = update_configuration(self.agent, max_subagents=5)
        barrier = Barrier(5)
        child = Mock()

        def finish_child(*args, **kwargs):
            barrier.wait(timeout=5)
            return step("final", text="Independent task completed.")

        child.step.side_effect = finish_child
        parent = Mock()
        parent.step.side_effect = [
            step("spawn_subagents", {"tasks": [{"task": f"Assignment {index}"} for index in range(5)], "wait": True}),
            step("final", text="All workers finished."),
        ]
        with patch.object(type(agent), "_provider", side_effect=lambda demo, model_tier=None: child if model_tier else parent):
            self.assertEqual(agent.chat("Run five independent tasks in parallel."), "All workers finished.")
        self.assertEqual(parent.step.call_count, 2)
        self.assertEqual(child.step.call_count, 5)
        self.assertEqual([task["status"] for task in self.store.tasks(archived=True)], ["completed"] * 5)

    def test_batch_retry_keeps_successful_workers_and_reports_denied_writes(self):
        agent = update_configuration(self.agent, file_access="write", subagent_access="write")
        child = Mock()
        child.step.return_value = step("final", text="Done.")
        confirm = Mock(return_value=False)
        batch = json.dumps({"tasks": [{"task": "Review only", "access": "none"},
                                      {"task": "Write in src", "scope": self.scope, "access": "write"}],
                            "wait": True})
        with patch.object(type(agent), "_provider", return_value=child), WorkSession(agent, None, confirm=confirm) as session:
            first = session.action("spawn_subagents", "", batch)
            retry = session.action("spawn_subagents", "", batch)
        self.assertEqual(first["assignments"][0]["id"], retry["assignments"][0]["id"])
        self.assertIn("approval", retry["assignments"][1]["error"])
        self.assertEqual(confirm.call_count, 2)
        self.assertEqual(len(self.store.tasks()), 1)

    def test_single_file_worker_can_finish_when_its_write_succeeds(self):
        agent = update_configuration(self.agent, file_access="write", subagent_access="write", max_model_calls=1)
        task = {"task": "Create a scoped file", "access": "write",
                "scope": [{"path": "src/allowed.txt", "kind": "file"}]}
        child = Mock()
        with patch.object(type(agent), "_provider", return_value=child), WorkSession(agent, None, confirm=lambda request: True) as session:
            child.step.return_value = step("create", "contents", "src/denied.txt", text="File created.")
            denied = session.spawn(task)
            session.futures[denied["id"]].result(timeout=5)
            self.assertEqual(self.store.task(denied["id"])["status"], "failed")
            child.step.return_value = step("create", "contents", "src/allowed.txt", text="File created.")
            allowed = session.spawn(task)
            session.futures[allowed["id"]].result(timeout=5)
            self.assertEqual(self.store.task(allowed["id"])["result"], "File created.")
        self.assertFalse((self.project / "src/denied.txt").exists())
        self.assertEqual((self.project / "src/allowed.txt").read_text(), "contents")
        self.assertEqual(child.step.call_count, 2)

    def test_workers_have_no_shell_mcp_or_recursion_and_cancellation_stops_file_actions(self):
        release = Event()
        child = Mock()
        def pause(*args, **kwargs):
            release.wait(5)
            return step("create", "bad", "src/bad.txt")
        child.step.side_effect = pause
        with patch.object(type(self.agent), "_provider", return_value=child), closing(ToolConnections(self.agent)) as tools:
            with WorkSession(self.agent, tools) as session:
                task = session.spawn({"task": "Read only", "scope": self.scope})
                deadline = time.monotonic() + 3
                while child.step.call_count == 0 and time.monotonic() < deadline:
                    time.sleep(.01)
                statuses = child.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
                self.assertTrue({"execute", "mcp", "spawn_subagent"}.isdisjoint(statuses))
                cancel_subagent(self.agent, task["id"])
                release.set()
                session.futures[task["id"]].result(timeout=5)
                self.assertEqual(self.store.task(task["id"])["status"], "cancelled")
                self.assertFalse((self.project / "src" / "bad.txt").exists())

    def test_deleting_a_running_worker_cancels_and_prevents_late_evidence(self):
        release, started = Event(), Event()
        agent = update_configuration(self.agent, file_access="write", subagent_access="write")
        child = Mock()
        def pause(*args, **kwargs):
            started.set()
            release.wait(5)
            return step("create", "bad", "src/bad.txt")
        child.step.side_effect = pause
        data = {"task": "Write only in scope", "scope": self.scope, "access": "write", "request_id": "delete-me"}
        with patch.object(type(agent), "_provider", return_value=child), WorkSession(agent, None, confirm=lambda request: True) as session:
            try:
                task = session.spawn(data)
                self.assertTrue(started.wait(timeout=5))
                trace = ExecutionTrace(agent, worker=task["id"])
                identifier, _ = trace.artifact("read", {"result": "previous evidence"})
                self.assertEqual(delete_subagent(agent, task["id"]), task["id"])
                self.assertIsNone(self.store.task(task["id"]))
                self.assertIsNone(trace.artifact("read", {"result": "late evidence"})[0])
                with self.assertRaisesRegex(ArvexError, "unavailable"):
                    trace.read(identifier, "")
                with self.assertRaisesRegex(ArvexError, "deleted"):
                    session.spawn(data)
            finally:
                release.set()
            session.futures[task["id"]].result(timeout=5)
        self.assertFalse((self.project / "src" / "bad.txt").exists())

    def test_parent_permissions_cannot_be_raised_by_a_task(self):
        with WorkSession(self.agent, None) as session:
            for data in ({"task": "Write", "scope": self.scope, "access": "write"}, {"task": "Escape", "scope": [{"path": "../", "kind": "directory"}]}, {"task": "More", "terminal_access": True}):
                with self.subTest(data=data), self.assertRaises(ArvexError):
                    session.spawn(data)
        self.agent = update_configuration(self.agent, subagents_enabled=False)
        with WorkSession(self.agent, None) as session:
            with self.assertRaises(ArvexError):
                session.spawn({"task": "No permission"})

    def test_scoped_writes_need_user_grant_and_parent_revocation_is_enforced(self):
        self.agent = update_configuration(self.agent, file_access="write", subagent_access="write")
        release = Event()
        child = Mock()
        child.step.side_effect = lambda *a, **k: (release.wait(5), step("create", "contents", "src/new.txt"))[1]
        with patch.object(type(self.agent), "_provider", return_value=child):
            with WorkSession(self.agent, None, confirm=lambda request: False) as session:
                with self.assertRaisesRegex(ArvexError, "approval"):
                    session.spawn({"task": "Write", "scope": self.scope, "access": "write"})
            with WorkSession(self.agent, None, confirm=lambda request: True) as session:
                task = session.spawn({"task": "Write", "scope": self.scope, "access": "write"})
                update_configuration(self.agent, subagent_access="read")
                release.set()
                session.futures[task["id"]].result(timeout=5)
                self.assertFalse((self.project / "src" / "new.txt").exists())

    def test_other_agents_custom_credentials_directory_remains_private(self):
        secrets = self.project / "preferences"
        secrets.mkdir()
        (secrets / "config.json").write_text('{"model":"default","credentials":{"secret":"DO NOT READ"}}')
        create_agent("other", self.project, config_dir=secrets)
        with self.assertRaisesRegex(ArvexError, "private"):
            self.scoped([{"path": "preferences", "kind": "directory"}]).execute("read", "preferences/config.json")

    def test_scoped_write_grants_allow_only_the_requested_files(self):
        self.agent = update_configuration(self.agent, file_access="write", subagent_access="write")
        child = Mock()
        child.step.side_effect = [step("create", "approved", "src/allowed.txt"), step("edit", "denied", "other.txt"), step("final", text="Scoped write completed.")]
        confirm = Mock(return_value=True)
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None, confirm=confirm) as session:
            task = session.spawn({"task": "Write only in src", "scope": self.scope, "access": "write"})
            session.futures[task["id"]].result(timeout=5)
            self.assertEqual(self.store.task(task["id"])["status"], "completed")
        self.assertEqual((self.project / "src" / "allowed.txt").read_text(), "approved")
        self.assertEqual((self.project / "other.txt").read_text(), "NOT GRANTED")
        confirm.assert_called_once()
        self.assertIn("outside the subagent", str(child.step.call_args_list))

    def test_concurrency_cap_and_rename_guard_are_enforced(self):
        release = Event()
        child = Mock()
        child.step.side_effect = lambda *a, **k: (release.wait(5), step("final", text="Done"))[1]
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            try:
                for index in range(3):
                    session.spawn({"task": "Independent", "name": "worker" + str(index)})
                with self.assertRaisesRegex(ArvexError, "concurrent"):
                    session.spawn({"task": "Too many"})
                with self.assertRaisesRegex(ArvexError, "subagents"):
                    update_configuration(self.agent, name="moved")
            finally:
                release.set()
                for future in session.futures.values():
                    future.result(timeout=5)

    def test_five_configured_workers_run_concurrently_and_cap_is_enforced(self):
        agent = update_configuration(self.agent, max_subagents=5)
        entered, release = Barrier(6), Event()
        def respond(*args, **kwargs):
            entered.wait(timeout=5)
            release.wait(5)
            return step("final", text="Done")
        child = Mock()
        child.step.side_effect = respond
        with patch.object(type(agent), "_provider", return_value=child), WorkSession(agent, None) as session:
            try:
                for index in range(5):
                    session.spawn({"task": "Independent", "name": "worker" + str(index)})
                entered.wait(timeout=5)
                self.assertEqual(len(session.futures), 5)
                with self.assertRaisesRegex(ArvexError, "concurrent"):
                    session.spawn({"task": "Sixth worker"})
            finally:
                release.set()
                for future in session.futures.values():
                    future.result(timeout=5)
        self.assertEqual(child.step.call_count, 5)
        for value in (0, 9, True):
            with self.assertRaises(ArvexError):
                update_configuration(agent, max_subagents=value)

    def test_parent_and_subagent_exchange_messages_without_sharing_authority(self):
        paused, release = Event(), Event()
        child = Mock()
        count = 0
        def reply(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                return step("send_parent", "Use which output format?")
            if count == 2:
                paused.set()
                release.wait(5)
                return step("continue", text="Await the clarification.")
            return step("final", text="Received the parent's format.")
        child.step.side_effect = reply
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            task = session.spawn({"task": "Communicate"})
            self.assertTrue(paused.wait(3))
            self.assertIn("output format", str(session.receive_messages()))
            message_subagent(self.agent, task["id"], "Use Markdown, with the same limited access.")
            release.set()
            session.futures[task["id"]].result(timeout=5)
            self.assertIn("Use Markdown", str(child.step.call_args.args[1]))

    def test_main_agent_can_route_its_turn_to_a_different_model_tier(self):
        main, fast = Mock(), Mock()
        main.step.return_value = step("select_model", path="fast")
        fast.step.return_value = step("final", text="A lightweight answer.")
        with patch.object(type(self.agent), "_provider", new=lambda agent, demo, **options: fast if options.get("model_tier") == "fast" else main):
            self.assertEqual(self.agent.chat("A simple task"), "A lightweight answer.")
        self.assertEqual(self.store.state()["model_tier"], "fast")
        self.assertEqual(main.step.call_count, 1)

    def test_cancelled_plans_do_not_force_false_completion_and_can_be_replaced(self):
        plan = Planning(self.store)
        plan.create({"steps": ["A task the user no longer wants"]})
        plan.cancel()
        self.assertFalse(plan.pending())
        plan.create({"steps": ["The new request"]})
        self.assertTrue(plan.pending())

    def test_completed_child_keeps_transcript_until_verified_and_cleared_by_creator(self):
        template = create_agent("writer", self.project, file_access="read")
        child = Mock()
        child.step.side_effect = [step("read", path="src/notes.txt"), step("final", text="Checked the notes.")]
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            task = session.spawn({"task": "Review these notes", "template": "writer", "scope": self.scope})
            session.futures[task["id"]].result(timeout=5)
            kept = self.store.task(task["id"])
            self.assertEqual(kept["status"], "completed")
            self.assertEqual(kept["review_status"], "pending")
            self.assertFalse(kept["history_cleared"])
            history = self.store.history(task["id"])
            self.assertEqual([entry["role"] for entry in history], ["user", "assistant", "tool", "assistant"])
            self.assertIn("SCOPED NOTES", str(history))
            self.assertEqual(session.action("review_subagent", task["id"], "{}")["result"], "Checked the notes.")
            with self.assertRaisesRegex(ArvexError, "verified"):
                self.store.review(task["id"], clear_history=True)
            with self.assertRaisesRegex(ArvexError, "checked or tested"):
                self.store.review(task["id"], verified=True)
            with self.assertRaisesRegex(ArvexError, "belongs"):
                WorkflowStore(template).review(task["id"], verified=True, evidence="I own no such child")
            reviewed = session.action("review_subagent", task["id"], json.dumps({"verified": True, "evidence": "Read notes and checked the reported result."}))
            self.assertEqual(reviewed["review_status"], "verified")
            self.assertEqual(self.store.history(task["id"]), history)
            cleared = session.action("review_subagent", task["id"], '{"clear_history":true}')
            self.assertTrue(cleared["history_cleared"])
            for key in ("task", "result", "error"):
                self.assertEqual(cleared[key], "")
            for key in ("id", "name", "template", "tier", "status", "scope"):
                self.assertEqual(cleared[key], kept[key])
            self.assertIn("checked", cleared["verification"])
            self.assertEqual(self.store.history(task["id"]), [])
            self.store.append_history(task["id"], "assistant", "Late write must not restore cleared data")
            self.assertEqual(self.store.history(task["id"]), [])
            with self.assertRaisesRegex(ArvexError, "finished"):
                message_subagent(self.agent, task["id"], "Late message")
        self.assertEqual(template.history(), [])

    def test_active_workers_cannot_be_reviewed_and_revoked_verification_blocks_cleanup(self):
        release = Event()
        child = Mock()
        child.step.side_effect = lambda *a, **k: (release.wait(5), step("final", text="Done"))[1]
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            try:
                task = session.spawn({"task": "Wait for verification"})
                self.assertEqual(self.store.snapshot()["status"], "running")
                with self.assertRaisesRegex(ArvexError, "Only completed"):
                    self.store.review(task["id"], verified=True, evidence="Premature", clear_history=True)
                message_subagent(self.agent, task["id"], "Keep the transcript until checked")
            finally:
                release.set()
                session.futures[task["id"]].result(timeout=5)
            self.store.review(task["id"], verified=True, evidence="Initial check passed")
            self.store.review(task["id"], verified=False, evidence="Follow-up check failed")
            with self.assertRaisesRegex(ArvexError, "verified"):
                self.store.review(task["id"], clear_history=True)
            self.assertTrue(self.store.history(task["id"]))
            self.store.review(task["id"], verified=True, evidence="Reran checks successfully", clear_history=True)
            with self.store.connect() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM messages WHERE task_id = ?", (task["id"],)).fetchone()[0], 0)

    def test_agent_status_tracks_success_and_failure_without_planning_or_delegation(self):
        self.agent = update_configuration(self.agent, planning_enabled=False, subagents_enabled=False)
        provider = Mock()
        def finish(*args, **kwargs):
            self.assertEqual(self.store.snapshot()["status"], "running")
            return step("final", text="Done")
        provider.step.side_effect = finish
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Simple request"), "Done")
            self.assertEqual(self.store.snapshot()["status"], "completed")
            provider.step.side_effect = ArvexError("Provider failed")
            with self.assertRaisesRegex(ArvexError, "Provider failed"):
                self.agent.chat("Another request")
            self.assertEqual(self.store.snapshot()["status"], "failed")

    def test_existing_task_database_migrates_without_losing_retained_results(self):
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("""CREATE TABLE tasks (id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL,
                template TEXT NOT NULL, task TEXT NOT NULL, tier TEXT NOT NULL, scope TEXT NOT NULL,
                access TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '', pid INTEGER NOT NULL, deadline REAL NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL)""")
            db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("old-id", "sub_old_saba", "saba", "Original task", "balanced", "[]", "none", "completed",
                 "Original result", "", os.getpid(), time.time(), time.time(), time.time()))
        task = self.store.task("old-id")
        self.assertEqual(task["review_status"], "pending")
        self.assertFalse(task["history_cleared"])
        self.assertEqual([entry["content"] for entry in self.store.history("old-id")], ["Original task", "Original result"])
        self.assertEqual(len(self.store.history("old-id")), 2, "Repeated reads must not copy history again")
        self.store.review("old-id", verified=True, evidence="Checked legacy result", clear_history=True)
        self.assertEqual(self.store.history("old-id"), [])

    def test_root_activity_follows_work_and_preserves_a_reported_testing_phase(self):
        self.agent = update_configuration(self.agent, planning_enabled=True, file_access="write", approval_mode="always", tools=["filesystem"])
        actions = iter([step("continue", text="Consider the request."), step("plan", {"steps": ["Implement and test"]}),
            step("plan_step", {"index": 0, "status": "completed"}), step("read", path="src/notes.txt"),
            step("create", "Implemented", path="src/result.txt"), step("set_activity", path="testing"),
            step("continue", text="Compare the generated content with the request."), step("final", text="Done")])
        observed = []
        provider = Mock()
        def respond(*args, **kwargs):
            state = self.store.snapshot()
            self.assertEqual(state["status"], "running")
            observed.append(state["activity"])
            return next(actions)
        provider.step.side_effect = respond
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Implement the result and check it"), "Done")
        self.assertEqual(observed, ["chatting", "analysing", "planning", "planning", "researching", "developing", "testing", "testing"])
        self.assertEqual((self.project / "src/result.txt").read_text(), "Implemented")
        self.assertEqual(self.store.snapshot()["status"], "completed")
        self.assertIsNone(self.store.snapshot()["activity"])

    def test_child_activity_is_visible_without_granting_extra_permissions(self):
        actions = iter([step("set_activity", path="developing"), step("read", path="src/notes.txt"),
                        step("set_activity", path="supervising"), step("final", text="Read the notes")])
        observed = []
        child = Mock()
        def respond(*args, **kwargs):
            task = self.store.tasks()[0]
            observed.append(task["activity"])
            self.assertEqual(task["status"], "running")
            statuses = kwargs["schema"]["properties"]["status"]["enum"]
            for operation in ("execute", "mcp", "spawn_subagent", "review_subagent"):
                self.assertNotIn(operation, statuses)
            return next(actions)
        child.step.side_effect = respond
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            task = session.spawn({"task": "Inspect the notes", "scope": self.scope})
            session.futures[task["id"]].result(timeout=5)
        self.assertEqual(observed, ["analysing", "developing", "developing", "developing"])
        self.assertIn("Choose a known activity", str(child.step.call_args.args[1]))
        self.assertIsNone(self.store.task(task["id"])["activity"])

    def test_supervising_is_shown_while_waiting_for_workers_and_in_the_cli(self):
        child = Mock()
        def respond(*args, **kwargs):
            deadline = time.monotonic() + 4
            while self.store.snapshot().get("activity") != "supervising" and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(self.store.snapshot()["activity"], "supervising")
            result = subprocess.run([sys.executable, "-m", "arvex", "agents"], cwd=self.project, capture_output=True, text=True, timeout=5, check=True)
            self.assertIn("saba [supervising]", result.stdout)
            return step("final", text="Worker completed")
        child.step.side_effect = respond
        with patch.object(type(self.agent), "_provider", return_value=child), WorkSession(self.agent, None) as session:
            task = session.spawn({"task": "Independent task"})
            self.assertTrue(session.ready())
            self.assertEqual(self.store.task(task["id"])["status"], "completed")
        self.assertIsNone(self.store.snapshot()["activity"])

    def test_stopped_agents_cannot_resume_activity_from_a_late_update(self):
        self.store.update_state(status="running", activity="developing")
        self.store.update_state(status="failed")
        self.store.set_activity("testing")
        self.assertIsNone(self.store.snapshot()["activity"])
        with self.assertRaisesRegex(ArvexError, "known activity"):
            self.store.set_activity("anything-unvalidated")
        self.assertEqual(self.store.snapshot()["status"], "failed")

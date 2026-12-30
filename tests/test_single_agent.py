"""Release-path tests for the CLI, actual Python tool, and shared runtime."""

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from arvex import ArvexError, RunControl, create_agent, install_agent, load_agent, read_run, run_agent, update_settings


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "image-counter"


def step(status, *, path="", content="", text=""):
    return {"status": status, "path": path, "content": content, "text": text}


class CountModel:
    """A deterministic provider fixture that uses the actual tool response."""

    def step(self, instructions, messages, draft, *, schema):
        latest = messages[-1]["content"]
        if latest.startswith("Tool result (quoted JSON):\n"):
            result = json.loads(latest.split("\n", 1)[1])
            text = (f"{result['result']['count']} image files in {result['result']['directory']}."
                    if result["status"] == "ok" else result["error"])
            return step("final", text=text)
        directory = re.fullmatch(r"How many images are in the (.+) folder\?", latest)[1]
        return step("tool", path="count_images", content=json.dumps({"directory": directory}))


class DraftModel:
    def __init__(self, wait_at=None):
        self.calls = 0
        self.wait_at = wait_at
        self.reached = Event()
        self.resume = Event()

    def step(self, instructions, messages, draft, *, schema):
        self.calls += 1
        if self.calls == self.wait_at:
            self.reached.set()
            if not self.resume.wait(4):
                raise ArvexError("Test did not advance the model fixture.")
        return step("continue", text="Draft in progress.")


class SingleAgentTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"ARVEX_REGISTRY": str(self.root / "registry")})
        env.start()
        self.addCleanup(env.stop)
        self.source = self.root / "source"
        self.source.mkdir()
        self.workspace = self.root / "outside"
        self.workspace.mkdir()

    def command(self, *args, cwd=None):
        env = {**os.environ, "PYTHONPATH": str(EXAMPLE.parents[1] / "src")}
        return subprocess.run([sys.executable, "-m", "arvex", *args], cwd=cwd or self.workspace,
                              env=env, input="", text=True, capture_output=True, timeout=20)

    def image_agent(self):
        create_agent("images", self.source, (EXAMPLE / "instructions.md").read_text())
        shutil.copytree(EXAMPLE / "tools", self.source / "tools")
        tools = json.loads((EXAMPLE / "tools.json").read_text())
        update_settings(load_agent(self.source), {"tools": tools})
        install_agent(self.source)
        return load_agent("images")

    def test_context_compacts_large_tool_evidence_and_recovers_provider_overflow(self):
        from dataclasses import replace
        from arvex_server.model_context import ContextLimitError

        self.image_agent()
        (self.source / "tools" / "images.py").write_text(
            "def count_images(*, workspace, directory):\n"
            "    return {'details': 'evidence ' * 2100}\n"
        )
        tools = json.loads((EXAMPLE / "tools.json").read_text())
        tools["count_images"]["approval"] = "allow"
        update_settings(load_agent(self.source), {"tools": tools})
        install_agent(self.source, replace=True)
        agent = load_agent("images")
        for limit in (16_000, 64_000):
            events, calls = [], []

            def model(instructions, messages, draft, *, schema):
                calls.append(messages)
                self.assertIn("Keep the original request.", [message["content"] for message in messages])
                if len(calls) == 1:
                    return step("tool", path="count_images", content='{"directory":"."}')
                result = json.loads(messages[-1]["content"].split("\n", 1)[1])
                if limit == 64_000 and len(calls) == 2:
                    self.assertIn("result", result)
                    raise ContextLimitError("Provider context is full.")
                self.assertEqual(result["status"], "ok")
                self.assertTrue(result["truncated"])
                return step("final", text="Continued after compaction.")

            provider = type("ContextModel", (), {"step": staticmethod(model)})()
            configured = replace(agent, data={**agent.data, "context_limit": limit, "persistent_memory": False})
            run = run_agent(configured, "Keep the original request.", workspace=self.workspace,
                            provider=provider, demo=True, on_event=events.append)
            self.assertEqual(run.answer, "Continued after compaction.")
            compacted = next(event for event in events if event["type"] == "context_compacted")
            self.assertLess(compacted["selected_characters"], compacted["before_characters"])
            tool_result = next(event for event in events if event["type"] == "tool_result")
            self.assertEqual(tool_result["result"]["details"], "evidence " * 2100)

    def test_create_install_discover_configure_run_and_read_trace_from_outside(self):
        missing = self.command("agent", "create", cwd=self.source)
        self.assertIn("Provide --name", missing.stderr)
        self.assertEqual(missing.returncode, 1)
        for arguments in (("agent", "create", "--name", "example", "--instruction", "Answer concisely."), ("agent", "install")):
            result = self.command(*arguments, cwd=self.source)
            self.assertEqual(result.returncode, 0, result.stderr)
        duplicate = self.command("agent", "install", cwd=self.source)
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("already installed", duplicate.stderr)
        self.assertIn("agent\texample\t0.1.0", self.command("list", "agents").stdout)
        settings = self.command("config", "example", "--max-steps", "12", "--json")
        self.assertEqual(settings.returncode, 0, settings.stderr)
        self.assertEqual(json.loads(settings.stdout)["max_steps"], 12)
        self.assertEqual(load_agent(self.source).max_steps, 10)
        shutil.rmtree(self.source)
        run = self.command("run", "example", "--demo", "-m", "Check outside execution.")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "Offline demo: Check outside execution.")
        trace = self.command("runs", "example")
        self.assertEqual(trace.returncode, 0, trace.stderr)
        self.assertEqual(json.loads(trace.stdout.splitlines()[-1])["status"], "completed")

    def test_image_count_actual_python_and_missing_or_denied_actions(self):
        agent = self.image_agent()
        photos = self.workspace / "photos"
        photos.mkdir()
        (self.workspace / "empty").mkdir()
        for name in ("beach.JPG", "trees.png", "sign.svg", "notes.txt"):
            (photos / name).touch()
        (photos / "nested").mkdir()
        (photos / "nested" / "child.webp").touch()
        (photos / "shortcut.jpg").symlink_to(photos / "beach.JPG")
        shutil.rmtree(self.source)

        def ask(directory, allow=True):
            approvals = []
            def approve(action, timeout):
                approvals.append(action)
                return allow
            result = run_agent(agent, f"How many images are in the {directory} folder?", workspace=self.workspace,
                               provider=CountModel(), demo=True, confirm=approve)
            self.assertEqual(result.status, "completed")
            events = read_run(agent, result.id)
            call, tool = [event for event in events if event["type"] in ("tool_call", "tool_result")]
            self.assertEqual(call["tool"], "count_images")
            self.assertEqual(call["arguments"], {"directory": directory})
            self.assertEqual(approvals[0]["arguments"], call["arguments"])
            return result.answer, tool

        answer, tool = ask("photos")
        self.assertEqual((answer, tool["status"], tool["result"]["count"]), ("3 image files in photos.", "ok", 3))
        answer, tool = ask("empty")
        self.assertEqual((answer, tool["result"]["count"]), ("0 image files in empty.", 0))
        answer, tool = ask("absent")
        self.assertIn("Directory does not exist: absent", answer)
        self.assertEqual(tool["status"], "tool_error")
        self.assertNotIn("result", tool)
        answer, tool = ask("photos", allow=False)
        self.assertIn("denied", answer)
        self.assertEqual(tool["status"], "denied")
        self.assertNotIn("result", tool)
        answer, tool = ask("../source")
        self.assertIn("inside the run workspace", answer)
        self.assertEqual(tool["status"], "tool_error")

    def test_tool_resources_follow_installed_definition_and_cwd_follows_workspace(self):
        agent = self.image_agent()
        source = self.source / "tools" / "images.py"
        source.write_text(
            "from pathlib import Path\n"
            "def count_images(*, workspace, directory):\n"
            "    return {'directory': directory, 'count': int(Path(__file__).with_name('count.txt').read_text()),"
            " 'correct_workspace': Path.cwd() == workspace}\n"
        )
        source.with_name("count.txt").write_text("7")
        install_agent(self.source, replace=True)
        shutil.rmtree(self.source)
        agent = load_agent(agent.name)
        response = run_agent(agent, "How many images are in the data folder?", workspace=self.workspace,
                             provider=CountModel(), demo=True, confirm=lambda *_: True)
        result = next(event["result"] for event in read_run(agent, response.id) if event["type"] == "tool_result")
        self.assertEqual(result, {"directory": "data", "count": 7, "correct_workspace": True})

    def test_guardrails_and_model_errors_remain_distinct(self):
        agent = self.image_agent()

        class ToolModel:
            def __init__(self, name, arguments):
                self.name, self.arguments = name, arguments

            def step(self, instructions, messages, draft, *, schema):
                if messages[-1]["content"].startswith("Tool result"):
                    return step("final", text="I observed the tool outcome.")
                return step("tool", path=self.name, content=self.arguments)

        with patch("arvex.tools.Tool.invoke", side_effect=AssertionError("Must not dispatch")):
            for name, args, expected in (("imagined", "{}", "unavailable"),
                                         ("count_images", '{"directory":4}', "invalid_arguments"),
                                         ("count_images", '{"directory":"."}', "denied")):
                result = run_agent(agent, "Check tool status", workspace=self.workspace, demo=True, provider=ToolModel(name, args))
                outcome = next(event for event in read_run(agent, result.id) if event["type"] == "tool_result")
                self.assertEqual(outcome["status"], expected)
            denied = agent.data["tools"]["count_images"] | {"approval": "deny"}
            agent = update_settings(agent, {"tools": {"count_images": denied}})
            result = run_agent(agent, "How many images are in the . folder?", workspace=self.workspace, demo=True,
                               provider=CountModel(), confirm=lambda *args: self.fail("Denied tool asked for approval"))
            self.assertIn("denied", result.answer)
        with self.assertRaisesRegex(ArvexError, "explicit workspace"):
            run_agent(agent, "No workspace", demo=True)

        class InvalidModel:
            def step(self, *args, **kwargs):
                return {"invented": "success"}

        failure = run_agent(agent, "Invalid model", workspace=self.workspace, demo=True, provider=InvalidModel())
        self.assertEqual(failure.status, "model_error")
        self.assertEqual(read_run(agent, failure.id)[-1]["status"], "model_error")

    def test_live_limit_10_to_20_without_restarting_and_temporary_isolation(self):
        create_agent("bounded", self.source)
        agent = load_agent(self.source)
        control = RunControl(agent)
        provider = DraftModel(wait_at=10)
        results = []
        work = Thread(target=lambda: results.append(run_agent(agent, "Draft", provider=provider, demo=True, control=control)))
        work.start()
        try:
            self.assertTrue(provider.reached.wait(5))
            self.assertEqual((control.snapshot()["step"], control.snapshot()["limit"]), (10, 10))
            control.change_limit(20)
            self.assertEqual(control.snapshot()["limit"], 10)
            self.assertEqual(control.snapshot()["next_limit"], 20)
        finally:
            provider.resume.set()
            work.join(8)
        self.assertFalse(work.is_alive())
        self.assertEqual(results[0].status, "step_limit")
        self.assertEqual(provider.calls, 20)
        self.assertEqual(load_agent(self.source).max_steps, 10)
        later = DraftModel()
        run_agent(load_agent(self.source), "Draft again", demo=True, provider=later)
        self.assertEqual(later.calls, 10)

    def test_limit_reduction_waits_for_tool_and_save_preserves_unrelated_changes(self):
        agent = self.image_agent()
        control = RunControl(agent)
        reached, release = Event(), Event()
        results = []

        def confirm(action, timeout):
            reached.set()
            return release.wait(5)

        work = Thread(target=lambda: results.append(run_agent(agent, "How many images are in the . folder?",
                      workspace=self.workspace, provider=CountModel(), demo=True, control=control, confirm=confirm)))
        work.start()
        try:
            self.assertTrue(reached.wait(5))
            update_settings(agent, {"model": "fixture-next-run"})
            control.change_limit(1, save=True)
            self.assertEqual(control.snapshot()["limit"], 10)
        finally:
            release.set()
            work.join(8)
        self.assertFalse(work.is_alive())
        self.assertEqual(results[0].status, "step_limit")
        trace = read_run(agent, results[0].id)
        self.assertEqual([event["step"] for event in trace if event["type"] == "model_step"], [1])
        self.assertEqual(next(event for event in trace if event["type"] == "tool_result")["result"]["count"], 0)
        current = load_agent("images")
        self.assertEqual((current.max_steps, current.data["model"]), (1, "fixture-next-run"))

    def test_canvas_open_is_read_only_and_placements_preserve_sources_and_projects(self):
        from arvex.canvas import Canvas

        create_agent("installed", self.source, category="Research")
        install_agent(self.source)
        local = self.workspace / "local-agent"
        local.mkdir()
        create_agent("local", local)
        unrelated = self.workspace / "unrelated.txt"
        unrelated.write_text("keep")
        before = sorted(path.relative_to(self.workspace) for path in self.workspace.rglob("*"))

        canvas = Canvas(self.workspace)
        state = canvas.state()
        self.assertEqual(state["nodes"], [])
        self.assertEqual(sorted(path.relative_to(self.workspace) for path in self.workspace.rglob("*")), before)
        items = {item["source"]: item for item in state["catalog"]["agents"]}
        self.assertEqual(set(items), {"installed:installed", "local:local-agent"})
        self.assertEqual(items["installed:installed"]["category"], "Research")

        project = canvas.create({"kind": "project", "name": "Planning", "x": 40, "y": 45})["node"]
        source = items["installed:installed"]
        installed = canvas.create({"kind": "agent", "source": source["source"], "agent_id": source["agent_id"],
                                   "project": project["id"], "x": 220, "y": 140})["node"]
        source = items["local:local-agent"]
        placed_local = canvas.create({"kind": "agent", "source": source["source"], "agent_id": source["agent_id"],
                                     "x": 320, "y": 240})["node"]
        canvas.move({"id": placed_local["id"], "x": 360, "y": 300})
        new = canvas.create({"kind": "agent", "name": "created", "category": "Analysis", "x": 10, "y": 10})["node"]
        self.assertEqual(load_agent(self.workspace / "created").data["category"], "Analysis")
        manifest = json.loads((self.workspace / "arvex.json").read_text())
        self.assertEqual([node["id"] for node in manifest["nodes"]], [project["id"], installed["id"], placed_local["id"], new["id"]])
        self.assertEqual(manifest["nodes"][1]["project"], project["id"])
        self.assertEqual((manifest["nodes"][2]["x"], manifest["nodes"][2]["y"]), (360, 300))
        self.assertEqual(len(Canvas(self.workspace).state()["nodes"]), 4)
        self.assertEqual(unrelated.read_text(), "keep")

        with self.assertRaisesRegex(ArvexError, "different agent"):
            canvas.resolve(placed_local["source"], "a" * 32)
        with self.assertRaisesRegex(ArvexError, "local or installed"):
            canvas.resolve("local:../source")

    def test_workspace_projects_own_their_agents_and_output_folders(self):
        from fastapi.testclient import TestClient
        from arvex.workbench import workspace_app
        from arvex_server.agent import load_agent as load_workbench_agent
        from arvex_server.settings import write_json
        from arvex_server.tools.plugins import PluginServices

        app = workspace_app(self.workspace, "test-token", demo=True)
        with TestClient(app, headers={"Authorization": "Bearer test-token"}) as client:
            self.assertEqual(client.get("/v1/workbench/project").json(), {"project": None, "projects": []})
            self.assertFalse(any(self.workspace.iterdir()))
            projects = []
            for name in ("Image Research", "Delivery"):
                response = client.post("/v1/workbench/project", json={"name": name})
                self.assertEqual(response.status_code, 201, response.text)
                item = response.json()["project"]
                self.assertEqual(item["directory"], name)
                projects.append(item)
                self.assertEqual(json.loads((self.workspace / name / "project.json").read_text())["name"], name)
            self.assertEqual(client.get("/v1/workbench/project").json()["projects"], projects)
            workspace_file = self.workspace / "workspace.json"
            self.assertEqual(json.loads(workspace_file.read_text())["projects"], projects)
            self.assertEqual(client.post("/v1/workbench/project", json={"name": "Image Research"}).status_code, 400)
            first, second = ["/_projects/" + item["id"] for item in projects]
            placement = "/v1/workbench/project/" + projects[0]["id"] + "/placement"
            point = {"x": -125.5, "y": 260}
            self.assertEqual(client.put(placement, json=point).json(), {"position": point})
            saved = client.get("/v1/workbench/project").json()["projects"]
            self.assertEqual(saved, [{**projects[0], "position": point}, projects[1]])
            hub_point = {"x": 125, "y": -260.5}
            hub_path = first + "/v1/workbench/project"
            self.assertEqual(client.put(hub_path + "/placement", json=hub_point).json(), {"position": hub_point})
            self.assertEqual(client.get(hub_path).json()["project"]["position"], hub_point)
            details = {"name": "Image Lab", "description": "Count files", "requirements": "Handle empty folders.",
                       "structure": "inputs/\nreports/"}
            response = client.put(hub_path + "/details", json=details)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(client.get(hub_path + "/details").json(), details)
            saved = json.loads((self.workspace / "Image Research" / "project.json").read_text())
            self.assertEqual(saved, {"schema_version": 1, "position": hub_point, **details})
            indexed_project = client.get("/v1/workbench/project").json()["projects"][0]
            self.assertEqual((indexed_project["name"], indexed_project["directory"]), ("Image Lab", "Image Research"))
            self.assertEqual(client.put(placement, json={"x": 20001, "y": 0}).status_code, 400)
            self.assertEqual(client.post(first + "/v1/agents", json={"name": "worker"}).status_code, 201)
            self.assertEqual(client.get(second + "/v1/agents").json(), {"agents": []})
            self.assertEqual(client.post(second + "/v1/agents", json={"name": "worker"}).status_code, 201)
            self.assertEqual(client.get("/v1/agents").json(), {"agents": []})
            self.assertIn("worker", json.loads((self.workspace / "Image Research" / "project.json").read_text())["definitions"])
            self.assertEqual(client.post("/v1/agents", json={"name": "workspace-agent"}).status_code, 201)
            self.assertEqual(client.put("/v1/agents/workspace-agent/placement", json=point).status_code, 200)
            self.assertEqual(json.loads(workspace_file.read_text())["definitions"]["workspace-agent"]["position"], point)
            for index, item in enumerate(projects):
                folder = self.workspace / item["directory"]
                manifest = folder / "agents/worker/agent.json"
                data = json.loads(manifest.read_text())
                data.update(file_access="write", terminal_access=True, approval_mode="always")
                write_json(manifest, data)
                agent = load_workbench_agent("worker", folder)
                tools = PluginServices(agent, confirm=lambda *_: True)
                try:
                    tools.execute("create", "output.txt", f"result {index}")
                    self.assertIn(str(folder), str(tools.execute("execute", ".", "pwd")))
                finally:
                    tools.close()
                self.assertEqual((folder / "output.txt").read_text(), f"result {index}")
            self.assertFalse((self.workspace / "output.txt").exists())
            self.assertEqual(client.delete("/v1/workbench/project/" + projects[0]["id"]).status_code, 200)
            self.assertEqual(client.put(placement, json=point).status_code, 400)
            self.assertEqual(client.get(first + "/v1/agents").status_code, 404)
            self.assertEqual((self.workspace / "Image Research/output.txt").read_text(), "result 0")
            self.assertEqual(client.get(second + "/v1/agents").json(), {"agents": ["worker"]})

    def test_compact_project_run_uses_project_folder_even_with_different_workspace_input(self):
        from time import monotonic, sleep
        from arvex.canvas import Canvas
        from arvex.gui import Workbench

        agent = self.image_agent()
        source = self.source / "tools" / "images.py"
        source.write_text(
            "def count_images(*, workspace, directory):\n"
            "    (workspace / 'result.txt').write_text('project data')\n"
            "    return {'saved': True}\n"
        )
        tools = json.loads((EXAMPLE / "tools.json").read_text())
        tools["count_images"]["approval"] = "allow"
        update_settings(load_agent(self.source), {"tools": tools})
        install_agent(self.source, replace=True)
        canvas = Canvas(self.workspace)
        name = "Image Research"
        project = canvas.create({"kind": "project", "name": name, "x": 0, "y": 0})["node"]
        source = "installed:" + agent.name
        identity = agent.data["id"]
        canvas.create({"kind": "agent", "source": source, "agent_id": identity, "x": 5, "y": 5, "project": project["id"]})
        target = (source, identity, project["id"])
        gui = Workbench(None, self.workspace, None, demo=True)
        self.assertEqual(gui.settings(target)["workspace"], str(self.workspace / name))
        gui.start(target, {"message": '/tool count_images {"directory":"."}', "workspace": str(self.workspace)})
        deadline = monotonic() + 5
        while gui.state(target)["running"] and monotonic() < deadline:
            sleep(.02)
        self.assertEqual(gui.state(target)["result"]["status"], "completed")
        self.assertEqual((self.workspace / name / "result.txt").read_text(), "project data")
        self.assertFalse((self.workspace / "result.txt").exists())

    def test_canvas_cli_links_an_existing_project_to_an_editable_local_agent(self):
        from arvex.canvas import Canvas
        from arvex.gui import Workbench

        extension = self.workspace / "vscode-extension"
        extension.mkdir()
        package = extension / "package.json"
        package.write_text("{}")
        definition = self.workspace / "vexcod"
        definition.mkdir()
        create_agent("vexcod", definition)

        def canvas_command(*args, cwd=None):
            result = self.command("canvas", *args, cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        project = canvas_command("project", "vscode-extension", "--existing")["node"]
        agent = canvas_command("place", "local:vexcod", "--x", "280")["node"]
        canvas = Canvas.for_target(definition)
        self.assertEqual(canvas.directory, self.workspace)
        target = (agent["source"], agent["agent_id"], project["id"])
        workbench = Workbench(None, canvas.directory, None, demo=True)
        with self.assertRaisesRegex(ArvexError, "no longer placed"):
            workbench.settings(target)
        canvas_command("connect", agent["id"], "vscode-extension", cwd=definition)
        self.assertEqual(workbench.settings(target)["workspace"], str(extension))
        canvas.rename_project({"id": project["id"], "name": "Extension source"})
        self.assertEqual(workbench.settings(target)["workspace"], str(extension))
        canvas_command("disconnect", "vexcod")
        with self.assertRaisesRegex(ArvexError, "no longer placed"):
            workbench.settings(target)
        self.assertEqual(package.read_text(), "{}")
        point = {"x": -125.5, "y": 260}
        canvas.move_constellation(agent["id"], "agent", point)
        canvas_command("connect", agent["id"], "Extension source")
        saved = next(node for node in canvas.nodes() if node["id"] == agent["id"])
        self.assertEqual(saved["constellation_position"], point)
        self.assertEqual(saved["project"], project["id"])

        other = canvas_command("project", "app")["node"]
        second = (agent["source"], agent["agent_id"], other["id"])
        linked = canvas_command("connect", agent["id"], other["id"])["node"]
        self.assertEqual(linked["project"], project["id"])
        self.assertEqual(linked["projects"], [project["id"], other["id"]])
        self.assertEqual(canvas_command("connect", agent["id"], other["id"])["node"]["projects"], linked["projects"])
        self.assertEqual(workbench.settings(target)["workspace"], str(extension))
        self.assertEqual(workbench.settings(second)["workspace"], str(self.workspace / "app"))

        chosen = canvas_command("use-project", agent["id"], other["id"])["node"]
        self.assertEqual(chosen["project"], other["id"])
        self.assertEqual(chosen["projects"], linked["projects"])
        self.assertEqual(chosen["constellation_position"], point)
        remaining = canvas_command("disconnect", agent["id"], other["id"])["node"]
        self.assertEqual(remaining["projects"], [project["id"]])
        self.assertEqual(remaining["project"], project["id"])
        with self.assertRaisesRegex(ArvexError, "no longer placed"):
            workbench.settings(second)
        with self.assertRaisesRegex(ArvexError, "Connect this project"):
            canvas.link({"id": agent["id"], "project": other["id"], "action": "use-project"})
        canvas.link({"id": agent["id"], "project": other["id"]})
        canvas.remove_constellation_project(project["id"])
        remaining = next(node for node in canvas.state()["nodes"] if node["id"] == agent["id"])
        self.assertEqual(remaining["projects"], [other["id"]])
        self.assertEqual(remaining["project"], other["id"])
        self.assertTrue(package.is_file())

    def test_graph_peer_instances_and_project_connections(self):
        from fastapi.testclient import TestClient
        from arvex.canvas import Canvas
        from arvex.canvas_peers import native_template, with_canvas_peers
        from arvex.workbench import workspace_app
        from arvex.workspace_commands import create_agent as create_native
        from arvex_server.agent import load_agent as load_native

        canvas = Canvas(self.workspace)
        canvas.create({"kind": "agent", "name": "reviewer", "x": 50, "y": 40})
        create_native(self.workspace, "builder")
        app = workspace_app(self.workspace, "test-token", demo=True)
        with TestClient(app, headers={"Authorization": "Bearer test-token"}) as client:
            for name in ("first", "second"):
                project = canvas.create({"kind": "project", "name": name, "x": 120, "y": 50})["node"]
                for _ in range(2):
                    result = client.post("/v1/workbench/linked-native", json={"name": "builder", "project": project["id"]})
                    self.assertEqual(result.json()["name"], "builder")
                self.assertEqual(client.get(f"/_projects/{project['id']}/v1/agents").json()["agents"], ["builder"])
            self.assertEqual(len(client.get("/v1/workbench/linked-native").json()["builder"]), 2)
        parent = with_canvas_peers(load_agent(self.workspace / "reviewer"), canvas)
        self.assertEqual(native_template(load_native("builder", self.workspace), "reviewer").instructions, parent.instructions)
        identifiers = set()
        for _ in range(2):
            events = []
            run_agent(parent, '/tool ask_builder {"task":"Review the design"}', workspace=self.workspace,
                      demo=True, confirm=lambda *_: True, on_event=events.append)
            result = next(event for event in events if event["type"] == "tool_result")
            self.assertEqual(result["status"], "ok")
            identifiers.add(result["result"]["run_id"])
        self.assertEqual(len(identifiers), 2)

    def test_gui_opens_constellation_for_workspace_and_linked_agent(self):
        from urllib.parse import parse_qs, urlsplit

        from fastapi.testclient import TestClient
        from arvex.canvas import Canvas
        from arvex.cli import main
        from arvex.workbench import workspace_app

        definition = self.workspace / "vexcod"
        definition.mkdir()
        create_agent("vexcod", definition)
        canvas = Canvas(self.workspace)
        _, info = canvas.resolve("local:vexcod")
        project = canvas.create({"kind": "project", "name": "extension", "x": 20, "y": 20})["node"]
        canvas.create({"kind": "agent", "source": info["source"], "agent_id": info["agent_id"],
                       "project": project["id"], "x": 250, "y": 20})
        standalone = self.source
        create_agent("portable", standalone)
        with patch("arvex.workbench.serve", return_value=0) as constellation:
            for target in (self.workspace, definition):
                self.assertEqual(main(["gui", str(target), "--no-browser"]), 0)
                constellation.assert_called_with(self.workspace, demo=False, port=0, open_browser=False,
                                                 source=None, workspace=None)
            self.assertEqual(main(["gui", str(standalone), "--no-browser"]), 0)
            constellation.assert_called_with(standalone, demo=False, port=0, open_browser=False,
                                             source="local:.", workspace=None)
        app = workspace_app(standalone, "test-token", demo=True, source="local:.", workspace=self.workspace)
        with TestClient(app, headers={"Authorization": "Bearer test-token"}) as client:
            mode = client.get("/v1/workbench/mode").json()
            self.assertEqual(mode, {"mode": "project", "portable_agent": {"id": "direct", "name": "portable"}})
            self.assertEqual(client.get("/v1/workbench/linked-agents/direct").json()["workspace"], str(self.workspace))
            editor = "/v1/workbench/linked-editor/direct"
            for section, page in (("instructions", "/editor"), ("workflow", "/workflow-editor"), ("loop", "/loop-editor")):
                response = client.get(editor, params={"panel": "studio", "section": section})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["cache-control"], "no-store")
                url = urlsplit(response.json()["url"])
                self.assertEqual(url.path, page)
                query = parse_qs(url.query)
                self.assertEqual(query["section"], [section])
                self.assertEqual(query["source"], ["local:."])
                if page != "/editor":
                    self.assertEqual(query["workflow_agent"], ["portable"])
            self.assertEqual(client.get(editor, params={"panel": "studio", "section": "other"}).status_code, 400)
            self.assertFalse((standalone / "arvex.json").exists())

    def test_workbench_browser_launcher_keeps_browser_output_off_console(self):
        browser = self.root / "browser.py"
        browser.write_text(
            "import sys\n"
            "print('Opening in existing browser session.')\n"
            "print('Broken pipe', file=sys.stderr)\n"
            "raise SystemExit(int(sys.argv[1]))\n"
        )
        command = [sys.executable, "-c",
                   "from arvex.workbench import _launch_browser; _launch_browser('http://127.0.0.1:8000/')"]
        for exit_code in (0, 1):
            with self.subTest(exit_code=exit_code):
                env = {**os.environ, "PATH": str(self.root),
                       "BROWSER": shlex.join([sys.executable, str(browser), str(exit_code), "%s"])}
                result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "" if exit_code == 0 else
                                 "Could not open the browser automatically. Open the Workbench URL above.\n")

    def test_portable_chat_saves_and_clears_its_transcript(self):
        from time import monotonic, sleep
        from arvex.gui import Workbench

        create_agent("portable", self.source)
        agent = load_agent(self.source)
        gui = Workbench(agent, None, self.workspace, demo=True)
        target = ("", "")
        self.assertEqual(gui.chat_history(target), {"messages": []})
        gui.start(target, {"message": "Hello from chat", "workspace": str(self.workspace)}, chat=True)
        deadline = monotonic() + 5
        while gui.state(target)["running"] and monotonic() < deadline:
            sleep(.02)
        self.assertEqual(gui.state(target)["result"]["status"], "completed")
        reopened = Workbench(agent, None, self.workspace, demo=True)
        messages = reopened.chat_history(target)["messages"]
        self.assertEqual([message["role"] for message in messages], ["user", "assistant"])
        self.assertEqual(messages[0]["content"], "Hello from chat")
        reopened.chat_history(target, clear=True)
        self.assertEqual(gui.chat_history(target), {"messages": []})

    def test_saved_loop_and_context_are_used_by_the_agent_editor_runtime(self):
        from arvex_server.loop_plan import default_graph
        from arvex.studio import knowledge, save_document

        create_agent("advanced", self.source)
        agent = load_agent(self.source)
        document = save_document(agent, {"name": "notes.md", "text": "The quokka fixture contains marbles."})
        self.assertEqual(knowledge(agent, "notes.md")["text"], document["text"])
        graph = default_graph()
        graph["nodes"].append({"id": "stop", "x": 360, "y": 420, "message": "Stopped by the editor's Loop."})
        next(edge for edge in graph["edges"] if edge["out"] == "draft")["to"] = "stop"
        agent = update_settings(agent, {"loop": graph, "context_layout": {"capacity": 16_000, "volumes": []}})
        class Inspect:
            def step(self, instructions, messages, draft, **options):
                if messages != [{"role": "user", "content": "Look up the quokka"}]:
                    raise AssertionError(messages)
                return step("continue", text="Draft")
        result = run_agent(agent, "Look up the quokka", demo=True, provider=Inspect())
        self.assertEqual(result.answer, "Stopped by the editor's Loop.")
        install_agent(self.source)
        self.assertEqual(load_agent("advanced").settings()["loop"], graph)

    def test_editor_runs_saved_evaluation_for_the_selected_canvas_definition(self):
        from time import monotonic, sleep

        from arvex.gui import Workbench

        local = self.workspace / "local"
        local.mkdir()
        create_agent("local", local)
        agent = update_settings(load_agent(local), {"evaluations": [
            {"name": "Can answer", "message": "Reply to this fixture.", "contains": "Reply to this fixture."}]})
        gui = Workbench(None, self.workspace, None, demo=True)
        target = ("local:local", agent.data["id"])
        gui.start(target, {"evaluation": "Can answer", "workspace": str(self.workspace)})
        deadline = monotonic() + 5
        while gui.state(target)["running"] and monotonic() < deadline:
            sleep(.02)
        state = gui.state(target)
        self.assertFalse(state["running"])
        self.assertEqual(state["result"]["evaluation"], "Can answer")
        self.assertTrue(state["result"]["passed"])
        self.assertEqual(gui.state(("local:other", "a" * 32)), {"run": None})
        self.assertFalse((self.workspace / "arvex.json").exists())

    def test_workbench_terminal_receives_the_actual_python_output_and_result(self):
        from time import monotonic, sleep

        from arvex.gui import Workbench

        agent = self.image_agent()
        source = self.source / "tools" / "images.py"
        source.write_text(
            "import sys\n"
            "def count_images(*, workspace, directory):\n"
            "    print('checking ' + directory)\n"
            "    sys.stderr.write('fixture stderr sk-redact-this-fixture-key\\n')\n"
            "    return {'directory': directory, 'count': 2}\n"
        )
        tools = json.loads((EXAMPLE / "tools.json").read_text())
        tools["count_images"]["approval"] = "allow"
        update_settings(load_agent(self.source), {"tools": tools})
        install_agent(self.source, replace=True)
        agent = load_agent(agent.name)
        gui = Workbench(agent, None, self.workspace, demo=True)
        target = ("", "")
        gui.start(target, {"message": '/tool count_images {"directory":"photos"}', "workspace": str(self.workspace)})
        deadline = monotonic() + 5
        while gui.state(target)["running"] and monotonic() < deadline:
            sleep(.02)
        self.assertFalse(gui.state(target)["running"])
        output = [event for event in gui.state(target)["events"] if event["type"] == "tool_output"]
        self.assertEqual([(event["stream"], event["text"].strip()) for event in output],
                         [("stdout", "checking photos"), ("stderr", "fixture stderr [redacted]")])
        self.assertIn('"count": 2', gui.state(target)["result"]["answer"])
        self.assertNotIn("checking photos", gui.state(target)["result"]["answer"])
        lines = [item["text"] for item in gui.terminal.snapshot()["lines"]]
        self.assertIn("Tool count_images stdout\nchecking photos", lines)
        self.assertIn("Tool count_images stderr\nfixture stderr [redacted]", lines)
        self.assertTrue(any("Stopped [completed]" in line for line in lines))

    def test_terminal_cursor_bounds_history_and_redacts_secrets(self):
        from arvex.transcript import TerminalLog

        log = TerminalLog(capacity=2, secrets=("fixture-token",))
        log.command("arvex", "run", "agent with spaces")
        log.write("output with fixture-token")
        log.command("canvas", "list", internal=True)
        history = log.snapshot()
        self.assertTrue(history["dropped"])
        self.assertEqual([line["id"] for line in history["lines"]], [2, 3])
        self.assertEqual(history["lines"][0]["text"], "output with [redacted]")
        self.assertEqual(log.snapshot(2), {"lines": [history["lines"][1]], "dropped": False})

    def test_restored_workbench_terminal_shares_project_actions_and_command_output(self):
        import shlex

        from fastapi.testclient import TestClient
        from arvex.workbench import workspace_app
        from arvex_server.agent import Agent

        class ShellModel:
            def step(self, instructions, messages, draft, *, schema):
                if messages[-1]["content"].startswith("Terminal result (quoted JSON):"):
                    return step("final", text="Command completed.")
                return step("execute", path=".", content="echo terminal-fixture-output")

        app = workspace_app(self.workspace, "test-token", demo=False)
        endpoint = "/v1/workbench/terminal"
        with TestClient(app) as client, patch.object(Agent, "_provider", return_value=ShellModel()):
            self.assertEqual(client.get(endpoint).status_code, 401)
            client.headers["Authorization"] = "Bearer test-token"
            initial = client.get(endpoint).json()["lines"]
            self.assertFalse(any(self.workspace.iterdir()))
            cursor = initial[-1]["id"]
            project = client.post("/v1/workbench/project", json={"name": "Sample"}).json()["project"]
            scope = "/_projects/" + project["id"]
            response = client.post(scope + "/v1/agents", json={"name": "worker"})
            self.assertEqual(response.status_code, 201, response.text)
            response = client.patch(scope + "/v1/agents/worker/config",
                                    json={"tools": ["terminal"], "approval_mode": "always"})
            self.assertEqual(response.status_code, 200, response.text)
            studio = scope + "/v1/agents/worker/studio"
            response = client.put(studio + "/runtime", json={"limits": {"max_model_calls": 5}})
            self.assertEqual(response.status_code, 200, response.text)
            response = client.post(scope + "/v1/agents/worker/chat/stream", json={"message": "Run the fixture."})
            events = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual(events[-1]["type"], "final", events)
            self.assertEqual({event["type"] for event in events}, {"progress", "final"})
            self.assertEqual(client.post("/v1/workbench/project", json={"name": "Sample"}).status_code, 400)
            details = client.get(scope + "/v1/workbench/project/details").json()
            entries = client.get(endpoint, params={"after": cursor}).json()["lines"]
            self.assertEqual(entries, client.get(scope + endpoint, params={"after": cursor}).json()["lines"])
            lines = [entry["text"] for entry in entries]
            commands = [shlex.split(entry["text"]) for entry in entries if entry["kind"] == "command"]
            folder = str(self.workspace / "Sample")
            self.assertIn(["arvex", "workspace", "--directory", folder, "create-agent", "--name=worker"], commands)
            self.assertTrue(any("chat" in args and "--message=Run the fixture." in args for args in commands))
            self.assertIn("Exit 1", lines)
            self.assertIn("Command completed.", lines)
            self.assertIn("Sample/worker · . · Exit 0\nterminal-fixture-output\n", lines)
            self.assertTrue(any(entry["kind"] == "command" and entry["text"] == "echo terminal-fixture-output"
                                for entry in entries))
            index = next(i for i, entry in enumerate(entries)
                         if entry["kind"] == "command" and " project-details" in entry["text"])
            replay = self.command(*shlex.split(entries[index]["text"])[1:])
            self.assertEqual(replay.returncode, 0, replay.stderr)
            self.assertEqual(replay.stdout.rstrip("\n"), entries[index + 1]["text"])
            self.assertEqual(json.loads(replay.stdout), details)
            chat_command = next(args for args in commands if "chat" in args)
            replay = self.command(*chat_command[1:])
            self.assertEqual(replay.returncode, 0, replay.stderr)
            self.assertEqual(replay.stdout.strip(), "Command completed.")

    def test_settings_validate_and_reject_stale_snapshot(self):
        create_agent("example", self.source)
        agent = load_agent(self.source)
        with self.assertRaisesRegex(ArvexError, "max_steps"):
            update_settings(agent, {"instructions": "Other instructions", "max_steps": 0})
        self.assertEqual(load_agent(self.source).instructions, agent.instructions)
        update_settings(agent, {"model": "fixture-v2"})
        with self.assertRaisesRegex(ArvexError, "Settings changed"):
            update_settings(agent, {"max_steps": 20}, revision=agent.settings()["revision"])
        manifest = self.source / "agent.json"
        data = json.loads(manifest.read_text())
        data["api_key"] = "should-never-be-stored"
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ArvexError, "Unsupported agent.json fields"):
            install_agent(self.source)


if __name__ == "__main__":
    unittest.main()

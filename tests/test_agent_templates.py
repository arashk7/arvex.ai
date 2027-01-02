import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from arvex.agent_templates import ORDER, catalog
from arvex.canvas import Canvas
from arvex.cli import main
from arvex.config import AgentTool, create_agent, install_agent, load_agent
from arvex.runtime import run_agent
from arvex.workbench import workspace_app
from arvex_server.settings import ArvexError


class AgentTemplateTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        registry = patch.dict(os.environ, {"ARVEX_REGISTRY": str(self.root / "registry")})
        registry.start()
        self.addCleanup(registry.stop)
        self.work = self.root / "work"
        self.work.mkdir()

    def agent(self, template):
        folder = self.root / template
        if not folder.exists():
            folder.mkdir()
            create_agent(template, folder, template=template)
        return load_agent(folder)

    def call(self, template, tool, approve=True, **arguments):
        """Dispatch through the real run loop, approval policy, and child process."""
        events = []
        run_agent(self.agent(template), f"/tool {tool} " + json.dumps(arguments), workspace=self.work, demo=True,
                  confirm=lambda event, timeout: approve, on_event=events.append)
        return next(event for event in events if event["type"] == "tool_result")

    def ok(self, *args, **kwargs):
        result = self.call(*args, **kwargs)
        self.assertEqual(result["status"], "ok", result)
        return result["result"]

    def test_every_template_creates_installs_and_answers(self):
        self.assertEqual([item["id"] for item in catalog()], list(ORDER))
        for item in catalog():
            with self.subTest(item["id"]):
                agent = self.agent(item["id"])
                self.assertEqual(set(agent.tools), set(item["tools"]))
                self.assertEqual(agent.data["category"], item["category"])
                self.assertTrue(agent.settings()["evaluations"])
                install_agent(agent.path)
                self.assertEqual(run_agent(load_agent(item["id"]), "hello", workspace=self.work, demo=True).status, "completed")

    def test_actions_that_change_or_leave_the_workspace_need_approval(self):
        for name in ORDER:
            for tool in self.agent(name).tools.values():
                if tool.name in ("write_file", "replace_text", "run_command", "fetch_url", "remove_event", "export_calendar"):
                    self.assertEqual(tool.approval, "ask", f"{name}: {tool.name}")
                if isinstance(tool, AgentTool):
                    # A subagent has nobody to ask, so its tools must all be usable without a review.
                    self.assertEqual({item.approval for item in tool.template().tools.values()}, {"allow"})
        self.assertEqual(self.call("coding", "write_file", approve=False, path="a.txt", content="x")["status"], "denied")
        self.assertFalse((self.work / "a.txt").exists())

    def test_explicit_settings_replace_the_template(self):
        folder = self.root / "custom"
        folder.mkdir()
        agent = load_agent(create_agent("custom", folder, "My own rules.", template="data", model="my-model", max_steps=7, category="Mine"))
        self.assertEqual((agent.instructions.strip(), agent.data["model"], agent.max_steps, agent.data["category"]),
                         ("My own rules.", "my-model", 7, "Mine"))
        self.assertIn("query_data", agent.tools)

    def test_coding_tools(self):
        self.ok("coding", "write_file", path="src/app.py", content="print('one')\n")
        read = self.ok("coding", "read_file", path="src/app.py")
        self.assertEqual(self.call("coding", "write_file", path="src/app.py", content="lost")["status"], "tool_error")
        self.ok("coding", "replace_text", path="src/app.py", base=read["sha256"], old="one", new="two")
        self.assertEqual(self.call("coding", "replace_text", path="src/app.py", base=read["sha256"], old="two", new="x")["status"], "tool_error")
        self.assertEqual(self.ok("coding", "search_text", query="TWO")["matches"][0]["line"], 1)
        self.assertEqual(self.ok("coding", "list_files", pattern="*.py")["files"], ["src/app.py"])
        result = self.ok("coding", "run_command", command=f"{sys.executable} src/app.py; exit 3")
        self.assertEqual((result["exit_code"], result["output"]), (3, "two\n"))
        (self.work / "link").symlink_to(self.root)
        for path in ("../outside", "/etc/passwd", "link/x", ".arvex/config.json"):
            self.assertEqual(self.call("coding", "read_file", path=path)["status"], "tool_error", path)

    def test_data_tools_calculate_and_stay_read_only(self):
        (self.work / "sales.csv").write_text("Region,region,total sales\nNorth,a,10\nSouth,b,2.5\nNorth,c,\n")
        profile = self.ok("data", "profile_data", path="sales.csv")
        self.assertEqual(profile["rows"], 3)
        self.assertEqual([item["name"] for item in profile["columns"]], ["Region", "region_2", "total sales"])
        self.assertEqual((profile["columns"][2]["missing"], profile["columns"][2]["max"]), (1, 10))
        query = 'SELECT Region, SUM("total sales") AS total FROM data GROUP BY Region ORDER BY total DESC'
        self.assertEqual(self.ok("data", "query_data", path="sales.csv", sql=query)["rows"], [["North", 10], ["South", 2.5]])
        for sql in ("DELETE FROM data", "ATTACH '/tmp/x.db' AS x", "PRAGMA database_list", "SELECT 1; SELECT 2", ""):
            self.assertNotEqual(self.call("data", "query_data", path="sales.csv", sql=sql)["status"], "ok", sql)
        (self.work / "items.json").write_text('[{"n": 1}, {"n": 2, "tag": "x"}]')
        self.assertEqual(self.ok("data", "query_data", path="items.json", sql="SELECT SUM(n) FROM data")["rows"], [[3]])
        (self.work / "bad.csv").write_text("a,b\n1,2,3\n")
        self.assertEqual(self.call("data", "profile_data", path="bad.csv")["status"], "tool_error")

    def test_planner_finds_time_and_refuses_clashes(self):
        day = "2030-01-03"  # A Thursday.
        self.assertEqual(date.fromisoformat(day).weekday(), 3)
        self.ok("planner", "add_event", title="Review, part 1; é" * 9, start=day + "T10:00", end=day + "T11:00", notes="one\ntwo")
        clash = self.call("planner", "add_event", title="Other", start=day + "T10:30", end=day + "T12:00")
        self.assertIn("overlaps", clash["error"])
        self.ok("planner", "add_event", title="After", start=day + "T11:00", end=day + "T12:00")
        free = self.ok("planner", "find_free_time", start=day + "T00:00", end="2030-01-05T23:00", minutes=90)["free"]
        self.assertEqual(free, [{"start": day + "T12:00", "end": day + "T17:00"}, {"start": "2030-01-04T09:00", "end": "2030-01-04T17:00"}])
        self.ok("planner", "export_calendar")
        raw = (self.work / "calendar.ics").read_bytes()
        self.assertTrue(all(len(line) <= 75 for line in raw.split(b"\r\n")))
        self.assertIn("SUMMARY:Review\\, part 1\\; é", raw.decode())
        self.ok("planner", "remove_event", id=1)
        self.assertEqual(len(self.ok("planner", "list_events", start=day + "T00:00", end=day + "T23:00")["events"]), 1)
        self.assertIn("weekday", self.ok("planner", "today"))

    def test_assistant_tasks(self):
        self.ok("assistant", "add_task", title="Call the bank", due="2030-01-03")
        self.ok("assistant", "complete_task", id=1)
        self.assertEqual(self.ok("assistant", "list_tasks")["tasks"], [])
        self.assertTrue(self.ok("assistant", "list_tasks", include_done=True)["tasks"][0]["done"])
        self.assertEqual(self.call("assistant", "complete_task", id=9)["status"], "tool_error")

    def test_manager_delegates_to_a_working_specialist(self):
        class Provider:
            request_timeout = None

            def __init__(self):
                self.steps = []

            def step(self, instructions, messages, *_args, **_kwargs):
                self.steps.append(instructions)
                if instructions.startswith("# Project manager"):
                    return ({"status": "tool", "text": "", "path": "ask_analyst", "content": '{"task":"Add the values in t.csv"}'}
                            if len(self.steps) == 1 else {"status": "final", "text": "done", "path": "", "content": ""})
                return ({"status": "tool", "text": "", "path": "query_data", "content": '{"path":"t.csv","sql":"SELECT SUM(a) FROM data"}'}
                        if len(self.steps) == 2 else {"status": "final", "text": "The sum is 3.", "path": "", "content": ""})

        (self.work / "t.csv").write_text("a\n1\n2\n")
        events = []
        result = run_agent(self.agent("manager"), "Add them", workspace=self.work, provider=Provider(), on_event=events.append)
        self.assertEqual(result.status, "completed", result.reason)
        reply = next(event for event in events if event["type"] == "tool_result")
        self.assertEqual(reply["result"]["answer"], "The sum is 3.")

    def test_the_model_sees_its_own_request_with_each_result(self):
        seen = []

        class Provider:
            request_timeout = None

            def step(self, _instructions, messages, *_args, **_kwargs):
                seen.append(messages[-1]["content"])
                return ({"status": "tool", "text": "", "path": "query_data", "content": json.dumps({"path": "t.csv", "sql": "SELECT 41 + 1" + " " * 3000})}
                        if len(seen) == 1 else {"status": "final", "text": "done", "path": "", "content": ""})

        (self.work / "t.csv").write_text("a\n1\n")
        run_agent(self.agent("data"), "Query it", workspace=self.work, provider=Provider())
        observation = json.loads(seen[1].partition("\n")[2])
        self.assertEqual(observation["result"]["rows"], [[42]])
        self.assertIn("SELECT 41 + 1", observation["arguments"])
        self.assertLessEqual(len(observation["arguments"]), 2000)

    def test_terminal_and_browser_create_the_same_agent(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["agent", "templates", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue()), catalog())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["canvas", "--workspace", str(self.work), "create", "terminal", "--template", "planner"]), 0)
        with TestClient(workspace_app(self.work, "token", demo=True), base_url="http://127.0.0.1") as client:
            headers = {"Authorization": "Bearer token"}
            path = "/v1/workbench/linked-"
            self.assertEqual(client.get(path + "templates").status_code, 401)
            self.assertEqual(client.get(path + "templates", headers=headers).json(), {"templates": catalog()})
            body = {"name": "browser", "template": "planner", "position": {"x": 300, "y": 200}}
            self.assertEqual(client.post(path + "placements", headers=headers, json=body).status_code, 201)
            self.assertEqual(client.post(path + "placements", headers=headers, json={**body, "name": "bad", "template": "../x"}).status_code, 400)
            self.assertEqual(client.post(path + "placements", headers=headers, json={**body, "name": "bad", "template": None}).status_code, 201)
            self.assertEqual(client.post(path + "placements", headers=headers, json={"name": "anywhere", "template": "data"}).status_code, 201)
        nodes = Canvas(self.work).nodes()
        self.assertEqual([node["name"] for node in nodes], ["terminal", "browser", "bad", "anywhere"])
        self.assertEqual([node.get("constellation_position") for node in nodes][1::2], [body["position"], None])
        first, second = (load_agent(self.work / name) for name in ("terminal", "browser"))
        self.assertEqual((first.instructions, first.data["tools"]), (second.instructions, second.data["tools"]))

    def test_failed_creation_leaves_no_folder(self):
        with self.assertRaises(ArvexError):
            Canvas(self.work).create({"kind": "agent", "name": "broken", "template": "nope", "x": 1, "y": 1})
        self.assertFalse((self.work / "broken").exists())

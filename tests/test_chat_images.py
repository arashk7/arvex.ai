from base64 import b64decode, b64encode
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from arvex_clt.tools.file_manager import FileManager, IMAGE_LIMIT, SHOW_IMAGE
from arvex_clt.sandbox import SandboxConfig
from arvex_clt.sandbox.backend import DockerBackend, worker_script
from arvex_server import ArvexError, create_agent, load_agent
from arvex_server.configuration import update_configuration
from arvex_server.server import create_app
from arvex_server.tools.mcp_client import ToolConnections
from test_sandbox import FakeBackend


PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO9uDioAAAAASUVORK5CYII=")


def step(status, path="", content="", text=""):
    return {"status": status, "path": path, "content": content, "text": text}


class ChatImageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("artist", self.project, config_dir=self.project / "config", file_access="read")
        self.agent = update_configuration(self.agent, subagents_enabled=False)
        (self.project / "chart.png").write_bytes(PNG)

    def provider(self):
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [step(SHOW_IMAGE, "chart.png"), step("final", text="Here is the chart.")]
        return provider

    def test_images_are_saved_on_the_assistant_reply_and_survive_reload(self):
        provider = self.provider()
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Show chart.png", message_id="chart"), "Here is the chart.")
        agent = load_agent("artist", self.project)
        history = agent.history(include_attachments=True)
        self.assertNotIn("attachments", history[0])
        image = history[1]["attachments"][0]
        self.assertEqual(image["name"], "chart.png")
        self.assertEqual(agent.chat_attachment(image["id"]).data, PNG)
        self.assertEqual(agent.output_images("chart"), [image])
        self.assertNotIn(b64encode(PNG).decode(), str(provider.step.call_args.args[1]))
        self.assertIn("shown_in_chat", str(provider.step.call_args.args[1]))
        schema = provider.step.call_args.kwargs["schema"]
        self.assertIn(SHOW_IMAGE, schema["properties"]["status"]["enum"])
        (self.project / "chart.png").unlink()
        self.assertEqual(agent.chat_attachment(image["id"]).data, PNG)
        with patch.object(type(agent), "_provider") as retry:
            self.assertEqual(agent.chat("Show chart.png", message_id="chart"), "Here is the chart.")
            retry.assert_not_called()
        agent.clear_history()
        self.assertIsNone(agent.chat_attachment(image["id"]))

    def test_api_returns_image_metadata_and_protects_the_bytes(self):
        provider = self.provider()
        app = create_app(self.project, "admin", "fixture", client_token="client", gui=True)
        route = "/v1/agents/artist"
        with patch.object(type(self.agent), "_provider", return_value=provider), TestClient(app) as client:
            headers = {"Authorization": "Bearer admin"}
            response = client.post(route + "/chat", headers=headers, json={"message": "Show chart.png", "message_id": "api-chart"})
            self.assertEqual(response.status_code, 200, response.text)
            image = response.json()["attachments"][0]
            endpoint = route + "/attachments/" + image["id"]
            self.assertEqual(client.get(endpoint).status_code, 401)
            self.assertEqual(client.get(endpoint, headers={"Authorization": "Bearer client"}).status_code, 403)
            self.assertEqual(b64decode(client.get(endpoint, headers=headers).json()["data"]), PNG)
            history = client.get(route + "/history", headers=headers).json()["messages"]
            self.assertEqual(history[1]["attachments"], [image])
            cached = client.post(route + "/chat", headers=headers, json={"message": "Show chart.png", "message_id": "api-chart"})
            self.assertEqual(cached.json(), response.json())
            client.delete(route + "/history", headers=headers)
            self.assertEqual(client.get(endpoint, headers=headers).status_code, 404)

    def test_api_returns_images_when_message_id_is_not_provided(self):
        app = create_app(self.project, "admin", "fixture", gui=True)
        with patch.object(type(self.agent), "_provider", return_value=self.provider()), TestClient(app) as client:
            response = client.post("/v1/agents/artist/chat", headers={"Authorization": "Bearer admin"}, json={"message": "Show chart.png"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["attachments"][0]["name"], "chart.png")

    def test_image_read_reuses_file_permissions_and_link_protections(self):
        files = FileManager(self.project, "read", config_dir=self.agent.config_dir)
        self.assertEqual(b64decode(files.execute(SHOW_IMAGE, "chart.png")["data"]), PNG)
        (self.project / "linked.png").symlink_to(self.project / "chart.png")
        import os
        os.link(self.project / "chart.png", self.project / "hard.png")
        for path in ("linked.png", "hard.png", "../outside.png", "agents/artist/instruction.md"):
            with self.subTest(path=path), self.assertRaises(ArvexError):
                files.execute(SHOW_IMAGE, path)
        with self.assertRaises(ArvexError):
            FileManager(self.project, "none", config_dir=self.agent.config_dir).execute(SHOW_IMAGE, "chart.png")

    def test_active_content_invalid_types_and_oversized_images_are_rejected(self):
        files = FileManager(self.project, "read", config_dir=self.agent.config_dir)
        for name, data in (("script.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'),
                           ("fake.png", b"not an image"), ("huge.png", PNG + b"x" * IMAGE_LIMIT)):
            (self.project / name).write_bytes(data)
            with self.subTest(name=name), self.assertRaises(ArvexError):
                files.execute(SHOW_IMAGE, name)

    def test_reply_is_limited_to_three_images(self):
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [*[step(SHOW_IMAGE, "chart.png") for _ in range(4)], step("final", text="Three images shown.")]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.agent.chat("Show images", message_id="three")
        self.assertEqual(len(self.agent.output_images("three")), 3)
        self.assertIn("up to three images", str(provider.step.call_args.args[1]))

    def test_disabled_filesystem_does_not_advertise_image_reading(self):
        agent = update_configuration(self.agent, file_access="none")
        provider = Mock(model="fixture", last_usage={}, step=Mock(return_value=step("final", text="Files disabled")))
        with patch.object(type(agent), "_provider", return_value=provider):
            agent.chat("Show image")
        self.assertNotIn(SHOW_IMAGE, provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"])

    def test_cancelled_reply_does_not_save_images(self):
        provider = self.provider()
        with closing(ToolConnections(self.agent)) as files:
            def finish(*args, **kwargs):
                if provider.step.call_count == 1:
                    return step(SHOW_IMAGE, "chart.png")
                files.cancelled = True
                return step("final", text="Cancelled")
            provider.step.side_effect = finish
            with patch.object(type(self.agent), "_provider", return_value=provider), self.assertRaises(ArvexError):
                self.agent._chat("Show", demo=False, files=files, message_id="cancelled")
        self.assertEqual(self.agent.history(include_attachments=True), [])
        self.assertEqual(self.agent.output_images("cancelled"), [])

    def test_sandbox_created_image_survives_sandbox_cleanup(self):
        class ImageBackend(FakeBackend):
            def execute(self, request):
                if request["operation"] == "execute":
                    (self.workspace / "sandbox.png").write_bytes(PNG)
                    return {"output": "Image created", "exit_code": 0}
                return super().execute(request)
        policy = self.project / ".arvex"
        policy.mkdir(exist_ok=True)
        (policy / "sandbox.json").write_text('{"enabled":true}')
        (policy / "sandbox.json").chmod(0o600)
        agent = update_configuration(self.agent, tools=["filesystem", "terminal"], file_access="write")
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [step("execute", ".", "make chart"), step(SHOW_IMAGE, "sandbox.png"), step("final", text="Sandbox chart")]
        with patch.dict("arvex_clt.sandbox.manager.BACKENDS", {"docker": ImageBackend}), \
                patch.object(type(agent), "_provider", return_value=provider):
            agent.chat("Create and show a chart", message_id="sandbox")
        image = agent.output_images("sandbox")[0]
        self.assertEqual(agent.chat_attachment(image["id"]).data, PNG)
        self.assertFalse((self.project / "sandbox.png").exists())

    def test_sandbox_image_transport_has_a_bounded_image_sized_response(self):
        backend = DockerBackend(SandboxConfig(enabled=True))
        backend.started = True
        with patch.object(backend, "_exec", return_value=["fixture"]), \
                patch.object(backend, "_json", return_value={"ok": True, "result": {}}) as response:
            backend.execute({"operation": SHOW_IMAGE})
            self.assertEqual(response.call_args.kwargs["limit"], 4_000_000)
            backend.execute({"operation": "read"})
            self.assertEqual(response.call_args.kwargs["limit"], 128000)

    def test_trusted_worker_reads_binary_images_larger_than_text_tool_limits(self):
        import json
        import subprocess
        import sys
        image = PNG + b"\x00" * 150_000
        (self.project / "large.png").write_bytes(image)
        program = worker_script().rsplit("sys.modules['arvex_clt.sandbox.worker'].main()", 1)[0]
        program += f"m = sys.modules['arvex_clt.sandbox.worker']; m.ROOT = m.Path({str(self.project)!r}); m.main()"
        request = {"operation": SHOW_IMAGE, "path": "large.png", "content": "", "file_access": "read"}
        result = subprocess.run([sys.executable, "-I", "-S", "-c", program], input=json.dumps(request),
                                text=True, capture_output=True, timeout=5, check=True)
        response = json.loads(result.stdout)
        self.assertTrue(response["ok"], response)
        self.assertEqual(b64decode(response["result"]["data"]), image)


if __name__ == "__main__":
    unittest.main()

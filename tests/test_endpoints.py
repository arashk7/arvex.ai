from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from arvex.config import create_agent as create_portable
from arvex.runtime import connected_provider, run_agent
from arvex_server import ArvexError, create_agent, endpoints
from arvex_server.configuration import configuration
from arvex_server.model_context import ContextLimitError
from arvex_server.project_config import available_models, project_configuration, update_project_configuration
from arvex_server.settings import setup, shared_settings


FINAL = json.dumps({"status": "final", "text": "ready"})
KEY = "fixture-key-123"


class FakeServer(BaseHTTPRequestHandler):
    """Answers from a script: each POST takes the next (status, body) entry; the last one repeats."""

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.requests.append((self.path, dict(self.headers), None))
        self.reply(*self.server.listing)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, dict(self.headers), body))
        if self.path == "/api/show":
            return self.reply(200, {"model_info": {"llama.context_length": self.server.window}})
        script = self.server.script
        self.reply(*(script.pop(0) if len(script) > 1 else script[0]))


def chat(text, **choice):
    return 200, {"choices": [{"message": {"content": text}, "finish_reason": "stop", **choice}],
                 "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10, "prompt_tokens_details": {"cached_tokens": 2}}}


def refuse(message, status=400):
    return status, {"error": {"message": message}}


class EndpointTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.settings = self.project / ".arvex"
        cleared = {"OPENAI_API_KEY": "", "ARVEX_REGISTRY": str(self.root / "registry"),
                   **{item["env"]: "" for item in endpoints.PRESETS.values() if "env" in item}}
        environment = patch.dict(os.environ, cleared)
        environment.start()
        self.addCleanup(environment.stop)
        for cache in (endpoints.ChatCompletionsProvider._formats, endpoints.OllamaProvider._windows, endpoints.OllamaProvider._loaded):
            cache.clear()

    @contextmanager
    def server(self, *script, listing=(200, {"data": [{"id": "small"}, {"id": "large"}]}), window=131_072):
        with ThreadingHTTPServer(("127.0.0.1", 0), FakeServer) as server:
            server.requests, server.script, server.listing, server.window = [], list(script) or [chat(FINAL)], listing, window
            server.url = f"http://127.0.0.1:{server.server_port}"
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join()

    def connect(self, server, **options):
        return endpoints.connect(self.settings, **{"preset": "custom", "url": server.url + "/v1", **options})

    def provider(self, model=None):
        data = shared_settings(self.settings)
        return endpoints.provider_for(data, data["endpoint"], model)

    def step(self, provider, **options):
        return provider.step("Instructions", [{"role": "user", "content": "Hello"}], None, **options)

    def test_connection_runs_project_and_portable_agents(self):
        agent = create_agent("helper", self.project, file_access="none")
        portable = create_portable("portable", self.root)
        with self.server() as server:
            self.connect(server, api_key=KEY, model="large")
            self.assertEqual((agent._provider(False).model, configuration(agent)["provider"]), ("large", "endpoint"))
            self.assertEqual(self.step(agent._provider(False))["text"], "ready")
            from arvex.config import load_agent
            result = run_agent(load_agent(portable), "Hello", workspace=self.project)
            self.assertEqual((result.status, result.answer), ("completed", "ready"), result.reason)
            self.assertEqual({headers["Authorization"] for _, headers, _ in server.requests}, {"Bearer " + KEY})
            self.assertEqual(server.requests[-1][2]["model"], "large")

    def test_saved_settings_are_private_and_descriptions_hide_the_key(self):
        with self.server() as server:
            self.connect(server, api_key=KEY, model="large")
        self.assertEqual((self.settings / "config.json").stat().st_mode & 0o077, 0)
        shown = json.dumps([project_configuration(self.project), endpoints.saved_endpoints(self.settings)])
        self.assertNotIn(KEY, shown)
        self.assertTrue(endpoints.saved_endpoints(self.settings)[0]["has_key"])

    def test_saved_key_is_never_sent_to_a_changed_address(self):
        with self.server() as first, self.server() as second:
            self.connect(first, api_key=KEY, model="large")
            endpoints.discover(shared_settings(self.settings), preset="custom", url=second.url + "/v1")
            self.connect(second, model="large")
            self.assertNotIn("Authorization", second.requests[0][1])
            self.assertNotIn("Authorization", second.requests[1][1])
        self.assertNotIn(KEY, (self.settings / "config.json").read_text())

    def test_provider_variable_only_applies_to_its_own_address(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": KEY}):
            self.assertEqual(endpoints.resolve({}, preset="groq")[2], KEY)
            self.assertEqual(endpoints.resolve({}, preset="groq", url="https://example.com/v1")[2], "")
        with self.assertRaisesRegex(ArvexError, "API key"):
            endpoints.discover({}, preset="groq")

    def test_key_variable_is_read_on_every_run_and_not_saved(self):
        with self.server() as server, patch.dict(os.environ, {"MY_LLM_KEY": KEY}):
            self.connect(server, key_env="MY_LLM_KEY", model="large")
            self.step(self.provider())
            self.assertEqual(server.requests[-1][1]["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY, (self.settings / "config.json").read_text())
        with self.assertRaisesRegex(ArvexError, "MY_LLM_KEY"):
            self.provider()

    def test_addresses(self):
        for url in ("http://example.com/v1", "ftp://127.0.0.1", "https://user:pw@example.com", "https://example.com/v1?key=x", "http://169.254.169.254", "", "nonsense"):
            with self.subTest(url=url), self.assertRaises(ArvexError):
                endpoints.validate_url(url, "openai")
        for url, protocol, expected in (("http://192.168.1.5:8000/v1/", "openai", "http://192.168.1.5:8000/v1"), ("http://ollama:11434/v1", "ollama", "http://ollama:11434"),
                                        ("https://example.com/v1/chat/completions", "openai", "https://example.com/v1")):
            self.assertEqual(endpoints.validate_url(url, protocol), expected)

    def test_falls_back_to_the_format_a_server_supports_and_remembers_it(self):
        with self.server(refuse("response_format json_schema is unsupported"), chat(f"<think>hm</think>\n```json\n{FINAL}\n```"), chat(FINAL)) as server:
            self.connect(server, model="large")
            provider = self.provider()
            self.assertEqual(self.step(provider)["text"], "ready")
            self.step(self.provider())
            formats = [body["response_format"]["type"] for _, _, body in server.requests if body]
            self.assertEqual(formats, ["json_schema", "json_object", "json_object"])
            self.assertIn("JSON schema", server.requests[-1][2]["messages"][0]["content"])

    def test_adapts_the_output_limit_name(self):
        with self.server(refuse("Unsupported parameter: 'max_tokens'. Use 'max_completion_tokens' instead."), chat(FINAL)) as server:
            self.connect(server, model="large")
            self.step(self.provider())
            body = server.requests[-1][2]
            self.assertIn("max_completion_tokens", body)
            self.assertEqual(body["response_format"]["type"], "json_schema")

    def test_invalid_reply_gets_one_correction_and_counts_both_requests(self):
        with self.server(chat("Sure! " + FINAL), chat(FINAL)) as server:
            self.connect(server, model="large")
            provider = self.provider()
            self.assertEqual(self.step(provider)["status"], "final")
            self.assertEqual(provider.last_usage, {"input_tokens": 14, "output_tokens": 6, "total_tokens": 20, "cached_input_tokens": 4})
        with self.server(chat('{"status": "delete", "text": "x"}')) as server:
            self.connect(server, model="large")
            with self.assertRaisesRegex(ArvexError, "required response format"):
                self.step(self.provider())
            self.assertEqual(len([1 for _, _, body in server.requests if body]), 2)

    def test_turns_alternate_and_images_are_attached(self):
        image = {"media_type": "image/png", "data": "QUJD"}
        messages = [{"role": "assistant", "content": "old"}, {"role": "user", "content": "one"}, {"role": "user", "content": "two", "images": [image]}]
        with self.server() as server:
            self.connect(server, model="large")
            self.provider().step("Instructions", messages, "my draft")
            sent = server.requests[-1][2]["messages"]
        self.assertEqual([message["role"] for message in sent], ["system", "user", "assistant", "user"])
        self.assertEqual(sent[-1]["content"][1]["image_url"]["url"], "data:image/png;base64,QUJD")
        self.assertIn("one\n\ntwo", sent[-1]["content"][0]["text"])
        self.assertIn("my draft", sent[-1]["content"][0]["text"])

    def test_errors_are_explained_without_the_key(self):
        cases = ((refuse(f"Bad key {KEY}", 401), "rejected the API key"), (refuse("slow down", 429), "slow down"),
                 (refuse("no such model", 404), "no such model"), (chat("x", finish_reason="length"), "output limit"),
                 ((200, b"<html>"), "did not return JSON"), ((302, {}), "HTTP 302"))
        for reply, expected in cases:
            with self.subTest(expected=expected), self.server(reply) as server:
                self.connect(server, api_key=KEY, model="large")
                with self.assertRaisesRegex(ArvexError, expected) as raised:
                    self.step(self.provider())
                self.assertNotIn(KEY, str(raised.exception))
        with self.server(refuse("This model's maximum context length is 8192 tokens")) as server:
            self.connect(server, model="large")
            with self.assertRaises(ContextLimitError):
                self.step(self.provider())

    def test_ollama_sizes_its_window_and_reports_what_does_not_fit(self):
        answer = 200, {"message": {"content": FINAL}, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2}
        listing = 200, {"models": [{"name": "tiny:latest"}]}
        with self.server(answer, listing=listing, window=16_384) as server:
            self.connect(server, preset="ollama", model="tiny")
            provider = self.provider()
            self.step(provider)
            self.assertEqual(server.requests[-1][2]["options"]["num_ctx"], 4096)
            self.assertEqual(provider.last_usage, {"input_tokens": 5, "output_tokens": 2})
            provider.step("Instructions", [{"role": "user", "content": "x" * 24_000}], None)
            self.assertEqual(server.requests[-1][2]["options"]["num_ctx"], 16_384)
            self.step(provider)  # Shrinking would reload the model.
            self.assertEqual(server.requests[-1][2]["options"]["num_ctx"], 16_384)
            with self.assertRaises(ContextLimitError):
                provider.step("Instructions", [{"role": "user", "content": "x" * 60_000}], None)
            with self.assertRaisesRegex(ArvexError, "ollama pull other"):
                self.connect(server, preset="ollama", model="other")

    def test_ollama_uses_a_smaller_window_when_memory_is_short(self):
        answer = 200, {"message": {"content": FINAL}, "done_reason": "stop"}
        with self.server(refuse("model requires more system memory (9 GiB) than is available (4 GiB)", 500), answer,
                         listing=(200, {"models": [{"name": "tiny:latest"}]})) as server:
            self.connect(server, preset="ollama")
            self.provider().step("Instructions", [{"role": "user", "content": "x" * 8_000}], None)
            self.assertEqual([body["options"]["num_ctx"] for path, _, body in server.requests if path == "/api/chat"], [8192, 4096])

    def test_anthropic_key_uses_the_messages_api(self):
        answer = 200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": FINAL}], "usage": {"input_tokens": 1, "output_tokens": 1}}
        with self.server(answer, listing=(200, {"data": [{"id": "claude-x"}], "has_more": False})) as server:
            self.connect(server, protocol="anthropic", api_key=KEY, model="claude-x")
            self.assertEqual(self.step(self.provider())["text"], "ready")
            path, headers, _ = server.requests[-1]
            self.assertEqual((path, headers["X-Api-Key"]), ("/v1/messages", KEY))
            self.assertNotIn("Authorization", headers)

    def test_portable_agents_keep_models_the_server_can_have(self):
        with self.server() as server:
            self.connect(server, model="large")
            models = [connected_provider(name, self.project)[0].model for name in ("gpt-4.1-mini", "gpt-5.5", "claude-haiku-5-5", "sonnet", "small", "gpt-oss:20b")]
        self.assertEqual(models, ["large"] * 4 + ["small", "gpt-oss:20b"])

    def test_tiers_switching_and_removal(self):
        with self.server() as server, self.server(listing=(404, {})) as unlisted:
            self.connect(server, model="large", name="one")
            tiers = {"fast": "small", "balanced": "large", "advanced": "unlisted-model"}
            self.assertEqual(update_project_configuration(self.project, model_tiers=tiers)["model_tiers"], tiers)
            self.assertEqual(available_models(self.settings)["models"], ["large", "small"])
            with self.assertRaisesRegex(ArvexError, "Choose a model"):
                self.connect(unlisted, name="two")
            self.connect(unlisted, model="typed", name="two")
            self.assertEqual(available_models(self.settings)["models"], ["typed"])
            self.assertEqual(update_project_configuration(self.project, provider="endpoint", account="one")["model_tiers"], tiers)
            endpoints.remove(self.settings, "one")
            self.assertEqual(project_configuration(self.project)["provider"], "openai")
            self.assertEqual([item["name"] for item in endpoints.saved_endpoints(self.settings)], ["two"])

    def test_other_connections_replace_the_endpoint(self):
        with self.server() as server:
            self.connect(server, model="large")
        setup(self.settings, api_key="openai-key")
        self.assertEqual(project_configuration(self.project)["provider"], "openai")
        self.assertEqual(shared_settings(self.settings)["model"], "gpt-4.1-mini")

    def test_terminal_commands(self):
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO
        from arvex.cli import main
        out, err = StringIO(), StringIO()
        with self.server() as server, redirect_stdout(out), redirect_stderr(err), patch("sys.stdin.isatty", return_value=False):
            base = ["setup", "--config-dir", str(self.settings)]
            self.assertEqual(main([*base, "--llm", "custom", "--url", server.url + "/v1", "--name", "mine", "--model", "small"]), 0)
            self.assertEqual(main([*base, "--llm", "mine", "--model", "large"]), 0)
            with patch("arvex_server.cli.config_directory", return_value=self.settings), patch("arvex_server.cli.is_agent_directory", return_value=False):
                main(["models"])
            self.assertEqual(main([*base, "--forget", "mine"]), 0)
            self.assertEqual(main([*base, "--llm", "unknown"]), 1)
            self.assertEqual(main([*base, "--url", server.url]), 1)
        self.assertIn("* mine:", out.getvalue())
        self.assertIn("large  [fast, balanced, advanced]", out.getvalue())
        self.assertIn("Unknown service", err.getvalue())


if __name__ == "__main__":
    unittest.main()

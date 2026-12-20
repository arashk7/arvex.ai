import io
import json
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from jsonschema import Draft202012Validator

from arvex_server import ArvexError, create_agent
from arvex_server.agent import run_turn
from arvex_server.claude import ClaudeProvider
from arvex_server.claude_account import ClaudeAccountProvider, _json_command
from arvex_server.configuration import update_configuration
from arvex_server.provider import OpenAIProvider
from arvex_server.structured import FILE_STEP_SCHEMA, STEP_SCHEMA, parse_json, validate_json
from arvex_server.tools.mcp_client import MCPConnection, ToolConnections


class StructuredProviderTests(unittest.TestCase):
    def call_provider(self, source, value, *, schema=STEP_SCHEMA, stop=None):
        text = value if isinstance(value, str) else json.dumps(value)
        if source in ("openai", "chatgpt"):
            data = {"status": stop or "completed", "usage": {"output_tokens": 9}, "output": [
                {"type": "message", "content": [{"type": "output_text", "text": text}]}]}
            if source == "chatgpt":
                body = "data: " + json.dumps({"type": "response.completed", "response": data}) + "\n\n"
            else:
                body = json.dumps(data)
            provider = OpenAIProvider("fixture", "PRIVATE TOKEN", chatgpt=source == "chatgpt")
            with patch("arvex_server.provider.build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(body.encode())
                result = provider.step("instructions", [], None, schema=schema)
                payload = json.loads(opener.return_value.open.call_args.args[0].data)
            self.assertEqual(payload["text"]["format"], {
                "type": "json_schema", "name": "arvex_step", "strict": True, "schema": schema})
            self.assertEqual(provider.last_usage, {"output_tokens": 9})
            return result
        if source == "claude":
            data = {"stop_reason": stop or "end_turn", "content": [{"type": "text", "text": text}]}
            with patch("arvex_server.claude._access_token", return_value="PRIVATE TOKEN"), \
                    patch("arvex_server.claude.build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(json.dumps(data).encode())
                result = ClaudeProvider("fixture", "profile").step("instructions", [], None, schema=schema)
                payload = json.loads(opener.return_value.open.call_args.args[0].data)
            self.assertEqual(payload["output_config"]["format"], {"type": "json_schema", "schema": schema})
            return result
        data = {"subtype": stop or "success", "structured_output": parse_json(text)}
        with patch("arvex_server.claude_account.account_status", return_value={"ready": True}), \
                patch("arvex_server.claude_account._json_command", return_value=(0, data)) as command:
            result = ClaudeAccountProvider().step("instructions", [], None, schema=schema)
        args = command.call_args.args[0]
        self.assertEqual(json.loads(args[args.index("--json-schema") + 1]), schema)
        return result

    def test_all_providers_request_and_validate_the_exact_schema(self):
        action = {"status": "read", "text": "", "path": "notes.txt", "content": ""}
        for source in ("openai", "chatgpt", "claude", "claude_account"):
            with self.subTest(source=source):
                self.assertEqual(self.call_provider(source, action, schema=FILE_STEP_SCHEMA), action)
                self.assertEqual(self.call_provider(source, {"status": "final", "text": "Done"}),
                                 {"status": "final", "text": "Done"})

    def test_all_providers_reject_schema_violations(self):
        invalid = [None, [], {"status": "final"}, {"status": "final", "text": 1},
                   {"status": "final", "text": "ok", "extra": "PRIVATE DATA"},
                   {"status": "execute", "text": ""}]
        for source in ("openai", "chatgpt", "claude", "claude_account"):
            for value in invalid:
                with self.subTest(source=source, value=value), self.assertRaises(ArvexError) as raised:
                    self.call_provider(source, value)
                self.assertNotIn("PRIVATE", str(raised.exception))
            with self.subTest(source=source, missing_tool_fields=True), self.assertRaises(ArvexError):
                self.call_provider(source, {"status": "final", "text": "Done"}, schema=FILE_STEP_SCHEMA)

    def test_api_providers_reject_invalid_json_and_duplicate_keys(self):
        for source in ("openai", "chatgpt", "claude"):
            for value in ('{"status":"final","text":"ok"} trailing',
                          '{"status":"read","status":"final","text":"ok"}',
                          '{"status":"final","text":NaN}', '```json\n{}\n```'):
                with self.subTest(source=source, value=value), self.assertRaises(ArvexError):
                    self.call_provider(source, value)

    def test_incomplete_and_refused_outputs_never_become_steps(self):
        for source, stops in (("openai", ["incomplete", "failed"]),
                              ("chatgpt", ["incomplete", "failed"]),
                              ("claude", ["max_tokens", "refusal"]),
                              ("claude_account", ["error_max_turns", "error_during_execution"])):
            for stop in stops:
                with self.subTest(source=source, stop=stop), self.assertRaises(ArvexError):
                    self.call_provider(source, {"status": "final", "text": "ok"}, stop=stop)
        data = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "refusal", "refusal": "Declined"}]}]}
        with patch("arvex_server.provider.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(data).encode())
            with self.assertRaisesRegex(ArvexError, "declined"):
                OpenAIProvider("fixture", "token").step("", [], None)

    def test_claude_enum_casing_is_normalized_before_validation(self):
        for source in ("claude", "claude_account"):
            with self.subTest(source=source):
                self.assertEqual(self.call_provider(source, {"status": "Final", "text": "Keep My Case"}),
                                 {"status": "final", "text": "Keep My Case"})

    def test_claude_runtime_rejects_duplicate_structured_properties(self):
        output = ('{"type":"result","subtype":"success","structured_output":'
                  '{"status":"read","status":"final","text":"ok"}}')
        reply = {"output": output, "exit_code": 0, "timed_out": False, "truncated": False}
        for stream in (False, True):
            with self.subTest(stream=stream), \
                    patch("arvex_server.claude_account.cli_path", return_value="fixture"), \
                    patch("arvex_server.claude_account.environment", return_value={}), \
                    patch("arvex_server.claude_account.run_process", return_value=reply), \
                    self.assertRaisesRegex(ArvexError, "invalid response"):
                _json_command([], stream=stream)

    def test_dynamic_operation_enum_is_enforced_before_execution(self):
        provider, files = Mock(), Mock()
        provider.step.return_value = {"status": "execute", "text": "", "path": ".", "content": "echo bad"}
        with self.assertRaises(ArvexError):
            run_turn(provider, "", [{"role": "user", "content": "Read"}], files=files, file_access="read")
        files.execute.assert_not_called()
        schema = provider.step.call_args.kwargs["schema"]
        Draft202012Validator.check_schema(schema)
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), set(schema["properties"]))
        self.assertNotIn("execute", schema["properties"]["status"]["enum"])


class ToolSchemaTests(unittest.TestCase):
    SCHEMA = {"type": "object", "properties": {"count": {"type": "integer", "minimum": 1}},
              "required": ["count"], "additionalProperties": False}

    def test_json_schema_keywords_and_local_references_are_enforced(self):
        schema = {"$defs": {"count": {"type": "integer", "minimum": 1}},
                  "type": "object", "properties": {"count": {"$ref": "#/$defs/count"}},
                  "required": ["count"], "additionalProperties": False}
        self.assertEqual(validate_json({"count": 2}, schema, error="invalid"), {"count": 2})
        for value in ({}, {"count": True}, {"count": 0}, {"count": "2"}, {"count": 2, "extra": 1}):
            with self.subTest(value=value), self.assertRaises(ArvexError):
                validate_json(value, schema, error="invalid")

    def test_invalid_schemas_and_external_references_fail_without_network(self):
        for schema in ({"type": "unknown"}, {"$schema": "https://example.test/unknown"},
                       {"$ref": "https://example.test/schema.json"}, None):
            with self.subTest(schema=schema), self.assertRaisesRegex(ArvexError, "invalid"), \
                    patch("urllib.request.urlopen") as network:
                validate_json({}, schema, error="invalid")
            network.assert_not_called()

    def test_non_json_numbers_and_duplicate_properties_are_rejected(self):
        for text in ('{"a":1,"a":2}', '{"nested":{"a":1,"a":2}}', 'NaN', 'Infinity', '-Infinity', '1e999'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_json(text)
        for value in (float("inf"), {"nested": float("nan")}):
            with self.subTest(value=value), self.assertRaises(ArvexError):
                validate_json(value, {}, error="invalid")

    def test_mcp_checks_arguments_before_confirmation_or_execution(self):
        with TemporaryDirectory() as temporary:
            project = Path(temporary)
            agent = create_agent("test", project, config_dir=project / "config", file_access="none")
            config = {"command": "fixture"}
            agent = update_configuration(agent, mcp_servers={"service": config})
            confirm = Mock(return_value=True)
            with closing(ToolConnections(agent, confirm)) as tools:
                client = Mock(config=config, tools={"tool": {"inputSchema": self.SCHEMA}})
                tools.clients["service"] = client
                for content in ('{}', '{"count":true}', '{"count":1,"count":2}', '{"count":NaN}'):
                    with self.subTest(content=content), self.assertRaises(ArvexError):
                        tools.call_mcp("service/tool", content)
                client.call.assert_not_called()
                confirm.assert_not_called()
                tools.call_mcp("service/tool", '{"count":1}')
                client.call.assert_called_once_with("tool", {"count": 1})
                confirm.assert_called_once()

    def test_mcp_validates_structured_results(self):
        client = MCPConnection("service", {}, Path("."))
        client.tools = {"tool": {"inputSchema": self.SCHEMA, "outputSchema": self.SCHEMA}}
        client.portal, client.client = Mock(), Mock()
        reply = client.portal.call.return_value
        reply.is_error = False
        for result in ({"content": []}, {"structuredContent": {"count": "wrong"}}):
            reply.model_dump.return_value = result
            with self.subTest(result=result), self.assertRaises(ArvexError):
                client.call("tool", {"count": 1})
        reply.model_dump.return_value = {"structuredContent": {"count": 1}}
        self.assertEqual(client.call("tool", {"count": 1}), {"structuredContent": {"count": 1}})
        client.portal.reset_mock()
        with self.assertRaises(ArvexError):
            client.call("tool", {})
        client.portal.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()

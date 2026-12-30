"""Regression tests for the active provider and explicit tool JSON validation."""

import io
import json
import unittest
from unittest.mock import patch

from arvex.runtime import _TOOL_STEP
from arvex_server.provider import OpenAIProvider
from arvex_server.settings import ArvexError
from arvex_server.structured import STEP_SCHEMA, parse_json, validate_json


class StructuredProviderTests(unittest.TestCase):
    def response(self, output, schema=STEP_SCHEMA, *, status="completed", refusal=False):
        body = {"status": status, "usage": {"output_tokens": 9}, "output": [
            {"type": "message", "content": [{"type": "refusal"} if refusal else {"type": "output_text", "text": output}]}]}
        provider = OpenAIProvider("fixture", "PRIVATE TOKEN")
        with patch("arvex_server.provider.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(body).encode())
            result = provider.step("instructions", [], None, schema=schema)
            payload = json.loads(opener.return_value.open.call_args.args[0].data)
        self.assertEqual(payload["text"]["format"], {"type": "json_schema", "name": "arvex_step", "strict": True, "schema": schema})
        self.assertFalse(payload["store"])
        self.assertEqual(provider.last_usage, {"output_tokens": 9})
        return result

    def test_requests_and_validates_the_exact_schema(self):
        action = {"status": "tool", "text": "", "path": "count_images", "content": "{}"}
        self.assertEqual(self.response(json.dumps(action), _TOOL_STEP), action)
        final = {"status": "final", "text": "Done"}
        self.assertEqual(self.response(json.dumps(final)), final)

    def test_rejects_bad_json_and_invalid_steps(self):
        for value in ('{"status":"final","text":"ok"} trailing',
                      '{"status":"read","status":"final","text":"ok"}',
                      '{"status":"final","text":NaN}', 'null', '[]',
                      '{"status":"final"}', '{"status":"final","text":1}',
                      '{"status":"final","text":"ok","extra":"PRIVATE DATA"}', '{"status":"execute","text":""}'):
            with self.subTest(value=value), self.assertRaises(ArvexError) as error:
                self.response(value)
            self.assertNotIn("PRIVATE", str(error.exception))
        with self.assertRaises(ArvexError):
            self.response('{"status":"final","text":"ok"}', _TOOL_STEP)

    def test_incomplete_and_refused_outputs_never_become_steps(self):
        for options in ({"status": "incomplete"}, {"refusal": True}):
            with self.assertRaises(ArvexError):
                self.response('{"status":"final","text":"ok"}', **options)

    def test_tool_schema_resolves_local_refs_without_fetching_external_refs(self):
        schema = {"$defs": {"answer": {"type": "integer", "minimum": 0}}, "$ref": "#/$defs/answer"}
        self.assertEqual(validate_json(parse_json("2"), schema, error="Invalid count"), 2)
        with self.assertRaisesRegex(ArvexError, "Invalid count"):
            validate_json(-1, schema, error="Invalid count")
        external = {"$ref": "https://example.invalid/schema"}
        with self.assertRaisesRegex(ArvexError, "External references are unavailable"):
            validate_json({}, external, error="External references are unavailable")

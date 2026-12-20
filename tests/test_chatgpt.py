import unittest
import io
import json
from threading import Event
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

from arvex_server import ArvexError
from arvex_server.chatgpt import _authorize
from arvex_server.provider import FILE_STEP_SCHEMA, OpenAIProvider, _completed_stream


class ChatGPTStreamTests(unittest.TestCase):
    def test_openai_sends_images_as_native_input(self):
        response = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": '{"status":"final","text":"Done"}'},
        ]}]}
        with patch("arvex_server.provider.build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(json.dumps(response).encode())
            provider = OpenAIProvider("fixture-model", "fixture-token")
            provider.step("", [{"role": "user", "content": "Describe it.",
                                "images": [{"media_type": "image/png", "data": "aW1hZ2U="}]}], None)
            payload = json.loads(opener.return_value.open.call_args.args[0].data)
        self.assertEqual(payload["input"], [{"role": "user", "content": [
            {"type": "input_text", "text": "Describe it."},
            {"type": "input_image", "image_url": "data:image/png;base64,aW1hZ2U="},
        ]}])

    def test_multiple_assistant_messages_return_only_the_first_step(self):
        first = {"status": "execute", "text": "", "path": ".", "content": "python3 sample.py"}
        schema = {**FILE_STEP_SCHEMA, "properties": {**FILE_STEP_SCHEMA["properties"],
                  "status": {"type": "string", "enum": ["execute", "final"]}}}
        later = {"status": "final", "text": "The command worked.", "path": "", "content": ""}
        text = json.dumps(first)
        event = {"type": "response.completed", "response": {"status": "completed", "usage": {"output_tokens": 30}, "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": text[:20]},
                                             {"type": "output_text", "text": text[20:]}]},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(later)}]},
        ]}}
        response = io.BytesIO(("data: " + json.dumps(event) + "\n\n").encode())
        with patch("arvex_server.provider.build_opener") as opener:
            opener.return_value.open.return_value = response
            provider = OpenAIProvider("fixture-model", "fixture-token", chatgpt=True)
            self.assertEqual(provider.step("", [{"role": "user", "content": "Run it."}], None, schema=schema), first)
        self.assertEqual(provider.last_usage, {"output_tokens": 30})

    def test_stream_returns_the_first_completed_step_before_followup_output(self):
        first = {"type": "message", "status": "completed", "content": [{"type": "output_text", "text": '{"status":"list_subagents"}'}]}
        events = [{"type": "response.output_item.done", "item": first},
                  {"type": "response.output_item.added", "item": {"type": "reasoning"}},
                  {"type": "response.completed", "response": {"status": "completed", "output": []}}]
        stream = io.BytesIO("".join("data: " + json.dumps(event) + "\n\n" for event in events).encode())
        self.assertEqual(_completed_stream(stream), {"status": "completed", "output": [first]})
        self.assertIn(b"response.completed", stream.read())

    def test_chatgpt_commentary_accepts_only_complete_structured_json(self):
        action = {"status": "list", "path": ".", "content": "", "text": ""}
        for suffix in ("", "\nI will inspect the project."):
            with self.subTest(suffix=suffix), patch("arvex_server.provider.build_opener") as opener:
                message = {"type": "message", "role": "assistant", "status": "completed", "phase": "commentary",
                           "content": [{"type": "output_text", "text": json.dumps(action) + suffix}]}
                events = [{"type": "response.output_item.done", "item": message},
                          {"type": "response.output_item.added", "item": {"type": "reasoning"}}]
                opener.return_value.open.return_value = io.BytesIO(
                    "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode())
                provider = OpenAIProvider("fixture-model", "fixture-token", chatgpt=True)
                if suffix:
                    with self.assertRaises(ArvexError):
                        provider.step("", [], None, schema=FILE_STEP_SCHEMA)
                else:
                    self.assertEqual(provider.step("", [], None, schema=FILE_STEP_SCHEMA), action)

    def test_chatgpt_skips_prose_commentary_before_a_structured_action(self):
        action = {"status": "list", "path": ".", "content": "", "text": ""}
        commentary = {"type": "message", "role": "assistant", "status": "completed", "phase": "commentary",
                      "content": [{"type": "output_text", "text": "I will inspect the project."}]}
        message = {**commentary, "phase": "final_answer",
                   "content": [{"type": "output_text", "text": json.dumps(action)}]}
        incomplete = {**commentary, "content": [{"type": "output_text", "text": '{"status":"list"}'}]}
        events = [{"type": "response.output_item.done", "item": commentary},
                  {"type": "response.output_item.added", "item": {"type": "reasoning"}},
                  {"type": "response.output_item.done", "item": incomplete},
                  {"type": "response.output_item.added", "item": {"type": "message"}},
                  {"type": "response.output_item.done", "item": message}]
        complete = {"type": "response.completed", "response": {"status": "completed", "output": [commentary, incomplete, message]}}
        next_item = {"type": "response.output_item.added", "item": {"type": "reasoning"}}
        for last in (complete, next_item):
            with self.subTest(event=last["type"]), patch("arvex_server.provider.build_opener") as opener:
                body = "".join("data: " + json.dumps(event) + "\n\n" for event in [*events, last])
                opener.return_value.open.return_value = io.BytesIO(body.encode())
                provider = OpenAIProvider("fixture-model", "fixture-token", chatgpt=True)
                self.assertEqual(provider.step("", [{"role": "user", "content": "Inspect the project."}],
                                               None, schema=FILE_STEP_SCHEMA), action)

    def test_subscription_sharing_limit_in_error_event_is_actionable(self):
        for event in ({"type": "error", "code": "subscription_sharing_usage_limit_exceeded"},
                      {"type": "error", "error": {"code": "subscription_sharing_usage_limit_exceeded"}}):
            with self.subTest(event=event), self.assertRaisesRegex(ArvexError, "Subscription Sharing usage limit reached"):
                _completed_stream(io.BytesIO(("data: " + json.dumps(event) + "\n\n").encode()))


class ChatGPTCallbackTests(unittest.TestCase):
    def setUp(self):
        self.opener = build_opener(ProxyHandler({}))

    def test_fastapi_callback_validates_state_and_completes_sign_in(self):
        redirect = []

        def browser(url):
            params = parse_qs(urlsplit(url).query)
            redirect.append(params["redirect_uri"][0])
            query = {"state": "incorrect", "code": "fixture-code"}
            with self.assertRaises(HTTPError) as rejected:
                self.opener.open(redirect[0] + "?" + urlencode(query), timeout=3)
            self.assertEqual(rejected.exception.code, 400)
            rejected.exception.close()
            query["state"] = params["state"][0]
            with self.opener.open(redirect[0] + "?" + urlencode(query), timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")
                self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            return True

        with patch("arvex_server.chatgpt.webbrowser.open", side_effect=browser), \
                patch("arvex_server.chatgpt._exchange", return_value={"access_token": "fixture-token"}) as exchange:
            issued, nonce, tokens = _authorize("host", {"client_id": "fixture-client"}, Mock(), timeout=3)
        self.assertEqual(issued, "fixture-client")
        self.assertTrue(nonce)
        self.assertEqual(tokens, {"access_token": "fixture-token"})
        self.assertEqual(exchange.call_args.kwargs["code"], "fixture-code")
        self.assertEqual(exchange.call_args.kwargs["redirect_uri"], redirect[0])
        with self.assertRaises((URLError, OSError)):
            self.opener.open(redirect[0], timeout=1)

    def test_declined_consent_stops_callback_server_without_exchanging_tokens(self):
        def browser(url):
            params = parse_qs(urlsplit(url).query)
            query = urlencode({"state": params["state"][0], "error": "access_denied"})
            with self.opener.open(params["redirect_uri"][0] + "?" + query, timeout=3) as response:
                self.assertEqual(response.status, 200)

        with patch("arvex_server.chatgpt.webbrowser.open", side_effect=browser), \
                patch("arvex_server.chatgpt._exchange") as exchange:
            with self.assertRaisesRegex(ArvexError, "declined"):
                _authorize("host", {"client_id": "fixture-client"}, Mock(), timeout=3)
            exchange.assert_not_called()

    def test_timeout_stops_callback_server(self):
        with patch("arvex_server.chatgpt.webbrowser.open"), patch("arvex_server.chatgpt._exchange") as exchange:
            with self.assertRaisesRegex(ArvexError, "timed out"):
                _authorize("host", {"client_id": "fixture-client"}, Mock(), timeout=1)
            exchange.assert_not_called()

    def test_initial_registration_uses_arvex_and_retains_client_before_exchange(self):
        retained = []
        def browser(url):
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["agent_name_hint"], ["arvex"])
            self.assertEqual(params["client_id"], ["dynamic_agent_client"])
            query = urlencode({"state": params["state"][0], "code": "fixture", "client_id": "issued-once"})
            with self.opener.open(params["redirect_uri"][0] + "?" + query, timeout=3):
                pass
        def exchange(**kwargs):
            self.assertEqual(retained, ["issued-once"])
            raise ArvexError("exchange failed")
        with patch("arvex_server.chatgpt._exchange", side_effect=exchange), self.assertRaisesRegex(ArvexError, "exchange failed"):
            _authorize("host", {}, Mock(), timeout=3, open_browser=browser, on_registered=retained.append)

    def test_gui_callback_relay_checks_state_and_does_not_expose_identity_hint(self):
        handlers = []
        def browser(url):
            params = parse_qs(urlsplit(url).query)
            self.assertNotIn("agent_name_hint", params)
            self.assertNotIn("id_token_hint", params)
            self.assertEqual(params["client_id"], ["fixture-client"])
            redirect = params["redirect_uri"][0]
            with self.assertRaises(ArvexError):
                handlers[0](redirect + "?" + urlencode({"state": "wrong", "code": "fixture"}))
            handlers[0](redirect + "?" + urlencode({"state": params["state"][0], "code": "fixture"}))
        with patch("arvex_server.chatgpt._exchange", return_value={"access_token": "fixture"}):
            issued, _, _ = _authorize("host", {"client_id": "fixture-client", "id_token": "PRIVATE"}, Mock(), timeout=3,
                                      open_browser=browser, on_ready=handlers.append, use_hint=False)
        self.assertEqual(issued, "fixture-client")

    def test_cancellation_after_registration_retains_id_but_does_not_exchange_code(self):
        cancelled = Event()
        retained = []
        handlers = []
        def browser(url):
            params = parse_qs(urlsplit(url).query)
            query = urlencode({"state": params["state"][0], "code": "fixture", "client_id": "issued-once"})
            handlers[0](params["redirect_uri"][0] + "?" + query)
            cancelled.set()
        with patch("arvex_server.chatgpt._exchange") as exchange, self.assertRaisesRegex(ArvexError, "cancelled"):
            _authorize("host", {}, Mock(), timeout=3, open_browser=browser, cancelled=cancelled,
                       on_ready=handlers.append, on_registered=retained.append)
        self.assertEqual(retained, ["issued-once"])
        exchange.assert_not_called()


if __name__ == "__main__":
    unittest.main()

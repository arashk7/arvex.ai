import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, build_opener

from arvex_server import ArvexError
from arvex_server.chatgpt import _authorize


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


if __name__ == "__main__":
    unittest.main()

"""Pair, start, and remove Telegram with a simulated Bot API."""

from contextlib import chdir, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch

from arvex.ai import create_agent, setup
from arvex.ai.channels.telegram import TelegramAPI
from arvex.ai.cli import main as arvex
from arvex.ai.settings import read_json


def update(number, text, sender=42, chat_type="private"):
    return {"update_id": number, "message": {
        "message_id": number, "text": text, "from": {"id": sender, "is_bot": False},
        "chat": {"id": sender, "type": chat_type},
    }}


def main():
    with TemporaryDirectory() as directory, chdir(directory):
        project = Path(directory)
        preferences = setup(project / "config")
        agent = create_agent("aras", project, config_dir=preferences)
        with patch("builtins.input", side_effect=["Hello from the terminal.", "/exit"]):
            assert arvex(["start", "aras", "--demo"]) == 0

        token = "9001:demo_token"
        config_path = agent.path / "agent.json"
        setup_output = StringIO()
        messages = []
        offsets = []
        replies = []

        def pretend_call(api, method, **payload):
            if method == "getMe":
                return {"id": 9001, "username": "arvex_demo_bot"}
            if method == "getWebhookInfo":
                return {"url": ""}
            if method == "getUpdates":
                offsets.append(payload.get("offset"))
                if len(offsets) == 1:
                    assert read_json(config_path)["active_channel"] == "terminal"
                    code = re.search(r"/pair (\S+)", setup_output.getvalue())[1]
                    messages.extend([
                        update(1, "An unpaired message", sender=99),
                        update(2, f"/pair {code}", chat_type="group"),
                        update(3, f"/pair {code}"),
                        update(4, f"/pair {code}", sender=99),
                        update(5, "Hello from Telegram."),
                    ])
                    return messages
                if len(offsets) == 2:
                    return messages + [messages[-1]]
                raise KeyboardInterrupt
            assert method == "sendMessage"
            replies.append(payload)

        with patch.object(TelegramAPI, "call", pretend_call), \
                patch.dict(os.environ, {"ARVEX_TELEGRAM_BOT_TOKEN": token}):
            with redirect_stdout(setup_output):
                assert arvex(["channel", "add", "telegram", "--agent", "aras", "--bot-id", "9001"]) == 0
            data = read_json(config_path)
            assert data["active_channel"] == "telegram"
            assert data["channels"]["telegram"]["bot_id"] == 9001
            assert data["channels"]["telegram"]["user_id"] == 42
            assert token not in config_path.read_text()
            assert len(agent.history()) == 2
            assert arvex(["start", "aras", "--demo"]) == 0

        assert offsets == [None, 4, 6]
        assert [reply["chat_id"] for reply in replies] == [42, 42]
        assert replies[-1]["text"] == "Offline demo: Hello from Telegram."
        assert [message["content"] for message in agent.history() if message["role"] == "user"] == [
            "Hello from the terminal.", "Hello from Telegram.",
        ]
        print(replies[-1]["text"])
        history = agent.history()
        with patch.object(TelegramAPI, "call", side_effect=AssertionError("Unexpected Telegram request")):
            assert arvex(["channel", "rm", "telegram", "--agent", "aras"]) == 0
            assert arvex(["channel", "rm", "telegram", "--agent", "aras"]) == 0
            with patch("builtins.input", return_value="/exit"):
                assert arvex(["start", "aras", "--demo"]) == 0
        data = read_json(config_path)
        assert "telegram" not in data.get("channels", {})
        assert data["active_channel"] == "terminal"
        assert agent.history() == history
        assert (preferences / "telegram" / "9001.json").is_file()
        print("Verified pairing, active-channel startup, removal, and shared history.")


if __name__ == "__main__":
    main()

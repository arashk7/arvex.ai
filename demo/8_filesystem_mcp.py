"""Exercise the agent's real MCP filesystem connection without a model account."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from arvex_server import create_agent
from arvex_server.tools.mcp_client import FileMCPClient


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        project = root / "project"
        project.mkdir()
        (project / "notes.txt").write_text("The meeting is on Tuesday.", encoding="utf-8")
        (root / "update.txt").write_text("The meeting moved to Thursday.", encoding="utf-8")
        agent = create_agent("aras", project, file_access="read")
        provider = Mock()
        provider.step.side_effect = [
            {"status": "read", "path": "notes.txt", "content": "", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "Read notes.txt."},
            {"status": "read", "path": "../update.txt", "content": "", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "The outside read was denied."},
            {"status": "read", "path": "../update.txt", "content": "", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "Read the approved outside file."},
            {"status": "create", "path": "summary.txt", "content": "Meeting on Thursday.", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "The read-only agent could not write."},
            {"status": "create", "path": "summary.txt", "content": "Meeting on Thursday.", "text": ""},
            {"status": "final", "path": "", "content": "", "text": "Created summary.txt."},
        ]
        confirm = Mock(side_effect=[False, True, True])
        with patch.object(type(agent), "_provider", return_value=provider), \
                patch.object(FileMCPClient, "_start", autospec=True, side_effect=FileMCPClient._start) as start:
            with agent.chat_session(confirm_file_access=confirm) as chat:
                print(chat("Read notes.txt."))
                assert "The meeting is on Tuesday." in provider.step.call_args.args[1][-1]["content"]
                print(chat("Read ../update.txt."))
                assert "requires explicit confirmation" in provider.step.call_args.args[1][-1]["content"]
                print(chat("Try reading ../update.txt again."))
                assert "The meeting moved to Thursday." in provider.step.call_args.args[1][-1]["content"]
                print(chat("Create summary.txt."))
                assert "lacks permission" in provider.step.call_args.args[1][-1]["content"]
                agent.configure_file_access("write")
                print(chat("Try creating summary.txt again."))
                assert (project / "summary.txt").read_text(encoding="utf-8") == "Meeting on Thursday."
            start.assert_called_once()
        assert confirm.call_count == 3
        confirm.assert_any_call("read", root / "update.txt")
        confirm.assert_called_with("create", project / "summary.txt")


if __name__ == "__main__":
    main()

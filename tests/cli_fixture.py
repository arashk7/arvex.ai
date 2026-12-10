"""Offline provider injection for CLI integration tests; not an installed command."""

import sys

from arvex_server.agent import Agent
from arvex_server.cli import main
from arvex_server import server

chat_session = Agent.chat_session
serve_project = server.serve_project
Agent.chat_session = lambda self, **options: chat_session(self, **{**options, "demo": True})
server.serve_project = lambda *args, **options: serve_project(*args, **{**options, "demo": True})
sys.exit(main())

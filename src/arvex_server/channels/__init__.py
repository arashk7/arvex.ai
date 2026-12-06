"""Bundled channel plugins registered with the Arvex CLI."""

from . import telegram
from ..settings import ArvexError, read_json


_PLUGINS = {"telegram": telegram}


def register_commands(commands):
    channel = commands.add_parser("channel", help="Configure an agent communication channel")
    actions = channel.add_subparsers(dest="channel_action", required=True)
    add = actions.add_parser("add", help="Install and configure a channel for an agent")
    add_plugins = add.add_subparsers(dest="channel_name", required=True)
    for plugin in _PLUGINS.values():
        plugin.register_commands(add_plugins)
    start = actions.add_parser("start", help="Run the agent's paired channel through the project API")
    start.add_argument("--agent", required=True, help="Agent name")
    start.set_defaults(channel_handler=_start_command)
    remove = actions.add_parser("rm", help="Remove a channel from an agent")
    remove.add_argument("channel_name", choices=_PLUGINS)
    remove.add_argument("--agent", required=True, help="Agent name")
    remove.set_defaults(channel_handler=_remove_command)


def _remove_command(agent, args):
    if _PLUGINS[args.channel_name].remove(agent):
        print(f"Removed the {args.channel_name} channel from {agent.name}.")
    else:
        print(f"The {args.channel_name} channel is already absent for {agent.name}.")


def _start_command(agent, args):
    data = read_json(agent.path / "agent.json")
    active = data.get("active_channel")
    if active is None:
        stored = data.get("channels", {})
        active = "telegram" if isinstance(stored, dict) and telegram.is_paired(stored.get("telegram")) else "terminal"
    if active == "terminal":
        raise ArvexError(f"Use arvex --agent {agent.name} for terminal chat. Pair Telegram to start its worker.")
    if not isinstance(active, str) or active not in _PLUGINS:
        raise ArvexError("The agent's active_channel must name a supported channel.")
    _PLUGINS[active].run(agent)

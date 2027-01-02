"""Terminal access to the same canvas operations used by the browser."""

import json
from pathlib import Path

from .agent_templates import ORDER
from .canvas import Canvas


def register(actions):
    parser = actions.add_parser("canvas", help="Manage project and agent nodes on the workspace canvas")
    parser.add_argument("--workspace", type=Path, default=Path("."), help="Canvas workspace (default: current directory)")
    commands = parser.add_subparsers(dest="canvas_action", required=True)
    commands.add_parser("list", help="List canvas nodes and agent definitions as JSON")
    project = commands.add_parser("project", help="Add a project folder to the canvas")
    project.add_argument("name")
    project.add_argument("--existing", action="store_true", help="Use an existing folder in this workspace")
    place = commands.add_parser("place", help="Add an agent from the library to the canvas")
    place.add_argument("source", help="Definition reference, such as local:vexcod or installed:reviewer")
    place.add_argument("--project", help="Project canvas ID or unique name")
    create = commands.add_parser("create", help="Create an agent in this workspace and add it to the canvas")
    create.add_argument("name")
    create.add_argument("--template", choices=ORDER, help="Agent type to start from (see arvex agent templates)")
    create.add_argument("--project", help="Project canvas ID or unique name")
    for command in (project, place, create):
        command.add_argument("--x", type=int, default=28)
        command.add_argument("--y", type=int, default=29)
    connect = commands.add_parser("connect", help="Add a project connection to an agent node")
    disconnect = commands.add_parser("disconnect", help="Remove one or all project connections from an agent node")
    use_project = commands.add_parser("use-project", help="Choose the connected project used for GUI runs")
    for command in (connect, disconnect, use_project):
        command.add_argument("agent", help="Agent node ID or unique name")
        command.add_argument("project", **({"nargs": "?"} if command is disconnect else {}),
                             help="Project node ID or unique name")


def run(args):
    canvas = Canvas.for_target(args.workspace.expanduser().resolve())
    action = args.canvas_action
    if action == "list":
        result = canvas.state()
    elif action == "project":
        result = canvas.create({"kind": "project", "name": args.name, "existing": args.existing, "x": args.x, "y": args.y})
    elif action == "create":
        result = canvas.create({"kind": "agent", "name": args.name, "template": args.template, "project": args.project,
                                "x": args.x, "y": args.y})
    elif action == "place":
        _, definition = canvas.resolve(args.source)
        result = canvas.create({"kind": "agent", "source": args.source, "agent_id": definition["agent_id"],
                                "project": args.project, "x": args.x, "y": args.y})
    else:
        result = canvas.link({"id": args.agent, "project": args.project, "action": action})
    print(json.dumps(result, indent=2))
    return 0

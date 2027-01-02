"""Commands shared by the workbench API and the shell."""

import argparse
import json
from pathlib import Path
from shutil import rmtree
from uuid import uuid4

from filelock import FileLock, Timeout

from arvex_clt.tools.project_files import ProjectFiles
from arvex_server.agent import agent_names, agents_directory, is_agent_directory, load_agent, project_directory, validate_name
from arvex_server.channels.catalog import change_channel, channel_options, require_channel
from arvex_server.configuration import configuration, update_configuration
from arvex_server.platform_eval import evaluate
from arvex_server.project_agents import add_folder, add_instance, library, move_instance, properties, remove_canvas_agent, save_properties
from arvex_server.project_directory import (
    add_project, move_project, project_settings, remove_project, save_project_settings, set_definition_position,
    work_directory, workspace_project_nodes,
)
from arvex_server.registry import scaffold_agent
from arvex_server.settings import ArvexError, read_json, write_json
from arvex_server.structured import parse_json
from arvex_server.studio import save_knowledge, save_loop, save_studio_settings, update_component


def create_agent(workspace, name):
    validate_name(name)
    if name == "skills":
        raise ArvexError("Choose an unused agent name.")
    root = agents_directory(workspace, create=True)
    destination = root / name
    with FileLock(root / ".lock", mode=0o600):
        if name in agent_names(workspace):
            raise ArvexError("Choose an unused agent name.")
        try:
            destination.mkdir(mode=0o700)
        except FileExistsError:
            raise ArvexError("An agent directory with this name already exists.") from None
        try:
            scaffold_agent(destination, name)
            set_definition_position(workspace, name)
        except (ArvexError, OSError, Timeout):
            rmtree(destination)
            raise
    return configuration(load_agent(name, workspace))


def delete_agent(workspace, name):
    if name not in agent_names(workspace):
        raise ArvexError("This agent is no longer on the canvas.")
    agent = load_agent(name, workspace)
    result = remove_canvas_agent(agent)
    if not agent.instance:
        set_definition_position(workspace, name, remove=True)
    return result


def move_agent(workspace, name, x, y):
    from arvex_server.project_directory import valid_position

    point = {"x": x, "y": y}
    if not valid_position(point):
        raise ArvexError("Provide a valid canvas position.")
    agent = load_agent(name, workspace)
    if agent.instance:
        return move_instance(agent, **point)
    set_definition_position(workspace, name, point)
    return point


def deploy_agent(workspace, source, x, y):
    from arvex_server.project_directory import valid_position

    if not valid_position({"x": x, "y": y}):
        raise ArvexError("Provide a valid canvas position.")
    if is_agent_directory(workspace):
        raise ArvexError("Open a project directory to deploy agent instances.")
    return add_instance(workspace, source, x, y)


def move_project_node(workspace, x, y, identifier=None):
    point = {"x": x, "y": y}
    move_project(workspace, point, identifier)
    return {"position": point}


def delete_project_node(workspace, identifier):
    remove_project(workspace, identifier)
    return {"removed": identifier}


def project_details(workspace, settings=None):
    from arvex_server.server import ProjectDetails

    if settings is not None:
        document = save_project_settings(workspace, _validated(ProjectDetails, settings), create=True)
    else:
        # An existing folder on the canvas has no project.json until its details are first saved.
        document = project_settings(workspace) or {"name": workspace.name}
    return {key: document.get(key, "") for key in ProjectDetails.model_fields}


def _validated(model, values, *, exclude_unset=True):
    from pydantic import ValidationError

    try:
        return model.model_validate(values).model_dump(exclude_unset=exclude_unset)
    except ValidationError as error:
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        raise ArvexError(f"Invalid command settings for {fields}.") from None


def agent_config(workspace, name, settings):
    from arvex_server.server import AgentUpdate

    changes = _validated(AgentUpdate, settings)
    if any(value is None for value in changes.values()):
        raise ArvexError("Provide a value for each setting you change.")
    return configuration(update_configuration(load_agent(name, workspace), **changes))


def agent_properties(workspace, name, settings=None):
    from arvex_server.server import ProjectProperties

    agent = load_agent(name, workspace)
    return properties(agent) if settings is None else save_properties(
        agent, **_validated(ProjectProperties, settings, exclude_unset=False)
    )


def channel(workspace, operation, key, name=None):
    return {"channels": channel_options(change_channel(workspace, key, operation=operation, name=name))}


def studio(workspace, name, section, settings, identifier=None):
    from arvex_server.server import (StudioArguments, StudioComponentUpdate, StudioEvaluationCases, StudioKnowledgeDocument,
                                     StudioLoopGraph, StudioRuntimeUpdate)

    agent = load_agent(name, workspace)
    if section == "component":
        if not identifier:
            raise ArvexError("Provide the component identifier.")
        return update_component(agent, identifier, **_validated(StudioComponentUpdate, settings))
    if section == "runtime":
        return save_studio_settings(agent, **_validated(StudioRuntimeUpdate, settings, exclude_unset=False))
    if section == "loop":
        values = _validated(StudioLoopGraph, settings)
        return save_loop(agent, values["graph"], values["revision"])
    if section == "knowledge":
        values = _validated(StudioKnowledgeDocument, settings)
        return save_knowledge(agent, values["name"], values["text"], values.get("revision"))
    if not agent.packaged:
        raise ArvexError("Use a portable agent to save Studio settings.")
    if section == "arguments":
        from arvex_server.studio import studio_state, validate_arguments

        values = _validated(StudioArguments, settings)
        with agent.definition_lock():
            path = agent.path / "agent.json"
            write_json(path, {**read_json(path), "arguments": validate_arguments(values["arguments"])})
        return studio_state(agent)

    from arvex_server.platform_eval import cases_path, validate_cases

    values = _validated(StudioEvaluationCases, settings)
    cases = validate_cases(values["cases"], allow_empty=True)
    with agent.definition_lock():
        path = cases_path(agent)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        write_json(path, {"cases": cases})
    return {"cases": cases}


def evaluate_agent(workspace, name, demo=False):
    return evaluate(load_agent(name, workspace), demo=demo)


def files(workspace, path=".", after=""):
    return ProjectFiles(work_directory(workspace)).list_directory(path, after)


def file(workspace, path):
    return ProjectFiles(work_directory(workspace)).read_text(path)


def chat(workspace, name, message, message_id=None, demo=False, *, confirm=None, on_event=None, on_tool_result=None):
    agent = load_agent(name, workspace)
    require_channel(agent, "workbench")
    with agent.chat_session(demo=demo, confirm_tool_access=confirm) as send:
        return send(message, message_id=message_id or uuid4().hex, on_event=on_event, on_tool_result=on_tool_result)


def _identity(result):
    return result


def _agent_summary(result):
    return {key: result[key] for key in ("name", "effective_model", "tools")}


def _property_summary(result):
    return {key: result[key] for key in ("name", "model", "instance", "disabled_channels")}


def _studio_summary(result):
    return {"saved": True, **({"revision": result["revision"]} if "revision" in result else {})}


# Each entry defines one command's accepted flags, implementation, and printed result.
COMMANDS = {
    "list-projects": (workspace_project_nodes, {}, _identity),
    "create-project": (lambda workspace, name: {"project": add_project(workspace, name)}, {"name": str}, _identity),
    "move-project": (move_project_node, {"x": float, "y": float, "identifier": str}, _identity),
    "delete-project": (delete_project_node, {"identifier": str}, _identity),
    "project-details": (project_details, {"settings": dict}, _identity),
    "list-agents": (agent_names, {}, _identity),
    "agent-library": (lambda workspace: library(), {}, _identity),
    "create-agent": (create_agent, {"name": str}, _agent_summary),
    "delete-agent": (delete_agent, {"name": str}, _identity),
    "move-agent": (move_agent, {"name": str, "x": float, "y": float}, _identity),
    "deploy-agent": (deploy_agent, {"source": str, "x": float, "y": float}, _identity),
    "add-agent-directory": (lambda workspace, path: add_folder(path), {"path": str},
                            lambda result: {"folders": result["folders"]}),
    "agent-config": (agent_config, {"name": str, "settings": dict}, _agent_summary),
    "agent-properties": (agent_properties, {"name": str, "settings": dict}, _property_summary),
    "channel": (channel, {"operation": ("add", "edit", "delete"), "key": str, "name": str}, _identity),
    "agent-studio": (studio, {"name": str, "section": ("component", "runtime", "loop", "knowledge", "arguments", "evaluations"),
                             "settings": dict, "identifier": str}, _studio_summary),
    "evaluate": (evaluate_agent, {"name": str, "demo": bool}, _identity),
    "chat": (chat, {"name": str, "message": str, "message_id": str, "demo": bool}, _identity),
    "list-files": (files, {"path": str, "after": str}, _identity),
    "read-file": (file, {"path": str}, _identity),
}

OPTIONAL_FLAGS = {
    ("move-project", "identifier"), ("project-details", "settings"), ("agent-properties", "settings"),
    ("channel", "name"), ("agent-studio", "identifier"),
    ("list-files", "path"), ("list-files", "after"),
    ("chat", "message_id"),
}


def _json_object(value):
    try:
        result = parse_json(value)
    except (ValueError, RecursionError):
        raise argparse.ArgumentTypeError("Provide a JSON object with unique keys.") from None
    if not isinstance(result, dict):
        raise argparse.ArgumentTypeError("Provide a JSON object.")
    return result


def register(actions):
    parser = actions.add_parser("workspace", help="Run workbench operations from the terminal")
    parser.add_argument("--directory", type=Path, default=Path.cwd(), help="Workspace or project directory")
    commands = parser.add_subparsers(dest="workspace_action", required=True)
    for action, (_, fields, _) in COMMANDS.items():
        command = commands.add_parser(action)
        for key, spec in fields.items():
            flag = "--" + key.replace("_", "-")
            if spec is bool:
                command.add_argument(flag, action="store_true")
            else:
                required = (action, key) not in OPTIONAL_FLAGS
                if isinstance(spec, tuple):
                    command.add_argument(flag, choices=spec, required=required)
                else:
                    command.add_argument(flag, type=_json_object if spec is dict else spec, required=required)


def _redact_fields(value):
    if isinstance(value, dict):
        return {key: "[redacted]" if key.lower().replace("-", "_") in
                {"headers", "env", "credentials", "api_key", "password", "secret", "token", "authorization"}
                else _redact_fields(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_fields(item) for item in value]
    return value


def command_args(directory, action, arguments):
    args = ["arvex", "workspace", "--directory", str(directory), action]
    for key in COMMANDS[action][1]:
        value = arguments.get(key)
        flag = "--" + key.replace("_", "-")
        if value is True:
            args.append(flag)
        elif value is not None and value is not False:
            encoded = json.dumps(_redact_fields(value), ensure_ascii=False, separators=(",", ":")) if isinstance(value, dict) else str(value)
            args.append(f"{flag}={encoded}")
    return args


def output(action, result):
    shown = COMMANDS[action][2](result)
    return shown if isinstance(shown, str) else json.dumps(shown, ensure_ascii=False, indent=2)


def execute(directory, action, arguments, *, terminal=None, run=None):
    if terminal is not None:
        terminal.command(*command_args(directory, action, arguments))
    try:
        result = run() if run else COMMANDS[action][0](directory, **arguments)
    except (ArvexError, OSError, Timeout, UnicodeError) as error:
        if terminal is not None:
            terminal.write(f"Error: {error}", kind="error")
            terminal.write("Exit 1", kind="error")
        raise
    if terminal is not None:
        terminal.write(output(action, result))
        terminal.write("Exit 0")
    return result


def run_cli(args):
    workspace = project_directory(args.directory)
    action = args.workspace_action
    arguments = {key: getattr(args, key) for key in COMMANDS[action][1] if getattr(args, key) is not None}
    if action == "chat":
        from arvex_clt.tools.permissions import console_approval

        result = chat(workspace, **arguments, confirm=console_approval)
    else:
        result = execute(workspace, action, arguments)
    print(output(action, result))

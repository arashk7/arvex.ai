"""Launch the constellation workbench and route its project workspaces."""

from asyncio import Lock
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import subprocess
import sys
from threading import Thread
from urllib.parse import urlencode

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse

from arvex_server.project_directory import list_projects, project_folder, project_settings, workspace_project_nodes
from arvex_server.server import bind_listener, create_app
from arvex_server.settings import ArvexError
from .agent_templates import catalog
from .canvas import Canvas, connected_projects
from .transcript import TerminalLog


def workspace_app(directory, token, *, demo, origin=None, source=None, workspace=None):
    terminal = TerminalLog(secrets=(token,))
    terminal.command("arvex", "gui", directory, *(("--demo",) if demo else ()))
    terminal.write("Workbench ready.")
    editor = None
    app = create_app(directory, token, token_urlsafe(16), demo=demo, gui=True, terminal=terminal,
                     gui_frame_origin=lambda: editor.origin if editor else None)
    original_lifespan = app.router.lifespan_context
    projects = {}
    lock = Lock()
    resources = AsyncExitStack()
    canvas = Canvas(directory)
    default_workspace = Path(workspace).expanduser().resolve() if workspace is not None else directory
    direct = canvas.resolve(source)[1] if source else None

    async def editor_server():
        from .gui import LocalServer

        nonlocal editor
        async with lock:
            if editor is None:
                editor = LocalServer(directory=directory, workspace=default_workspace, demo=demo, frame_parent=origin, terminal=terminal)
                Thread(target=editor.serve_forever, daemon=True).start()
                resources.callback(editor.server_close)
                resources.callback(editor.shutdown)
            return editor

    @asynccontextmanager
    async def lifespan(application):
        async with original_lifespan(application), resources:
            yield

    app.router.lifespan_context = lifespan

    async def dispatch(scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http":
            return await app(scope, receive, send)
        if path == "/" and scope["method"] == "GET" and origin:
            await editor_server()
        project_route = path.startswith("/_projects/")
        linked_route = path.startswith("/v1/workbench/linked-")
        project_prefix = "/v1/workbench/project"
        overlay = (canvas.manifest.is_file() or direct) and (path == project_prefix or path.startswith(project_prefix + "/"))
        direct_mode = direct and path == "/v1/workbench/mode" and scope["method"] == "GET"
        if not (project_route or linked_route or overlay or direct_mode):
            return await app(scope, receive, send)
        headers = dict(scope.get("headers", ()))
        if not compare_digest(headers.get(b"authorization", b""), f"Bearer {token}".encode()):
            return await JSONResponse({"error": "A valid Bearer API token is required."}, status_code=401)(scope, receive, send)
        try:
            nodes = canvas.nodes()
            placed = next((node for node in nodes if direct and node.get("source") == direct["source"]
                           and node.get("agent_id") == direct["agent_id"]), None)
            if direct_mode:
                data = {"mode": "project", "portable_agent": {"id": placed["id"] if placed else "direct", "name": direct["name"]}}
                return await JSONResponse(data)(scope, receive, send)
            method = scope["method"]
            if overlay and path == project_prefix and method == "GET":
                entries = {item["id"]: item for item in workspace_project_nodes(directory)}
                for node in nodes:
                    if node["kind"] == "project" and "directory" in node:
                        entry = {**entries.get(node["id"], {}), "id": node["id"], "canvas": True,
                                 "name": canvas.project_label(node), "directory": node["directory"]}
                        if position := node.get("constellation_position"):
                            entry["position"] = position
                        entries[node["id"]] = entry
                agents = [{"id": node["id"], "name": node["name"], "project": node["project"],
                           "projects": connected_projects(node),
                           "position": node.get("constellation_position")}
                          for node in nodes if node["kind"] == "agent"]
                if direct and placed is None:
                    agents.append({"id": "direct", "name": direct["name"], "project": None, "projects": [], "preview": True})
                data = {"project": project_settings(directory), "projects": list(entries.values()), "linked_agents": agents}
                return await JSONResponse(data)(scope, receive, send)
            if overlay:
                if path == project_prefix and method == "POST":
                    body = await Request(scope, receive).json()
                    result = canvas.create({"kind": "project", "name": body["name"], "x": 28, "y": 29})
                    node = result["node"]
                    return await JSONResponse({"project": {key: node[key] for key in ("id", "name", "directory")}},
                                              status_code=201)(scope, receive, send)
                project_id, _, action = path.removeprefix(project_prefix + "/").partition("/")
                if any(node["kind"] == "project" and node["id"] == project_id for node in nodes):
                    if method == "PUT" and action == "placement":
                        position = await Request(scope, receive).json()
                        return await JSONResponse(canvas.move_constellation(project_id, "project", position))(scope, receive, send)
                    if method == "DELETE" and not action:
                        return await JSONResponse(canvas.remove_constellation_project(project_id))(scope, receive, send)
                return await app(scope, receive, send)
            if linked_route:
                request = Request(scope, receive)
                route, _, action = path.removeprefix("/v1/workbench/").partition("/")
                if route == "linked-native":
                    from arvex_server.agent import load_agent
                    from arvex_server.project_agents import definition_record, instances, place_definition

                    entries = {item["id"]: item for item in workspace_project_nodes(directory)}
                    entries.update({item["id"]: item for item in nodes if item["kind"] == "project" and "directory" in item})
                    if method == "GET":
                        links = {}
                        for key, entry in entries.items():
                            folder = directory / entry["directory"]
                            if folder.is_dir() and not folder.is_symlink():
                                for item in instances(folder).values():
                                    links.setdefault(item["definition"]["path"], []).append(key)
                        from arvex_server.agent import agent_names
                        result = {name: links[str(agent.path)] for name in agent_names(directory)
                                  if str((agent := load_agent(name, directory)).path) in links} if links else {}
                        return await JSONResponse(result)(scope, receive, send)
                    if method == "POST":
                        body = await request.json()
                        agent = load_agent(body["name"], directory)
                        entry = entries[body["project"]]
                        reference = definition_record(agent.path, "directory")
                        if reference is None:
                            raise ArvexError("This agent definition is unavailable.")
                        result = place_definition(project_folder(directory, entry["directory"]), reference, 255, 120, reuse=True)
                        return await JSONResponse(result)(scope, receive, send)
                if route == "linked-library" and not action and method == "GET":
                    return await JSONResponse(canvas.catalog())(scope, receive, send)
                if route == "linked-templates" and not action and method == "GET":
                    return await JSONResponse({"templates": catalog()})(scope, receive, send)
                if route == "linked-placements" and not action and method == "POST":
                    body = await request.json()
                    if "template" in body:
                        definition = {"name": body["name"], "template": body["template"]}
                    else:
                        _, item = canvas.resolve(body["source"])
                        definition = {"source": item["source"], "agent_id": item["agent_id"]}
                    result = canvas.create({"kind": "agent", **definition, "project": body.get("project"), "x": 28, "y": 29,
                                            # Without a position the canvas lays the agent out in free space.
                                            **({"constellation_position": body["position"]} if body.get("position") else {})})
                    return await JSONResponse(result, status_code=201)(scope, receive, send)
                identifier, _, subpath = action.partition("/")
                node = next((item for item in nodes if item["id"] == identifier and item["kind"] == "agent"), None)
                if node is None and identifier == "direct" and direct and method == "GET":
                    node = {**direct, "project": None}
                if node is None:
                    raise ArvexError("Choose an agent on this canvas.")
                if route == "linked-agents" and method == "PUT":
                    body = await request.json()
                    if subpath == "placement":
                        result = canvas.move_constellation(identifier, "agent", body)
                    elif not subpath:
                        result = canvas.link({**body, "id": identifier})
                    else:
                        return await JSONResponse({"error": "Unsupported canvas action."}, status_code=405)(scope, receive, send)
                    return await JSONResponse(result)(scope, receive, send)
                if method != "GET" or subpath:
                    return await JSONResponse({"error": "Unsupported canvas action."}, status_code=405)(scope, receive, send)
                _, definition = canvas.resolve(node["source"], node["agent_id"])
                working_directory = (canvas.agent_workspace(node["project"], node["source"], node["agent_id"])
                                     if node["project"] else default_workspace)
                if route == "linked-agents":
                    return await JSONResponse({**definition, "workspace": str(working_directory)})(scope, receive, send)
                if route != "linked-editor":
                    return await JSONResponse({"error": "Unsupported canvas action."}, status_code=405)(scope, receive, send)
                params = {"source": node["source"], "agent": node["agent_id"], "from_workbench": "1"}
                if origin:
                    params["workbench_origin"] = origin
                panel = request.query_params.get("panel", "studio")
                if panel not in ("studio", "chat", "profiler"):
                    raise ArvexError("Choose an agent panel.")
                params["panel"] = panel
                if node["project"]:
                    params["project"] = node["project"]
                page = "editor"
                if panel in ("chat", "profiler"):
                    page = "agent-" + panel
                    params.update(workflow_agent=definition["name"])
                elif section := request.query_params.get("section"):
                    if section not in ("instructions", "configuration", "tools", "workflow", "harness", "context", "loop",
                                       "knowledge", "evaluation", "test"):
                        raise ArvexError("Choose an Agent Studio section.")
                    params["section"] = section
                    if section in ("workflow", "loop"):
                        page = section + "-editor"
                        params["workflow_agent"] = definition["name"]
                server = await editor_server()
                url = f"{server.origin}/{page}?{urlencode(params)}#token={server.token}"
                return await JSONResponse({"url": url}, headers={"Cache-Control": "no-store"})(scope, receive, send)
            identifier, _, request_path = path.removeprefix("/_projects/").partition("/")
            item = next((entry for entry in list_projects(directory) if entry["id"] == identifier), None)
            if item is None:
                item = next((entry for entry in nodes if entry["id"] == identifier and entry["kind"] == "project"
                             and "directory" in entry), None)
            if item is None:
                return await JSONResponse({"error": "This project is no longer in the workspace."}, status_code=404)(scope, receive, send)
            folder = project_folder(directory, item["directory"])
            async with lock:
                child = projects.get(identifier)
                if child is None:
                    child = create_app(folder, token, token_urlsafe(16), demo=demo, gui=True, project_view=True,
                                       terminal=terminal)
                    await resources.enter_async_context(child.router.lifespan_context(child))
                    projects[identifier] = child
        except (ArvexError, OSError) as error:
            return await JSONResponse({"error": str(error)}, status_code=400)(scope, receive, send)
        except (ValueError, KeyError, TypeError):
            return await JSONResponse({"error": "Invalid canvas action."}, status_code=400)(scope, receive, send)
        return await child({**scope, "path": "/" + request_path}, receive, send)

    return dispatch


def _launch_browser(url):
    # Browser launchers and their children share a separate set of streams.
    command = [sys.executable, "-I", "-c",
               "import sys, webbrowser; sys.exit(not webbrowser.open(sys.argv[1]))", url]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True, check=False)
        if result.returncode == 0:
            return
    except OSError:
        pass
    print("Could not open the browser automatically. Open the Workbench URL above.", file=sys.stderr, flush=True)


def serve(directory, *, demo, port, open_browser, source=None, workspace=None):
    if not 0 <= port <= 65535:
        raise ArvexError("Choose a port from 0 to 65535.")
    token = token_urlsafe(32)
    class WorkbenchServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                url = f"http://127.0.0.1:{listener.getsockname()[1]}/#token={token}"
                print(f"Workspace: {directory}\nWorkbench: {url}\nPress Ctrl+C to stop the service.", flush=True)
                if open_browser:
                    Thread(target=_launch_browser, args=(url,), daemon=True).start()

    with bind_listener("127.0.0.1", port, False) as listener:
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        app = workspace_app(directory, token, demo=demo, origin=origin, source=source, workspace=workspace)
        config = uvicorn.Config(app, log_level="warning", lifespan="on")
        server = WorkbenchServer(config)
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            pass  # Ctrl+C is the documented way to stop the workbench.
        if not server.started:
            raise ArvexError("The workbench could not start.")
    return 0

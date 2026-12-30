"""Authenticated workbench endpoints for portable workflows."""

import json
from queue import SimpleQueue
from threading import Thread

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from arvex import workflow_definition as definition
from arvex import workflow_runtime as runtime
from arvex import wnodes
from arvex.workflow_cli import save_preset, snapshot

from .settings import ArvexError


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document: dict
    revision: str | None = None


class Template(BaseModel):
    template: str


class Run(BaseModel):
    inputs: dict = Field(default_factory=dict)
    demo: bool = True


class Decision(BaseModel):
    approved: bool


class Preset(BaseModel):
    id: str
    node: dict | None = None


class NewNode(BaseModel):
    name: str = Field(max_length=64)
    label: str | None = Field(default=None, max_length=80)


class NodeSource(BaseModel):
    source: str = Field(max_length=48000)
    revision: str


class InstallNode(BaseModel):
    revision: str



def node_routes(api, selected_agent, terminal=None, *, loop=False):
    base = "/alnodes" if loop else "/wnodes"

    @api.get(base)
    def list_nodes(agent=Depends(selected_agent)):
        nodes, diagnostics = wnodes.library(agent.path, loop=loop)
        return {"catalog": nodes if loop else definition.catalog(agent.path), "diagnostics": diagnostics}

    def node_command(request, agent, args, operation, describe):
        if terminal is not None:
            request.state.workspace_command = True
            terminal.command("arvex", "loop" if loop else "workflow", "--agent", agent.path, "alnode" if loop else "wnode", *args)
        try:
            result = operation()
        except (ArvexError, OSError) as error:
            if terminal is not None:
                terminal.write(f"Error: {error}", kind="error")
                terminal.write("Exit 1", kind="error")
            raise
        if terminal is not None:
            terminal.write(str(describe(result)))
            terminal.write("Exit 0")
        return result

    @api.post(base)
    def create_node(body: NewNode, request: Request, agent=Depends(selected_agent)):
        flags = (f"--label={body.label}",) if body.label else ()
        return node_command(request, agent, ("create", body.name, *flags),
                            lambda: wnodes.create(agent.path, body.name, body.label, loop=loop),
                            lambda item: wnodes.local_directory(agent.path, loop=loop) / f"{item['name']}.py")

    @api.get(base + "/{id}")
    def node_source(id: str, agent=Depends(selected_agent)):
        return wnodes.local(agent.path, id, loop=loop)

    @api.put(base + "/{id}")
    def save_node(id: str, body: NodeSource, agent=Depends(selected_agent)):
        return wnodes.save(agent.path, id, body.source, body.revision, loop=loop)

    @api.delete(base + "/{id}")
    def delete_node(id: str, revision: str, request: Request, agent=Depends(selected_agent)):
        return node_command(request, agent, ("delete", id, "--revision", revision),
                            lambda: wnodes.delete(agent.path, id, revision, loop=loop),
                            lambda item: f"Deleted local Python node {item['name']}.")

    @api.post(base + "/{id}/install")
    def install_node(id: str, body: InstallNode, request: Request, agent=Depends(selected_agent)):
        return node_command(request, agent, ("install", id, "--revision", body.revision),
                            lambda: wnodes.install(agent.path, id, expected=body.revision, loop=loop),
                            lambda item: f"Installed Python node {item['name']} {item['version']}.")

def loop_router(selected_agent, terminal=None):
    from arvex.loop_cli import persist
    from . import loop_plan
    from .agent_graph import revision

    api = APIRouter(prefix="/v1/agents/{name}/loop")
    node_routes(api, selected_agent, terminal, loop=True)

    def snapshot(agent):
        graph = loop_plan.read_graph(agent.path)
        nodes, diagnostics = loop_plan.node_library(agent.path)
        return {"graph": graph, "revision": revision(graph), "catalog": loop_plan.catalog(),
                "nodes": nodes, "diagnostics": diagnostics}

    @api.get("")
    def open_loop(agent=Depends(selected_agent)):
        return snapshot(agent)

    @api.put("")
    def save_loop(body: Draft, agent=Depends(selected_agent)):
        persist(agent, body.document, None, body.revision)
        return snapshot(agent)

    return api


def profiler_router(selected_agent):
    from .profiler import snapshot

    api = APIRouter(prefix="/v1/agents/{name}/profiler")

    @api.get("")
    def profile(agent=Depends(selected_agent)):
        return snapshot(agent)

    return api


def router(selected_agent, workspace_for=None, terminal=None):
    api = APIRouter(prefix="/v1/agents/{name}/workflow")

    @api.get("")
    def open_workflow(workflow: str | None = None, agent=Depends(selected_agent)):
        return snapshot(agent.path, workflow)

    @api.post("/template")
    def create(body: Template, workflow: str | None = None, agent=Depends(selected_agent)):
        definition.save(agent.path, definition.template(body.template), None, name=workflow)
        return snapshot(agent.path, workflow)

    @api.put("")
    def save(body: Draft, workflow: str | None = None, agent=Depends(selected_agent)):
        revision = definition.save(agent.path, body.document, body.revision, name=workflow)
        return {"document": body.document, "revision": revision,
                "diagnostics": definition.validate(body.document, definition.catalog(agent.path))}

    @api.post("/validate")
    def validate(body: Draft, agent=Depends(selected_agent)):
        return {"diagnostics": definition.validate(body.document, definition.catalog(agent.path))}

    node_routes(api, selected_agent, terminal)

    @api.post("/presets")
    def add_preset(body: Preset, workflow: str | None = None, agent=Depends(selected_agent)):
        return save_preset(agent.path, body.id, node=body.node, name=workflow)

    @api.get("/trace/{run_id}")
    def trace(run_id: str, agent=Depends(selected_agent)):
        return runtime.trace(agent, run_id)

    @api.get("/approvals")
    def approvals(agent=Depends(selected_agent)):
        return runtime.approvals(agent).workflow_pending()

    @api.post("/approvals/{identifier}")
    def decide(identifier: str, body: Decision, agent=Depends(selected_agent)):
        runtime.approvals(agent).decide(identifier, body.approved)
        return {"id": identifier, "approved": body.approved}

    def stream(agent, workspace, **options):
        events = SimpleQueue()

        if terminal is not None:
            target = agent.name if getattr(agent, "instance", None) else agent.path
            flags = ("--agent", target, "--workspace", workspace, "--json")
            if options.get("run_id"):
                terminal.command("arvex", "workflow", *flags, "resume", options["run_id"])
            else:
                mode = ("--demo",) if options.get("demo") else ()
                inputs = runtime._event_safe(options["inputs"], ())
                terminal.command("arvex", "workflow", *flags, "--name", options["name"], "run", *mode,
                                 "--inputs", json.dumps(inputs, ensure_ascii=False))

        def run():
            try:
                result = runtime.run(agent, workspace=workspace, on_event=events.put, **options)
                if terminal is not None:
                    terminal.write(json.dumps(result, indent=2, ensure_ascii=False))
                    code = {"completed": 0, "paused": 3, "failed": 1}[result["status"]]
                    terminal.write(f"Exit {code}", kind="error" if code == 1 else "output")
                events.put({"type": "final", "result": result})
            except ArvexError as error:
                if terminal is not None:
                    terminal.write(f"Error: {error}\nExit 1", kind="error")
                events.put({"type": "error", "error": str(error)})
            except Exception:
                import logging

                logging.exception("Workflow execution failed")
                events.put({"type": "error", "error": "Workflow execution failed. See the server log."})
            finally:
                events.put(None)

        def content():
            Thread(target=run, daemon=True, name="arvex-workflow-stream").start()
            for event in iter(events.get, None):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(content(), media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})

    @api.post("/run")
    def execute(body: Run, request: Request, workflow: str | None = None, agent=Depends(selected_agent)):
        workspace = agent.work_directory if workspace_for is None else workspace_for(agent, request)
        request.state.workspace_command = terminal is not None
        return stream(agent, workspace, inputs=body.inputs, demo=body.demo, name=definition.bounded_path(agent.path, workflow).stem)

    @api.post("/resume/{run_id}")
    def resume(run_id: str, request: Request, agent=Depends(selected_agent)):
        workspace = agent.work_directory if workspace_for is None else workspace_for(agent, request)
        request.state.workspace_command = terminal is not None
        return stream(agent, workspace, run_id=run_id)

    return api

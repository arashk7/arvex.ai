"""Run the same local coding tasks through Arvex and Codex and grade their outputs."""

import argparse
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from cases import CASES, Case


IMAGE = "python:3.12-slim"
FILE_LIMIT = 12_000
PROMPT_SUFFIX = "\nKeep the implementation in the requested files. Leave the other supplied files intact."


def command(args, *, timeout, text_input=None):
    with subprocess.Popen(args, start_new_session=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.PIPE if text_input is not None else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            stdout, stderr = process.communicate(text_input, timeout=timeout)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            stdout, stderr = process.communicate()
            return subprocess.CompletedProcess(args, 124, stdout, stderr + "\nBenchmark time limit reached.")
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def docker_command():
    socket = Path(f"/run/user/{os.getuid()}/docker.sock")
    if not socket.is_socket() or socket.stat().st_uid != os.getuid() or os.getuid() == 0:
        raise RuntimeError("The benchmark requires the current user's rootless Docker socket.")
    docker = ["docker", "--host", f"unix://{socket}"]
    info = command(docker + ["info", "--format", "{{json .SecurityOptions}}"], timeout=10)
    if info.returncode or "name=rootless" not in (json.loads(info.stdout) or []):
        raise RuntimeError("The benchmark requires rootless Docker.")
    image = command(docker + ["image", "inspect", IMAGE, "--format", "{{.Id}}"], timeout=10)
    if image.returncode:
        raise RuntimeError(f"Provision {IMAGE} in the rootless Docker image store first.")
    return docker, image.stdout.strip()


def run_arvex(case, workspace, config, model, image):
    # This entry point runs in a separate process so each agent has the same wall-time limit.
    from arvex_server.agent import load_agent
    from arvex_server.configuration import update_configuration
    from arvex_server.execution import agent_token_usage
    from arvex_server.project_config import update_sandbox_configuration
    from arvex_server.registry import scaffold_agent
    from arvex_server.settings import ArvexError, read_json, shared_settings, write_json
    from arvex_server.workflow import WorkflowStore

    settings = shared_settings(config)
    if settings.get("claude_account") or settings.get("claude_profile"):
        raise RuntimeError("Select an OpenAI connection for the Arvex trial.")

    update_sandbox_configuration(workspace, {"enabled": True, "image": image, "session_seconds": 300,
                                           "network": "none", "include": sorted(set(case.files) | set(case.outputs))})
    definition = workspace / "agents" / "leader"
    definition.mkdir(parents=True)
    scaffold_agent(definition, "leader", "Implement only the requested changes and verify the resulting files.")
    manifest = definition / "agent.json"
    write_json(manifest, {**read_json(manifest), "config_dir": str(config), "model": model,
                         "file_access": "write", "subagents_enabled": True})
    os.environ["ARVEX_REGISTRY"] = str(workspace.parent / "registry")
    agent = update_configuration(load_agent("leader", workspace),
                                 max_subagents=5, subagent_access="write", approval_mode="always",
                                 tools=["filesystem", "terminal"])

    error, answer = "", ""
    try:
        # Pin the leader and every delegated tier to the comparison model.
        with patch("arvex_server.agent.selected_model", return_value=model):
            answer = agent.chat(case.prompt + PROMPT_SUFFIX, confirm_tool_access=lambda request: True)
    except ArvexError as failure:
        error = str(failure)

    usage = agent_token_usage(agent)
    totals = usage["total"]
    store = WorkflowStore(agent)
    workers = store.tasks()
    tools = {}
    if store.path.exists():
        with store.connect() as db:
            tools = dict(db.execute("SELECT operation, COUNT(*) FROM tool_artifacts GROUP BY operation"))
    reported_tokens = totals["total_tokens"] if totals["usage_reported_calls"] else None
    return {"answer": answer, "error": error, "reported_tokens": reported_tokens, "calls": totals["calls"],
            "leader_calls": usage["own"]["calls"], "worker_calls": usage["subagents"]["calls"],
            "calls_with_usage": totals["usage_reported_calls"], "tool_operations": tools,
            "workers_started": len(workers), "workers_completed": sum(task["status"] == "completed" for task in workers)}


def run_arvex_trial(options, case_name, workspace, image):
    result = command([sys.executable, __file__, "--arvex-trial", "--arvex-config", str(options.arvex_config),
                      "--model", options.model, "--case", case_name, "--workspace", str(workspace), "--image", image],
                     timeout=options.timeout)
    if result.returncode:
        return {"error": result.stderr.strip()[-1800:], "agent_exit_code": result.returncode}
    return {**json.loads(result.stdout), "agent_exit_code": result.returncode}


def run_codex(options, case, workspace):
    result = command([options.codex, "-a", "never", "exec", "--ephemeral", "--ignore-user-config", "--ignore-rules",
                      "--sandbox", "workspace-write", "--skip-git-repo-check", "--json", "--color", "never",
                      "-m", options.model, "-c", 'model_reasoning_effort="medium"',
                      "-c", "sandbox_workspace_write.network_access=false", "-c", "agents.max_threads=6",
                      "-C", str(workspace), "-"],
                     timeout=options.timeout, text_input=case.prompt + PROMPT_SUFFIX)
    events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    usage = [event["usage"] for event in events if event["type"] == "turn.completed" and event.get("usage")]
    items = [event["item"] for event in events if event["type"] == "item.completed" and "item" in event]
    error = next((event.get("message", "") for event in reversed(events) if event["type"] == "error"), "")
    tools = {}
    for item in items:
        kind = item["type"]
        if kind in {"command_execution", "file_change", "mcp_tool_call", "collab_tool_call", "collab_agent_tool_call"}:
            tools[kind] = tools.get(kind, 0) + 1
    return {"agent_exit_code": result.returncode, "error": error or (result.stderr.strip()[-1800:] if result.returncode else ""),
            "reported_tokens": sum(turn.get("input_tokens", 0) + turn.get("output_tokens", 0) for turn in usage) if usage else None,
            "tool_operations": tools,
            "answer": next((item["text"] for item in reversed(items) if item["type"] == "agent_message"), "")}


def actual_files(case: Case, workspace: Path, agent: str):
    names = set(case.files) | set(case.outputs)
    if agent == "arvex":
        from arvex_clt.sandbox.review import read_bundle

        files = {path: text.encode() for path, text in case.files.items()}
        bundles = list((workspace / ".arvex-sandbox" / "changes").glob("*.json"))
        if len(bundles) > 1:
            raise RuntimeError("More than one sandbox produced changes for this trial.")
        if bundles:
            for change in read_bundle(workspace, bundles[0].stem)["changes"]:
                path = change["path"]
                if path in names:
                    files.pop(path, None)
                    if "content" in change:
                        files[path] = change["content"].encode()
        return files

    files = {}
    for name in names:
        path = workspace / name
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= FILE_LIMIT:
            files[name] = path.read_bytes()
    return files


def grade(case, workspace, folder, agent, docker, image):
    files = actual_files(case, workspace, agent)
    missing = sorted(set(case.outputs) - files.keys())
    changed = sorted(name for name, text in case.files.items() if name not in case.outputs and files.get(name) != text.encode())
    if agent == "arvex":
        from arvex_clt.sandbox.review import read_bundle

        edited = {change["path"] for bundle in (workspace / ".arvex-sandbox" / "changes").glob("*.json")
                  for change in read_bundle(workspace, bundle.stem)["changes"]}
    else:
        edited = {path.relative_to(workspace).as_posix() for path in workspace.rglob("*")
                  if (path.is_file() or path.is_symlink()) and "__pycache__" not in path.relative_to(workspace).parts}
        edited -= set(case.files) - set(changed)
    outside = sorted(edited - set(case.outputs))
    if missing or changed or outside:
        return {"passed": False, "missing_outputs": missing, "changed_inputs": changed, "out_of_scope": outside}
    folder.mkdir(mode=0o755)
    for name, contents in files.items():
        (folder / name).write_bytes(contents)
    result = command(docker + ["run", "--rm", "--pull=never", "--network", "none", "--read-only",
                               "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "256m",
                               "--cpus", "1", "--pids-limit", "64", "--user", "65534:65534",
                               "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777", "--workdir", "/submission",
                               "--mount", f"type=bind,source={folder},target=/submission,readonly",
                               image, "timeout", "-k", "1", "25", "python3", "-B", "-c", case.verifier], timeout=30)
    if result.returncode == 125:
        raise RuntimeError("The verifier container could not start: " + result.stderr.strip())
    return {"passed": result.returncode == 0, "out_of_scope": outside, "verifier_exit_code": result.returncode,
            "verifier": (result.stdout + result.stderr)[-4000:]}


def trial_status(run, grade_result):
    if run["agent_exit_code"] == 124:
        return "timeout"
    error = run["error"].lower()
    if any(message in error for message in ("usage limit", "usage is limited", "rate limit", "http 429")):
        return "blocked"
    if error or run["agent_exit_code"]:
        return "error"
    return "pass" if grade_result["passed"] else "fail"


def run_suite(options):
    docker, image = docker_command()
    selected = options.case or list(CASES)
    version = command([options.codex, "--version"], timeout=10) if options.agent != "arvex" else None
    if version and version.returncode:
        raise RuntimeError("Could not run the Codex CLI.")
    agents = ("arvex", "codex") if options.agent == "both" else (options.agent,)
    with options.output.open("x", encoding="utf-8") as report:
        report.write(json.dumps({"type": "configuration", "model": options.model, "time_limit_seconds": options.timeout,
                                 "grader_image": image, "codex_version": version.stdout.strip() if version else None}) + "\n")
        for case_name in selected:
            case = CASES[case_name]
            for agent in agents:
                print(f"Running {case_name} with {agent}…", flush=True)
                with TemporaryDirectory(prefix="arvex-benchmark-") as temporary:
                    root = Path(temporary).resolve()
                    workspace = root / "task"
                    workspace.mkdir()
                    for name, text in case.files.items():
                        (workspace / name).write_text(text, encoding="utf-8")
                    start = time.monotonic()
                    run = (run_arvex_trial(options, case_name, workspace, image) if agent == "arvex"
                           else run_codex(options, case, workspace))
                    elapsed = round(time.monotonic() - start, 2)
                    result = ({"passed": None} if run["error"] or run["agent_exit_code"]
                              else grade(case, workspace, root / "grader", agent, docker, image))
                    status = trial_status(run, result)
                    report.write(json.dumps({"type": "trial", "case": case_name, "agent": agent,
                                             "seconds": elapsed, "status": status, **run, **result}) + "\n")
                    report.flush()
                    token_count = run.get("reported_tokens")
                    usage = f"{token_count:,} reported tokens" if token_count is not None else "usage unavailable"
                    print(f"{case_name} / {agent}: {status.upper()}, {elapsed:.2f} s, {usage}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Use the same model ID for both agents")
    parser.add_argument("--arvex-config", type=Path, default=Path(".arvex"), help="Read an existing Arvex connection")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--agent", choices=("both", "arvex", "codex"), default="both")
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--timeout", type=int, default=180, help="Wall-clock limit for each agent trial")
    parser.add_argument("--output", type=Path, help="Write JSON Lines to a new report file")
    parser.add_argument("--arvex-trial", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--workspace", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--image", help=argparse.SUPPRESS)
    options = parser.parse_args()
    options.arvex_config = options.arvex_config.expanduser().resolve()
    if options.arvex_trial:
        print(json.dumps(run_arvex(CASES[options.case[0]], options.workspace, options.arvex_config, options.model, options.image)))
    else:
        if not options.output or not 1 <= options.timeout <= 240:
            parser.error("Provide --output and a timeout from 1 to 240 seconds.")
        run_suite(options)


if __name__ == "__main__":
    main()

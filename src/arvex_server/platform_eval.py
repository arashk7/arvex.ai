"""Isolated acceptance cases and reproducible offline runtime timings."""

from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile
from statistics import median
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from .agent import load_package_agent
from .plugin_runtime import PluginSet
from .registry import package, regular
from .settings import ArvexError, read_json, write_json


@contextmanager
def evaluation_agent(agent):
    with TemporaryDirectory(prefix="arvex-eval-") as temporary:
        directory = Path(temporary)
        _, data, files = package(agent.path, expected="agent")
        for file in files:
            target = directory / file.relative_to(agent.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(file, target)
        data.update(persistent_memory=False, file_access="none", terminal_access=False, subagents_enabled=False,
                    mcp_servers={}, internet_access=False, config_dir=str(agent.config_dir))
        data["id"] = uuid4().hex
        write_json(directory / "agent.json", data)
        yield load_package_agent(directory, data=data)


def validate_cases(cases, *, allow_empty=False):
    if not isinstance(cases, list) or not (0 if allow_empty else 1) <= len(cases) <= 40:
        raise ArvexError("Run between 1 and 40 evaluation cases.")
    for case in cases:
        if (not isinstance(case, dict) or not all(isinstance(case.get(key), str) and case[key].strip()
                and len(case[key]) <= maximum for key, maximum in (("name", 160), ("message", 12000), ("contains", 2000)))):
            raise ArvexError("Each evaluation case needs name, message, and contains strings.")
    return cases


def cases_path(agent):
    directory = agent.path / "evals"
    path = directory / "cases.json"
    if directory.is_symlink() or path.is_symlink():
        raise ArvexError("Evaluation files cannot be symbolic links.")
    return path


def evaluate(agent, *, demo=False):
    cases = validate_cases(read_json(regular(cases_path(agent))).get("cases"))
    results = []
    for case in cases:
        start = time.monotonic()
        result = {"name": case["name"], "passed": False}
        try:
            with evaluation_agent(agent) as fixture:
                answer = fixture.chat(case["message"], demo=demo)
                data = read_json(fixture.path / "agent.json")
                extensions = PluginSet(data, project=fixture.path, definition=fixture.path)
                plugin_passes = all(extensions.invoke(name, "evaluate", {"case": case, "answer": answer}) is True
                                    for name in extensions.hosts("evaluate"))
            result.update(answer=answer, passed=case["contains"] in answer and plugin_passes)
        except ArvexError as error:
            result["error"] = str(error)
        result["milliseconds"] = round((time.monotonic() - start) * 1000, 2)
        results.append(result)
    return {"passed": all(case["passed"] for case in results), "cases": results}


def benchmark(agent, *, samples):
    if not 1 <= samples <= 20:
        raise ArvexError("Choose between 1 and 20 benchmark samples.")
    measurements = {}
    for label, enabled in (("disabled", False), ("enabled", True)):
        startup, runs = [], []
        for _ in range(samples):
            with evaluation_agent(agent) as fixture:
                data = read_json(fixture.path / "agent.json")
                start = time.monotonic()
                configured = PluginSet(data if enabled else {}, project=fixture.path)
                startup.append((time.monotonic() - start) * 1000)
                message = "Benchmark the offline model."
                if enabled and (tools := configured.tools()):
                    for target, spec in tools.items():
                        if target.endswith("/rank") and set(spec["inputSchema"].get("required", [])) == {"query", "sources"}:
                            message = f'/tool {target} {{"query":"alpha","sources":["beta", "alpha"]}}'
                            break
                with fixture.chat_session(demo=True) as chat:
                    start = time.monotonic()
                    answer = chat(message, plugins_enabled=enabled)
                    runs.append((time.monotonic() - start) * 1000)
                if message.startswith("/tool ") and '"error":' in answer:
                    raise ArvexError("The benchmark plugin tool returned an error.")
        measurements[label] = {"manifest_startup_ms": round(median(startup), 2), "offline_run_ms": round(median(runs), 2)}
    return {"samples_per_mode": samples, "measurements": measurements}

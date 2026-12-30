"""Install the packaged Arvex runtime into the extension's private virtualenv."""

import fcntl
from pathlib import Path
import shutil
import subprocess
import sys
import venv


def provision(storage):
    storage.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment = storage / ".venv"
    python = environment / "bin" / "python"
    ready = storage / "ready"
    source = str(Path(sys.executable).resolve())
    with (storage / "setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if python.is_file() and ready.is_file() and ready.read_text(encoding="utf-8") == source:
            return
        ready.unlink(missing_ok=True)
        if environment.exists():
            shutil.rmtree(environment)
        builder = venv.EnvBuilder(symlinks=True, with_pip=False)
        builder.create(environment)
        packages = Path(builder.ensure_directories(environment).lib_path)
        shutil.copytree(Path(__file__).with_name("runtime") / "packages", packages, dirs_exist_ok=True)
        subprocess.run(
            [str(python), "-I", "-B", "-c", "from arvex.config import load_agent; from arvex.runtime import run_agent"],
            cwd=storage, check=True, timeout=30,
        )
        ready.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    provision(Path(sys.argv[1]))

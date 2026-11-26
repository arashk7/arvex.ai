"""Build a real wheel and exercise its executable outside the source tree, offline."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import venv


class InstallationCase(unittest.TestCase):
    def test_installed_command_and_plugin_resources(self):
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheels = root / "wheels"
            environment = os.environ.copy()
            environment.pop("PYTHONPATH", None)
            environment.pop("ARAS_HOME", None)
            environment["XDG_DATA_HOME"] = str(root / "user-data")
            environment["PIP_NO_INDEX"] = "1"
            environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
            environment["PIP_CACHE_DIR"] = str(root / "pip-cache")

            def run(*command, cwd=root, stdin=None):
                result = subprocess.run(command, cwd=cwd, env=environment, input=stdin,
                                        text=True, capture_output=True, timeout=90)
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                return result.stdout

            run(sys.executable, "-m", "pip", "wheel", "--no-build-isolation", "--no-deps",
                "--no-index", "--wheel-dir", str(wheels), str(project))
            venv.EnvBuilder(with_pip=True).create(root / "venv")
            binary_dir = root / "venv" / "bin"
            run(str(binary_dir / "python"), "-m", "pip", "install", "--no-deps", "--no-index",
                str(next(wheels.glob("aras_agents-*.whl"))))
            environment["PATH"] = str(binary_dir) + os.pathsep + environment.get("PATH", "")

            self.assertEqual("0.1.0", run("aras", "--version").strip())
            self.assertIn("Manage agents", run("aras", stdin="0\n"))
            run("aras", "agent", "create", "installed-agent")
            run("aras", "memory", "remember", "installed-agent", "installed-memory-sentinel")
            elsewhere = root / "another-working-directory"
            elsewhere.mkdir()
            notes = json.loads(run("aras", "memory", "list", "installed-agent", cwd=elsewhere))
            self.assertEqual("installed-memory-sentinel", notes[0]["text"])
            self.assertFalse((elsewhere / ".aras").exists())
            run("aras", "plugin", "install", "telegram", cwd=elsewhere)
            self.assertTrue(json.loads(run("aras", "telegram", "status"))["installed"])
            self.assertTrue((root / "user-data" / "aras" / "platform.json").exists())

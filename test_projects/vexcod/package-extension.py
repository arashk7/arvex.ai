"""Build a Linux x64 Vexcod VSIX with an offline Arvex runtime."""

from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
from shutil import copy2, copyfileobj, copytree, ignore_patterns, rmtree, which
import subprocess
import tarfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen


PYTHON_RELEASE = "20260807"
PYTHON_ARCHIVE = f"cpython-3.12.13+{PYTHON_RELEASE}-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
PYTHON_SHA256 = "506191be3ee7bd190a8834dcdc1b3bc70aab50608deccc711935aa007239cabd"
SOURCE_SHA256 = "7381b66fd6674fb1f2d2fe6b8240a474f1d9b4ac1135c458943657c9cc2318ae"
UPSTREAM = "https://github.com/astral-sh/python-build-standalone"


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def download(cache, name, url, expected):
    destination = cache / name
    if destination.is_file() and checksum(destination) == expected:
        return destination
    with NamedTemporaryFile(dir=cache, delete=False) as pending:
        temporary = Path(pending.name)
    try:
        with urlopen(url, timeout=60) as response, temporary.open("wb") as stream:
            copyfileobj(response, stream)
        if checksum(temporary) != expected:
            raise RuntimeError(f"The checksum does not match for {name}.")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def package_runtime(repository, stage, build):
    uv = which("uv")
    if uv is None:
        raise RuntimeError("The Vexcod packaging tool requires uv on the build machine.")
    cache = Path(os.environ.get("VEXCOD_BUILD_CACHE", Path.home() / ".cache" / "vexcod-build"))
    cache.mkdir(parents=True, exist_ok=True)
    archive = download(cache, PYTHON_ARCHIVE,
                       f"{UPSTREAM}/releases/download/{PYTHON_RELEASE}/{PYTHON_ARCHIVE.replace('+', '%2B')}",
                       PYTHON_SHA256)
    source = download(cache, f"python-build-standalone-{PYTHON_RELEASE}.tar.gz",
                      f"https://codeload.github.com/astral-sh/python-build-standalone/tar.gz/refs/tags/{PYTHON_RELEASE}",
                      SOURCE_SHA256)
    runtime = stage / "runtime"
    with tarfile.open(archive) as distribution:
        distribution.extractall(build / "python-build", filter="data")
    python_home = runtime / "python"
    extracted = build / "python-build" / "python"
    (python_home / "bin").mkdir(parents=True)
    python = python_home / "bin" / "python3.12"
    copy2(extracted / "bin" / "python3.12", python)
    copytree(extracted / "lib", python_home / "lib",
             ignore=ignore_patterns("__pycache__", "site-packages", "pkgconfig"))
    notices = runtime / "licenses"
    notices.mkdir()
    with tarfile.open(source) as sources:
        for member in sources:
            parts = Path(member.name).parts
            if member.isfile() and len(parts) == 2 and parts[-1].startswith("LICENSE"):
                (notices / parts[-1]).write_bytes(sources.extractfile(member).read())
    (notices / "python-build-standalone.txt").write_text(f"{UPSTREAM}/tree/{PYTHON_RELEASE}\n", encoding="utf-8")

    def run_uv(*args):
        subprocess.run([uv, *args], cwd=repository, check=True)

    requirements = build / "requirements.txt"
    wheels = build / "wheels"
    packages = runtime / "packages"
    run_uv("export", "--quiet", "--locked", "--no-dev", "--no-emit-project", "--output-file", str(requirements))
    run_uv("build", "--wheel", "--python", str(python), "--out-dir", str(wheels))
    install = ("pip", "install", "--target", str(packages), "--python", str(python), "--only-binary=:all:")
    run_uv(*install, "--require-hashes", "-r", str(requirements))
    run_uv(*install, "--no-deps", str(next(wheels.glob("arvex-*.whl"))))
    if (packages / "bin").is_dir():
        rmtree(packages / "bin")


def main():
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Build this Linux x64 VSIX on Linux x64.")
    root = Path(__file__).resolve().parent
    repository = root.parents[1]
    destination = root / "dist"
    destination.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="vexcod-vsix-") as directory:
        build = Path(directory)
        stage = build / "extension"
        copytree(root / "vscode-extension", stage, ignore=ignore_patterns("tests", "__pycache__", "node_modules"))
        manifest = json.loads((stage / "package.json").read_text(encoding="utf-8"))
        artifact = destination / f"arvexer-{manifest['version']}-linux-x64.vsix"
        copytree(root / "vexcod", stage / "agent", ignore=ignore_patterns("*.lock", "__pycache__"))
        copy2(repository / "LICENSE", stage / "LICENSE")
        copy2(root / "README.md", stage / "README.md")
        package_runtime(repository, stage, build)
        vsce = which("vsce")
        command = [vsce] if vsce else ["npm", "exec", "--yes", "--package=@vscode/vsce@3.7.1", "--", "vsce"]
        subprocess.run([*command, "package", "--target", "linux-x64", "--no-dependencies", "--allow-missing-repository",
                        "--out", str(artifact)], cwd=stage, check=True)


if __name__ == "__main__":
    main()

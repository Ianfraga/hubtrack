"""Builds the single-file HubTrack executables. Any target can be built from any system.

    python packaging/build.py                  # this computer's system
    python packaging/build.py macos-arm64 windows-x64
    python packaging/build.py all

Needs Go 1.22+ and uv (https://docs.astral.sh/uv/). Results go to dist/, with SHA256SUMS.
"""
from __future__ import annotations

import gzip
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK, DIST = ROOT / "build", ROOT / "dist"
PYTHON = "3.12"
# target: (uv runtime key, GOOS, GOARCH, wheel platforms)
TARGETS = {
    "linux-x64": ("linux-x86_64-gnu", "linux", "amd64", ["manylinux_2_28_x86_64", "manylinux_2_17_x86_64", "manylinux2014_x86_64"]),
    "macos-arm64": ("macos-aarch64-none", "darwin", "arm64", ["macosx_12_0_arm64"]),
    "macos-x64": ("macos-x86_64-none", "darwin", "amd64", ["macosx_12_0_x86_64"]),
    "windows-x64": ("windows-x86_64-none", "windows", "amd64", ["win_amd64"]),
}
# Parts of the Python runtime HubTrack never uses.
DROP_DIRS = {"test", "tests", "idlelib", "tkinter", "turtledemo", "ensurepip", "lib2to3", "include", "Include", "share",
             "tcl", "libs", "Scripts", "pip", "__pycache__", "pkgconfig", "site-packages"}
DROP_PREFIX = ("tcl", "tk", "libtcl", "libtk", "itcl", "thread2", "_tkinter", "config-3", "_test", "_ctypes_test", "pip-", "turtle.py",
               "2to3", "idle3", "pydoc3", "pip3", "python3-config", "python3.12-config")


def here() -> str:
    system = {"Darwin": "macos", "Windows": "windows", "Linux": "linux"}[platform.system()]
    return f"{system}-{'arm64' if platform.machine().lower() in ('arm64', 'aarch64') else 'x64'}"


def sh(*command, **options):
    subprocess.run([str(c) for c in command], check=True, **options)


def runtime(key: str) -> Path:
    folder = WORK / "runtimes"
    sh("uv", "python", "install", f"cpython-{PYTHON}-{key}", "--install-dir", folder, "--no-bin")
    found = [p for p in folder.glob(f"cpython-{PYTHON}.*-{key}") if p.is_dir() and not p.is_symlink()]
    return max(found, key=lambda p: tuple(map(int, p.name.split("-")[1].split("."))))


def libraries(name: str, platforms: list[str]) -> Path:
    folder = WORK / name / "app"
    shutil.rmtree(folder, ignore_errors=True)
    requirements = [r for r in (ROOT / "requirements.txt").read_text().split("\n") if r and "python_version" not in r]
    if name.startswith("windows"):
        requirements.append("colorama")  # pip evaluates markers for the building system, not the target
    sh(sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--root-user-action=ignore", "--no-compile",
       "--only-binary=:all:", "--python-version", PYTHON, "--implementation", "cp", "--target", folder,
       *(f"--platform={p}" for p in platforms), *requirements)
    shutil.copytree(ROOT / "hubtrack", folder / "hubtrack", ignore=shutil.ignore_patterns("__pycache__"))
    return folder


def pack(target: Path, python: Path, app: Path) -> None:
    def clean(info: tarfile.TarInfo):
        info.uid = info.gid = info.mtime = 0
        info.uname = info.gname = ""
        return info

    def add(archive, base: Path, prefix: str, skip_dirs, skip_prefix=()):
        for folder, dirs, names in os.walk(base):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith(skip_prefix or ("\0",)))
            for name in sorted(names):
                path = Path(folder) / name
                if name.startswith(skip_prefix or ("\0",)) or name.endswith((".pdb", ".a", ".pyi", ".whl")):
                    continue
                archive.add(path, f"{prefix}/{path.relative_to(base).as_posix()}", recursive=False, filter=clean)

    with open(target, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as zipped:
        with tarfile.open(fileobj=zipped, mode="w") as archive:
            add(archive, python, "python", DROP_DIRS, DROP_PREFIX)
            add(archive, app, "app", {"__pycache__", "tests", "bin"})


def build(name: str) -> Path:
    key, goos, goarch, platforms = TARGETS[name]
    print(f"== {name}")
    launcher = WORK / name / "launcher"
    shutil.rmtree(launcher, ignore_errors=True)
    shutil.copytree(ROOT / "packaging" / "launcher", launcher)
    pack(launcher / "payload.tar.gz", runtime(key), libraries(name, platforms))
    DIST.mkdir(exist_ok=True)
    output = DIST / f"hubtrack-{name}{'.exe' if goos == 'windows' else ''}"
    # Go adds the ad-hoc signature that macOS on Apple silicon requires.
    sh("go", "build", "-trimpath", "-ldflags=-s -w", "-o", output, ".", cwd=launcher,
       env={**os.environ, "GOOS": goos, "GOARCH": goarch, "CGO_ENABLED": "0", "GOFLAGS": "-mod=mod"})
    print(f"   {output.relative_to(ROOT)}  {output.stat().st_size / 1e6:.0f} MB")
    return output


def main() -> None:
    names = sys.argv[1:] or [here()]
    names = list(TARGETS) if names == ["all"] else names
    unknown = [n for n in names if n not in TARGETS]
    if unknown:
        sys.exit(f"Unknown target: {', '.join(unknown)}. Choose from {', '.join(TARGETS)} or all.")
    for tool in ("go", "uv"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found. Install it first.")
    for name in names:
        build(name)
    files = sorted(p for p in DIST.glob("hubtrack-*") if p.is_file())
    (DIST / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in files))


if __name__ == "__main__":
    main()

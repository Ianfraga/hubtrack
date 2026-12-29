"""Builds the single-file HubTrack executables. Any target can be built from any system.
The desktop app is built on a Mac only.

    python packaging/build.py                  # this computer's system
    python packaging/build.py macos-arm64 windows-x64
    python packaging/build.py all
    python packaging/build.py app              # HubTrack.app, in a .dmg; also app-arm64 or app-x64

Needs uv (https://docs.astral.sh/uv/), plus Go 1.22+ for the executables or Xcode's command line tools for the app. Results go to dist/, with SHA256SUMS.
"""
from __future__ import annotations

import gzip
import hashlib
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK, DIST = ROOT / "build", ROOT / "dist"
PYTHON = "3.12"
MACOS = "13.0"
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


def build_app(arch: str) -> Path:
    """HubTrack.app: a small program that embeds the Python runtime, so macOS sees HubTrack and not "python"."""
    name = f"macos-{arch}"
    key, _, _, _ = TARGETS[name]
    machine = {"arm64": "arm64", "x64": "x86_64"}[arch]
    print(f"== app {name}")
    # Outside the project: folders synced by iCloud gain attributes that codesign refuses.
    with tempfile.TemporaryDirectory(prefix="hubtrack-app-") as folder:
        return _build_app(Path(folder).resolve(), name, key, arch, machine)


def _build_app(stage: Path, name: str, key: str, arch: str, machine: str) -> Path:
    contents = stage / "HubTrack.app" / "Contents"
    resources, program = contents / "Resources", contents / "MacOS" / "HubTrack"
    program.parent.mkdir(parents=True)
    python = runtime(key)

    def unused(folder, names):
        return [n for n in names if n in DROP_DIRS or n.startswith(DROP_PREFIX) or n.endswith((".a", ".pyi")) or Path(folder) == python and n == "bin"]

    shutil.copytree(python, resources / "python", ignore=unused, symlinks=True)
    sh("uv", "pip", "install", "--quiet", "--python-version", PYTHON, "--python-platform", f"{'aarch64' if arch == 'arm64' else 'x86_64'}-apple-darwin",
       "--target", resources / "app", "-r", ROOT / "requirements-desktop.txt")
    shutil.rmtree(resources / "app" / "bin", ignore_errors=True)
    shutil.copytree(ROOT / "hubtrack", resources / "app" / "hubtrack", ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    shutil.copy(ROOT / "packaging" / "macos" / "HubTrack.icns", resources)
    # A signed app must not change, so the bytecode is compiled now instead of on first use.
    sh(sys.executable if sys.version_info[:2] == (3, 12) else python / "bin" / "python3.12", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash",
       "-s", contents, resources / "python" / "lib" / "python3.12", resources / "app")

    library = resources / "python" / "lib" / "libpython3.12.dylib"
    sh("install_name_tool", "-id", "@executable_path/../Resources/python/lib/libpython3.12.dylib", library, stderr=subprocess.DEVNULL)
    sh("clang", "-O2", "-Wall", "-arch", machine, f"-mmacosx-version-min={MACOS}", f"-I{python / 'include' / 'python3.12'}",
       ROOT / "packaging" / "macos" / "main.c", library, "-o", program)
    version = re.search(r'__version__ = "(.+)"', (ROOT / "hubtrack" / "__init__.py").read_text())[1]
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "io.github.michelleamesquita.hubtrack", "CFBundleName": "HubTrack", "CFBundleDisplayName": "HubTrack",
        "CFBundleExecutable": "HubTrack", "CFBundleIconFile": "HubTrack", "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleShortVersionString": version, "CFBundleVersion": version, "LSMinimumSystemVersion": MACOS,
        "LSApplicationCategoryType": "public.app-category.developer-tools", "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }))
    # Ad-hoc signature: enough to run on Apple silicon, but not notarized.
    native = [p for p in resources.rglob("*") if p.suffix in (".so", ".dylib") and not p.is_symlink()]
    sh("codesign", "--force", "--sign", "-", *native, stderr=subprocess.DEVNULL)
    sh("codesign", "--force", "--sign", "-", contents.parent)
    sh("codesign", "--verify", "--deep", "--strict", contents.parent)

    (stage / "Applications").symlink_to("/Applications")
    DIST.mkdir(exist_ok=True)
    output = DIST / f"hubtrack-{name}.dmg"
    sh("hdiutil", "create", "-quiet", "-ov", "-volname", "HubTrack", "-srcfolder", stage, "-format", "UDZO", output)
    print(f"   {output.relative_to(ROOT)}  {output.stat().st_size / 1e6:.0f} MB")
    return output


def main() -> None:
    names = sys.argv[1:] or [here()]
    names = [here().replace("macos", "app") if n == "app" else n for n in names]
    apps = [n for n in names if n in ("app-arm64", "app-x64")]
    if apps and platform.system() != "Darwin" or "app" in sys.argv[1:] and not apps:
        sys.exit("The desktop app can only be built on a Mac.")
    names = [n for n in names if n not in apps]
    names = list(TARGETS) if names == ["all"] else names
    unknown = [n for n in names if n not in TARGETS]
    if unknown:
        sys.exit(f"Unknown target: {', '.join(unknown)}. Choose from {', '.join(TARGETS)}, all or app.")
    for tool in (["go"] if names else []) + (["clang"] if apps else []) + ["uv"]:
        if not shutil.which(tool):
            sys.exit(f"{tool} not found. Install it first.")
    for name in names:
        build(name)
    for name in apps:
        build_app(name.removeprefix("app-"))
    files = sorted(p for p in DIST.glob("hubtrack-*") if p.is_file())
    (DIST / "SHA256SUMS").write_text("".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in files))


if __name__ == "__main__":
    main()

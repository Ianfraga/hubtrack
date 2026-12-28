"""Data structures shared by importers, scanner and metrics."""
from __future__ import annotations

from dataclasses import dataclass, field

ROOT = "root"


@dataclass
class Lib:
    """One library at one version (a graph node)."""

    ecosystem: str  # ecosystem name as OSV spells it: PyPI, npm, Maven...
    name: str
    version: str
    exact: bool = True  # False when the resolver estimated the version
    dev: bool = False
    files: set[str] = field(default_factory=set)  # manifests that declare the library

    @property
    def id(self) -> str:
        return f"{self.ecosystem}/{self.name}@{self.version}"


@dataclass
class Project:
    """Import result: libraries plus 'A depends on B' relations."""

    libs: dict[str, Lib] = field(default_factory=dict)
    # (dependent, dependency) -> declared version constraint ("" if unknown)
    deps: dict[tuple[str, str], str] = field(default_factory=dict)
    manifests: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def add_lib(self, lib: Lib) -> Lib:
        known = self.libs.get(lib.id)
        if known is None:
            self.libs[lib.id] = lib
            return lib
        known.files |= lib.files
        known.exact = known.exact or lib.exact
        known.dev = known.dev and lib.dev
        return known

    def add_dep(self, parent: str, child: str, spec: str = "") -> None:
        if parent == child:
            return
        if not self.deps.get((parent, child)):
            self.deps[(parent, child)] = spec

    def warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)


class ImportFailure(ValueError):
    """Import error whose message is ready to show to the user."""

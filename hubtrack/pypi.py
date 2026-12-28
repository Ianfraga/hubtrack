"""PyPI metadata and a version resolver that never installs or runs packages.

`pip` may run arbitrary code (setup.py) while resolving dependencies. Since the targets here are
precisely suspicious packages, we use pip's own algorithm (resolvelib) with nothing but public PyPI
metadata. Without a lockfile, the result is "what pip would install today".
"""
from __future__ import annotations

import os
import sys
import time
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor

from packaging.markers import Marker, UndefinedEnvironmentName, default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version
from resolvelib import AbstractProvider, BaseReporter, ResolutionError, Resolver

from .ai import CLASSIFIER
from .internal import Internal
from .net import Http

# Any server with PyPI's JSON API works, such as an internal mirror.
API = os.environ.get("HUBTRACK_PYPI_URL", "https://pypi.org/pypi").rstrip("/")
INDEX_AGE = 6 * 3600
MAX_STEPS = 200_000
TIME_LIMIT = 30  # seconds before giving up on backtracking

Candidate = namedtuple("Candidate", "name version")


def default_python() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _trim_index(data: dict) -> dict:
    """Only what the resolver needs: versions, requires_python and yanked."""
    releases = {}
    for version, files in (data.get("releases") or {}).items():
        if not files:
            continue
        releases[version] = {
            "yanked": all(f.get("yanked") for f in files),
            "python": next((f["requires_python"] for f in files if f.get("requires_python")), None),
        }
    return {"releases": releases}


class PyPI:
    def __init__(self, http: Http, python: str | None = None, internal: Internal | None = None):
        self.http = http
        self.internal = internal or Internal()
        self.python = python or default_python()
        self._matches: dict[tuple[str, str], list[str]] = {}
        self._parsed: dict[str, list] = {}
        self._deps: dict[tuple, list[Requirement]] = {}
        self.env = dict(default_environment())
        self.env.update(
            python_version=self.python,
            python_full_version=f"{self.python}.0",
            sys_platform="linux",
            platform_system="Linux",
            os_name="posix",
            platform_machine="x86_64",
            implementation_name="cpython",
            platform_python_implementation="CPython",
        )

    # ---------------------------------------------------------------- metadata
    def index(self, name: str) -> dict:
        if self.internal("PyPI", name):
            return {}
        data = self.http.get_json(
            f"{API}/{name}/json", key=f"pypi-index:{name}", max_age=INDEX_AGE, trim=_trim_index
        )
        return (data or {}).get("releases", {})

    def requires(self, name: str, version: str) -> list[str] | None:
        """The version's `requires_dist`, or None if that version is not on PyPI."""
        data = self._release(name, version)
        return None if data is None else data["requires"]

    def _release(self, name: str, version: str) -> dict | None:
        if self.internal("PyPI", name):
            return {"requires": [], "ai": False}
        return self.http.get_json(
            f"{API}/{name}/{version}/json",
            key=f"pypi-release:{name}@{version}",
            trim=lambda d: {
                "requires": d["info"].get("requires_dist") or [],
                "ai": CLASSIFIER in (d["info"].get("classifiers") or []),
            },
        )

    def says_ai(self, name: str, version: str) -> bool:
        """Does the library declare itself as AI in its PyPI classifiers?"""
        return bool((self._release(name, version) or {}).get("ai"))

    def vanished(self, name: str, version: str) -> bool:
        """The version left PyPI but the package is still there (internal packages never on PyPI do not count)."""
        return self._release(name, version) is None and bool(self.index(name))

    def active(self, marker: Marker | None, extras: set[str]) -> bool:
        if marker is None:
            return True
        for extra in extras or {""}:
            try:
                if marker.evaluate({**self.env, "extra": extra}):
                    return True
            except UndefinedEnvironmentName:
                return True
        return False

    def dependencies(self, name: str, version: str, extras=frozenset()) -> list[Requirement]:
        key = (name, version, frozenset(extras))
        if key in self._deps:
            return self._deps[key]
        parsed = []
        for text in self.requires(name, version) or []:
            try:
                parsed.append(Requirement(text))
            except InvalidRequirement:
                continue
        wanted = {"", *extras}
        while True:  # `pkg[all]` may require `pkg[a,b]`: expand the package's own extras
            result = [r for r in parsed if self.active(r.marker, wanted)]
            more = {e for r in result if canonicalize_name(r.name) == name for e in r.extras}
            if more <= wanted:
                break
            wanted |= more
        result = [r for r in result if canonicalize_name(r.name) != name and not self.internal("PyPI", r.name)]
        self._deps[key] = result  # only once complete: several threads read it
        return result

    def matches(self, name: str, spec: SpecifierSet) -> list[str]:
        """Versions matching `spec`, newest first, the way pip would choose."""
        key = (name, str(spec))
        if key not in self._matches:
            self._matches[key] = self._compute_matches(name, spec)
        return self._matches[key]

    def _versions(self, name: str) -> list[tuple[Version, str, bool]]:
        """(version, text, installable on the target Python and not yanked), already parsed."""
        if name not in self._parsed:
            rows = []
            for text, info in self.index(name).items():
                try:
                    version = Version(text)
                except InvalidVersion:
                    continue
                usable = not info["yanked"]
                try:
                    if usable and info["python"]:
                        usable = SpecifierSet(info["python"]).contains(f"{self.python}.0", prereleases=True)
                except InvalidSpecifier:
                    pass
                rows.append((version, text, usable))
            self._parsed[name] = rows
        return self._parsed[name]

    def _compute_matches(self, name: str, spec: SpecifierSet) -> list[str]:
        pinned = any(s.operator in ("==", "===") and "*" not in s.version for s in spec)
        stable, pre = [], []
        for version, text, usable in self._versions(name):
            if (usable or pinned) and spec.contains(version, prereleases=True):
                (pre if version.is_prerelease else stable).append((version, text))
        # Pre-releases only count if the constraint names one, or if there is no stable version.
        asked = any(_is_pre(s.version) for s in spec)
        pool = stable + pre if asked or not stable else stable
        return [text for _, text in sorted(pool, reverse=True)]

    def latest(self, name: str, spec: SpecifierSet | None = None) -> str | None:
        return next(iter(self.matches(name, spec if spec is not None else SpecifierSet())), None)

    # --------------------------------------------------------------- resolution
    def resolve(self, roots: list[Requirement], warn, progress=lambda text: None):
        """Returns (versions, edges), with edges[(parent, child)] = constraint; parent None is the project."""
        gone = {}
        for req in roots:
            pin = _pin(req)
            if self.internal("PyPI", req.name):
                gone[canonicalize_name(req.name)] = pin or "unpinned"
            elif pin and not self.matches(canonicalize_name(req.name), req.specifier):
                gone[canonicalize_name(req.name)] = pin
                warn(f"{req.name} {pin}: not on PyPI, so its own dependencies are missing from the graph.")
        roots = [r for r in roots if canonicalize_name(r.name) not in gone and self._known(r, warn)]
        self._warm(roots, progress)
        progress("Resolving compatible versions")
        try:
            chosen, extras = self._solve(roots, progress)
        except ResolutionError:
            chosen, extras = self._best_effort(roots)
        edges: dict[tuple[str | None, str], str] = {}
        broken = []
        wanted = [(None, r) for r in roots]
        for name, version in chosen.items():
            wanted += [(name, r) for r in self.dependencies(name, version, extras.get(name, ()))]
        for parent, req in wanted:
            child = canonicalize_name(req.name)
            if child == parent or child not in chosen:
                continue
            edges[(parent, child)] = edges.get((parent, child)) or str(req.specifier)
            if not req.specifier.contains(chosen[child], prereleases=True):
                broken.append(f"{parent or 'the project'} requires {child}{req.specifier} but the scan used {chosen[child]}")
        if broken:
            more = f" and {len(broken) - 4} more conflicts" if len(broken) > 4 else ""
            warn("The declared versions are not compatible with each other, so pip would not install this set. "
                 f"The scan used the oldest disputed version: {'; '.join(broken[:4])}{more}.")
        for name, pin in gone.items():
            chosen[name] = pin
            edges[(None, name)] = "" if pin == "unpinned" else f"=={pin}"
        return chosen, edges

    def _known(self, req: Requirement, warn) -> bool:
        name = canonicalize_name(req.name)
        if not self.index(name):
            warn(f"{name}: not found on PyPI (internal, removed, or misspelled). "
                 "If it is internal, add it to the internal packages so that its name is never sent out.")
            return False
        if not self.matches(name, req.specifier):
            warn(f"{req}: no published version matches. The library was left out of the scan.")
            return False
        return True

    def _warm(self, roots, progress, rounds: int = 12) -> None:
        """Downloads the likeliest metadata in parallel; the resolver itself is sequential."""
        level, seen = list(roots), set()
        with ThreadPoolExecutor(12) as pool:
            for _ in range(rounds):
                level = [r for r in level if (canonicalize_name(r.name), str(r.specifier)) not in seen]
                if not level:
                    return
                seen |= {(canonicalize_name(r.name), str(r.specifier)) for r in level}

                def expand(req):
                    name = canonicalize_name(req.name)
                    version = self.latest(name, req.specifier)
                    return self.dependencies(name, version, req.extras) if version else []

                level = [r for found in pool.map(expand, level) for r in found]
                progress(f"Reading PyPI metadata: {len({n for n, _ in seen})} libraries")

    def _solve(self, roots, progress):
        """Extras are part of the package; solving repeats until no new extra shows up."""
        extras: dict[str, set[str]] = {}
        for req in roots:
            extras.setdefault(canonicalize_name(req.name), set()).update(req.extras)
        reporter = _Reporter(progress)
        while True:
            result = Resolver(_Provider(self, roots, extras), reporter).resolve(roots, max_rounds=MAX_STEPS)
            chosen = {name: c.version for name, c in result.mapping.items()}
            grew = False
            for name, version in chosen.items():
                for req in self.dependencies(name, version, extras.get(name, ())):
                    known = extras.setdefault(canonicalize_name(req.name), set())
                    grew |= not req.extras <= known
                    known |= req.extras
            if not grew:
                return chosen, extras

    def _best_effort(self, roots):
        """Unsolvable set: the oldest disputed version wins, so that risk is not hidden."""
        chosen: dict[str, str] = {}
        extras: dict[str, set[str]] = {}
        for _ in range(25):
            asked: dict[str, list[tuple[bool, SpecifierSet]]] = {}
            queue = [(True, r) for r in roots]
            for name, version in chosen.items():
                queue += [(False, r) for r in self.dependencies(name, version, extras.get(name, ()))]
            for is_root, req in queue:
                name = canonicalize_name(req.name)
                asked.setdefault(name, []).append((is_root, req.specifier))
                extras.setdefault(name, set()).update(req.extras)
            picked = {}
            for name, wanted in asked.items():
                merged = SpecifierSet(",".join(str(s) for _, s in wanted if str(s)))
                version = self.latest(name, merged)
                if not version:
                    own = [s for is_root, s in wanted if is_root]
                    options = [v for v in (self.latest(name, s) for s in own or [s for _, s in wanted]) if v]
                    version = min(options, key=Version, default=None)
                if version:
                    picked[name] = version
            if picked == chosen:
                break
            chosen = picked
        return chosen, extras


def _pin(req: Requirement) -> str | None:
    """Exact version requested with ==, if any."""
    exact = [s.version for s in req.specifier if s.operator in ("==", "===") and "*" not in s.version]
    return exact[0] if len(exact) == 1 else None


def _is_pre(text: str) -> bool:
    try:
        return Version(text.removesuffix(".*")).is_prerelease
    except InvalidVersion:
        return False


class _Reporter(BaseReporter):
    def __init__(self, progress):
        self.progress = progress
        self.limit = time.monotonic() + TIME_LIMIT

    def starting_round(self, index):
        if time.monotonic() > self.limit:
            raise ResolutionError("timed out")
        if index and index % 100 == 0:
            self.progress(f"Resolving compatible versions: step {index}")


class _Provider(AbstractProvider):
    """Connects resolvelib to PyPI metadata."""

    def __init__(self, pypi: PyPI, roots, extras):
        self.pypi = pypi
        self.extras = extras
        self.order = {canonicalize_name(r.name): i for i, r in reversed(list(enumerate(roots)))}
        # Parsing specifiers dominates backtracking time, so everything is cached.
        self._texts: dict[int, tuple] = {}
        self._found: dict[tuple[str, str], list[str]] = {}
        self._fits: dict[tuple[str, str], bool] = {}

    def _text(self, req: Requirement) -> str:
        known = self._texts.get(id(req))
        if known is None:
            known = self._texts[id(req)] = (str(req.specifier), req)  # keep req alive so its id is not reused
        return known[0]

    def _options(self, name: str, text: str) -> list[str]:
        key = (name, text)
        if key not in self._found:
            self._found[key] = self.pypi.matches(name, SpecifierSet(text))
        return self._found[key]

    def identify(self, requirement_or_candidate):
        return canonicalize_name(requirement_or_candidate.name)

    def get_preference(self, identifier, resolutions, candidates, information, backtrack_causes):
        # Same order as pip: direct, pinned, upper-bounded, order requested.
        rows = list(information[identifier])
        texts = [self._text(i.requirement) for i in rows]
        direct = any(i.parent is None for i in rows)
        pinned = any("==" in t and "*" not in t for t in texts)
        capped = any(op in t for t in texts for op in ("<", "~=", "*"))
        return (not direct, not pinned, not capped, self.order.get(identifier, 10**6), not any(texts), identifier)

    def narrow_requirement_selection(self, identifiers, resolutions, candidates, information, backtrack_causes):
        """After a conflict, try the packages involved in it first (also like pip)."""
        names = {self.identify(c.requirement) for c in backtrack_causes}
        names |= {c.parent.name for c in backtrack_causes if c.parent}
        identifiers = list(identifiers)
        return [i for i in identifiers if i in names] or identifiers

    def find_matches(self, identifier, requirements, incompatibilities):
        texts = {self._text(r) for r in requirements[identifier]} - {""}
        banned = {c.version for c in incompatibilities[identifier]}
        return [Candidate(identifier, v) for v in self._options(identifier, ",".join(sorted(texts))) if v not in banned]

    def is_satisfied_by(self, requirement, candidate):
        text = self._text(requirement)
        if not text:
            return True
        key = (text, candidate.version)
        if key not in self._fits:
            self._fits[key] = requirement.specifier.contains(candidate.version, prereleases=True)
        return self._fits[key]

    def get_dependencies(self, candidate):
        return self.pypi.dependencies(candidate.name, candidate.version, self.extras.get(candidate.name, ()))

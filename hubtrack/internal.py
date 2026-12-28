"""Internal package names that must never leave the company.

Looking up `acme-billing` on PyPI or OSV reveals that it exists, which helps dependency confusion
attacks. Libraries matching these patterns stay in the graph but are never queried anywhere.
"""
from __future__ import annotations

import os
import re
from fnmatch import fnmatchcase


def split(text: str) -> list[str]:
    """Patterns separated by commas, spaces or line breaks."""
    return list(dict.fromkeys(p for p in re.split(r"[\s,;]+", text or "") if p))


def from_environment() -> list[str]:
    return split(os.environ.get("HUBTRACK_INTERNAL", ""))


def _plain(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


class Internal:
    def __init__(self, patterns=()):
        self.patterns = [p.lower() for p in patterns]

    def __call__(self, ecosystem: str, name: str) -> bool:
        if ecosystem == "PyPI":  # PyPI treats -, _ and . as the same character
            return any(fnmatchcase(_plain(name), _plain(p)) for p in self.patterns)
        return any(fnmatchcase(name.lower(), p) for p in self.patterns)

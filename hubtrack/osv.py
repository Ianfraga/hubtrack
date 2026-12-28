"""Client for the public OSV API (https://osv.dev), which aggregates GHSA, PYSEC, RustSec, Go and others."""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor

import cvss
import requests

from .net import Http
from .versions import compare, highest

API = os.environ.get("HUBTRACK_OSV_URL", "https://api.osv.dev").rstrip("/")
BATCH = 500
LEVELS = ["unknown", "low", "medium", "high", "critical"]
GHSA_LEVEL = {"LOW": "low", "MODERATE": "medium", "MEDIUM": "medium", "HIGH": "high", "CRITICAL": "critical"}


class ScanFailure(RuntimeError):
    """The lookup failed. It must never be reported as 'zero vulnerabilities'."""


class OSV:
    def __init__(self, http: Http):
        self.http = http

    def query(self, packages: list[tuple[str, str, str]]) -> list[list[tuple[str, str]]]:
        """For each (ecosystem, name, version), the list of (id, modified) affecting that version."""
        results: list[list[tuple[str, str]]] = [[] for _ in packages]
        pending = []
        for i, (eco, name, version) in enumerate(packages):
            if eco == "Go":
                version = version.lstrip("v")
            pending.append((i, {"package": {"ecosystem": eco, "name": name}, "version": version}))
        try:
            while pending:
                chunk, pending = pending[:BATCH], pending[BATCH:]
                answer = self.http.post_json(f"{API}/v1/querybatch", {"queries": [q for _, q in chunk]})
                rows = answer.get("results", [])
                if len(rows) != len(chunk):
                    raise ScanFailure("OSV returned an incomplete response. Run the scan again.")
                for (i, query), row in zip(chunk, rows):
                    results[i] += [(v["id"], v.get("modified", "")) for v in (row or {}).get("vulns", [])]
                    if (row or {}).get("next_page_token"):
                        pending.append((i, {**query, "page_token": row["next_page_token"]}))
        except (requests.RequestException, ValueError) as exc:
            raise ScanFailure(
                f"Could not reach OSV at {API} ({type(exc).__name__}). "
                "Check your connection, proxy or firewall, then run the scan again."
            ) from exc
        return results

    def details(self, found: set[tuple[str, str]]) -> dict[str, dict]:
        def fetch(item):
            ident, modified = item
            return ident, self.http.get_json(f"{API}/v1/vulns/{ident}", key=f"osv:{API}:{ident}|{modified}")

        try:
            with ThreadPoolExecutor(12) as pool:
                rows = dict(pool.map(fetch, sorted(found)))
        except (requests.RequestException, ValueError) as exc:
            raise ScanFailure(
                f"OSV stopped responding during the scan ({type(exc).__name__}). Run it again."
            ) from exc
        return {k: v for k, v in rows.items() if v and not v.get("withdrawn")}


# ------------------------------------------------------------------ reading records
def _score(record: dict) -> tuple[float | None, str]:
    """Highest CVSS base score in the record, preferring the version that agrees with the GHSA label."""
    label = GHSA_LEVEL.get(str((record.get("database_specific") or {}).get("severity", "")).upper())
    scores = []
    for item in record.get("severity") or []:
        vector = item.get("score", "")
        try:
            if vector.startswith("CVSS:4"):
                scores.append(float(cvss.CVSS4(vector).base_score))
            elif vector.startswith("CVSS:3"):
                scores.append(float(cvss.CVSS3(vector).scores()[0]))
            elif item.get("type") == "CVSS_V2":
                scores.append(float(cvss.CVSS2(vector).scores()[0]))
        except (cvss.CVSSError, KeyError, ValueError):
            continue
    matching = [s for s in scores if level_of(s) == label]
    score = max(matching or scores, default=None)
    return score, label or level_of(score)


def level_of(score: float | None) -> str:
    if score is None:
        return "unknown"
    return "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"


def fixed_version(record: dict, ecosystem: str, name: str, version: str) -> str | None:
    """First fixed version for the range that contains `version`."""
    exact, later = [], []
    for entry in record.get("affected") or []:
        package = entry.get("package") or {}
        if package.get("ecosystem", "").split(":")[0] != ecosystem:
            continue
        if _norm(ecosystem, package.get("name", "")) != _norm(ecosystem, name):
            continue
        for item in entry.get("ranges") or []:
            if item.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            start = None
            for event in item.get("events") or []:
                if "introduced" in event:
                    start = event["introduced"]
                elif "fixed" in event:
                    end = event["fixed"]
                    if compare(ecosystem, version, end) < 0:
                        later.append(end)
                        if start in (None, "0") or compare(ecosystem, version, start) >= 0:
                            exact.append(end)
                    start = None
                elif "last_affected" in event:
                    start = None
    pool = exact or later
    best = None
    for item in pool:
        if best is None or compare(ecosystem, item, best) < 0:
            best = item
    return best


def last_affected(record: dict, ecosystem: str, name: str, version: str) -> str | None:
    """Some records only state the last affected version: anything after it will do."""
    found = []
    for entry in record.get("affected") or []:
        package = entry.get("package") or {}
        if package.get("ecosystem", "").split(":")[0] != ecosystem:
            continue
        if _norm(ecosystem, package.get("name", "")) != _norm(ecosystem, name):
            continue
        for item in entry.get("ranges") or []:
            found += [e["last_affected"] for e in item.get("events") or []
                      if "last_affected" in e and compare(ecosystem, version, e["last_affected"]) <= 0]
    return highest(ecosystem, found)


def _norm(ecosystem: str, name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "PyPI" else name


def group(records: list[dict], ecosystem: str, name: str, version: str) -> list[dict]:
    """Merges records of the same issue (GHSA, PYSEC and CVE ids are aliases of each other)."""
    clusters: list[tuple[set[str], list[dict]]] = []
    for record in records:
        keys = {record["id"], *(record.get("aliases") or [])}
        merged, rest = [record], []
        for other_keys, other in clusters:
            if keys & other_keys:
                keys |= other_keys
                merged = other + merged
            else:
                rest.append((other_keys, other))
        clusters = [*rest, (keys, merged)]

    result = []
    for keys, members in clusters:
        rated = [_score(m) for m in members]
        score = max((s for s, _ in rated if s is not None), default=None)
        level = max((lv for _, lv in rated), key=LEVELS.index)
        main = sorted(members, key=lambda m: (not m["id"].startswith("GHSA"), m["id"]))[0]
        cves = sorted(k for k in keys if k.startswith("CVE-"))
        cwes = sorted(
            {c for m in members for c in (m.get("database_specific") or {}).get("cwe_ids") or []},
            key=lambda c: int(re.sub(r"\D", "", c) or 0),
        )
        # Not all malware has a MAL- id: the GHSA for LiteLLM 1.82.7/1.82.8 only carries CWE-506.
        malicious = "CWE-506" in cwes or any(k.startswith("MAL-") for k in keys)
        result.append({
            "id": cves[0] if cves else main["id"],
            "osv": main["id"],
            "aliases": sorted(keys),
            "summary": main.get("summary") or (main.get("details") or "").strip().split("\n")[0][:220],
            "level": "critical" if malicious else level,
            "score": 10.0 if malicious else score,
            "malicious": malicious,
            "cwes": cwes,
            "published": (main.get("published") or "")[:10],
            "fixed": highest(ecosystem, [fixed_version(m, ecosystem, name, version) for m in members]),
            "after": highest(ecosystem, [last_affected(m, ecosystem, name, version) for m in members]),
        })
    return sorted(result, key=lambda g: (-LEVELS.index(g["level"]), -(g["score"] or 0), g["id"]))

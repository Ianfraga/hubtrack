"""Downloads repositories from GitHub and GitLab, in the cloud or self-hosted.

Token rules: a token typed by the user is used for one download and never stored; a token from the
environment only goes to the server it was configured for; no token travels over plain HTTP.
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass
from urllib.parse import quote, unquote, urlsplit

import requests

from .importers import MAX_DOWNLOAD, read_zip
from .model import ImportFailure

CLOUD = {"github": "https://github.com", "gitlab": "https://gitlab.com"}
LABEL = {"github": "GitHub", "gitlab": "GitLab"}
SEGMENT = re.compile(r"[\w.-]+")


@dataclass(frozen=True)
class Repo:
    provider: str  # github or gitlab
    server: str  # https://gitlab.company.com, with a path if the instance is installed under one
    path: str  # owner/repo or group/subgroup/project
    ref: str | None = None

    @property
    def cloud(self) -> bool:
        return self.server == CLOUD[self.provider]

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    def stored(self) -> dict:
        return asdict(self)


def configured() -> list[dict]:
    """Self-hosted servers declared in the environment."""
    found = []
    for provider, prefix in (("github", "HUBTRACK_GITHUB_ENTERPRISE"), ("gitlab", "HUBTRACK_GITLAB_SELF_HOSTED")):
        url = os.environ.get(f"{prefix}_URL", "").strip()
        if url:
            found.append({"provider": provider, "server": clean_server(url), "token": os.environ.get(f"{prefix}_TOKEN", "")})
    return found


def environment_token(repo: Repo) -> str:
    if repo.cloud:
        return os.environ.get(f"HUBTRACK_{repo.provider.upper()}_TOKEN", "")
    return next((c["token"] for c in configured() if (c["provider"], c["server"]) == (repo.provider, repo.server)), "")


# ------------------------------------------------------------------ addresses
def clean_server(text: str) -> str:
    text = text.strip().rstrip("/")
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if parts.scheme not in ("https", "http") or not parts.hostname or port == -1 or parts.username or parts.password \
            or parts.query or parts.fragment or not re.fullmatch(r"(/[\w.-]+)*", parts.path) or ".." in parts.path:
        raise ImportFailure("The server address is not valid. Use something like https://gitlab.company.com.")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{parts.path}"


def parse(repository: str, provider: str | None = None, server: str | None = None, ref: str | None = None) -> Repo:
    """Accepts a web address, a clone address (HTTPS or SSH) or, with `server`, just the path."""
    text = (repository or "").strip()
    if not text:
        raise ImportFailure("Enter the repository address.")
    if provider and provider not in CLOUD:
        raise ImportFailure("The provider must be github or gitlab.")
    ssh = re.fullmatch(r"(?:ssh://)?git@([\w.-]+)(?::\d+/|[:/])(.+)", text)
    if ssh:
        text = f"https://{ssh.group(1)}/{ssh.group(2)}"
    if server:
        server = clean_server(server)
        if "://" in text:
            if not text.lower().startswith(server.lower() + "/"):
                raise ImportFailure(f"The repository address is not on {server}.")
            path = text[len(server):]
        else:
            path = text
        provider = provider or _provider_of(server)
    else:
        if "://" not in text:
            if not re.match(r"(www\.)?[\w-]+(\.[\w-]+)+(:\d+)?/", text):
                raise ImportFailure("Use the full repository address, such as https://gitlab.com/group/project.")
            text = f"https://{text}"
        parts = urlsplit(text)
        host = (parts.hostname or "").removeprefix("www.")
        known = next((c for c in configured() if text.lower().startswith(c["server"].lower() + "/")), None)
        if known:
            server, provider = known["server"], known["provider"]
            path = text[len(server):]
        else:
            server = clean_server(f"{parts.scheme}://{parts.netloc.removeprefix('www.')}")
            if host in ("github.com", "gitlab.com"):
                server = f"https://{host}"  # never talk to the cloud over plain HTTP
            path = parts.path
            provider = _provider_of(server) or provider
    if not provider:
        raise ImportFailure(f"{server} is a self-hosted server. Say whether it runs GitLab or GitHub Enterprise.")

    path = unquote(re.split(r"[?#]", path)[0]).strip("/")
    if provider == "gitlab":
        path, _, rest = path.partition("/-/")
        found = re.fullmatch(r"tree/(.+)", rest)
    else:
        bits = path.split("/", 2)
        path, rest = "/".join(bits[:2]), bits[2] if len(bits) > 2 else ""
        found = re.fullmatch(r"tree/(.+)", rest)
    ref = (ref or "").strip() or (found.group(1) if found else None)
    path = path.removesuffix(".git")
    pieces = path.split("/")
    if len(pieces) < 2 or not all(SEGMENT.fullmatch(p) and p not in (".", "..") for p in pieces):
        example = "group/project" if provider == "gitlab" else "owner/repo"
        raise ImportFailure(f"That does not look like a {LABEL[provider]} repository. The path should be like {example}.")
    if ref and (len(ref) > 250 or ".." in ref or not re.fullmatch(r"[^\s~^:?*\[\\\x00-\x1f]+", ref)):
        raise ImportFailure("That branch or tag name is not valid.")
    return Repo(provider, server, path, ref)


def _provider_of(server: str) -> str | None:
    host = urlsplit(server).hostname or ""
    if host.endswith(".ghe.com"):
        return "github"
    return next((p for p, url in CLOUD.items() if server == url or host == urlsplit(url).hostname), None) or next(
        (c["provider"] for c in configured() if c["server"] == server), None)


# ------------------------------------------------------------------ download
def _targets(repo: Repo, token: str) -> list[str]:
    ref = quote(repo.ref, safe="/") if repo.ref else ""
    if repo.provider == "gitlab":
        base = f"{repo.server}/api/v4/projects/{quote(repo.path, safe='')}/repository/archive.zip?include_lfs_blobs=false"
        return [base + (f"&sha={quote(repo.ref, safe='')}" if repo.ref else "")]
    if repo.cloud and not token:
        # Public repositories skip the API, whose anonymous limit is low. A name may be a branch or a tag.
        options = [f"refs/heads/{ref}", f"refs/tags/{ref}", ref] if ref else ["HEAD"]
        return [f"https://codeload.github.com/{repo.path}/zip/{o}" for o in options]
    parts = urlsplit(repo.server)
    if repo.cloud:
        api = "https://api.github.com"
    elif (parts.hostname or "").endswith(".ghe.com"):
        api = f"https://api.{parts.netloc}"
    else:
        api = f"{repo.server}/api/v3"
    return [f"{api}/repos/{repo.path}/zipball" + (f"/{ref}" if ref else "")]


def _auth(token: str):
    """Sets the header itself, so credentials in ~/.netrc are never mixed in. Dropped on cross-host redirects."""
    def apply(request):
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        return request
    return apply


def fetch(repo: Repo, token: str = "") -> dict[str, bytes]:
    token = (token or "").strip() or environment_token(repo)
    where = f"{LABEL[repo.provider]} at {repo.server}"
    parts = urlsplit(repo.server)
    if token and (not token.isascii() or re.search(r"\s", token)):
        raise ImportFailure("The access token has invalid characters. Copy it again.")
    if token and parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ImportFailure("Tokens are only sent over HTTPS. Use the https:// address of the server.")
    blob = None
    try:
        for target in _targets(repo, token):
            with requests.get(target, timeout=(15, 120), stream=True, auth=_auth(token)) as response:
                if response.status_code == 404:
                    continue
                _check(response, where, bool(token))
                blob = bytearray()
                for chunk in response.iter_content(1 << 16):
                    blob += chunk
                    if len(blob) > MAX_DOWNLOAD:
                        raise ImportFailure("Repository larger than 200 MB. Clone it and choose the folder instead.")
            break
    except requests.exceptions.SSLError as exc:
        raise ImportFailure(
            f"The certificate of {repo.server} is not trusted by this computer. Install your company's root certificate, "
            "or point REQUESTS_CA_BUNDLE to it."
        ) from exc
    except requests.RequestException as exc:
        raise ImportFailure(f"Could not reach {where} ({type(exc).__name__}). Check the address, VPN and proxy.") from exc
    if blob is None:
        raise ImportFailure(
            f"{repo.path}{f' at {repo.ref}' if repo.ref else ''} was not found on {repo.server}. "
            + ("Check the name and whether the token can read it." if token else "If it is private, add an access token.")
        )
    if blob[:2] != b"PK":
        raise ImportFailure(f"{repo.server} did not return a repository archive. Check the server address and type.")
    return {path.split("/", 1)[-1]: data for path, data in read_zip(bytes(blob)).items()}


def _check(response, where: str, token: bool) -> None:
    code = response.status_code
    if code < 400:
        return
    if code == 429 or (code == 403 and response.headers.get("x-ratelimit-remaining") == "0"):
        raise ImportFailure(f"{where} is limiting requests. Wait a minute, or use an access token.")
    if code == 401:
        raise ImportFailure(f"{where} rejected the access token. It may be wrong or expired." if token
                            else f"{where} requires an access token.")
    if code == 403:
        raise ImportFailure(f"{where} denied access. The token needs read access: Contents on GitHub, read_api on GitLab.")
    raise ImportFailure(f"{where} answered with error {code}. Try again later.")

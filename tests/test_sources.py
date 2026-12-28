import pytest
from forge import SECRET, Forge

from hubtrack import sources
from hubtrack.model import ImportFailure

HOSTED = "https://gitlab.company.com"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for key in ("GITHUB_TOKEN", "GITLAB_TOKEN", "GITHUB_ENTERPRISE_URL", "GITHUB_ENTERPRISE_TOKEN", "GITLAB_SELF_HOSTED_URL", "GITLAB_SELF_HOSTED_TOKEN"):
        monkeypatch.delenv(f"HUBTRACK_{key}", raising=False)


@pytest.fixture
def forge():
    server = Forge()
    yield server
    server.shutdown()


@pytest.mark.parametrize("args, want", [
    (("https://github.com/pallets/flask",), ("github", "https://github.com", "pallets/flask", None)),
    (("github.com/pallets/flask.git",), ("github", "https://github.com", "pallets/flask", None)),
    (("https://github.com/a/b/tree/feature/x",), ("github", "https://github.com", "a/b", "feature/x")),
    (("git@github.com:a/b.git",), ("github", "https://github.com", "a/b", None)),
    (("http://www.github.com/a/b",), ("github", "https://github.com", "a/b", None)),
    (("https://gitlab.com/g/sub/deep/p/-/tree/release/1.0?ref_type=heads",), ("gitlab", "https://gitlab.com", "g/sub/deep/p", "release/1.0")),
    (("https://gitlab.com/g/p/-/blob/main/a.py",), ("gitlab", "https://gitlab.com", "g/p", None)),
    (("https://git.company.com:8443/g/p", "gitlab"), ("gitlab", "https://git.company.com:8443", "g/p", None)),
    (("ssh://git@git.company.com:2222/g/p.git", "gitlab"), ("gitlab", "https://git.company.com", "g/p", None)),
    (("g/sub/p", "gitlab", "gitlab.company.com/"), ("gitlab", HOSTED, "g/sub/p", None)),
    ((f"{HOSTED}/git/g/p", "gitlab", f"{HOSTED}/git"), ("gitlab", f"{HOSTED}/git", "g/p", None)),
    (("team/api", "github", "https://github.company.com", "v1.2"), ("github", "https://github.company.com", "team/api", "v1.2")),
])
def test_addresses(args, want):
    repo = sources.parse(*args)
    assert (repo.provider, repo.server, repo.path, repo.ref) == want


@pytest.mark.parametrize("args", [
    ("",), ("just-text",), ("https://git.company.com/g/p",), ("https://github.com/only-owner",), ("https://gitlab.com/g/../../x",),
    ("g/p", "gitlab", "ftp://x.com"), ("g/p", "gitlab", "https://user:pass@x.com"), ("https://other.com/g/p", "gitlab", HOSTED),
    ("https://gitlab.com/g/p", None, None, "a b"), ("https://github.com/a/b", None, None, "../../x"), ("g/p", "bitbucket", HOSTED),
])
def test_bad_addresses(args):
    with pytest.raises(ImportFailure):
        sources.parse(*args)


def test_api_addresses():
    def first(repo, token=""):
        return sources._targets(repo, token)[0]
    github = sources.parse("https://github.com/a/b/tree/dev")
    assert first(github) == "https://codeload.github.com/a/b/zip/refs/heads/dev"
    assert first(github, "t") == "https://api.github.com/repos/a/b/zipball/dev"
    assert first(sources.parse("a/b", "github", "https://github.company.com")) == "https://github.company.com/api/v3/repos/a/b/zipball"
    assert first(sources.parse("https://acme.ghe.com/a/b")) == "https://api.acme.ghe.com/repos/a/b/zipball"
    assert "/api/v4/projects/g%2Fsub%2Fp/repository/archive.zip" in first(sources.parse("https://gitlab.com/g/sub/p"))


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_self_hosted_download(forge, provider):
    repo = sources.parse("team/private", provider, forge.url, "main")
    assert sources.fetch(repo, SECRET) == {"requirements.txt": b"requests==2.22.0\n"}
    assert forge.seen[0][1] == f"Bearer {SECRET}"
    assert "main" in forge.seen[0][0]
    assert sources.fetch(sources.parse("team/public", provider, forge.url))


def test_gitlab_under_a_path(forge):
    assert sources.fetch(sources.parse("g/public", "gitlab", f"{forge.url}/git"))
    assert forge.seen[0][0].startswith("/git/api/v4/projects/g%2Fpublic/")


@pytest.mark.parametrize("name, token, says", [
    ("private", "", "add an access token"), ("private", "wrong", "rejected"), ("limited", "", "limiting"), ("forbidden", "", "read access"),
    ("login", "", "did not return a repository archive"), ("private", "bad token", "invalid characters"),
])
def test_messages(forge, name, token, says):
    with pytest.raises(ImportFailure, match=says):
        sources.fetch(sources.parse(f"team/{name}", "gitlab", forge.url), token)


def test_token_does_not_follow_a_redirect_to_another_host(forge):
    other = Forge()
    forge.elsewhere = other.url.replace("127.0.0.1", "localhost")
    assert sources.fetch(sources.parse("team/private", "github", forge.url), SECRET)
    assert other.seen == [("/download", None)]
    other.shutdown()


def test_token_only_over_https():
    with pytest.raises(ImportFailure, match="HTTPS"):
        sources.fetch(sources.parse("g/p", "gitlab", "http://gitlab.company.com"), SECRET)


def test_environment_tokens_stay_with_their_server(monkeypatch):
    monkeypatch.setenv("HUBTRACK_GITLAB_TOKEN", "cloud")
    monkeypatch.setenv("HUBTRACK_GITLAB_SELF_HOSTED_URL", HOSTED + "/")
    monkeypatch.setenv("HUBTRACK_GITLAB_SELF_HOSTED_TOKEN", "hosted")
    token = lambda *a: sources.environment_token(sources.parse(*a))  # noqa: E731
    assert token("https://gitlab.com/g/p") == "cloud"
    assert token(f"{HOSTED}/g/p") == "hosted"  # recognized without saying the provider
    assert token("https://gitlab.evil.example/g/p", "gitlab") == ""
    assert token("https://github.com/g/p") == ""


def test_too_large(forge, monkeypatch):
    monkeypatch.setattr(sources, "MAX_DOWNLOAD", 10)
    with pytest.raises(ImportFailure, match="200 MB"):
        sources.fetch(sources.parse("team/public", "gitlab", forge.url))

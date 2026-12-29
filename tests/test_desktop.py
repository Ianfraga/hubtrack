"""The desktop window's server. The window itself needs a screen, so pywebview is replaced."""
import sys
import types
import urllib.request

import pytest

from hubtrack import desktop
from hubtrack.web import bind, create_app


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_bind_skips_a_port_in_use(tmp_path, host):
    app = create_app(tmp_path)
    first, port = bind(app, host, 18775)
    second, other = bind(app, host, 18775)
    try:
        assert port < other
    finally:
        first.close()
        second.close()


def test_window_opens_the_local_server_without_asking_for_the_token(tmp_path, monkeypatch):
    monkeypatch.setenv("HUBTRACK_API_TOKEN", "x" * 32)
    monkeypatch.setattr(desktop, "_folder_picker", lambda: None)
    seen = {}

    def start(**options):
        seen["status"] = urllib.request.urlopen(seen["url"] + "/api/v1/projects", timeout=5).status
        seen["private"] = options["private_mode"]

    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(
        settings={}, create_window=lambda title, url, **_: seen.update(url=url), start=start))
    assert desktop.run(tmp_path, 18795) == 0
    assert seen["status"] == 200 and seen["private"] is False


def test_missing_pywebview_is_explained(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "webview", None)
    assert desktop.run(tmp_path) == 2
    assert "requirements-desktop.txt" in capsys.readouterr().err

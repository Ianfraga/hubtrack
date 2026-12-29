"""Desktop window: the same interface as the browser, in a native window with its own local server."""
from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

PORT = 8775  # apart from `serve`, and stable because the page's saved preferences belong to its address


def run(home: Path, port: int = PORT) -> int:
    try:
        import webview
    except ImportError:
        print("Error: the desktop window needs pywebview. Run: pip install -r requirements-desktop.txt", file=sys.stderr)
        return 2
    from .web import bind, create_app

    home.mkdir(parents=True, exist_ok=True)
    # Opened from the Finder there is no terminal to read errors from.
    log = RotatingFileHandler(home / "desktop.log", maxBytes=1_000_000, backupCount=1, encoding="utf-8")
    log.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(log)

    server, used = bind(create_app(home, local_only=True, token=""), "127.0.0.1", port)
    if server is None:
        message = f"Ports {port} to {port + 9} are all in use."
        logging.error(message)
        print(f"Error: {message}", file=sys.stderr)
        return 2
    threading.Thread(target=server.run, daemon=True).start()

    webview.settings["ALLOW_DOWNLOADS"] = True
    if sys.platform == "darwin":
        _folder_picker()
    webview.create_window("HubTrack", f"http://127.0.0.1:{used}", width=1360, height=860, min_size=(900, 600),
                          background_color="#282a36", text_select=True, zoomable=True)
    webview.start(private_mode=False)  # keeps the theme between sessions
    return 0


def _folder_picker() -> None:
    """pywebview's file panel on macOS ignores `webkitdirectory`, so "Choose folder" could not pick a folder."""
    import AppKit
    import objc
    from webview.platforms.cocoa import BrowserView

    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(self, view, parameters, frame, done):
        panel = AppKit.NSOpenPanel.openPanel()
        folders = parameters.allowsDirectories()
        panel.setCanChooseDirectories_(folders)
        panel.setCanChooseFiles_(not folders)
        panel.setAllowsMultipleSelection_(parameters.allowsMultipleSelection())
        done(panel.URLs() if panel.runModal() == AppKit.NSModalResponseOK else None)

    objc.classAddMethods(BrowserView.BrowserDelegate, [webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_])

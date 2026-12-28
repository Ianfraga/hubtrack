"""Small stand-in for GitHub Enterprise and self-hosted GitLab, over real HTTP."""
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET = "right-token"


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for path, text in files.items():
            z.writestr(f"project-main-abc/{path}", text)
    return buffer.getvalue()


class Forge(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=0):
        super().__init__(("127.0.0.1", port), Handler)
        self.seen, self.files, self.elsewhere = [], {"requirements.txt": "requests==2.22.0\n"}, None
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b"{}", **headers):
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        sent = self.headers.get("Authorization")
        self.server.seen.append((self.path, sent))
        path = self.path.split("?")[0]
        if path == "/download":
            return self.reply(200, archive(self.server.files))
        if sent and sent != f"Bearer {SECRET}":
            return self.reply(401)
        if "limited" in path:
            return self.reply(429)
        if "forbidden" in path:
            return self.reply(403)
        if "login" in path:
            return self.reply(200, b"<html>Sign in</html>")
        if "public" not in path and not sent:
            return self.reply(404)
        if path.startswith("/api/v3/repos/team/"):  # GitHub answers with a redirect to the download
            return self.reply(302, Location=f"{self.server.elsewhere or self.server.url}/download")
        if path.startswith(("/api/v4/projects/", "/git/api/v4/projects/")):
            return self.reply(200, archive(self.server.files))
        self.reply(404)

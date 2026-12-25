"""A read-only dashboard for this computer."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlsplit

from promptbench import PromptBenchError
from promptbench.compare import compare
from promptbench.project import Project

_TYPES = {"index.html": "text/html", "app.js": "text/javascript", "app.css": "text/css"}
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def answer(project: Project, path: str, query: dict[str, list[str]]) -> Any:
    """Data for one API path, or ``None`` when there is no such path."""
    if path == "/api/runs":
        keys = ("id", "created", "suite", "prompt", "model", "repeat", "summary")
        return [{key: run[key] for key in keys} for run in (project.load_run(i) for i in project.run_ids()[:200])]
    if path == "/api/run":
        return project.load_run(query.get("id", [""])[0])
    if path == "/api/compare":
        a, b = (project.load_run(query.get(side, [""])[0]) for side in ("a", "b"))
        return {"runs": [a, b], "comparison": compare(a, b)}
    if path == "/api/prompts":
        library = project.library
        return [
            {"name": name, "versions": [vars(library.load(f"{name}@{v}")) for v in library.versions(name)]}
            for name in library.names()
        ]
    return None


def make_server(project: Project, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "PromptBench"
        sys_version = ""

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            for name, value in _HEADERS.items():
                self.send_header(name, value)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            # Another website may point its name at 127.0.0.1; only these names are answered.
            number = self.server.server_port  # type: ignore[attr-defined]
            if self.headers.get("Host") not in (f"127.0.0.1:{number}", f"localhost:{number}"):
                return self._send(403, b"forbidden", "text/plain")
            parts = urlsplit(self.path)
            name = parts.path.lstrip("/") or "index.html"
            if name in _TYPES:
                return self._send(200, files("promptbench").joinpath("web", name).read_bytes(), _TYPES[name])
            try:
                data, status = answer(project, parts.path, parse_qs(parts.query)), 200
            except PromptBenchError as error:
                data, status = {"error": str(error)}, 404
            if data is None:
                data, status = {"error": "not found"}, 404
            self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)

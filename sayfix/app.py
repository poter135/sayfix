"""One app, one entry point: `python3 -m sayfix studio`.

It opens the studio on Fireworks Nexus, like any product. A small Compare switch in the corner turns on the
side-by-side race against another model, live, without a restart. Compare needs COMPARE_MODEL and a key for
that model, read from the environment or .env; when they're missing the screen says how to add them.
"""
from __future__ import annotations

import json
import os
import queue
import re
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import dotenv, fireworks
from .providers import ProviderError, compare_provider, fireworks_provider
from .studio import Studio

HERE = os.path.dirname(os.path.abspath(__file__))
CTYPES = {"html": "text/html; charset=utf-8", "css": "text/css", "js": "text/javascript",
          "svg": "image/svg+xml", "png": "image/png"}

COMPARE_HELP = ("Compare needs a second model. Add two lines to .env in the sayfix folder: "
                "COMPARE_MODEL=<model id> and COMPARE_API_KEY=<key>, then press Compare again. "
                "Or restart with: python3 -m sayfix studio --race (it asks for both).")


KEY_RE = re.compile(r"^fw_[A-Za-z0-9_-]{8,300}$")


def save_key(key: str) -> dict:
    """Store a Fireworks key typed into the page: .env (mode 600) and this process. Never echoes the key back.

    Returns {"ok": bool, "error"|"warning": str}. A quick Nexus Auto call checks the key so a wrong or
    non-Nexus key shows up right away; the key is kept either way, so the user can see the reason and fix it.
    """
    key = (key or "").strip()
    if not KEY_RE.match(key):
        return {"ok": False, "error": "That doesn't look like a Fireworks key. It starts with fw_ and has no spaces."}
    dotenv.save("FIREWORKS_API_KEY", key)
    os.environ["FIREWORKS_API_KEY"] = key
    try:
        fireworks.chat([{"role": "user", "content": "Reply with OK."}], max_tokens=1, temperature=0)
    except fireworks.FireworksError as e:
        return {"ok": True, "warning": str(e)[:300]}
    return {"ok": True}


class App:
    def __init__(self, config: str, workdir: str | None = None, mode: str | None = None):
        self.config = config
        self.root = workdir or os.path.join(tempfile.gettempdir(), "sayfix")
        self.studio = Studio(config, os.path.join(self.root, "studio"), mode)
        self.race = None
        self.lock = threading.Lock()
        self.start_compare = False

    @classmethod
    def from_parts(cls, studio: Studio, race=None) -> "App":
        app = cls.__new__(cls)
        app.config, app.root, app.studio, app.race = None, None, studio, race
        app.lock, app.start_compare = threading.Lock(), race is not None
        return app

    def compare_status(self) -> dict:
        if self.race:
            return {"available": True, "label": self.race.lanes["cmp"].p.label}
        dotenv.load()  # pick up lines added to .env while the app runs
        try:
            p = compare_provider()
            return {"available": True, "label": p.label}
        except ProviderError as e:
            return {"available": False, "reason": str(e), "help": COMPARE_HELP}

    def enable_compare(self):
        """Start the race, seeded from the studio's tiles as they are now. Raises ProviderError if not set up."""
        with self.lock:
            if self.race:
                return self.race
            dotenv.load()
            from .race import Race
            providers = [fireworks_provider(), compare_provider()]
            sources = {tid: t.dir for tid, t in self.studio.tiles.items()}
            self.race = Race(self.config, os.path.join(self.root, "race"), providers, sources)
            return self.race


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

        def _page(self, name: str) -> None:
            with open(os.path.join(HERE, name), "rb") as fh:
                self._send(200, fh.read(), "text/html; charset=utf-8")

        def _file(self, folder: str, rel: str) -> bool:
            full = os.path.realpath(os.path.join(folder, unquote(rel) or "index.html"))
            if full.startswith(os.path.realpath(folder) + os.sep) and os.path.isfile(full):
                with open(full, "rb") as fh:
                    self._send(200, fh.read(), CTYPES.get(full.rsplit(".", 1)[-1], "application/octet-stream"))
                return True
            return False

        def _stream(self, src) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = src.subscribe()
            try:
                while True:
                    try:
                        ev = q.get(timeout=15)
                        self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                src.unsubscribe(q)

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                return self._page("race.html" if app.start_compare and app.race else "studio.html")
            if path == "/studio":
                return self._page("studio.html")
            if path == "/race":
                if not app.race:
                    self.send_response(302); self.send_header("Location", "/"); self.send_header("Content-Length", "0")
                    return self.end_headers()
                return self._page("race.html")
            if path == "/api/events":
                return self._stream(app.studio)
            if path == "/api/compare":
                return self._json(app.compare_status())
            if path == "/api/key":
                return self._json({"set": bool(os.environ.get("FIREWORKS_API_KEY", "").strip())})
            if path == "/api/race/events" and app.race:
                return self._stream(app.race)
            if path == "/api/race/summary" and app.race:
                return self._json(app.race.summary())
            m = re.match(r"^/tile/([a-z0-9_-]+)/(.*)$", path)
            if m and m.group(1) in app.studio.tiles and self._file(app.studio.tiles[m.group(1)].dir, m.group(2)):
                return
            m = re.match(r"^/lane/([a-z]+)/([a-z0-9_-]+)/(.*)$", path)
            if m and app.race and m.group(1) in app.race.lanes and m.group(2) in app.race.lanes[m.group(1)].tiles:
                if self._file(app.race.lanes[m.group(1)].tiles[m.group(2)].dir, m.group(3)):
                    return
            self._send(404, b"not found", "text/plain")

        def _same_origin(self) -> bool:
            """Only this page may post: blocks other websites from driving the local server from a browser."""
            origin = self.headers.get("Origin")
            if not origin:
                return True  # curl, tests, same-origin requests from older browsers
            port = self.server.server_address[1]
            return origin in (f"http://localhost:{port}", f"http://127.0.0.1:{port}")

        def do_POST(self):
            path = urlparse(self.path).path
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if not self._same_origin():
                return self._json({"error": "forbidden"}, 403)
            target = app.studio
            if path == "/api/key":
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._json({"ok": False, "error": "send JSON"}, 415)
                try:
                    key = json.loads(body or b"{}").get("key", "")
                except (ValueError, AttributeError):
                    key = ""
                r = save_key(key)
                return self._json(r, 200 if r["ok"] else 400)
            try:
                if path == "/api/compare":
                    try:
                        app.enable_compare()
                        return self._json({"ok": True})
                    except ProviderError as e:
                        return self._json({"ok": False, "reason": str(e), "help": COMPARE_HELP})
                if path.startswith("/api/race/"):
                    if not app.race:
                        return self._json({"error": "Compare is off"}, 409)
                    target, path = app.race, "/api/" + path[len("/api/race/"):]
                if path == "/api/say":
                    ext = "webm" if "webm" in (self.headers.get("Content-Type") or "") else "wav"
                    fd, tmp = tempfile.mkstemp(suffix="." + ext)
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(body)
                    return self._json(target.hear(tmp))
                if path == "/api/text":
                    return self._json(target.say(json.loads(body)["text"]))
                self._json({}, 404)
            except Exception as e:  # noqa: BLE001 - shown on screen
                target.emit(type="error", message=str(e)[:300])
                self._json({"error": str(e)[:300]}, 500)

    return H


def serve(config: str, port: int = 8787, workdir: str | None = None, mode: str | None = None,
          compare: bool = False) -> None:
    app = App(config, workdir, mode)
    if compare:
        try:
            app.enable_compare()
            app.start_compare = True
        except ProviderError as e:
            print(f"Compare is off: {e}")
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    extra = f" · Compare on: Fireworks Nexus vs {app.race.lanes['cmp'].p.label}" if app.race else ""
    print(f"sayfix: http://localhost:{port}  (edit engine: {app.studio.mode}){extra}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    if app.race:
        from .race import print_summary
        s = app.race.summary()
        os.makedirs(".sayfix", exist_ok=True)
        with open(".sayfix/race-summary.json", "w", encoding="utf-8") as fh:
            json.dump(s, fh, ensure_ascii=False, indent=2)
        print_summary(s)
        print("  Full record: .sayfix/race-summary.json")

"""`sayfix studio`: one chat, four live projects, changed by voice.

Left: a 2x2 grid of tiny web projects, each a live preview. Right: a chat. Hold the button (or the
space bar) and say what to change. Whisper on Fireworks transcribes it, one fast Nexus Auto call
decides which tile you mean, and that tile's coding agent edits it. The tile reloads and flashes
when the change lands. Every step's time is shown, because speed is what makes this feel like
talking instead of juggling windows.

Edit engines (SAYFIX_EDIT_MODE):
  claude  - Claude Code headless on Nexus Auto, one resumable session per tile (default)
  direct  - a single Nexus Auto call that returns the whole new file (fastest, for tiny tiles)
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import fireworks, media, metrics, router
from .sessions import agent_env, claude_cmd

HERE = os.path.dirname(os.path.abspath(__file__))

TILE_PROMPT = """This folder is one tiny web page shown live on screen (index.html, maybe a CSS/JS file).
The developer said: {instruction}

- Make exactly that change, nothing else. Keep the page working and self-contained (no network requests).
- Edit files in this folder only. Do not run servers or git.
- Reply with one short English sentence saying what you changed."""

DIRECT_SYSTEM = """You edit one small self-contained HTML file. Apply exactly the requested change and nothing else.
Keep it working with no network requests. Reply with the complete new file in one ```html code block,
then one short English sentence saying what you changed."""


class Tile:
    def __init__(self, spec: dict, root: str):
        self.id, self.position, self.title = spec["id"], spec["position"], spec["title"]
        self.dir = os.path.join(root, self.id)
        self.state = "idle"
        self.latest = ""
        self.claude_session: str | None = None
        self.queue: list[str] = []
        self.lock = threading.Lock()

    def board(self) -> dict:
        return {"id": self.id, "position": self.position, "title": self.title, "state": self.state,
                "latest": self.latest}

    def git(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", self.dir, "-c", "user.name=sayfix", "-c", "user.email=sayfix@local",
                               *args], capture_output=True, text=True)


class Studio:
    def __init__(self, config: str, workdir: str | None = None, mode: str | None = None):
        with open(config, encoding="utf-8") as fh:
            spec = json.load(fh)
        base = os.path.dirname(os.path.abspath(config))
        self.root = workdir or os.path.join(tempfile.gettempdir(), "sayfix-studio")
        self.mode = mode or os.environ.get("SAYFIX_EDIT_MODE", "claude")
        self.tiles: dict[str, Tile] = {}
        for t in spec["tiles"]:
            tile = Tile(t, self.root)
            if os.path.exists(tile.dir):
                shutil.rmtree(tile.dir)
            shutil.copytree(os.path.join(base, t["dir"]), tile.dir)
            tile.git("init", "-q")
            tile.git("add", "-A")
            tile.git("commit", "-qm", "start")
            self.tiles[tile.id] = tile
        self.listeners: list[queue.Queue] = []
        self.llock = threading.Lock()

    # -- events --------------------------------------------------------------
    def emit(self, **ev) -> None:
        ev.setdefault("t", time.time())
        with self.llock:
            for q in list(self.listeners):
                q.put(ev)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.llock:
            self.listeners.append(q)
        q.put({"type": "board", "tiles": [t.board() for t in self.tiles.values()], "mode": self.mode})
        return q

    def unsubscribe(self, q) -> None:
        with self.llock:
            if q in self.listeners:
                self.listeners.remove(q)

    # -- one utterance ---------------------------------------------------------
    def hear(self, audio_path: str) -> dict:
        work = tempfile.mkdtemp(prefix="sayfix-say-")
        t0 = time.monotonic()
        flac = media.to_speech_audio(audio_path, work)
        tr = fireworks.transcribe(flac, prompt="A developer saying how to change small web pages on screen: colors, text, charts. 開發者在說要怎麼改畫面上的小網頁。")
        ms = int((time.monotonic() - t0) * 1000)
        self.emit(type="heard", text=tr.text, ms=ms)
        return self.say(tr.text, heard_ms=ms) if tr.text else {"action": "none"}

    def say(self, text: str, heard_ms: int | None = None) -> dict:
        if heard_ms is None:
            self.emit(type="heard", text=text, ms=None)
        r = router.route(text, [t.board() for t in self.tiles.values()], studio=True)
        metrics.record("route", action=r.action, target=r.target, ms=r.latency_ms, heard_ms=heard_ms,
                       model=r.served_model, tokens=r.tokens, text=text, mode="studio")
        self.emit(type="route", action=r.action, tile=r.target, tiles=r.targets, ms=r.latency_ms,
                  model=r.served_model, instruction=r.instruction)
        for tid in r.targets:
            if r.action == "followup":
                self.change(tid, r.instruction)
            elif r.action == "undo":
                self.undo(tid)
        return {"action": r.action, "tile": r.target, "tiles": r.targets, "ms": r.latency_ms,
                "instruction": r.instruction}

    def change(self, tid: str, instruction: str) -> None:
        tile = self.tiles[tid]
        with tile.lock:
            if tile.state == "working":
                tile.queue.append(instruction)
                self.emit(type="queued", tile=tid, instruction=instruction)
                return
            tile.state = "working"
        self.emit(type="working", tile=tid, instruction=instruction)
        threading.Thread(target=self._turn, args=(tile, instruction), daemon=True).start()

    def undo(self, tid: str) -> None:
        tile = self.tiles[tid]
        count = int((tile.git("rev-list", "--count", "HEAD").stdout or "1").strip())
        if count <= 1:
            self.emit(type="done", tile=tid, ok=True, message="Already at the original version", seconds=0, reload=False)
            return
        tile.git("reset", "-q", "--hard", "HEAD~1")
        tile.latest = "Reverted the last change"
        self.emit(type="done", tile=tid, ok=True, message="Reverted the last change", seconds=0, reload=True)

    # -- edit engines ----------------------------------------------------------
    def _turn(self, tile: Tile, instruction: str) -> None:
        t0 = time.monotonic()
        try:
            msg, model = (self._direct if self.mode == "direct" else self._claude)(tile, instruction)
            ok = True
        except Exception as e:  # noqa: BLE001 - shown in the chat
            msg, model, ok = f"Couldn't change it: {e}", "", False
        changed = bool(tile.git("status", "--porcelain").stdout.strip())
        if ok and changed:
            tile.git("add", "-A")
            tile.git("commit", "-qm", instruction[:72])
        secs = round(time.monotonic() - t0, 1)
        tile.latest = msg
        metrics.record("edit", tile=tile.id, seconds=secs, ok=ok, changed=changed, model=model, mode=self.mode)
        with tile.lock:
            nxt = tile.queue.pop(0) if tile.queue else None
            tile.state = "working" if nxt else "idle"
        self.emit(type="done", tile=tile.id, ok=ok and changed, message=msg if changed or not ok else f"No file changed: {msg}",
                  seconds=secs, model=model, reload=changed)
        if nxt:
            self.emit(type="working", tile=tile.id, instruction=nxt)
            self._turn(tile, nxt)

    def _claude(self, tile: Tile, instruction: str) -> tuple[str, str]:
        cmd = claude_cmd() + ["-p", TILE_PROMPT.format(instruction=instruction), "--output-format", "json",
                              "--max-turns", "12", "--permission-mode", "acceptEdits",
                              "--allowedTools", "Read,Edit,Write,Glob,Grep",
                              "--model", os.environ.get("SAYFIX_AGENT_MODEL", "auto")]
        if tile.claude_session:
            cmd += ["--resume", tile.claude_session]
        out = subprocess.run(cmd, cwd=tile.dir, env=agent_env(), capture_output=True, text=True,
                             timeout=int(os.environ.get("SAYFIX_TURN_TIMEOUT", "300")))
        lines = out.stdout.strip().splitlines()
        data = json.loads(lines[-1]) if lines else {}
        if out.returncode != 0 or data.get("is_error"):
            raise RuntimeError((data.get("result") or out.stderr or "agent failed").strip()[:200])
        tile.claude_session = data.get("session_id") or tile.claude_session
        models = sorted((data.get("modelUsage") or {}).keys())
        return (data.get("result") or "Done").strip(), ",".join(models)

    def _direct(self, tile: Tile, instruction: str) -> tuple[str, str]:
        r = direct_edit(tile.dir, instruction, fireworks.chat)
        return r.message, r.model


class Edit:
    def __init__(self, message: str, model: str, tokens_in: int, tokens_out: int):
        self.message, self.model, self.tokens_in, self.tokens_out = message, model, tokens_in, tokens_out


def direct_edit(folder: str, instruction: str, chat) -> Edit:
    """One model call returns the whole new index.html. Used by direct mode and by both sides of a race."""
    path = os.path.join(folder, "index.html")
    with open(path, encoding="utf-8") as fh:
        html = fh.read()
    res = chat([{"role": "system", "content": DIRECT_SYSTEM},
                {"role": "user", "content": f"Change: {instruction}\n\nCurrent file:\n```html\n{html}\n```"}],
               max_tokens=6000, temperature=0)
    m = re.search(r"```html\s*\n(.*?)```", res.text, re.S)
    if not m or "<" not in m.group(1):
        raise RuntimeError("the model did not return a complete HTML file")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(m.group(1).strip() + "\n")
    note = res.text[m.end():].strip().splitlines()
    return Edit(note[0] if note else "Done", res.served_model, res.prompt_tokens, res.completion_tokens)


# -- HTTP ------------------------------------------------------------------------

def make_handler(studio: Studio):
    ui_path = os.path.join(HERE, "studio.html")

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

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                with open(ui_path, "rb") as fh:
                    return self._send(200, fh.read(), "text/html; charset=utf-8")
            if path == "/api/events":
                return self._events()
            m = re.match(r"^/tile/([a-z0-9_-]+)/(.*)$", path)
            if m and m.group(1) in studio.tiles:
                tile = studio.tiles[m.group(1)]
                rel = unquote(m.group(2)) or "index.html"
                full = os.path.realpath(os.path.join(tile.dir, rel))
                if full.startswith(os.path.realpath(tile.dir) + os.sep) and os.path.isfile(full):
                    ctype = {"html": "text/html; charset=utf-8", "css": "text/css", "js": "text/javascript",
                             "svg": "image/svg+xml", "png": "image/png"}.get(full.rsplit(".", 1)[-1], "application/octet-stream")
                    with open(full, "rb") as fh:
                        return self._send(200, fh.read(), ctype)
            self._send(404, b"not found", "text/plain")

        def _events(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = studio.subscribe()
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
                studio.unsubscribe(q)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                if path == "/api/say":
                    ext = "webm" if "webm" in (self.headers.get("Content-Type") or "") else "wav"
                    fd, tmp = tempfile.mkstemp(suffix="." + ext)
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(body)
                    out = studio.hear(tmp)
                elif path == "/api/text":
                    out = studio.say(json.loads(body)["text"])
                else:
                    return self._send(404, b"{}", "application/json")
                self._send(200, json.dumps(out, ensure_ascii=False).encode(), "application/json")
            except Exception as e:  # noqa: BLE001
                studio.emit(type="error", message=str(e)[:300])
                self._send(500, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode(), "application/json")

    return H


def serve(config: str, port: int = 8787, workdir: str | None = None, mode: str | None = None) -> None:
    studio = Studio(config, workdir, mode)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(studio))
    print(f"sayfix studio: http://localhost:{port}  (edit engine: {studio.mode}, tiles in {studio.root})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

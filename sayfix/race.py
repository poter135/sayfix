"""`sayfix studio --race`: the same sentence, two models, side by side.

Left lane: Fireworks Nexus. Right lane: a comparison model the user names at run time (COMPARE_MODEL).
Each lane has its own copy of the four tiles. One sentence is transcribed once, then both lanes start at the
same instant: each routes the sentence with its own model and edits every tile it means, in parallel, with the
same prompts. The screen shows two stopwatches, the tiles flashing as each lane finishes, and how many times
faster one side was. A running summary (time, tokens, cost when prices are set) is kept for the whole session.
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from . import fireworks, media, metrics, router
from .providers import Provider, compare_provider, fireworks_provider
from .studio import Tile, direct_edit

HERE = os.path.dirname(os.path.abspath(__file__))


class Lane:
    def __init__(self, provider: Provider, spec: dict, base: str, root: str, race: "Race"):
        self.p, self.race = provider, race
        self.dir = os.path.join(root, provider.key)
        self.tiles: dict[str, Tile] = {}
        for t in spec["tiles"]:
            tile = Tile(t, self.dir)
            if os.path.exists(tile.dir):
                shutil.rmtree(tile.dir)
            shutil.copytree(os.path.join(base, t["dir"]), tile.dir)
            tile.git("init", "-q"); tile.git("add", "-A"); tile.git("commit", "-qm", "start")
            self.tiles[tile.id] = tile
        self.inbox: queue.Queue = queue.Queue()
        self.totals = {"rounds": 0, "ms": 0, "route_ms": 0, "edit_ms": 0, "tokens_in": 0, "tokens_out": 0,
                       "cost": 0.0, "errors": 0}
        threading.Thread(target=self._worker, daemon=True).start()

    def info(self) -> dict:
        return {"key": self.p.key, "label": self.p.label, "priced": self.p.price_in is not None}

    def _worker(self) -> None:
        while True:
            rnd, text, t_said = self.inbox.get()
            try:
                self._round(rnd, text, t_said)
            except Exception as e:  # noqa: BLE001 - shown on screen
                self.race.lane_finished(rnd, self, {"ok": False, "error": str(e)[:300]})

    def _round(self, rnd: int, text: str, t_said: float) -> None:
        emit = lambda **ev: self.race.emit(lane=self.p.key, round=rnd, **ev)
        t0 = time.monotonic()
        waited = int((t0 - t_said) * 1000)
        emit(type="lane_start", waited_ms=waited)
        r = router.route(text, [t.board() for t in self.tiles.values()], studio=True, chat=self.p.chat)
        tin, tout = r.tokens_in, r.tokens_out
        emit(type="route", action=r.action, tiles=r.targets, ms=r.latency_ms, model=r.served_model,
             instruction=r.instruction)
        results, lock = [], threading.Lock()

        def one(tile: Tile) -> None:
            emit(type="working", tile=tile.id)
            ts = time.monotonic()
            ok, msg, model, ti, to = True, "", "", 0, 0
            try:
                if r.action == "undo":
                    n = int((tile.git("rev-list", "--count", "HEAD").stdout or "1").strip())
                    if n > 1:
                        tile.git("reset", "-q", "--hard", "HEAD~1")
                    msg = "Reverted the last change"
                else:
                    e = direct_edit(tile.dir, r.instruction, self.p.chat)
                    msg, model, ti, to = e.message, e.model, e.tokens_in, e.tokens_out
                    if tile.git("status", "--porcelain").stdout.strip():
                        tile.git("add", "-A"); tile.git("commit", "-qm", r.instruction[:72])
                    else:
                        ok, msg = False, f"No file changed: {msg}"
            except Exception as ex:  # noqa: BLE001
                ok, msg = False, f"Couldn't change it: {ex}"[:300]
            secs = round(time.monotonic() - ts, 2)
            with lock:
                results.append({"tile": tile.id, "ok": ok, "seconds": secs, "tokens_in": ti, "tokens_out": to})
            emit(type="done", tile=tile.id, ok=ok, message=msg, seconds=secs, model=model, reload=True)

        threads = [threading.Thread(target=one, args=(self.tiles[t],), daemon=True) for t in r.targets]
        te = time.monotonic()
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        edit_ms = int((time.monotonic() - te) * 1000) if threads else 0
        total_ms = int((time.monotonic() - t0) * 1000)
        tin += sum(x["tokens_in"] for x in results)
        tout += sum(x["tokens_out"] for x in results)
        cost = self.p.cost(tin, tout)
        ok = all(x["ok"] for x in results)
        row = {"ok": ok, "ms": total_ms, "route_ms": r.latency_ms, "edit_ms": edit_ms, "waited_ms": waited,
               "tiles": r.targets, "action": r.action, "tokens_in": tin, "tokens_out": tout, "cost": cost,
               "model": r.served_model}
        metrics.record("race", lane=self.p.key, label=self.p.label, round=rnd, text=text, **row)
        self.race.lane_finished(rnd, self, row)


class Race:
    def __init__(self, config: str, workdir: str | None = None, providers: list[Provider] | None = None):
        with open(config, encoding="utf-8") as fh:
            spec = json.load(fh)
        base = os.path.dirname(os.path.abspath(config))
        root = workdir or os.path.join(tempfile.gettempdir(), "sayfix-race")
        self.listeners: list[queue.Queue] = []
        self.llock = threading.Lock()
        self.rounds: dict[int, dict] = {}
        self.history: list[dict] = []
        self.n = 0
        providers = providers or [fireworks_provider(), compare_provider()]
        self.spec = spec
        self.lanes = {p.key: Lane(p, spec, base, root, self) for p in providers}

    # -- events ---------------------------------------------------------------
    def emit(self, **ev) -> None:
        ev.setdefault("t", time.time())
        with self.llock:
            for q in list(self.listeners):
                q.put(ev)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue()
        with self.llock:
            self.listeners.append(q)
        q.put({"type": "board", "race": True, "lanes": [l.info() for l in self.lanes.values()],
               "tiles": [{"id": t["id"], "position": t["position"], "title": t["title"]} for t in self.spec["tiles"]],
               "summary": self.summary()})
        return q

    def unsubscribe(self, q) -> None:
        with self.llock:
            if q in self.listeners:
                self.listeners.remove(q)

    # -- one sentence ---------------------------------------------------------
    def hear(self, audio_path: str) -> dict:
        work = tempfile.mkdtemp(prefix="sayfix-say-")
        t0 = time.monotonic()
        flac = media.to_speech_audio(audio_path, work)
        tr = fireworks.transcribe(flac, prompt="A developer saying how to change small web pages on screen: colors, text, charts. 開發者在說要怎麼改畫面上的小網頁。")
        ms = int((time.monotonic() - t0) * 1000)
        return self.say(tr.text, heard_ms=ms) if tr.text else {"round": None}

    def say(self, text: str, heard_ms: int | None = None) -> dict:
        with self.llock:
            self.n += 1
            rnd = self.n
            self.rounds[rnd] = {"round": rnd, "text": text, "lanes": {}}
        self.emit(type="heard", round=rnd, text=text, ms=heard_ms)
        t_said = time.monotonic()
        for lane in self.lanes.values():  # both lanes get the sentence at the same instant
            lane.inbox.put((rnd, text, t_said))
        return {"round": rnd}

    def lane_finished(self, rnd: int, lane: Lane, row: dict) -> None:
        with self.llock:
            rd = self.rounds[rnd]
            rd["lanes"][lane.p.key] = row
            tot = lane.totals
            tot["rounds"] += 1
            if row.get("ok"):
                for k in ("ms", "route_ms", "edit_ms", "tokens_in", "tokens_out"):
                    tot[k] += row.get(k) or 0
                tot["cost"] += row.get("cost") or 0
            else:
                tot["errors"] += 1
            finished = len(rd["lanes"]) == len(self.lanes)
        self.emit(type="lane_done", round=rnd, lane=lane.p.key, **row)
        if finished:
            fw, cmp_ = rd["lanes"].get("fw", {}), rd["lanes"].get("cmp", {})
            rd["ratio"] = round(cmp_["ms"] / fw["ms"], 1) if fw.get("ok") and cmp_.get("ok") and fw.get("ms") else None
            with self.llock:
                self.history.append(rd)
            self.emit(type="race_done", round=rnd, ratio=rd["ratio"], summary=self.summary())

    def summary(self) -> dict:
        lanes = {}
        for k, l in self.lanes.items():
            t = dict(l.totals)
            good = t["rounds"] - t["errors"]
            t["avg_ms"] = int(t["ms"] / good) if good else None
            t["label"] = l.p.label
            t["priced"] = l.p.price_in is not None
            lanes[k] = t
        both = [r for r in self.history if r.get("ratio")]
        fw_ms = sum(r["lanes"]["fw"]["ms"] for r in both)
        cmp_ms = sum(r["lanes"]["cmp"]["ms"] for r in both)
        out = {"lanes": lanes, "rounds": len(self.history), "compared": len(both),
               "speedup": round(cmp_ms / fw_ms, 1) if fw_ms else None,
               "saved_s": round((cmp_ms - fw_ms) / 1000, 1) if both else None,
               "history": [{"round": r["round"], "text": r["text"], "ratio": r.get("ratio"),
                            "fw_ms": r["lanes"].get("fw", {}).get("ms"), "cmp_ms": r["lanes"].get("cmp", {}).get("ms")}
                           for r in self.history]}
        fc, cc = lanes.get("fw", {}), lanes.get("cmp", {})
        if fc.get("priced") and cc.get("priced") and fc.get("cost"):
            out["cost_ratio"] = round(cc["cost"] / fc["cost"], 1)
        return out


def make_handler(race: Race):
    ui_path = os.path.join(HERE, "race.html")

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
            if path == "/api/summary":
                return self._send(200, json.dumps(race.summary(), ensure_ascii=False).encode(), "application/json")
            if path == "/api/events":
                return self._events()
            m = re.match(r"^/tile/([a-z]+)/([a-z0-9_-]+)/(.*)$", path)
            if m and m.group(1) in race.lanes and m.group(2) in race.lanes[m.group(1)].tiles:
                tile = race.lanes[m.group(1)].tiles[m.group(2)]
                rel = unquote(m.group(3)) or "index.html"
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
            q = race.subscribe()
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
                race.unsubscribe(q)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                if path == "/api/say":
                    ext = "webm" if "webm" in (self.headers.get("Content-Type") or "") else "wav"
                    fd, tmp = tempfile.mkstemp(suffix="." + ext)
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(body)
                    out = race.hear(tmp)
                elif path == "/api/text":
                    out = race.say(json.loads(body)["text"])
                else:
                    return self._send(404, b"{}", "application/json")
                self._send(200, json.dumps(out, ensure_ascii=False).encode(), "application/json")
            except Exception as e:  # noqa: BLE001
                race.emit(type="error", message=str(e)[:300])
                self._send(500, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode(), "application/json")

    return H


def print_summary(s: dict) -> None:
    fw, cmp_ = s["lanes"].get("fw", {}), s["lanes"].get("cmp", {})
    print(f"\n{s['compared']} sentences compared")
    for t in (fw, cmp_):
        cost = f" · ${t['cost']:.4f}" if t.get("priced") else ""
        avg = f"{t['avg_ms']} ms" if t.get("avg_ms") is not None else "-"
        print(f"  {t['label']}: avg {avg} · tokens {t['tokens_in']}+{t['tokens_out']}{cost} · failed {t['errors']}")
    if s.get("speedup"):
        print(f"  Fireworks was {s['speedup']}× faster, {s['saved_s']} s saved in total")
    if s.get("cost_ratio"):
        print(f"  Cost: the comparison model cost {s['cost_ratio']}× as much as Fireworks")


def serve(config: str, port: int = 8787, workdir: str | None = None) -> None:
    race = Race(config, workdir)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(race))
    labels = " vs ".join(l.p.label for l in race.lanes.values())
    print(f"sayfix race: http://localhost:{port}  ({labels})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    s = race.summary()
    os.makedirs(".sayfix", exist_ok=True)
    with open(".sayfix/race-summary.json", "w", encoding="utf-8") as fh:
        json.dump(s, fh, ensure_ascii=False, indent=2)
    print_summary(s)
    print("  Full record: .sayfix/race-summary.json")

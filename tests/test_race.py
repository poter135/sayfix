"""Offline test of race mode: a fast fake Fireworks and a slow fake comparison API (Anthropic format)."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def answer(system, user):
    if "small web projects" in system:  # router
        said = user.split("Developer said:\n")[-1]
        if "全部" in said:
            d = {"action": "followup", "targets": ["chart", "profile", "weather", "todo"], "instruction": "全部換成深色"}
        else:
            d = {"action": "followup", "targets": ["chart"], "instruction": "長條改成紫色"}
        return json.dumps(d, ensure_ascii=False)
    html = user.split("```html\n", 1)[1].rsplit("```", 1)[0]
    return "```html\n" + html.replace("<body", "<body data-dark") .replace("#3b82f6", "#8b5cf6") + "\n<!-- edited -->```\n改好了。"


class FastFw(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(0.05)
        out = json.dumps({"model": "fw-served", "choices": [{"message": {"content": answer(
            b["messages"][0]["content"], b["messages"][-1]["content"])}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


class SlowCmp(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/messages" and self.headers["x-api-key"] == "cmp_test"
        time.sleep(0.4)
        out = json.dumps({"model": b["model"], "content": [{"type": "text", "text": answer(
            b["system"], b["messages"][-1]["content"])}], "usage": {"input_tokens": 100, "output_tokens": 50}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)


def start(h):
    s = ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class RaceTest(unittest.TestCase):
    def test_same_sentence_both_sides_timed_and_multi_tile(self):
        fw, cmp_ = start(FastFw), start(SlowCmp)
        tmp = tempfile.mkdtemp()
        os.environ.update(FIREWORKS_BASE_URL=f"http://127.0.0.1:{fw.server_port}/v1", FIREWORKS_API_KEY="fw_test",
                          COMPARE_MODEL="cmp-model-under-test", COMPARE_API_KEY="cmp_test",
                          COMPARE_BASE_URL=f"http://127.0.0.1:{cmp_.server_port}",
                          FIREWORKS_PRICE_IN="1", FIREWORKS_PRICE_OUT="1", COMPARE_PRICE_IN="10", COMPARE_PRICE_OUT="10",
                          SAYFIX_METRICS=os.path.join(tmp, "m.jsonl"))
        from sayfix.app import App, make_handler
        app = App(os.path.join(ROOT, "demo", "studio.json"), os.path.join(tmp, "app"), "direct")
        srv = start(make_handler(app))
        base = f"http://127.0.0.1:{srv.server_port}"
        events = []
        # The app opens as the single studio; Compare is switched on live.
        self.assertIn("sayfix", urllib.request.urlopen(base + "/").read().decode())
        self.assertTrue(json.loads(urllib.request.urlopen(base + "/api/compare").read())["available"])
        on = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/api/compare", b"", method="POST")).read())
        self.assertTrue(on["ok"])
        race = app.race

        def listen():
            with urllib.request.urlopen(base + "/api/race/events") as r:
                for line in r:
                    if line.startswith(b"data: "):
                        events.append(json.loads(line[6:]))
        threading.Thread(target=listen, daemon=True).start()
        time.sleep(0.3)
        self.assertIn("sayfix race", urllib.request.urlopen(base + "/race").read().decode())
        board = events[0]
        self.assertEqual([l["key"] for l in board["lanes"]], ["fw", "cmp"])
        self.assertEqual(board["lanes"][1]["label"], "cmp-model-under-test")

        post = lambda t: json.loads(urllib.request.urlopen(urllib.request.Request(
            base + "/api/race/text", json.dumps({"text": t}).encode(), {"Content-Type": "application/json"})).read())

        def wait_round(n):
            for _ in range(100):
                if any(e["type"] == "race_done" and e["round"] == n for e in events):
                    return [e for e in events if e["type"] == "race_done" and e["round"] == n][0]
                time.sleep(0.05)
            self.fail(f"round {n} never finished: {events[-5:]}")

        post("左上的圖表換成紫色")
        r1 = wait_round(1)
        done = {e["lane"]: e for e in events if e["type"] == "lane_done" and e["round"] == 1}
        self.assertTrue(done["fw"]["ok"] and done["cmp"]["ok"])
        self.assertLess(done["fw"]["ms"], done["cmp"]["ms"])
        self.assertGreater(r1["ratio"], 2)
        for lane in ("fw", "cmp"):
            self.assertIn("#8b5cf6", urllib.request.urlopen(f"{base}/lane/{lane}/chart/index.html").read().decode())
        fw_done = [e for e in events if e["type"] == "done" and e["lane"] == "fw"][0]
        cmp_done = [e for e in events if e["type"] == "done" and e["lane"] == "cmp"][0]
        self.assertLess(fw_done["t"], cmp_done["t"])  # Fireworks tile flashed first

        post("全部換成深色")
        r2 = wait_round(2)
        flashed = {(e["lane"], e["tile"]) for e in events if e["type"] == "done" and e["round"] == 2 and e["ok"]}
        self.assertEqual(len(flashed), 8)  # four tiles on each side
        s = r2["summary"]
        self.assertEqual(s["compared"], 2)
        self.assertGreater(s["speedup"], 2)
        self.assertEqual(s["cost_ratio"], 10.0)
        self.assertEqual(json.loads(urllib.request.urlopen(base + "/api/race/summary").read())["compared"], 2)
        # the other lane's tiles are a separate copy
        self.assertNotEqual(race.lanes["fw"].tiles["chart"].dir, race.lanes["cmp"].tiles["chart"].dir)

        # The single studio is untouched by the race.
        self.assertIn("#3b82f6", urllib.request.urlopen(base + "/tile/chart/index.html").read().decode())

    def test_compare_without_key_explains_instead_of_crashing(self):
        tmp = tempfile.mkdtemp()
        old = {k: os.environ.pop(k, None) for k in ("COMPARE_MODEL", "COMPARE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")}
        cwd = os.getcwd()
        os.chdir(tmp)  # no .env here
        try:
            os.environ.update(FIREWORKS_API_KEY="fw_test", SAYFIX_METRICS=os.path.join(tmp, "m.jsonl"))
            from sayfix.app import App, make_handler
            app = App(os.path.join(ROOT, "demo", "studio.json"), os.path.join(tmp, "app"), "direct")
            srv = start(make_handler(app))
            base = f"http://127.0.0.1:{srv.server_port}"
            st = json.loads(urllib.request.urlopen(base + "/api/compare").read())
            self.assertFalse(st["available"])
            r = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/api/compare", b"", method="POST")).read())
            self.assertFalse(r["ok"])
            self.assertIn("COMPARE_MODEL", r["help"])
            self.assertIsNone(app.race)
        finally:
            os.chdir(cwd)
            for k, v in old.items():
                if v is not None:
                    os.environ[k] = v


if __name__ == "__main__":
    unittest.main()

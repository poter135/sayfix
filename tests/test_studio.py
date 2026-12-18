"""Offline test of sayfix studio: fake Fireworks routes and edits, real HTTP server and SSE."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        system = body["messages"][0]["content"]
        user = body["messages"][-1]["content"]
        if "small web projects" in system:  # router
            said = user.split("Developer said:\n")[-1]
            if "退回" in said:
                d = {"action": "undo", "target": "chart", "instruction": said}
            else:
                d = {"action": "followup", "target": "chart", "instruction": "長條改成紫色"}
            content = json.dumps(d, ensure_ascii=False)
        else:  # direct edit
            html = user.split("```html\n", 1)[1].rsplit("```", 1)[0]
            content = "```html\n" + html.replace("#3b82f6", "#8b5cf6") + "```\n長條換成紫色了。"
        out = json.dumps({"model": "fast-model", "choices": [{"message": {"content": content}}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 10}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class StudioTest(unittest.TestCase):
    def test_voice_change_lands_in_right_tile_and_undo(self):
        fake = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        tmp = tempfile.mkdtemp()
        os.environ.update(FIREWORKS_BASE_URL=f"http://127.0.0.1:{fake.server_port}/v1", FIREWORKS_API_KEY="fw_test",
                          SAYFIX_METRICS=os.path.join(tmp, "m.jsonl"))
        from http.server import ThreadingHTTPServer
        from sayfix.studio import Studio, make_handler
        studio = Studio(os.path.join(ROOT, "demo", "studio.json"), os.path.join(tmp, "tiles"), "direct")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(studio))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_port}"

        events = []
        def listen():
            with urllib.request.urlopen(base + "/api/events") as r:
                for line in r:
                    if line.startswith(b"data: "):
                        events.append(json.loads(line[6:]))
        threading.Thread(target=listen, daemon=True).start()
        time.sleep(0.3)

        self.assertIn(b"sayfix studio", urllib.request.urlopen(base + "/").read())
        post = lambda t: json.loads(urllib.request.urlopen(urllib.request.Request(
            base + "/api/text", json.dumps({"text": t}).encode(), {"Content-Type": "application/json"})).read())
        r = post("左上那個圖表換成紫色")
        self.assertEqual((r["action"], r["tile"]), ("followup", "chart"))
        for _ in range(50):
            if any(e["type"] == "done" for e in events):
                break
            time.sleep(0.05)
        html = urllib.request.urlopen(base + "/tile/chart/index.html").read().decode()
        self.assertIn("#8b5cf6", html)
        done = [e for e in events if e["type"] == "done"][0]
        self.assertTrue(done["ok"] and done["reload"])
        self.assertEqual(events[0]["type"], "board")
        self.assertTrue(any(e["type"] == "route" and e["tile"] == "chart" for e in events))

        post("剛剛那個退回去")
        time.sleep(0.2)
        html = urllib.request.urlopen(base + "/tile/chart/index.html").read().decode()
        self.assertIn("#3b82f6", html)


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the voice router and parallel sessions (fake Fireworks + fake Claude Code)."""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

REPLY = {}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        said = body["messages"][-1]["content"].split("Developer said:\n")[-1]
        content = json.dumps(REPLY.get(said, {"action": "new", "target": None, "instruction": said,
                                               "title": said[:20], "confidence": 0.9}), ensure_ascii=False)
        out = json.dumps({"model": "fast-model", "choices": [{"message": {"content": content}}],
                          "usage": {"prompt_tokens": 300, "completion_tokens": 40}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, sys, os
args = sys.argv[1:]
prompt = args[args.index("-p") + 1]
sid = args[args.index("--resume") + 1] if "--resume" in args else "sess-" + os.path.basename(os.getcwd())
open("fixed.txt", "a").write(prompt[:40] + "\n")
print(json.dumps({"session_id": sid, "result": "改好了，測試通過。", "is_error": False, "num_turns": 3}))
'''


class HubTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        tmp = tempfile.mkdtemp()
        claude = os.path.join(tmp, "claude")
        open(claude, "w").write(FAKE_CLAUDE)
        os.chmod(claude, os.stat(claude).st_mode | stat.S_IEXEC)
        os.environ.update(FIREWORKS_BASE_URL=f"http://127.0.0.1:{cls.srv.server_port}/v1",
                          FIREWORKS_API_KEY="fw_test", SAYFIX_CLAUDE=f"{sys.executable} {claude}",
                          SAYFIX_METRICS=os.path.join(tmp, "m.jsonl"))
        cls.repo = os.path.join(tmp, "repo")
        os.makedirs(cls.repo)
        g = lambda *a: subprocess.run(["git", "-C", cls.repo, *a], check=True, capture_output=True)
        g("init", "-q"); g("config", "user.email", "t@t"); g("config", "user.name", "t")
        open(os.path.join(cls.repo, "a.py"), "w").write("x = 1\n")
        g("add", "."); g("commit", "-qm", "init")

    def wait(self, hub, sid, state="ready"):
        for _ in range(100):
            if hub.mgr.sessions[sid].state == state:
                return
            time.sleep(0.05)
        self.fail(f"session {sid} stuck in {hub.mgr.sessions[sid].state}")

    def test_router_rejects_unknown_target(self):
        from sayfix import router
        REPLY["幫 Z 改一下"] = {"action": "followup", "target": "Z", "instruction": "x", "confidence": 0.5}
        r = router.route("幫 Z 改一下", [{"id": "A", "title": "t", "state": "ready"}])
        self.assertEqual((r.action, r.target), ("new", None))
        self.assertEqual(r.served_model, "fast-model")

    def test_parallel_sessions_and_followup(self):
        from sayfix.hub import Hub
        out = io.StringIO()
        hub = Hub(self.repo, test_cmd="true", out=out)
        hub.handle("--help 會當掉")
        hub.handle("echo 的顏色不對")
        self.wait(hub, "A"); self.wait(hub, "B")
        self.assertNotEqual(hub.mgr.sessions["A"].worktree, hub.mgr.sessions["B"].worktree)
        REPLY["第一個要加測試"] = {"action": "followup", "target": "A", "instruction": "加一個測試",
                                 "confidence": 0.95}
        r = hub.handle("第一個要加測試")
        self.assertEqual((r.action, r.target), ("followup", "A"))
        self.wait(hub, "A")
        s = hub.mgr.sessions["A"]
        self.assertEqual(s.turns, 2)
        self.assertTrue(s.claude_session.startswith("sess-"))
        self.assertTrue(s.tests_passed)
        self.assertIn("routed", out.getvalue())
        REPLY["echo 那個不用了"] = {"action": "drop", "target": "B", "instruction": "", "confidence": 0.9}
        hub.handle("echo 那個不用了")
        self.assertEqual(hub.mgr.sessions["B"].state, "dropped")
        rows = [json.loads(l) for l in open(os.environ["SAYFIX_METRICS"])]
        self.assertTrue(any(r["stage"] == "route" and "ms" in r for r in rows))


if __name__ == "__main__":
    unittest.main()

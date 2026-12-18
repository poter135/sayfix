"""Offline tests: a fake Fireworks server stands in for Whisper and Nexus Auto."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CALLS = []
TRANSCRIPT = "呃就是那個，我在 Nightcall 按播放之後，故事播到一半切到背景，回來的時候進度條歸零了，應該要停在原本的位置。"


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        CALLS.append((self.path, self.headers.get("Authorization"), body[:200]))
        if self.path.endswith("/audio/transcriptions"):
            out = {"text": TRANSCRIPT, "language": "zh", "duration": 2.0, "segments": []}
        else:
            req = json.loads(body)
            assert req["model"] == "auto"
            content = json.dumps({
                "title": "背景切回後播放進度歸零",
                "summary": "故事播放中切到背景再回來，進度條被重設為 0。",
                "steps": ["開啟 Nightcall", "播放任一故事", "播到一半切到背景", "回到 App"],
                "expected": "進度停在離開前的位置",
                "actual": "進度條歸零",
                "environment": "iOS",
                "severity": "MAJOR",
                "suspected_files": ["src/player.py", "does/not/exist.swift"],
                "missing_info": ["iOS 版本", "App 版本"],
                "fix_hint": "在 App 回到前景時恢復保存的播放位置，而不是重新初始化播放器。",
            }, ensure_ascii=False)
            out = {"model": "glm-5p3", "choices": [{"message": {"content": "```json\n" + content + "\n```"}}],
                   "usage": {"prompt_tokens": 812, "completion_tokens": 190}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.srv.server_port}/v1"
        os.environ.update(FIREWORKS_BASE_URL=base, FIREWORKS_AUDIO_URL=base, FIREWORKS_API_KEY="fw_test",
                          SAYFIX_METRICS=os.path.join(tempfile.mkdtemp(), "m.jsonl"))
        import importlib
        import sayfix.fireworks
        importlib.reload(sayfix.fireworks)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def _video(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "bug.mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                        "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=2", "-shortest", "-pix_fmt", "yuv420p", p],
                       check=True)
        return p

    def test_video_to_issue(self):
        from sayfix import media, structure, fireworks
        audio = media.to_speech_audio(self._video())
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels", "-of", "json", audio],
                              capture_output=True, text=True).stdout
        st = json.loads(info)["streams"][0]
        self.assertEqual((st["sample_rate"], st["channels"]), ("16000", 1))
        tr = fireworks.transcribe(audio)
        self.assertIn("進度條歸零", tr.text)
        rep = structure.structure(tr.text, ["src/player.py", "src/ui.py"])
        self.assertEqual(rep.suspected_files, ["src/player.py"])  # hallucinated path dropped
        self.assertEqual(rep.severity, "major")
        self.assertEqual(rep.meta["served_model"], "glm-5p3")
        md = structure.to_markdown(rep, tr.text)
        for s in ("### Steps to reproduce", "1. 開啟 Nightcall", "`src/player.py`", "- [ ] iOS 版本", "Original voice transcript"):
            self.assertIn(s, md)
        self.assertTrue(any(c[1] == "Bearer fw_test" for c in CALLS))

    def test_find_media_urls(self):
        from sayfix import media
        body = ("播放器壞了\n\nhttps://github.com/user-attachments/assets/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b\n"
                "and https://github.com/user-attachments/assets/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b again")
        self.assertEqual(media.find_media_urls(body),
                         ["https://github.com/user-attachments/assets/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"])
        self.assertEqual(media.find_media_urls("no media here"), [])

    def test_agent_output(self):
        from sayfix import cli
        p = os.path.join(tempfile.mkdtemp(), "agent.json")
        with open(p, "w") as fh:
            json.dump({"type": "result", "is_error": False, "num_turns": 9, "duration_ms": 84000,
                       "result": "根因：回到前景時重新建立播放器。", "usage": {"input_tokens": 1000,
                       "cache_read_input_tokens": 50000, "output_tokens": 2400},
                       "modelUsage": {"kimi-k2p6": {}, "glm-5p3": {}}}, fh)
        info = cli.parse_agent_output(p)
        self.assertEqual(info["input_tokens"], 51000)
        self.assertEqual(info["served_models"], ["glm-5p3", "kimi-k2p6"])
        self.assertEqual(info["duration_s"], 84.0)


if __name__ == "__main__":
    unittest.main()

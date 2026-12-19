"""The studio page takes the Fireworks key: saved to .env (mode 600), never echoed, only from this page."""
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class KeyTest(unittest.TestCase):
    def setUp(self):
        global appmod, fireworks
        from sayfix import app as appmod, fireworks  # imported here, after other tests set their environment
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        os.chdir(self.tmp)
        self.saved = os.environ.pop("FIREWORKS_API_KEY", None)
        self.calls = []
        self.real_chat = fireworks.chat
        def fake_chat(messages, **kw):
            self.calls.append(os.environ.get("FIREWORKS_API_KEY"))
            if os.environ.get("FIREWORKS_API_KEY", "").endswith("notnexus"):
                raise fireworks.FireworksError(fireworks.NEXUS_HINT, 403)
            return fireworks.ChatResult("OK", "m", 1, 1, 0.01)
        fireworks.chat = fake_chat
        from http.server import ThreadingHTTPServer
        from sayfix.studio import Studio
        studio = Studio(os.path.join(ROOT, "demo", "studio.json"), os.path.join(self.tmp, "tiles"), "direct")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), appmod.make_handler(appmod.App.from_parts(studio)))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def tearDown(self):
        self.srv.shutdown()
        fireworks.chat = self.real_chat
        os.chdir(self.cwd)
        os.environ.pop("FIREWORKS_API_KEY", None)
        if self.saved is not None:
            os.environ["FIREWORKS_API_KEY"] = self.saved

    def post(self, key, origin=None, ctype="application/json"):
        headers = {"Content-Type": ctype}
        if origin:
            headers["Origin"] = origin
        req = urllib.request.Request(self.base + "/api/key", json.dumps({"key": key}).encode(), headers)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def status(self):
        return json.loads(urllib.request.urlopen(self.base + "/api/key").read())

    def test_save_good_key(self):
        self.assertEqual(self.status(), {"set": False})
        code, body = self.post("fw_abcdefgh12345678", origin=self.base)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertNotIn("fw_abcdefgh12345678", body)
        self.assertEqual(self.status(), {"set": True})
        self.assertEqual(os.environ["FIREWORKS_API_KEY"], "fw_abcdefgh12345678")
        path = os.path.join(self.tmp, ".env")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertIn('FIREWORKS_API_KEY="fw_abcdefgh12345678"', open(path).read())

    def test_non_nexus_key_is_kept_with_warning(self):
        code, body = self.post("fw_abcdefgh12345678notnexus")
        r = json.loads(body)
        self.assertEqual(code, 200)
        self.assertTrue(r["ok"])
        self.assertIn("isn't on Nexus", r["warning"])
        self.assertNotIn("fw_abcdefgh", body)

    def test_rejects_bad_input_and_other_sites(self):
        self.assertEqual(self.post("sk-not-fireworks")[0], 400)
        self.assertEqual(self.post('fw_abc"\nEVIL=1')[0], 400)
        self.assertEqual(self.post("fw_abcdefgh12345678", origin="https://evil.example")[0], 403)
        self.assertEqual(self.post("fw_abcdefgh12345678", ctype="text/plain")[0], 415)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, ".env")))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

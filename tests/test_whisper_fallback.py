import os
import tempfile
import unittest
from unittest import mock

from sayfix import fireworks


class WhisperFallback(unittest.TestCase):
    def setUp(self):
        fireworks._audio_down_until = 0.0
        self.env = mock.patch.dict(os.environ, {"FIREWORKS_API_KEY": "x"}, clear=False)
        self.env.start()
        for k in ("FIREWORKS_AUDIO_URL", "SAYFIX_WHISPER_MODEL"):
            os.environ.pop(k, None)
        fd, self.path = tempfile.mkstemp(suffix=".flac"); os.write(fd, b"x"); os.close(fd)

    def tearDown(self):
        self.env.stop(); os.unlink(self.path)

    def test_falls_back_on_503_and_sticks(self):
        calls = []

        def fake(url, body, ctype, timeout=120):
            calls.append(url)
            if "audio-turbo" in url:
                raise fireworks.FireworksError("HTTP 503: no healthy upstream", 503)
            return {"text": "hello", "language": "en", "duration": 1}

        with mock.patch.object(fireworks, "_post", fake):
            tr = fireworks.transcribe(self.path)
            self.assertEqual(tr.text, "hello")
            self.assertEqual(tr.model, "whisper-v3")
            fireworks.transcribe(self.path)  # second call goes straight to the backup
        self.assertIn("audio-turbo", calls[0])
        self.assertIn("audio-prod", calls[1])
        self.assertIn("audio-prod", calls[2])
        self.assertEqual(len(calls), 3)

    def test_auth_error_is_not_retried(self):
        def fake(url, body, ctype, timeout=120):
            raise fireworks.FireworksError("HTTP 401", 401)

        with mock.patch.object(fireworks, "_post", fake):
            with self.assertRaises(fireworks.FireworksError):
                fireworks.transcribe(self.path)

    def test_explicit_url_is_respected(self):
        os.environ["FIREWORKS_AUDIO_URL"] = "https://example.invalid/v1"
        seen = []
        with mock.patch.object(fireworks, "_post", lambda u, *a, **k: seen.append(u) or {"text": "ok"}):
            fireworks.transcribe(self.path)
        self.assertEqual(seen, ["https://example.invalid/v1/audio/transcriptions"])


class FriendlyErrors(unittest.TestCase):
    def test_nexus_403(self):
        msg = fireworks._friendly(403, "u", '{"error":{"message":"Nexus Auto is only available on Nexus."}}')
        self.assertIn("isn't on Nexus yet", msg)


if __name__ == "__main__":
    unittest.main()

"""Find, download and normalise the audio/video attached to an issue."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import urllib.request

# GitHub attachment URLs (videos dragged into an issue) and plain links to audio files.
ATTACHMENT_RE = re.compile(
    r"https://(?:github\.com/user-attachments/assets/[0-9a-f-]{36}"
    r"|github\.com/[\w.-]+/[\w.-]+/assets/\d+/[0-9a-f-]{36}"
    r"|[\w.-]*githubusercontent\.com/\S+?\.(?:mp4|mov|webm|m4a|mp3|wav|flac|ogg))",
    re.I,
)


def find_media_urls(body: str) -> list[str]:
    seen: list[str] = []
    for m in ATTACHMENT_RE.finditer(body or ""):
        url = m.group(0).rstrip(").>\"'")
        if url not in seen:
            seen.append(url)
    return seen


def download(url: str, dest_dir: str, token: str | None = None) -> str:
    headers = {"User-Agent": "sayfix/0.1"}
    if token and "github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as resp:
        ctype = resp.headers.get("Content-Type", "")
        ext = {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
               "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a",
               "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/flac": ".flac"}.get(ctype.split(";")[0], "")
        path = os.path.join(dest_dir, "input" + (ext or os.path.splitext(url)[1] or ".bin"))
        with open(path, "wb") as fh:
            shutil.copyfileobj(resp, fh)
    return path


def to_speech_audio(src: str, dest_dir: str | None = None) -> str:
    """Extract/convert to 16 kHz mono FLAC, the format Whisper resamples to anyway."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg not found")
    dest_dir = dest_dir or tempfile.mkdtemp(prefix="sayfix-")
    out = os.path.join(dest_dir, "speech.flac")
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000", out],
        check=True,
    )
    return out


def keyframes(src: str, dest_dir: str, every_s: float = 3.0, limit: int = 6) -> list[str]:
    """Grab a few frames from a screen recording (used as screenshots in the issue)."""
    if not shutil.which("ffmpeg"):
        return []
    pattern = os.path.join(dest_dir, "frame_%02d.jpg")
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", src, "-vf", f"fps=1/{every_s},scale=480:-2",
         "-frames:v", str(limit), pattern],
        check=False,
    )
    if r.returncode != 0:
        return []
    return sorted(os.path.join(dest_dir, f) for f in os.listdir(dest_dir) if f.startswith("frame_"))

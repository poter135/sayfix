"""Minimal Fireworks client: Nexus Auto chat + Whisper transcription.

Standard library only, so it runs in any GitHub Actions runner without installs.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
import urllib.request
import uuid
from dataclasses import dataclass, field

def _chat_base() -> str:
    return os.environ.get("FIREWORKS_BASE_URL", "https://api.fireworks.ai/inference/v1")


def _audio_base() -> str:
    return os.environ.get("FIREWORKS_AUDIO_URL", "https://audio-turbo.us-virginia-1.direct.fireworks.ai/v1")
DEFAULT_MODEL = os.environ.get("SAYFIX_MODEL", "auto")  # Nexus Auto


class FireworksError(RuntimeError):
    pass


def _key() -> str:
    key = os.environ.get("FIREWORKS_API_KEY")
    if not key:
        raise FireworksError("FIREWORKS_API_KEY is not set")
    return key


def _post(url: str, body: bytes, content_type: str, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {_key()}",
            "Content-Type": content_type,
            "Accept": "application/json",
            "User-Agent": "sayfix/0.1",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:  # pragma: no cover - message passthrough
        detail = e.read().decode("utf-8", "replace")[:500]
        raise FireworksError(f"HTTP {e.code} from {url}: {detail}") from e


@dataclass
class ChatResult:
    text: str
    served_model: str
    prompt_tokens: int
    completion_tokens: int
    seconds: float
    raw: dict = field(repr=False, default_factory=dict)


def chat(messages: list[dict], *, model: str = DEFAULT_MODEL, json_mode: bool = False,
         temperature: float = 0.2, max_tokens: int = 2000) -> ChatResult:
    payload: dict = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    t0 = time.monotonic()
    data = _post(f"{_chat_base()}/chat/completions", json.dumps(payload).encode(), "application/json")
    dt = time.monotonic() - t0
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError) as e:
        raise FireworksError(f"unexpected chat response: {str(data)[:300]}") from e
    usage = data.get("usage") or {}
    return ChatResult(
        text=text,
        served_model=data.get("model", model),  # Nexus Auto reports the model that served the turn
        prompt_tokens=int(usage.get("prompt_tokens", 0)),
        completion_tokens=int(usage.get("completion_tokens", 0)),
        seconds=dt,
        raw=data,
    )


def _multipart(fields: dict[str, str], file_field: str, path: str) -> tuple[bytes, str]:
    boundary = "----sayfix" + uuid.uuid4().hex
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    fname = os.path.basename(path)
    ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
    with open(path, "rb") as fh:
        blob = fh.read()
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
            f'filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n'
        ).encode()
        + blob
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


@dataclass
class Transcript:
    text: str
    language: str
    duration: float
    seconds: float
    segments: list = field(default_factory=list)


def transcribe(path: str, *, language: str | None = None, model: str | None = None,
               prompt: str = "") -> Transcript:
    model = model or os.environ.get("SAYFIX_WHISPER_MODEL", "whisper-v3-turbo")
    fields = {"model": model, "response_format": "verbose_json"}
    if language:  # leave it out to let Whisper detect any language
        fields["language"] = language
    if prompt:
        fields["prompt"] = prompt
    body, ctype = _multipart(fields, "file", path)
    t0 = time.monotonic()
    data = _post(f"{_audio_base()}/audio/transcriptions", body, ctype, timeout=600)
    return Transcript(
        text=(data.get("text") or "").strip(),
        language=data.get("language", language or ""),
        duration=float(data.get("duration") or 0),
        seconds=time.monotonic() - t0,
        segments=data.get("segments") or [],
    )

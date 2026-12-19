"""Minimal Fireworks client: Nexus Auto chat + Whisper transcription.

Standard library only, so it runs in any GitHub Actions runner without installs.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

def _chat_base() -> str:
    return os.environ.get("FIREWORKS_BASE_URL", "https://api.fireworks.ai/inference/v1")


TURBO_AUDIO = ("https://audio-turbo.us-virginia-1.direct.fireworks.ai/v1", "whisper-v3-turbo")
BACKUP_AUDIO = ("https://audio-prod.us-virginia-1.direct.fireworks.ai/v1", "whisper-v3")
_audio_down_until = 0.0  # while the turbo endpoint is failing, go to the backup first


def _audio_targets(model: str | None) -> list[tuple[str, str]]:
    """Endpoints to try in order. An explicit FIREWORKS_AUDIO_URL / SAYFIX_WHISPER_MODEL wins."""
    url = os.environ.get("FIREWORKS_AUDIO_URL")
    model = model or os.environ.get("SAYFIX_WHISPER_MODEL")
    if url:
        return [(url, model or TURBO_AUDIO[1])]
    if model and model not in (TURBO_AUDIO[1], BACKUP_AUDIO[1]):
        return [(TURBO_AUDIO[0], model)]
    if model == BACKUP_AUDIO[1]:
        return [BACKUP_AUDIO, TURBO_AUDIO]
    if time.monotonic() < _audio_down_until:
        return [BACKUP_AUDIO, TURBO_AUDIO]
    return [TURBO_AUDIO, BACKUP_AUDIO]
DEFAULT_MODEL = os.environ.get("SAYFIX_MODEL", "auto")  # Nexus Auto


class FireworksError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status  # HTTP status, or None for a network error

    @property
    def retryable(self) -> bool:
        return self.status is None or self.status >= 500 or self.status == 429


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
        raise FireworksError(_friendly(e.code, url, detail), e.code) from e
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise FireworksError(f"could not reach {url}: {e}") from e


NEXUS_HINT = ("Your Fireworks key isn't on Nexus yet, so Nexus Auto (model \"auto\") is refused. "
              "Create a key on nexus.fireworks.ai (Settings > API Keys > Create API key), "
              "then press Key at the top right and paste it.")


def _friendly(code: int, url: str, detail: str) -> str:
    """Turn the errors people actually hit into one plain sentence; keep the raw text otherwise."""
    low = detail.lower()
    if code == 403 and "nexus" in low:
        return NEXUS_HINT
    if code == 401:
        return ("Fireworks rejected the API key. Press Key at the top right and paste a key from "
                "nexus.fireworks.ai (Settings > API Keys).")
    return f"HTTP {code} from {url}: {detail}"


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
    model: str = ""


def transcribe(path: str, *, language: str | None = None, model: str | None = None,
               prompt: str = "") -> Transcript:
    """Whisper on Fireworks. If the turbo endpoint is down (5xx, 429 or no connection), fall back to
    the standard whisper-v3 endpoint, and keep using it first for a few minutes."""
    global _audio_down_until
    t0 = time.monotonic()
    errors = []
    for base, mdl in _audio_targets(model):
        fields = {"model": mdl, "response_format": "verbose_json"}
        if language:  # leave it out to let Whisper detect any language
            fields["language"] = language
        if prompt:
            fields["prompt"] = prompt
        body, ctype = _multipart(fields, "file", path)
        try:
            data = _post(f"{base}/audio/transcriptions", body, ctype, timeout=600)
        except FireworksError as e:
            if not e.retryable:
                raise
            errors.append(str(e))
            if base == TURBO_AUDIO[0]:
                _audio_down_until = time.monotonic() + 300
            continue
        if base == TURBO_AUDIO[0]:
            _audio_down_until = 0.0
        return Transcript(
            text=(data.get("text") or "").strip(),
            language=data.get("language", language or ""),
            duration=float(data.get("duration") or 0),
            seconds=time.monotonic() - t0,
            segments=data.get("segments") or [],
            model=mdl,
        )
    raise FireworksError("speech-to-text failed on every Fireworks endpoint: " + " | ".join(errors),
                         None)

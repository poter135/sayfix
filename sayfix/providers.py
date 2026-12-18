"""The two sides of a race: Fireworks Nexus, and a comparison model the user picks at run time.

Both expose the same `chat(messages, json_mode, temperature, max_tokens) -> fireworks.ChatResult`, so the
router and the edit engine run unchanged on either side. Nothing here names a comparison model: the user
sets COMPARE_MODEL (and their own key) when they run it.

Comparison side, from the environment:
  COMPARE_MODEL      model id to compare against (required)
  COMPARE_API        "anthropic" (default) or "openai" (any OpenAI-compatible chat endpoint)
  COMPARE_API_KEY    key for that API (falls back to ANTHROPIC_API_KEY / OPENAI_API_KEY)
  COMPARE_BASE_URL   override the endpoint (default https://api.anthropic.com or https://api.openai.com/v1)
  COMPARE_LABEL      name shown on screen (default: the model id)
Prices, optional, in US dollars per million tokens, used only to show cost:
  FIREWORKS_PRICE_IN / FIREWORKS_PRICE_OUT, COMPARE_PRICE_IN / COMPARE_PRICE_OUT
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from . import fireworks
from .fireworks import ChatResult


class ProviderError(RuntimeError):
    pass


def _price(name: str) -> float | None:
    v = os.environ.get(name, "").strip()
    try:
        return float(v) if v else None
    except ValueError:
        return None


@dataclass
class Provider:
    key: str                     # "fw" or "cmp"
    label: str                   # shown on screen
    chat: Callable[..., ChatResult]
    price_in: float | None = None
    price_out: float | None = None

    def cost(self, tokens_in: int, tokens_out: int) -> float | None:
        if self.price_in is None or self.price_out is None:
            return None
        return (tokens_in * self.price_in + tokens_out * self.price_out) / 1_000_000


def _post(url: str, payload: dict, headers: dict, timeout: int = 180) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "sayfix/0.1", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(f"HTTP {e.code} from {url}: {e.read().decode('utf-8', 'replace')[:400]}") from e


def fireworks_provider() -> Provider:
    return Provider("fw", os.environ.get("FIREWORKS_LABEL", "Fireworks Nexus"),
                    lambda messages, **kw: fireworks.chat(messages, **kw),
                    _price("FIREWORKS_PRICE_IN"), _price("FIREWORKS_PRICE_OUT"))


def _anthropic_chat(model: str, key: str, base: str) -> Callable[..., ChatResult]:
    def chat(messages, *, json_mode=False, temperature=0.2, max_tokens=2000, **_):
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        if json_mode:
            system += "\n\nReply with the JSON object only."
        payload = {"model": model, "max_tokens": max_tokens, "temperature": temperature, "system": system,
                   "messages": [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]}
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        t0 = time.monotonic()
        try:
            data = _post(f"{base}/v1/messages", payload, headers)
        except ProviderError as e:
            if "temperature" not in str(e):
                raise
            payload.pop("temperature")  # some models only take their default temperature
            data = _post(f"{base}/v1/messages", payload, headers)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return ChatResult(text=text, served_model=data.get("model", model),
                          prompt_tokens=int(usage.get("input_tokens", 0)),
                          completion_tokens=int(usage.get("output_tokens", 0)),
                          seconds=time.monotonic() - t0, raw=data)
    return chat


def _openai_chat(model: str, key: str, base: str) -> Callable[..., ChatResult]:
    def chat(messages, *, json_mode=False, temperature=0.2, max_tokens=2000, **_):
        payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        t0 = time.monotonic()
        data = _post(f"{base}/chat/completions", payload, {"Authorization": f"Bearer {key}"})
        usage = data.get("usage") or {}
        return ChatResult(text=data["choices"][0]["message"]["content"] or "", served_model=data.get("model", model),
                          prompt_tokens=int(usage.get("prompt_tokens", 0)),
                          completion_tokens=int(usage.get("completion_tokens", 0)),
                          seconds=time.monotonic() - t0, raw=data)
    return chat


def compare_provider() -> Provider:
    model = os.environ.get("COMPARE_MODEL", "").strip()
    if not model:
        raise ProviderError("COMPARE_MODEL is not set: put the id of the model to compare against in it")
    api = os.environ.get("COMPARE_API", "anthropic").strip().lower()
    if api == "openai":
        key = os.environ.get("COMPARE_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        chat = _openai_chat(model, key, os.environ.get("COMPARE_BASE_URL", "https://api.openai.com/v1").rstrip("/"))
    else:
        key = os.environ.get("COMPARE_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or ""
        chat = _anthropic_chat(model, key, os.environ.get("COMPARE_BASE_URL", "https://api.anthropic.com").rstrip("/"))
    if not key:
        raise ProviderError("no key for the comparison model: set COMPARE_API_KEY")
    return Provider("cmp", os.environ.get("COMPARE_LABEL", model), chat,
                    _price("COMPARE_PRICE_IN"), _price("COMPARE_PRICE_OUT"))

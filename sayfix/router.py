"""Voice router: decide in one fast call which running fix session an utterance is for.

The developer talks to 3-4 coding agents at once. Each utterance is routed to one of them,
or opens a new one. Speed is the point: the routing call must finish well under a second
so it feels like one conversation, not four windows.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass

from . import fireworks

ROUTER_MODEL = os.environ.get("SAYFIX_ROUTER_MODEL", fireworks.DEFAULT_MODEL)

SYSTEM = """You route a developer's spoken sentence to one of their running bug-fix sessions.
Each session is one bug being fixed by a coding agent. The developer talks casually in Mandarin
and never says session ids. Decide which session they mean from the content.

Actions:
- "followup": more information, a correction or a new instruction for an existing session.
- "ship": the developer approves an existing session's fix and wants it submitted ("可以送出", "這個好了開 PR").
- "drop": the developer wants an existing session stopped or discarded.
- "status": the developer asks how a session (or all) is going. Use target "all" if no session is meant.
- "new": a bug that no running session covers.

Return one JSON object: {"action": ..., "target": <session id, "all", or null for new>,
"instruction": <what to tell that agent, rewritten clearly in Traditional Chinese, keep code names>,
"title": <short bug title, only for new, else "">, "confidence": <0..1>}"""

ACTIONS = {"followup", "ship", "drop", "status", "new"}


@dataclass
class Route:
    action: str
    target: str | None
    instruction: str
    title: str
    confidence: float
    latency_ms: int
    served_model: str
    tokens: int


def _board(sessions: list[dict]) -> str:
    if not sessions:
        return "(no running sessions)"
    lines = []
    for s in sessions:
        lines.append(f"- id {s['id']} | {s.get('title','')} | state: {s.get('state','')} | "
                     f"latest: {(s.get('latest') or '')[:160]}")
    return "\n".join(lines)


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def route(utterance: str, sessions: list[dict]) -> Route:
    ids = {s["id"] for s in sessions}
    t0 = time.monotonic()
    res = fireworks.chat(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": f"Running sessions:\n{_board(sessions)}\n\nDeveloper said:\n{utterance}"}],
        model=ROUTER_MODEL, json_mode=True, temperature=0, max_tokens=300,
    )
    ms = int((time.monotonic() - t0) * 1000)
    try:
        d = _parse(res.text)
    except (ValueError, json.JSONDecodeError):
        d = {}
    action = d.get("action") if d.get("action") in ACTIONS else "new"
    target = d.get("target")
    target = str(target) if target is not None else None
    if action in {"followup", "ship", "drop"} and target not in ids:
        # The model named a session that doesn't exist: treat it as a new bug rather than guess.
        action, target = "new", None
    if action == "status" and target not in ids:
        target = "all"
    if action == "new":
        target = None
    return Route(
        action=action, target=target,
        instruction=(d.get("instruction") or utterance).strip(),
        title=(d.get("title") or "").strip()[:70],
        confidence=float(d.get("confidence") or 0),
        latency_ms=ms, served_model=res.served_model,
        tokens=res.prompt_tokens + res.completion_tokens,
    )

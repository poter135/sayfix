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
Each session is one bug being fixed by a coding agent. The developer talks casually, in any language,
and never says session ids. Decide which session they mean from the content.

Actions:
- "followup": more information, a correction or a new instruction for an existing session.
- "ship": the developer approves an existing session's fix and wants it submitted ("可以送出", "這個好了開 PR").
- "drop": the developer wants an existing session stopped or discarded.
- "status": the developer asks how a session (or all) is going. Use target "all" if no session is meant.
- "new": a bug that no running session covers.

Return one JSON object: {"action": ..., "target": <session id, "all", or null for new>,
"instruction": <what to tell that agent, rewritten clearly in English, keep code names>,
"title": <short bug title, only for new, else "">, "confidence": <0..1>}"""

ACTIONS = {"followup", "ship", "drop", "status", "new"}

STUDIO_SYSTEM = """You route a developer's spoken sentence to one of the small web projects shown on their screen.
The screen is a grid of live previews. Each project has an id, a position (top-left 左上, top-right 右上,
bottom-left 左下, bottom-right 右下) and a description. The developer talks casually, in any language, and refers
to a project by position, by what it shows, or by what they want changed. Pick the one they mean.

A sentence can be about several projects at once ("make everything dark", "全部換成深色"): list every project it means.

Actions:
- "followup": a change to make in those projects (also the default when they just describe a change).
- "undo": they want the last change in those projects reverted ("undo that", "退回去").
- "status": they ask how things are going.

Return one JSON object: {"action": ..., "targets": [<project ids>],
"instruction": <the change, rewritten clearly in English, keep any colors, numbers and words they said>,
"title": "", "confidence": <0..1>}"""

STUDIO_ACTIONS = {"followup", "undo", "status"}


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
    targets: list = None  # studio: every tile the sentence means
    tokens_in: int = 0
    tokens_out: int = 0


def _board(sessions: list[dict]) -> str:
    if not sessions:
        return "(no running sessions)"
    lines = []
    for s in sessions:
        pos = f" | position: {s['position']}" if s.get("position") else ""
        lines.append(f"- id {s['id']}{pos} | {s.get('title','')} | state: {s.get('state','')} | "
                     f"latest: {(s.get('latest') or '')[:160]}")
    return "\n".join(lines)


def _parse(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


def route(utterance: str, sessions: list[dict], *, studio: bool = False, chat=None) -> Route:
    """Route one sentence. `chat` lets the race run the same router on another model."""
    ids = {s["id"] for s in sessions}
    system, actions = (STUDIO_SYSTEM, STUDIO_ACTIONS) if studio else (SYSTEM, ACTIONS)
    chat = chat or fireworks.chat
    t0 = time.monotonic()
    res = chat(
        [{"role": "system", "content": system},
         {"role": "user", "content": f"Running sessions:\n{_board(sessions)}\n\nDeveloper said:\n{utterance}"}],
        model=ROUTER_MODEL, json_mode=True, temperature=0, max_tokens=300,
    )
    ms = int((time.monotonic() - t0) * 1000)
    try:
        d = _parse(res.text)
    except (ValueError, json.JSONDecodeError):
        d = {}
    target = d.get("target")
    target = str(target) if target is not None else None
    if studio:
        action = d.get("action") if d.get("action") in actions else "followup"
        raw = d.get("targets")
        if not isinstance(raw, list):
            raw = [target] if target is not None else []
        if any(str(x) == "all" for x in raw):
            raw = [s["id"] for s in sessions]
        targets = [str(x) for x in raw if str(x) in ids]
        targets = list(dict.fromkeys(targets))
        if action != "status" and not targets:
            action = "status"  # couldn't tell which tile: show the board instead of guessing
        if action == "status":
            targets = []
        return Route(action=action, target=targets[0] if targets else "all",
                     instruction=(d.get("instruction") or utterance).strip(),
                     title="", confidence=float(d.get("confidence") or 0), latency_ms=ms,
                     served_model=res.served_model, tokens=res.prompt_tokens + res.completion_tokens,
                     targets=targets, tokens_in=res.prompt_tokens, tokens_out=res.completion_tokens)
    action = d.get("action") if d.get("action") in actions else "new"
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

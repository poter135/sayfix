"""Turn a spoken bug report (transcript) into a structured GitHub issue."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import fireworks

SYSTEM = """You turn a developer's spoken bug report into a precise GitHub issue.
The speaker may talk in any language (often Mandarin Chinese), casually, with filler words and self-corrections.
Rules:
- Only state what the speaker said or what follows directly from it. Never invent steps, versions or error messages.
- If something needed to reproduce is missing, list it under "missing_info" instead of guessing.
- Write every field in English, except code identifiers and file paths.
- "suspected_files": pick at most 5 paths ONLY from the provided repository file list that most likely contain the bug. Empty list if unsure.
- "severity": one of "blocker", "major", "minor", "cosmetic".
Return one JSON object with exactly these keys:
title (<= 70 chars), summary, steps (array of strings), expected, actual, environment,
severity, suspected_files (array), missing_info (array), fix_hint (one sentence a coding agent can act on)."""

KEYS = ["title", "summary", "steps", "expected", "actual", "environment", "severity",
        "suspected_files", "missing_info", "fix_hint"]


@dataclass
class BugReport:
    title: str
    summary: str
    steps: list[str]
    expected: str
    actual: str
    environment: str
    severity: str
    suspected_files: list[str]
    missing_info: list[str]
    fix_hint: str
    meta: dict = field(default_factory=dict)


def _extract_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end != -1:
            text = text[start : end + 1]
    return json.loads(text)


def _as_list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [v] if v.strip() else []
    return [str(x) for x in v if str(x).strip()]


def parse(obj: dict, repo_files: list[str] | None = None) -> BugReport:
    files = _as_list(obj.get("suspected_files"))
    if repo_files is not None:
        allowed = set(repo_files)
        files = [f for f in files if f in allowed]  # drop hallucinated paths
    sev = str(obj.get("severity", "major")).lower()
    if sev not in {"blocker", "major", "minor", "cosmetic"}:
        sev = "major"
    return BugReport(
        title=str(obj.get("title", "")).strip()[:70] or "Bug reported by voice",
        summary=str(obj.get("summary", "")).strip(),
        steps=_as_list(obj.get("steps")),
        expected=str(obj.get("expected", "")).strip(),
        actual=str(obj.get("actual", "")).strip(),
        environment=str(obj.get("environment", "")).strip(),
        severity=sev,
        suspected_files=files[:5],
        missing_info=_as_list(obj.get("missing_info")),
        fix_hint=str(obj.get("fix_hint", "")).strip(),
    )


def structure(transcript: str, repo_files: list[str] | None = None, *, max_files: int = 400,
              retries: int = 1) -> BugReport:
    listing = "\n".join((repo_files or [])[:max_files]) or "(no file list provided)"
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Repository files:\n{listing}\n\nSpoken bug report transcript:\n{transcript}"},
    ]
    last_err: Exception | None = None
    for _ in range(retries + 1):
        res = fireworks.chat(messages, json_mode=True)
        try:
            report = parse(_extract_json(res.text), repo_files)
        except (ValueError, json.JSONDecodeError) as e:
            last_err = e
            messages.append({"role": "assistant", "content": res.text})
            messages.append({"role": "user", "content": "That was not valid JSON. Return only the JSON object."})
            continue
        report.meta = {
            "served_model": res.served_model,
            "prompt_tokens": res.prompt_tokens,
            "completion_tokens": res.completion_tokens,
            "seconds": round(res.seconds, 2),
        }
        return report
    raise fireworks.FireworksError(f"could not get valid JSON: {last_err}")


SEV_LABEL = {"blocker": "🔴 blocker", "major": "🟠 major", "minor": "🟡 minor", "cosmetic": "⚪ cosmetic"}


def to_markdown(r: BugReport, transcript: str, audio_ref: str = "") -> str:
    lines = [f"**Severity:** {SEV_LABEL.get(r.severity, r.severity)}", "", r.summary, ""]
    if r.steps:
        lines += ["### Steps to reproduce"] + [f"{i}. {s}" for i, s in enumerate(r.steps, 1)] + [""]
    lines += ["### Expected", r.expected or "(not stated)", "", "### Actual", r.actual or "(not stated)", ""]
    if r.environment:
        lines += ["### Environment", r.environment, ""]
    if r.suspected_files:
        lines += ["### Possibly related files"] + [f"- `{f}`" for f in r.suspected_files] + [""]
    if r.missing_info:
        lines += ["### Still missing"] + [f"- [ ] {m}" for m in r.missing_info] + [""]
    if r.fix_hint:
        lines += ["### Fix direction for the agent", r.fix_hint, ""]
    lines += ["<details><summary>Original voice transcript</summary>", "", transcript.strip(), "", "</details>"]
    if audio_ref:
        lines += ["", f"Voice recording: {audio_ref}"]
    m = r.meta
    if m:
        lines += ["", f"<sub>sayfix · Nexus Auto → {m.get('served_model')} · "
                      f"{m.get('prompt_tokens', 0)}+{m.get('completion_tokens', 0)} tokens · {m.get('seconds')}s</sub>"]
    return "\n".join(lines)

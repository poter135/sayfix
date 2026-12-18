"""Parallel fix sessions: one git worktree + one resumable Claude Code session per bug.

Each session runs Claude Code headless on Fireworks Nexus Auto. A follow-up resumes the same
Claude Code session, so the agent keeps its context while the developer talks to others.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field

from . import metrics

AGENT_PROMPT = """You are fixing one bug in this repository (a git worktree just for this bug).
Bug: {title}
Developer said: {instruction}

- Find the root cause and make the smallest fix. Add one test that would have caught it.
- Run the tests{test_hint}.
- Do not commit, push, or touch CI config.
- Answer in English, in at most 3 short sentences: root cause, change, test result.
- If you need information from the developer, ask one short question and change nothing."""

FOLLOWUP_PROMPT = """The developer said, about this same bug: {instruction}
Act on it. Same rules as before. Answer in at most 3 short English sentences."""


def claude_cmd() -> list[str]:
    return shlex.split(os.environ.get("SAYFIX_CLAUDE", "claude"))


def agent_env() -> dict:
    env = dict(os.environ)
    if os.environ.get("FIREWORKS_API_KEY") and not os.environ.get("SAYFIX_KEEP_ANTHROPIC_ENV"):
        env.update(ANTHROPIC_BASE_URL=os.environ.get("SAYFIX_ANTHROPIC_BASE", "https://api.fireworks.ai/inference"),
                   ANTHROPIC_AUTH_TOKEN=os.environ["FIREWORKS_API_KEY"],
                   ANTHROPIC_MODEL=os.environ.get("SAYFIX_AGENT_MODEL", "auto"),
                   ENABLE_TOOL_SEARCH="true")
        env.pop("ANTHROPIC_API_KEY", None)
    return env


@dataclass
class Session:
    id: str
    title: str
    worktree: str
    branch: str
    state: str = "starting"        # starting | working | ready | needs_you | shipped | dropped | error
    latest: str = ""
    claude_session: str | None = None
    turns: int = 0
    tests_passed: bool | None = None
    pr_url: str = ""
    queue: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)

    def board(self) -> dict:
        return {"id": self.id, "title": self.title, "state": self.state, "latest": self.latest}


class Manager:
    """Owns the sessions. Thread-safe: agent runs happen on worker threads."""

    LETTERS = "ABCDEFGH"

    def __init__(self, repo: str, *, test_cmd: str = "", on_change=None, max_sessions: int = 4):
        self.repo = os.path.abspath(repo)
        self.test_cmd = test_cmd
        self.on_change = on_change or (lambda s: None)
        self.max_sessions = max_sessions
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    # -- board -------------------------------------------------------------
    def active(self) -> list[Session]:
        return [s for s in self.sessions.values() if s.state not in {"shipped", "dropped"}]

    def board(self) -> list[dict]:
        return [s.board() for s in self.active()]

    def _git(self, *args, cwd=None) -> str:
        return subprocess.run(["git", "-C", cwd or self.repo, *args], capture_output=True, text=True,
                              check=True).stdout.strip()

    # -- lifecycle ---------------------------------------------------------
    def new(self, title: str, instruction: str) -> Session:
        with self.lock:
            if len(self.active()) >= self.max_sessions:
                raise RuntimeError(f"already {self.max_sessions} sessions running; ship or drop one first")
            sid = next(c for c in self.LETTERS if c not in self.sessions)
            stamp = time.strftime("%H%M%S")
            branch = f"sayfix/{sid.lower()}-{stamp}"
            wt = os.path.join(self.repo, ".sayfix", "worktrees", f"{sid}-{stamp}")
            self._git("worktree", "add", "-q", "-b", branch, wt, "HEAD")
            s = Session(id=sid, title=title or instruction[:40], worktree=wt, branch=branch)
            self.sessions[sid] = s
        self._run(s, AGENT_PROMPT.format(title=s.title, instruction=instruction,
                                         test_hint=f" with `{self.test_cmd}`" if self.test_cmd else ""))
        return s

    def followup(self, sid: str, instruction: str) -> Session:
        s = self.sessions[sid]
        with self.lock:
            if s.state in {"working", "starting"}:
                s.queue.append(instruction)  # delivered when the current turn ends
                self.on_change(s)
                return s
        self._run(s, FOLLOWUP_PROMPT.format(instruction=instruction))
        return s

    def drop(self, sid: str) -> Session:
        s = self.sessions[sid]
        s.state = "dropped"
        self.on_change(s)
        return s

    def ship(self, sid: str, repo_slug: str | None = None) -> Session:
        """Commit the session's change, push its branch and open a draft PR (in the user's own fork)."""
        s = self.sessions[sid]
        if not self._git("status", "--porcelain", cwd=s.worktree):
            s.latest = "Nothing to submit"
            self.on_change(s)
            return s
        self._git("add", "-A", cwd=s.worktree)
        self._git("commit", "-q", "-m", f"fix: {s.title}\n\nOpened by sayfix (Claude Code on Fireworks Nexus Auto).",
                  cwd=s.worktree)
        self._git("push", "-q", "-u", os.environ.get("SAYFIX_REMOTE", "origin"), s.branch, cwd=s.worktree)
        cmd = ["gh", "pr", "create", "--draft", "--head", s.branch, "--title", s.title,
               "--body", f"{s.latest}\n\n<sub>sayfix · tests passed: {s.tests_passed}</sub>"]
        if repo_slug:
            cmd += ["--repo", repo_slug]
        out = subprocess.run(cmd, cwd=s.worktree, capture_output=True, text=True)
        s.pr_url = out.stdout.strip().splitlines()[-1] if out.returncode == 0 and out.stdout.strip() else ""
        s.state = "shipped" if s.pr_url else "error"
        if not s.pr_url:
            s.latest = f"Opening the PR failed: {out.stderr.strip()[:200]}"
        metrics.record("ship", session=s.id, title=s.title, pr=s.pr_url, tests_passed=s.tests_passed,
                       turns=s.turns, seconds=round(time.monotonic() - s.started, 1))
        self.on_change(s)
        return s

    # -- agent turns -------------------------------------------------------
    def _run(self, s: Session, prompt: str) -> None:
        s.state = "working"
        self.on_change(s)
        threading.Thread(target=self._turn, args=(s, prompt), daemon=True).start()

    def _turn(self, s: Session, prompt: str) -> None:
        cmd = claude_cmd() + ["-p", prompt, "--output-format", "json", "--max-turns", "30",
                              "--permission-mode", "acceptEdits",
                              "--allowedTools", "Read,Edit,Write,Glob,Grep,Bash",
                              "--disallowedTools", "Bash(git push:*),Bash(git commit:*),Bash(curl:*),Bash(wget:*)"]
        if os.environ.get("SAYFIX_AGENT_MODEL", "auto"):
            cmd += ["--model", os.environ.get("SAYFIX_AGENT_MODEL", "auto")]
        if s.claude_session:
            cmd += ["--resume", s.claude_session]
        t0 = time.monotonic()
        try:
            out = subprocess.run(cmd, cwd=s.worktree, env=agent_env(), capture_output=True, text=True,
                                 timeout=int(os.environ.get("SAYFIX_TURN_TIMEOUT", "900")))
            raw = out.stdout.strip().splitlines()
            data = json.loads(raw[-1]) if raw else {}
            s.claude_session = data.get("session_id") or s.claude_session
            s.latest = (data.get("result") or out.stderr.strip()[-300:] or "(no reply from the agent)").strip()
            s.turns += 1
            failed = out.returncode != 0 or data.get("is_error")
        except Exception as e:  # noqa: BLE001 - surface any failure on the board
            s.latest, failed, data = f"Agent failed: {e}", True, {}
        if not failed and self.test_cmd:
            t = subprocess.run(self.test_cmd, shell=True, cwd=s.worktree, capture_output=True, text=True)
            s.tests_passed = t.returncode == 0
        metrics.record("turn", session=s.id, seconds=round(time.monotonic() - t0, 1), ok=not failed,
                       tests_passed=s.tests_passed, models=sorted((data.get("modelUsage") or {}).keys()))
        with self.lock:
            nxt = s.queue.pop(0) if s.queue else None
            if s.state == "dropped":
                nxt = None
            elif failed:
                s.state = "error"
            elif nxt is None:
                s.state = "needs_you" if s.latest.rstrip().endswith(("?", "？")) else "ready"
        self.on_change(s)
        if nxt:
            self._run(s, FOLLOWUP_PROMPT.format(instruction=nxt))

"""`sayfix hub`: talk to several fix sessions at once without switching windows.

Press Enter to start talking, Enter again to stop. Each sentence is transcribed (Whisper on
Fireworks), routed to the right session (Nexus Auto, one fast call) and handed to that agent.
The board shows every session and how long routing took.
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import tempfile
import threading
import time

from . import fireworks, metrics, router
from .sessions import Manager

STATE_ZH = {"starting": "啟動中", "working": "修改中", "ready": "可以送出", "needs_you": "在問你",
            "shipped": "已開 PR", "dropped": "已放棄", "error": "出錯"}


def record_until_enter(path: str) -> None:
    sysname = platform.system()
    if sysname == "Darwin":
        src = ["-f", "avfoundation", "-i", os.environ.get("SAYFIX_MIC", ":0")]
    elif sysname == "Windows":
        src = ["-f", "dshow", "-i", os.environ.get("SAYFIX_MIC", "audio=default")]
    else:
        src = ["-f", os.environ.get("SAYFIX_MIC_FORMAT", "pulse"), "-i", os.environ.get("SAYFIX_MIC", "default")]
    p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", *src, "-ac", "1", "-ar", "16000", path],
                         stdin=subprocess.PIPE)
    input()
    p.communicate(b"q", timeout=10)


class Hub:
    def __init__(self, repo: str, *, test_cmd: str = "", pr_repo: str | None = None, out=sys.stdout):
        self.out = out
        self.pr_repo = pr_repo
        self.print_lock = threading.Lock()
        self.mgr = Manager(repo, test_cmd=test_cmd, on_change=self._changed)

    def say(self, line: str) -> None:
        with self.print_lock:
            print(line, file=self.out, flush=True)

    def _changed(self, s) -> None:
        if s.state in {"ready", "needs_you", "error", "shipped"}:
            extra = f" {s.pr_url}" if s.pr_url else ""
            tests = "" if s.tests_passed is None else (" ✓測試通過" if s.tests_passed else " ✗測試失敗")
            self.say(f"  [{s.id}] {STATE_ZH[s.state]}{tests}{extra}：{s.latest[:300]}")

    def board(self) -> str:
        rows = [f"  [{s['id']}] {STATE_ZH.get(s['state'], s['state'])} · {s['title']}" for s in self.mgr.board()]
        return "\n".join(rows) or "  （目前沒有進行中的修正）"

    def handle(self, text: str, *, heard_ms: int | None = None) -> router.Route:
        r = router.route(text, self.mgr.board())
        timing = f"聽寫 {heard_ms} ms · " if heard_ms is not None else ""
        self.say(f"→ {timing}分派 {r.latency_ms} ms（{r.served_model}）：{r.action} "
                 f"{r.target or ''} {r.title}".rstrip())
        metrics.record("route", action=r.action, target=r.target, ms=r.latency_ms, heard_ms=heard_ms,
                       model=r.served_model, tokens=r.tokens, confidence=r.confidence, text=text)
        try:
            if r.action == "new":
                s = self.mgr.new(r.title, r.instruction)
                self.say(f"  [{s.id}] 新開：{s.title}")
            elif r.action == "followup":
                self.mgr.followup(r.target, r.instruction)
                self.say(f"  [{r.target}] 已轉告：{r.instruction}")
            elif r.action == "ship":
                self.mgr.ship(r.target, self.pr_repo)
            elif r.action == "drop":
                self.mgr.drop(r.target)
                self.say(f"  [{r.target}] 已放棄")
            else:
                self.say(self.board())
        except Exception as e:  # noqa: BLE001
            self.say(f"  ⚠ {e}")
        return r

    def loop(self, text_mode: bool = False) -> None:
        self.say("sayfix hub：按 Enter 開始說話，再按 Enter 結束。輸入 q 離開。" if not text_mode
                 else "sayfix hub（打字模式）：每行一句話，q 離開。")
        work = tempfile.mkdtemp(prefix="sayfix-hub-")
        n = 0
        while True:
            try:
                line = input()
            except EOFError:
                break
            if line.strip().lower() == "q":
                break
            if text_mode:
                if line.strip():
                    self.handle(line.strip())
                continue
            n += 1
            path = os.path.join(work, f"u{n}.wav")
            self.say("🎙 錄音中…（Enter 結束）")
            record_until_enter(path)
            t0 = time.monotonic()
            tr = fireworks.transcribe(path, prompt="開發者在口述 bug 或給 coding agent 的指示。")
            heard = int((time.monotonic() - t0) * 1000)
            self.say(f"「{tr.text}」")
            if tr.text:
                self.handle(tr.text, heard_ms=heard)
        self.say(self.board())

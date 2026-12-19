"""Command line entry points (used locally and by the GitHub Actions workflows)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

from . import fireworks, media, metrics, structure

TRIAGED_LABEL = "sayfix:triaged"
FIX_LABEL = "agent-fix"
MARKER = "<!-- sayfix:triaged -->"


def repo_files(root: str = ".") -> list[str]:
    try:
        out = subprocess.run(["git", "-C", root, "ls-files"], capture_output=True, text=True, check=True).stdout
        return [l for l in out.splitlines() if l and not l.startswith(".sayfix/")]
    except Exception:
        return []


def report_from_media(path: str, root: str = ".") -> tuple[structure.BugReport, str, dict]:
    work = tempfile.mkdtemp(prefix="sayfix-")
    audio = media.to_speech_audio(path, work)
    tr = fireworks.transcribe(audio, prompt="A bug report for an app. 這是一段 App 的 bug 回報。")
    rep = structure.structure(tr.text, repo_files(root))
    stats = {"audio_seconds": tr.duration, "whisper_seconds": round(tr.seconds, 2), **rep.meta}
    return rep, tr.text, stats


def cmd_transcribe(a) -> int:
    audio = media.to_speech_audio(a.file)
    tr = fireworks.transcribe(audio, language=a.language)
    print(tr.text)
    return 0


def cmd_report(a) -> int:
    rep, text, stats = report_from_media(a.file, a.repo_dir)
    metrics.record("report", source=os.path.basename(a.file), **stats, severity=rep.severity)
    if a.json:
        print(json.dumps({"report": rep.__dict__, "transcript": text, "stats": stats}, ensure_ascii=False, indent=2))
    else:
        print(f"# {rep.title}\n")
        print(structure.to_markdown(rep, text))
    if a.create_issue:
        from . import github
        issue = github.create_issue(a.create_issue, rep.title, MARKER + "\n" + structure.to_markdown(rep, text),
                                    [TRIAGED_LABEL])
        print(issue.get("html_url", ""), file=sys.stderr)
    return 0


def cmd_triage(a) -> int:
    """Action: an issue with an attached voice/screen recording becomes a structured bug report."""
    from . import github
    repo, num = a.repo or os.environ["GITHUB_REPOSITORY"], a.issue
    issue = github.get_issue(repo, num)
    body = issue.get("body") or ""
    if MARKER in body:
        print("already triaged")
        return 0
    urls = media.find_media_urls(body)
    if not urls:
        print("no audio/video attachment found")
        return 0
    work = tempfile.mkdtemp(prefix="sayfix-")
    src = media.download(urls[0], work, os.environ.get("GITHUB_TOKEN"))
    rep, text, stats = report_from_media(src)
    new_body = "\n".join([MARKER, structure.to_markdown(rep, text, audio_ref=urls[0]),
                          "", "---", "<details><summary>Original issue text</summary>", "", body, "", "</details>"])
    title = issue.get("title") or ""
    new_title = rep.title if (not title.strip() or len(title) < 8 or title.lower().startswith("voice")) else title
    github.update_issue(repo, num, title=new_title, body=new_body)
    github.add_labels(repo, num, [TRIAGED_LABEL, f"severity:{rep.severity}"])
    metrics.record("triage", issue=num, **stats, severity=rep.severity, files=len(rep.suspected_files))
    print(json.dumps(stats))
    return 0


FIX_PROMPT = """You are fixing one bug in this repository. The bug report below came from a spoken report.

# Bug report (issue #{num}): {title}
{body}

Instructions:
- Find the root cause. Start from the suspected files if listed, but verify.
- Make the smallest change that fixes the bug. Do not refactor unrelated code.
- If tests exist, run them{test_hint}. Add or update one test that would have caught this bug when practical.
- Do not touch CI config, secrets, or .github/.
- Do not create commits or branches; the workflow commits your changes.
- Finish with a short summary in English: root cause, what you changed, how you verified it.
- If the report lacks information to fix it safely, change nothing and explain what is missing.
"""


def cmd_fix_prompt(a) -> int:
    from . import github
    repo = a.repo or os.environ["GITHUB_REPOSITORY"]
    issue = github.get_issue(repo, a.issue)
    body = (issue.get("body") or "").split("<details><summary>Original issue text</summary>")[0]
    test_cmd = os.environ.get("SAYFIX_TEST_CMD", "").strip()
    print(FIX_PROMPT.format(num=a.issue, title=issue.get("title", ""), body=body.replace(MARKER, "").strip(),
                            test_hint=f" with `{test_cmd}`" if test_cmd else ""))
    return 0


def parse_agent_output(path: str) -> dict:
    """Summarise Claude Code's `--output-format json` result."""
    with open(path, encoding="utf-8") as fh:
        raw = fh.read().strip()
    data = json.loads(raw.splitlines()[-1]) if raw else {}
    usage = data.get("usage") or {}
    models = data.get("modelUsage") or {}
    return {
        "ok": not data.get("is_error", False),
        "turns": data.get("num_turns"),
        "duration_s": round((data.get("duration_ms") or 0) / 1000, 1),
        "input_tokens": usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "served_models": sorted(models.keys()),
        "summary": (data.get("result") or "")[:4000],
    }


def cmd_agent_report(a) -> int:
    info = parse_agent_output(a.file)
    row = metrics.record("fix", issue=a.issue, tests_passed=a.tests_passed, pr=a.pr or "",
                         **{k: v for k, v in info.items() if k != "summary"})
    if a.markdown:
        print(info["summary"])
        print()
        print(f"<sub>sayfix · Claude Code on Nexus Auto · models: {', '.join(info['served_models']) or 'n/a'} · "
              f"{info['input_tokens']} in / {info['output_tokens']} out tokens · {info['turns']} turns · "
              f"{info['duration_s']}s · tests: {a.tests_passed}</sub>")
    else:
        print(json.dumps(row, ensure_ascii=False))
    return 0


def cmd_hub(a) -> int:
    from .hub import Hub
    Hub(a.repo_dir, test_cmd=a.test_cmd or os.environ.get("SAYFIX_TEST_CMD", ""), pr_repo=a.pr_repo).loop(a.text)
    return 0


def _ask_env(name: str, question: str, secret: bool) -> None:
    """Ask in the terminal for a value that isn't set. Keys are read with getpass and never printed or saved."""
    if os.environ.get(name, "").strip() or not sys.stdin.isatty():
        return
    import getpass
    from . import dotenv
    val = (getpass.getpass if secret else input)(question).strip()
    if val:
        os.environ[name] = val
        dotenv.save(name, val)
        print("  Saved to .env (readable only by you, never committed)")


def cmd_studio(a) -> int:
    if not os.environ.get("FIREWORKS_API_KEY", "").strip():
        print("No Fireworks key yet: the page will ask for it. It is saved to .env (readable only by you).")
    if a.race:
        _ask_env("COMPARE_MODEL", "Comparison model id (COMPARE_MODEL): ", False)
        if not (os.environ.get("COMPARE_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
                or os.environ.get("OPENAI_API_KEY")):
            _ask_env("COMPARE_API_KEY", "Comparison model API key: ", True)
    from .app import serve
    serve(a.config, a.port, a.workdir, a.mode, compare=a.race)
    return 0


def main(argv: list[str] | None = None) -> int:
    from . import dotenv
    dotenv.load()  # keys saved by an earlier run; real environment variables win
    p = argparse.ArgumentParser(prog="sayfix")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("transcribe"); s.add_argument("file"); s.add_argument("--language", default=None, help="leave out to detect any language")
    s.set_defaults(fn=cmd_transcribe)
    s = sub.add_parser("report", help="voice/screen recording -> structured bug report")
    s.add_argument("file"); s.add_argument("--repo-dir", default="."); s.add_argument("--json", action="store_true")
    s.add_argument("--create-issue", metavar="OWNER/REPO"); s.set_defaults(fn=cmd_report)
    s = sub.add_parser("triage"); s.add_argument("--issue", type=int, required=True); s.add_argument("--repo")
    s.set_defaults(fn=cmd_triage)
    s = sub.add_parser("fix-prompt"); s.add_argument("--issue", type=int, required=True); s.add_argument("--repo")
    s.set_defaults(fn=cmd_fix_prompt)
    s = sub.add_parser("agent-report"); s.add_argument("file"); s.add_argument("--issue", type=int, required=True)
    s.add_argument("--tests-passed", default="unknown"); s.add_argument("--pr"); s.add_argument("--markdown", action="store_true")
    s.set_defaults(fn=cmd_agent_report)
    s = sub.add_parser("hub", help="talk to several fix sessions at once")
    s.add_argument("--repo-dir", default="."); s.add_argument("--test-cmd"); s.add_argument("--pr-repo")
    s.add_argument("--text", action="store_true", help="type sentences instead of speaking")
    s.set_defaults(fn=cmd_hub)
    s = sub.add_parser("studio", help="voice-controlled grid of live mini projects")
    s.add_argument("--config", default="demo/studio.json"); s.add_argument("--port", type=int, default=8787)
    s.add_argument("--workdir"); s.add_argument("--mode", choices=["claude", "direct"])
    s.add_argument("--race", action="store_true",
                   help="open with Compare on: Fireworks Nexus vs the model in COMPARE_MODEL, side by side")
    s.set_defaults(fn=cmd_studio)
    a = p.parse_args(argv)
    return a.fn(a)

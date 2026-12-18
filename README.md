# sayfix

**Say the bug, get the PR.** Speak a bug report in Chinese; sayfix turns it into a structured GitHub issue, and a coding agent running on Fireworks Nexus Auto opens a draft PR that fixes it.

Built for the Fireworks Ultra-fast Buildathon (Startup track, Nexus Auto, open-weight models only).

## How it works

```
You record a voice/video note   ─►  attach it to a new GitHub issue
            │
            ▼
sayfix-triage (GitHub Action)
  1. ffmpeg pulls the audio out of the attachment
  2. Fireworks Whisper transcribes the Chinese speech
  3. Nexus Auto turns the transcript into a structured issue:
     title, steps to reproduce, expected vs actual, severity,
     files that are probably involved (only real paths from the repo)
  4. The issue body is rewritten; the original transcript stays in a fold
            │
            ▼
You add the label  agent-fix
            │
            ▼
sayfix-fix (GitHub Action)
  5. Claude Code runs headless, pointed at Nexus Auto
     (ANTHROPIC_BASE_URL = https://api.fireworks.ai/inference, model "auto")
  6. It makes the smallest fix, adds a test, runs the repo's tests
  7. A draft PR "Fixes #N" is opened; a human reviews and merges
```

Every model call is logged (stage, model that actually served it, tokens, seconds) to `.sayfix/metrics.jsonl`, so cost and speed can be compared with frontier models.

## Set up on a repo

1. Copy `templates/workflows/*.yml` into the target repo's `.github/workflows/`.
2. In the target repo: **Settings → Secrets and variables → Actions**
   - secret `FIREWORKS_API_KEY` (your Fireworks key; never commit it)
   - variable `SAYFIX_REPO` = `<owner>/sayfix` (where this package is installed from)
   - variable `SAYFIX_TEST_CMD` = the repo's test command, e.g. `pytest -q`
3. Allow Actions to create pull requests (Settings → Actions → General).

## Run locally

```sh
pip install -e .
export FIREWORKS_API_KEY=...            # your own key
python -m sayfix report bug.m4a --repo-dir path/to/repo        # print the structured issue
python -m sayfix report bug.m4a --create-issue owner/repo      # also file it
```

Tests (offline, fake Fireworks server; needs ffmpeg):

```sh
python -m unittest discover -s tests
```

## Pieces

| File | What it does |
| --- | --- |
| `sayfix/fireworks.py` | Standard-library client for Nexus Auto chat and Fireworks Whisper |
| `sayfix/media.py` | Finds attachment URLs in an issue, downloads, converts to 16 kHz mono audio |
| `sayfix/structure.py` | Prompt + JSON parsing for the structured issue; drops file paths that don't exist |
| `sayfix/cli.py` | `transcribe`, `report`, `triage`, `fix-prompt`, `agent-report` |
| `sayfix/metrics.py` | JSONL log of every stage |
| `templates/workflows/` | The two GitHub Actions |

No third-party Python dependencies.

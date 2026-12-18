# sayfix

**Talk to four projects at once.** Hold a key and say what you want changed: "左上那個圖表換成紫色", "名片的按鈕改成圓的", "剛剛那個退回去". sayfix hears you, decides in a fraction of a second which project you mean, and that project's coding agent makes the change. The preview reloads and flashes when it lands. You never switch windows.

Built for the Fireworks Ultra-fast Buildathon (Startup track, Fireworks Nexus Auto, open-weight models only).

## Why speed matters here

Voice-to-code and "AI fixes it in a PR" already exist. They are slow, so you hand off a task and go do something else. When every step takes a moment instead, the loop changes: you can keep three or four agents busy at the same time, just by talking, the way you'd direct people sitting next to you. sayfix shows every step's time on screen.

## How it works

```
 hold space, speak ──► Fireworks Whisper (speech → text)            聽寫  ~ms
                         │
                         ▼
                  Nexus Auto router: one short JSON call             分派  ~ms
                  "which tile does this sentence mean?"
                         │
          ┌──────────────┼──────────────┬──────────────┐
          ▼              ▼              ▼              ▼
      左上 chart     右上 profile    左下 weather    右下 todo
      coding agent   coding agent    coding agent    coding agent
      (Claude Code headless on Nexus Auto, one resumable session per tile)
          │
          ▼
   files change → git commit (so "退回去" can undo) → preview reloads and flashes
```

- Each tile is a tiny self-contained web page in its own folder and its own git history.
- Tiles work in parallel. A sentence for a busy tile waits its turn; the others keep going.
- "退回去" reverts that tile's last change.
- Every call is logged (stage, the model Nexus Auto actually served, tokens, milliseconds) to `.sayfix/metrics.jsonl`.

## Run it

```sh
pip install -e .
export FIREWORKS_API_KEY=...          # your own key
python -m sayfix studio               # open http://localhost:8787
```

Hold the button (or the space bar), speak, let go. You can also type.

Edit engines:

- `--mode claude` (default): Claude Code headless, pointed at Nexus Auto
  (`ANTHROPIC_BASE_URL=https://api.fireworks.ai/inference`, model `auto`). Needs the `claude` CLI.
- `--mode direct`: one Nexus Auto call returns the whole new file. Fastest, fine for tiny tiles.

The four demo projects are in `demo/projects/`; `demo/studio.json` lists them with their positions. Point `--config` at your own list to use other projects.

Tests (offline, a fake Fireworks server stands in; needs ffmpeg):

```sh
python -m unittest discover -s tests
```

## Pieces

| File | What it does |
| --- | --- |
| `sayfix/studio.py` | The studio server: tiles, edit engines, undo, live event stream |
| `sayfix/studio.html` | The screen: 2×2 live previews, chat, push-to-talk, timings |
| `sayfix/router.py` | One fast Nexus Auto call that picks the tile (or session) a sentence is for |
| `sayfix/fireworks.py` | Standard-library client for Nexus Auto chat and Fireworks Whisper |
| `sayfix/sessions.py`, `sayfix/hub.py` | The same idea in a terminal, for bug-fix sessions on one repo (`sayfix hub`) |
| `sayfix/structure.py`, `templates/workflows/` | Voice bug report → structured GitHub issue → fix PR, as GitHub Actions |
| `sayfix/metrics.py` | JSONL log of every stage |

No third-party Python dependencies.

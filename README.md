# sayfix

**Talk to four projects at once.** Hold a key and say what you want changed: "make the top-left chart purple", "round the button on the profile card", "undo that". Any language works (we demo in English and Mandarin). sayfix hears you, decides in a fraction of a second which project you mean, and that project's coding agent makes the change. The preview reloads and flashes when it lands. You never switch windows.

Built for the Fireworks Ultra-fast Buildathon (Startup track, Fireworks Nexus Auto, open-weight models only).

## Why speed matters here

Voice-to-code and "AI fixes it in a PR" already exist. They are slow, so you hand off a task and go do something else. When every step takes a moment instead, the loop changes: you can keep three or four agents busy at the same time, just by talking, the way you'd direct people sitting next to you. sayfix shows every step's time on screen.

## How it works

```
 hold space, speak ──► Fireworks Whisper (speech → text)            heard   ~ms
                         │
                         ▼
                  Nexus Auto router: one short JSON call             routed  ~ms
                  "which tile does this sentence mean?"
                         │
          ┌──────────────┼──────────────┬──────────────┐
          ▼              ▼              ▼              ▼
   top-left chart  top-right profile bottom-left weather bottom-right todo
      coding agent   coding agent    coding agent    coding agent
      (Claude Code headless on Nexus Auto, one resumable session per tile)
          │
          ▼
   files change → git commit (so "undo that" works) → preview reloads and flashes
```

- Each tile is a tiny self-contained web page in its own folder and its own git history.
- Tiles work in parallel. A sentence for a busy tile waits its turn; the others keep going.
- "Undo that" reverts that tile's last change.
- Every call is logged (stage, the model Nexus Auto actually served, tokens, milliseconds) to `.sayfix/metrics.jsonl`.

## Run it

```sh
git clone https://github.com/poter135/sayfix && cd sayfix
python3 -m sayfix studio              # then open http://localhost:8787 and paste your Fireworks key there
```

Hold the button (or the space bar), speak, let go. You can also type. Nothing to install beyond Python 3.10+;
voice needs ffmpeg.

The first time, the page asks for your Fireworks key (press **Key** at the top right to change it later). It is
saved to `.env` in this folder (readable only by you, listed in `.gitignore`, never committed), so the next run
doesn't ask again. Real environment variables win over `.env`. The server listens on 127.0.0.1 only and accepts
the key only from its own page.

The key must belong to a Fireworks **Nexus** account: on nexus.fireworks.ai open Settings > API Keys and press
Create API key. Nexus Auto (model `auto`) refuses keys from a plain Fireworks platform account, and sayfix says so
on screen.

Speech goes to Whisper v3 Turbo on Fireworks. If that endpoint is down (5xx or no connection), sayfix switches to
the standard Whisper v3 endpoint by itself and keeps using it for a few minutes. Set `FIREWORKS_AUDIO_URL` or
`SAYFIX_WHISPER_MODEL` to pin one.

Edit engines:

- `--mode direct` (default): one Nexus Auto call returns the whole new file. Fastest, fine for tiny tiles.
- `--mode claude`: Claude Code headless, pointed at Nexus Auto
  (`ANTHROPIC_BASE_URL=https://api.fireworks.ai/inference`, model `auto`). Needs the `claude` CLI.

## Compare: Fireworks vs another model, side by side

Flip the **Compare** switch in the corner. It needs a second model: put `COMPARE_MODEL` and `COMPARE_API_KEY` in
`.env` (the screen tells you if they're missing), or start with `python3 -m sayfix studio --race`, which asks for
them and opens with Compare on. Flip the switch again to go back.

The screen splits in two: Fireworks Nexus on the left, the comparison model on the right, each with its own
copy of the four tiles. Say one sentence and both sides start at the same instant, route it with their own
model and edit every tile it means, in parallel, with the same prompts. Each side has a live stopwatch, tiles
flash as they land, and the faster side gets a big "N×". A sentence can hit several tiles ("make everything dark").
"Summary" shows the whole session: average time per sentence, routing and editing split, tokens, cost, and a bar
per sentence. Stopping the server (Ctrl-C) prints the same summary and saves `.sayfix/race-summary.json`.

| Variable | What |
|---|---|
| `FIREWORKS_API_KEY` | your Fireworks key |
| `COMPARE_MODEL` | id of the model to compare against (required, your choice) |
| `COMPARE_API_KEY` | key for that model's API |
| `COMPARE_API` | `anthropic` (default) or `openai` for any OpenAI-compatible endpoint |
| `COMPARE_BASE_URL`, `COMPARE_LABEL` | optional: other endpoint, name shown on screen |
| `FIREWORKS_PRICE_IN/OUT`, `COMPARE_PRICE_IN/OUT` | optional: US$ per million tokens, to show cost |

Compare always uses the direct edit engine on both sides, so the only difference is the model.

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
| `sayfix/race.py`, `race.html` | Race mode: two lanes, same sentence, stopwatches, summary |
| `sayfix/providers.py` | Fireworks and the comparison model behind one `chat()` |
| `sayfix/router.py` | One fast Nexus Auto call that picks the tile (or session) a sentence is for |
| `sayfix/fireworks.py` | Standard-library client for Nexus Auto chat and Fireworks Whisper |
| `sayfix/sessions.py`, `sayfix/hub.py` | The same idea in a terminal, for bug-fix sessions on one repo (`sayfix hub`) |
| `sayfix/structure.py`, `templates/workflows/` | Voice bug report → structured GitHub issue → fix PR, as GitHub Actions |
| `sayfix/metrics.py` | JSONL log of every stage |

No third-party Python dependencies.

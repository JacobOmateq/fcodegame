# Florent Code

Play [Florent Code League](https://game.code.florent.vc/docs/florent-code-league) by hand in a browser.

You control every unit on your team. The opponent is idle by default.

## Setup

Python 3.12 or 3.13, then:

```bash
python -m venv .venv
source .venv/bin/activate
pip install fcode
```

## Play

```bash
python play.py
```

That opens a map picker. Click a map, then click tiles to spawn, move, build, and fight.

```bash
python play.py --map nordkap --seed 1
python play.py --vision memory
python play.py --opening openings/antler-s1-1786733921.json
```

## Layout

| Path | What it is |
|------|------------|
| `play.py` | Local UI server and match runner |
| `play_ui.html` | The board |
| `bots/human` | Your side — waits for clicks |
| `bots/idle` | Opponent that does nothing |
| `maps/` | Playable maps |
| `openings/` | Saved action logs you can replay |
| `docs/game/` | Official rules and API snapshot |
| `CLAUDE.md` | Same game/API reference for coding agents |

`fcode run` still needs a `class Player` in `bots/*/main.py`. Do not delete those bots if you want the UI to work.

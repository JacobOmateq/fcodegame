#!/usr/bin/env python3
"""Play Florent Code by hand in a local browser UI.

You control every unit on your team. The official engine still runs the
match; this sidecar waits for your clicks instead of a 10ms bot turn.

    python play.py
    python play.py --map nordkap --seed 1
    python play.py --opening openings/antler-s1-1786733921.json
    python play.py --vision memory

With no --map, the UI opens a map picker. Default vision is this unit
only (same fog as a real match). --vision memory keeps explored terrain.
Save the action log as JSON and replay it later with --opening.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent


def _fcode_bin() -> str:
    venv_fcode = ROOT / ".venv" / "bin" / "fcode"
    if venv_fcode.exists():
        return str(venv_fcode)
    found = shutil.which("fcode")
    if found:
        return found
    raise SystemExit("fcode CLI not found (install with `pip install fcode`)")


HUMAN_BOT_DIR = ROOT / "bots" / "human"
if str(HUMAN_BOT_DIR) not in sys.path:
    sys.path.insert(0, str(HUMAN_BOT_DIR))
from protocol import select_script_action

UI_PATH = ROOT / "play_ui.html"
SESSION_PATH = ROOT / ".play_session"
OPENINGS_DIR = ROOT / "openings"
WATCH_LOG = ROOT / ".watch.log"


class PlaySession:
    """One match's turn queue, merged vision, and opening log."""

    def __init__(
        self,
        *,
        map_name: str,
        seed: int,
        side: str,
        opponent: str,
        until_round: int,
        script: list[dict] | None,
        manual_turrets: bool,
        vision_mode: str = "unit",
    ):
        self.map_name = map_name
        self.seed = seed
        self.side = side
        self.opponent = opponent
        self.until_round = until_round
        self.script = list(script or [])
        self.script_index = 0
        self.manual_turrets = manual_turrets
        self.vision_mode = vision_mode if vision_mode in ("unit", "memory") else "unit"
        self.lock = threading.Lock()
        self.turn_ready = threading.Condition(self.lock)
        self.snapshot: dict | None = None
        self.pending_action: dict | None = None
        self.known_tiles: dict[tuple[int, int], dict] = {}
        self.log: list[dict] = []
        self.status = "waiting_for_engine"
        self.game_over = False
        self.result: dict | None = None
        self.skip_until_round = -1
        self.skip_rest_round = -1
        self.width = 0
        self.height = 0
        self.round = 0
        self.our_core: tuple[int, int] | None = None
        self.our_team: str | None = None

    def public_state(self) -> dict:
        with self.lock:
            history = self._undo_history_locked()
            rewinding = self._rewinding_locked()
            symmetry = infer_symmetry(
                self.known_tiles, self.width, self.height, self.our_core,
            )
            return {
                "status": self.status,
                "game_over": self.game_over,
                "result": self.result,
                "snapshot": self.snapshot,
                "known_tiles": list(self.known_tiles.values()),
                "log": list(self.log),
                "round": self.round,
                "width": self.width,
                "height": self.height,
                "map": self.map_name,
                "seed": self.seed,
                "side": self.side,
                "opponent": self.opponent,
                "until_round": self.until_round,
                "scripted": bool(self.script),
                "manual_turrets": self.manual_turrets,
                "vision_mode": self.vision_mode,
                "board_tiles": board_tiles(
                    self.snapshot, self.known_tiles, self.vision_mode,
                    width=self.width, height=self.height, our_core=self.our_core,
                    guesses=symmetry["tiles"],
                ),
                "symmetry": {
                    "survivors": symmetry["survivors"],
                    "confident": symmetry["confident"],
                },
                "undo_count": len(history),
                "rewinding": rewinding,
                "can_undo": (not rewinding) and bool(history),
            }

    def undo_history(self) -> list[dict]:
        with self.lock:
            return self._undo_history_locked()

    def is_rewinding(self) -> bool:
        with self.lock:
            return self._rewinding_locked()

    def _rewinding_locked(self) -> bool:
        return bool(self.script) and self.script_index < len(self.script) and not self.game_over

    def _undo_history_locked(self) -> list[dict]:
        if self._rewinding_locked():
            return list(self.script)
        return committed_actions_from_log(self.log)

    def submit_turn(self, snapshot: dict) -> dict:
        round_num = int(snapshot.get("round") or 0)
        unit = snapshot.get("unit") or {}
        with self.lock:
            self.round = round_num
            self.width = int(snapshot.get("width") or self.width)
            self.height = int(snapshot.get("height") or self.height)
            self._merge_tiles(snapshot)
            self._note_friendly_core(snapshot)
            auto = immediate_action(
                snapshot,
                skip_until_round=self.skip_until_round,
                skip_rest_round=self.skip_rest_round,
                until_round=self.until_round,
                script=self.script,
                script_index=self.script_index,
            )
            if auto is not None:
                action, new_index = auto
                self.script_index = new_index
                self._record(snapshot, action, autoplay=True)
                return action

            self.snapshot = snapshot
            self.pending_action = None
            self.status = "your_turn"
            self.turn_ready.notify_all()
            while self.pending_action is None and not self.game_over:
                self.turn_ready.wait(timeout=0.25)
            action = self.pending_action or {"op": "wait"}
            self.pending_action = None
            self.status = "waiting_for_engine"
            if action.get("op") == "skip_round":
                self.skip_rest_round = round_num
                action = {"op": "wait"}
            elif action.get("op") == "skip_until":
                self.skip_until_round = int(action.get("round") or round_num)
                action = {"op": "wait"}
            self._record(snapshot, action, autoplay=False)
            self.turn_ready.notify_all()
            return action

    def set_vision_mode(self, mode: str) -> dict:
        with self.lock:
            if mode not in ("unit", "memory"):
                return {"ok": False, "error": "vision must be unit or memory"}
            self.vision_mode = mode
            return {"ok": True, "vision_mode": mode}

    def submit_action(self, action: dict) -> dict:
        with self.lock:
            if self.status != "your_turn" or self.snapshot is None:
                return {"ok": False, "error": "no unit is waiting"}
            self.pending_action = action
            self.turn_ready.notify_all()
            return {"ok": True}

    def finish(self, result: dict | None) -> None:
        with self.lock:
            self.game_over = True
            self.result = result
            self.status = "game_over"
            self.pending_action = self.pending_action or {"op": "wait"}
            self.turn_ready.notify_all()

    def opening_document(self) -> dict:
        with self.lock:
            return {
                "version": 1,
                "map": self.map_name,
                "seed": self.seed,
                "side": self.side,
                "opponent": self.opponent,
                "until_round": self.until_round,
                "actions": committed_actions_from_log(self.log),
            }

    def _merge_tiles(self, snapshot: dict) -> None:
        for tile in snapshot.get("tiles") or []:
            key = (int(tile["x"]), int(tile["y"]))
            self.known_tiles[key] = tile

    def _note_friendly_core(self, snapshot: dict) -> None:
        unit = snapshot.get("unit") or {}
        if unit.get("team"):
            self.our_team = str(unit["team"])
        if unit.get("type") == "core" and unit.get("x") is not None:
            self.our_core = (int(unit["x"]), int(unit["y"]))
            return
        team = self.our_team
        if not team:
            return
        for entity in snapshot.get("entities") or []:
            if entity.get("type") == "core" and entity.get("team") == team:
                self.our_core = (int(entity["x"]), int(entity["y"]))
                return
        found = []
        for tile in snapshot.get("tiles") or []:
            building = tile.get("building") or {}
            if building.get("type") == "core" and building.get("team") == team:
                found.append((int(tile["x"]), int(tile["y"])))
        if found:
            self.our_core = (min(x for x, _y in found), min(y for _x, y in found))

    def _record(self, snapshot: dict, action: dict, *, autoplay: bool) -> None:
        unit = snapshot.get("unit") or {}
        entry = {
            "round": snapshot.get("round"),
            "unit_id": unit.get("id"),
            "unit_type": unit.get("type"),
            "position": [unit.get("x"), unit.get("y")],
            "action": dict(action),
            "autoplay": autoplay,
            "resources": snapshot.get("resources"),
            "ammo": snapshot.get("ammo"),
        }
        self.log.append(entry)


SKIP_OPS = ("wait", "skip_round", "skip_until")


def committed_actions_from_log(log: list[dict]) -> list[dict]:
    """Replayable actions: waits are omitted because other units fill those gaps."""
    actions = []
    for entry in log:
        action = dict(entry.get("action") or {})
        if action.get("op") in SKIP_OPS:
            continue
        actions.append(action | {
            "round": entry.get("round"),
            "unit_id": entry.get("unit_id"),
            "unit_type": entry.get("unit_type"),
            "position": entry.get("position"),
        })
    return actions


def undo_keep_count(n: int, *, count: int | None = None, keep: int | None = None) -> int | None:
    """How many committed actions to keep after an undo. None = nothing to do."""
    if n <= 0:
        return None
    if keep is not None:
        target = int(keep)
    else:
        target = n - int(1 if count is None else count)
    if target < 0:
        target = 0
    if target >= n:
        return None
    return target


def list_play_maps(maps_dir: Path | None = None) -> dict[str, list[dict]]:
    """All playable maps. Paths are relative to the repo root."""
    root = maps_dir or (ROOT / "maps")
    base = root if maps_dir is not None else ROOT
    maps = []
    for path in sorted(root.glob("*.map26")):
        maps.append({
            "stem": path.stem,
            "path": str(path.relative_to(base)),
        })
    return {"maps": maps}


def resolve_play_map(choice: str, catalog: dict) -> str:
    """Return a catalog path. Rejects anything not in the listed maps."""
    if not choice or not str(choice).strip():
        raise ValueError("no map selected")
    raw = str(choice).strip().replace("\\", "/")
    name = Path(raw).name
    stem = Path(raw).stem
    entries = list(catalog.get("maps") or [])
    for entry in entries:
        if raw in (entry["stem"], entry["path"], entry["stem"] + ".map26"):
            return entry["path"]
        if name == Path(entry["path"]).name or stem == entry["stem"]:
            return entry["path"]
    raise ValueError(f"unknown map: {choice}")


def board_tiles(
    snapshot: dict | None,
    known_tiles: dict[tuple[int, int], dict],
    vision_mode: str,
    *,
    width: int = 0,
    height: int = 0,
    our_core: tuple[int, int] | None = None,
    guesses: list[dict] | None = None,
) -> list[dict]:
    """Tiles the UI should paint.

    `unit` (default, in-game): only the acting unit's live vision radius.
    `memory`: terrain this team has already seen, with live entities only
    inside the current unit's vision.
    Unseen tiles that every surviving map-symmetry agrees on are appended
    as guesses (walls, ore, empty, enemy core).
    """
    visible = {}
    if snapshot:
        for tile in snapshot.get("tiles") or []:
            visible[(int(tile["x"]), int(tile["y"]))] = dict(tile, visible=True)
    if vision_mode != "memory":
        painted = list(visible.values())
    else:
        painted = []
        for key, remembered in known_tiles.items():
            live = visible.get(key)
            if live is not None:
                painted.append(live)
                continue
            painted.append({
                "x": remembered["x"],
                "y": remembered["y"],
                "env": remembered.get("env") or "empty",
                "visible": False,
                "remembered": True,
            })
    occupied = {(int(tile["x"]), int(tile["y"])) for tile in painted}
    if guesses is None:
        guesses = infer_symmetry(known_tiles, width, height, our_core)["tiles"]
    for tile in guesses:
        key = (int(tile["x"]), int(tile["y"]))
        if key not in occupied:
            painted.append(tile)
            occupied.add(key)
    return painted


SYM_INVERSE = {
    "reflect_x": "reflect_x",
    "reflect_y": "reflect_y",
    "rotate_180": "rotate_180",
    "rotate_90": "rotate_270",
    "rotate_270": "rotate_90",
    "transpose": "transpose",
    "anti_transpose": "anti_transpose",
}


def candidate_symmetries(width: int, height: int) -> list[str]:
    names = ["reflect_x", "reflect_y", "rotate_180"]
    if width == height:
        names += ["rotate_90", "rotate_270", "transpose", "anti_transpose"]
    return names


def apply_sym(name: str, x: int, y: int, width: int, height: int) -> tuple[int, int]:
    if name == "reflect_x":
        return width - 1 - x, y
    if name == "reflect_y":
        return x, height - 1 - y
    if name == "rotate_180":
        return width - 1 - x, height - 1 - y
    if name == "rotate_90":
        return height - 1 - y, x
    if name == "rotate_270":
        return y, width - 1 - x
    if name == "transpose":
        return y, x
    if name == "anti_transpose":
        return width - 1 - y, height - 1 - x
    raise ValueError(f"unknown symmetry transform: {name!r}")


def apply_sym_core(name: str, x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """NW corner of a 2x2 core after the named symmetry."""
    if name == "reflect_x":
        return width - 2 - x, y
    if name == "reflect_y":
        return x, height - 2 - y
    if name == "rotate_180":
        return width - 2 - x, height - 2 - y
    if name == "rotate_90":
        return height - 2 - y, x
    if name == "rotate_270":
        return y, width - 2 - x
    if name == "transpose":
        return y, x
    if name == "anti_transpose":
        return width - 2 - y, height - 2 - x
    raise ValueError(f"unknown symmetry transform: {name!r}")


def eliminate_symmetries(
    hypotheses: set[str],
    observed: dict[tuple[int, int], str],
    width: int,
    height: int,
) -> list[str]:
    survivors = []
    for name in candidate_symmetries(width, height):
        if name not in hypotheses:
            continue
        consistent = True
        for (x, y), env in observed.items():
            mx, my = apply_sym(name, x, y, width, height)
            other = observed.get((mx, my))
            if other is not None and other != env:
                consistent = False
                break
        if consistent:
            survivors.append(name)
    return survivors


def infer_symmetry(
    known_tiles: dict[tuple[int, int], dict],
    width: int,
    height: int,
    our_core: tuple[int, int] | None,
) -> dict:
    """Guess unseen terrain and enemy-core tiles from surviving map symmetries."""
    empty = {"tiles": [], "survivors": [], "confident": False}
    if width < 2 or height < 2 or not known_tiles:
        return empty
    observed = {
        (int(tile["x"]), int(tile["y"])): str(tile.get("env") or "empty")
        for tile in known_tiles.values()
    }
    survivors = eliminate_symmetries(
        set(candidate_symmetries(width, height)), observed, width, height,
    )
    if not survivors:
        return empty
    confident = len(survivors) == 1
    guessed: dict[tuple[int, int], dict] = {}
    for y in range(height):
        for x in range(width):
            if (x, y) in observed:
                continue
            envs = []
            complete = True
            for name in survivors:
                sx, sy = apply_sym(SYM_INVERSE[name], x, y, width, height)
                env = observed.get((sx, sy))
                if env is None:
                    complete = False
                    break
                envs.append(env)
            if not complete or not envs or len(set(envs)) != 1:
                continue
            guessed[(x, y)] = {
                "x": x,
                "y": y,
                "env": envs[0],
                "visible": False,
                "guessed": True,
            }
    if our_core is not None:
        cx, cy = our_core
        core_votes: dict[tuple[int, int], int] = {}
        for name in survivors:
            ax, ay = apply_sym_core(name, cx, cy, width, height)
            if (ax, ay) == (cx, cy):
                continue
            if not (0 <= ax < width - 1 and 0 <= ay < height - 1):
                continue
            core_votes[(ax, ay)] = core_votes.get((ax, ay), 0) + 1
        for (ax, ay), votes in core_votes.items():
            core_confident = votes == len(survivors)
            for dx in (0, 1):
                for dy in (0, 1):
                    pos = (ax + dx, ay + dy)
                    if pos in observed:
                        continue
                    tile = guessed.get(pos) or {
                        "x": pos[0],
                        "y": pos[1],
                        "env": "empty",
                        "visible": False,
                        "guessed": True,
                    }
                    tile["guessed_core"] = True
                    tile["core_confident"] = core_confident
                    guessed[pos] = tile
    return {
        "tiles": list(guessed.values()),
        "survivors": survivors,
        "confident": confident,
    }


def immediate_action(
    snapshot: dict,
    *,
    skip_until_round: int,
    skip_rest_round: int,
    until_round: int,
    script: list[dict],
    script_index: int,
) -> tuple[dict, int] | None:
    """Return (action, new_script_index) when the sidecar should not wait."""
    round_num = int(snapshot.get("round") or 0)
    unit = snapshot.get("unit") or {}
    unit_type = unit.get("type") or ""
    unit_id = int(unit.get("id") or 0)
    position = (int(unit.get("x") or 0), int(unit.get("y") or 0))

    if until_round > 0 and round_num >= until_round and unit_type == "core":
        return {"op": "resign", "message": f"opening ended at round {until_round}"}, script_index
    if until_round > 0 and round_num >= until_round:
        return {"op": "wait"}, script_index
    if skip_until_round >= 0 and round_num <= skip_until_round:
        return {"op": "wait"}, script_index
    if skip_rest_round == round_num:
        return {"op": "wait"}, script_index
    if script:
        action, new_index = select_script_action(
            script, script_index, round_num, unit_type, unit_id, position,
        )
        return action, new_index
    return None


class PlayRuntime:
    """HTTP sidecar that hosts the lobby and successive matches."""

    def __init__(self, *, maps: dict, defaults: dict, start_config: dict | None = None):
        self.maps = maps
        self.defaults = defaults
        self.session: PlaySession | None = None
        self.start_event = threading.Event()
        self.start_config = dict(start_config) if start_config is not None else None
        self.last_config = dict(start_config) if start_config is not None else None
        self.match_proc: subprocess.Popen | None = None
        self.shutdown = False
        self.replay_opening = False
        self.pending_script: list[dict] | None = None
        self.quiet_stop = False
        self.phase = "starting" if start_config is not None else "lobby"
        if start_config is not None:
            self.start_event.set()

    def public_state(self) -> dict:
        if self.session is not None:
            state = self.session.public_state()
            state["maps"] = self.maps
            state["can_restart"] = True
            state["last_config"] = self.last_config
            return state
        cfg = self.start_config or self.last_config
        if self.phase in ("starting", "running", "restarting") and cfg:
            history = list(self.pending_script or [])
            return {
                "status": "starting",
                "maps": self.maps,
                "defaults": self.defaults,
                "map": Path(str(cfg.get("map_path") or "")).name or None,
                "seed": cfg.get("seed", self.defaults.get("seed", 1)),
                "board_tiles": [],
                "log": [],
                "vision_mode": cfg.get("vision") or self.defaults.get("vision") or "unit",
                "can_restart": True,
                "last_config": self.last_config,
                "undo_count": len(history),
                "can_undo": False,
                "rewinding": True,
            }
        return {
            "status": "lobby",
            "maps": self.maps,
            "defaults": self.defaults,
            "map": None,
            "seed": self.defaults.get("seed", 1),
            "board_tiles": [],
            "log": [],
            "vision_mode": self.defaults.get("vision", "unit"),
            "can_restart": self.last_config is not None,
            "last_config": self.last_config,
            "undo_count": 0,
            "can_undo": False,
            "rewinding": False,
        }

    def request_start(self, body: dict) -> dict:
        if self.session is not None and not self.session.game_over:
            return {"ok": False, "error": "match already running"}
        try:
            map_path = resolve_play_map(str(body.get("map") or ""), self.maps)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        seed = body.get("seed")
        until = body.get("until")
        vision = body.get("vision") or self.defaults.get("vision") or "unit"
        if vision not in ("unit", "memory"):
            vision = "unit"
        self.start_config = {
            "map_path": map_path,
            "seed": int(seed if seed not in (None, "") else self.defaults.get("seed", 1)),
            "until": int(until if until not in (None, "") else self.defaults.get("until", 0)),
            "opponent": str(body.get("opponent") or self.defaults.get("opponent") or "idle"),
            "side": str(body.get("side") or self.defaults.get("side") or "A"),
            "vision": vision,
        }
        self.last_config = dict(self.start_config)
        self.pending_script = None
        self.phase = "starting"
        self.start_event.set()
        return {"ok": True, "map": map_path}

    def request_restart(self) -> dict:
        cfg = self.last_config or self.start_config
        if cfg is None:
            return {"ok": False, "error": "no previous match"}
        self.phase = "restarting"
        self.pending_script = None
        self.quiet_stop = False
        self.start_config = dict(cfg)
        self._stop_current_match()
        self.session = None
        self.start_event.set()
        return {"ok": True, "map": self.start_config["map_path"]}

    def request_undo(self, body: dict | None = None) -> dict:
        body = body or {}
        cfg = self.last_config or self.start_config
        if cfg is None:
            return {"ok": False, "error": "no match"}
        history = self._undo_history()
        keep = undo_keep_count(
            len(history),
            count=body.get("count"),
            keep=body.get("keep"),
        )
        if keep is None:
            return {"ok": False, "error": "nothing to undo"}
        self.pending_script = history[:keep]
        self.quiet_stop = True
        self.phase = "restarting"
        self.start_config = dict(cfg)
        self._stop_current_match()
        self.session = None
        self.start_event.set()
        return {"ok": True, "kept": keep, "undone": len(history) - keep}

    def consume_script(self, opening_path: str | None) -> list[dict]:
        if self.pending_script is not None:
            script = list(self.pending_script)
            self.pending_script = None
            return script
        if self.replay_opening:
            return _load_opening(opening_path)
        return []

    def _undo_history(self) -> list[dict]:
        if self.session is not None:
            return self.session.undo_history()
        if self.pending_script is not None:
            return list(self.pending_script)
        return []

    def request_lobby(self) -> dict:
        self.phase = "lobby"
        self.start_config = None
        self.replay_opening = False
        self.pending_script = None
        self.start_event.clear()
        self._stop_current_match()
        self.session = None
        return {"ok": True}

    def _stop_current_match(self) -> None:
        if self.session is not None:
            self.session.finish({"restarted": True})
        self._kill_match()

    def _kill_match(self) -> None:
        proc = self.match_proc
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                proc.terminate()
            except OSError:
                return
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass


def _handler_for(runtime: PlayRuntime):
    ui_html = UI_PATH.read_text() if UI_PATH.exists() else "<p>play_ui.html missing</p>"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _json(self, payload, status=200):
            data = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                return {}
            return body if isinstance(body, dict) else {}

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                data = ui_html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/state":
                self._json(runtime.public_state())
                return
            if path == "/api/opening":
                if runtime.session is None:
                    self._json({"error": "no match"}, 400)
                    return
                self._json(runtime.session.opening_document())
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if path == "/api/start":
                self._json(runtime.request_start(body))
                return
            if path == "/api/restart":
                self._json(runtime.request_restart())
                return
            if path == "/api/lobby":
                self._json(runtime.request_lobby())
                return
            if path == "/api/undo":
                self._json(runtime.request_undo(body))
                return
            session = runtime.session
            if session is None:
                self._json({"error": "pick a map first"}, 400)
                return
            if path == "/api/turn":
                self._json(session.submit_turn(body))
                return
            if path == "/api/action":
                self._json(session.submit_action(body))
                return
            if path == "/api/vision":
                self._json(session.set_vision_mode(str(body.get("mode") or "")))
                return
            if path == "/api/save":
                path_out = save_opening(session, body.get("label"))
                self._json({"ok": True, "path": str(path_out)})
                return
            self._json({"error": "not found"}, 404)

    return Handler


def _save_opening_quietly(session: PlaySession) -> None:
    if not session.log:
        return
    try:
        saved = save_opening(session, None)
        print(f"Opening log: {saved}")
    except OSError as exc:
        print(f"Could not save opening: {exc}", file=sys.stderr)


def save_opening(session: PlaySession, label: str | None) -> Path:
    OPENINGS_DIR.mkdir(parents=True, exist_ok=True)
    stem = label.strip().replace(" ", "-") if label and label.strip() else None
    if not stem:
        stem = f"{Path(session.map_name).stem}-s{session.seed}-{int(time.time())}"
    path = OPENINGS_DIR / f"{stem}.json"
    path.write_text(json.dumps(session.opening_document(), indent=2) + "\n")
    return path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write_session_file(url: str, manual_turrets: bool) -> None:
    SESSION_PATH.write_text(json.dumps({
        "url": url,
        "manual_turrets": manual_turrets,
    }))


def _start_server(runtime: PlayRuntime, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), _handler_for(runtime))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def _run_match(
    runtime: PlayRuntime, bot_a: str, bot_b: str, map_path: str, seed: int, replay: str,
) -> dict | None:
    command = [
        _fcode_bin(), "run", bot_a, bot_b, map_path,
        "--replay", replay,
        "--seed", str(seed),
        "--tle", "0",
        "--json",
    ]
    env = os.environ.copy()
    env["FCODE_PLAY_SESSION"] = str(SESSION_PATH)
    env["FCODE_PLAY_URL"] = json.loads(SESSION_PATH.read_text())["url"]
    proc = subprocess.Popen(
        command,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    runtime.match_proc = proc
    try:
        stdout, stderr = proc.communicate()
    finally:
        runtime.match_proc = None
    if runtime.phase in ("restarting", "lobby", "shutdown"):
        return None
    if proc.returncode != 0:
        err = (stderr or stdout or "fcode run failed").strip()
        raise RuntimeError(err[-4000:])
    lines = stdout.strip().splitlines()
    payload = lines[-1] if lines else "{}"
    try:
        return json.loads(payload)
    except json.JSONDecodeError:
        return {"raw": stdout, "stderr": stderr}


def _maybe_watch(replay: str) -> None:
    WATCH_LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(WATCH_LOG, "w") as log_file:
        subprocess.Popen(
            [_fcode_bin(), "watch", replay],
            cwd=ROOT,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _load_opening(path: str | None) -> list[dict]:
    if not path:
        return []
    data = _read_opening_file(path)
    if isinstance(data, list):
        return data
    return list(data.get("actions") or [])


def _read_opening_file(path: str) -> dict | list:
    opening = Path(path)
    if not opening.exists():
        candidate = (ROOT / path).resolve()
        if candidate.exists():
            opening = candidate
    return json.loads(opening.read_text())


def _opening_map_hint(path: str | None) -> str | None:
    if not path:
        return None
    try:
        data = _read_opening_file(path)
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict):
        hint = data.get("map")
        return str(hint) if hint else None
    return None


def _resolve_cli_map(map_path: str, catalog: dict) -> Path:
    try:
        relative = resolve_play_map(map_path, catalog)
        return (ROOT / relative).resolve()
    except ValueError:
        resolved = Path(map_path)
        if not resolved.is_absolute():
            candidate = (ROOT / map_path).resolve()
            if candidate.exists():
                resolved = candidate
        if not resolved.exists():
            raise SystemExit(f"map not found: {map_path}")
        return resolved


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--map", dest="map_path", default=None, help="Skip the lobby and start this map")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--opponent", default="idle", help="Opponent bot name (default: idle)")
    parser.add_argument("--side", choices=("A", "B"), default="A", help="Which side you play")
    parser.add_argument("--until", type=int, default=0, help="Resign at this round (0 = play until you resign)")
    parser.add_argument("--opening", default=None, help="Replay a saved opening JSON instead of waiting for clicks")
    parser.add_argument("--replay", default=str(ROOT / "play.replay26"), help="Output replay path")
    parser.add_argument("--port", type=int, default=0, help="UI port (default: ephemeral)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser tab")
    parser.add_argument("--watch", action="store_true", help="Open the official visualiser after the match")
    parser.add_argument("--manual-turrets", action="store_true", help="Deprecated: gunners, sentinels, and launchers always wait for you")
    parser.add_argument(
        "--vision",
        choices=("unit", "memory"),
        default="unit",
        help="unit = this unit's live vision (in-game). memory = remembered terrain plus live vision",
    )
    args = parser.parse_args()

    catalog = list_play_maps()
    defaults = {
        "seed": args.seed,
        "until": args.until,
        "opponent": args.opponent,
        "side": args.side,
        "vision": args.vision,
    }
    map_choice = args.map_path or _opening_map_hint(args.opening)
    start_config = None
    if map_choice:
        map_resolved = _resolve_cli_map(map_choice, catalog)
        try:
            stored = str(map_resolved.relative_to(ROOT))
        except ValueError:
            stored = str(map_resolved)
        start_config = {
            "map_path": stored,
            "seed": args.seed,
            "until": args.until,
            "opponent": args.opponent,
            "side": args.side,
            "vision": args.vision,
        }

    runtime = PlayRuntime(maps=catalog, defaults=defaults, start_config=start_config)
    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}"
    _write_session_file(url, args.manual_turrets)
    server = _start_server(runtime, port)

    print(f"Play UI: {url}")
    if start_config is None:
        print("Pick a map in the browser to start.")
    if not args.no_browser and not args.opening:
        webbrowser.open(url)

    runtime.replay_opening = bool(args.opening)
    exit_code = 0
    try:
        while not runtime.shutdown:
            if runtime.start_config is None:
                runtime.start_event.wait()
                if runtime.shutdown:
                    break
            runtime.start_event.clear()
            config = runtime.start_config
            if config is None:
                continue
            runtime.start_config = None
            runtime.phase = "starting"
            runtime.last_config = dict(config)

            map_resolved = Path(config["map_path"])
            if not map_resolved.is_absolute():
                map_resolved = (ROOT / map_resolved).resolve()
            if not map_resolved.exists():
                print(f"map not found: {map_resolved}", file=sys.stderr)
                exit_code = 1
                runtime.phase = "lobby"
                continue

            if config["side"] == "B":
                bot_a, bot_b = config["opponent"], "human"
            else:
                bot_a, bot_b = "human", config["opponent"]

            session = PlaySession(
                map_name=map_resolved.name,
                seed=int(config["seed"]),
                side=config["side"],
                opponent=config["opponent"],
                until_round=int(config["until"]),
                script=runtime.consume_script(args.opening),
                manual_turrets=args.manual_turrets,
                vision_mode=config["vision"],
            )
            runtime.session = session
            runtime.phase = "running"

            print(f"Match: {bot_a} vs {bot_b} on {map_resolved.name} seed {config['seed']}  TLE off")
            print(f"Vision: {config['vision']} (unit = in-game fog, memory = explored terrain)")
            if int(config["until"]):
                print(f"Auto-resign at round {config['until']}")
            if session.script:
                print(f"Replaying {len(session.script)} recorded action(s)")

            result = None
            try:
                result = _run_match(
                    runtime, bot_a, bot_b, str(map_resolved), int(config["seed"]), args.replay,
                )
            except RuntimeError as exc:
                print(exc, file=sys.stderr)
                result = {"error": str(exc)}
                exit_code = 1
                session.finish(result)
                continue

            if runtime.shutdown:
                break
            if runtime.phase in ("restarting", "lobby"):
                if not runtime.quiet_stop:
                    _save_opening_quietly(session)
                runtime.quiet_stop = False
                if runtime.phase == "lobby":
                    runtime.session = None
                continue

            session.finish(result)
            saved = save_opening(session, None)
            print(f"Opening log: {saved}")
            print(f"Replay: {args.replay}")
            if isinstance(result, dict) and "winner" in result:
                print(f"Winner: {result.get('winner')}  turns: {result.get('turns')}  "
                      f"Ti {result.get('a_titanium')}/{result.get('b_titanium')}")
            if args.watch:
                _maybe_watch(args.replay)
                print("Started fcode watch (see .watch.log for the local URL)")
            print("Match finished. Restart, New game, or Ctrl+C to exit.")
    except KeyboardInterrupt:
        print()
        runtime.shutdown = True
        runtime.phase = "shutdown"
        runtime.start_event.set()
        runtime._kill_match()
    finally:
        runtime.shutdown = True
        runtime._kill_match()
        server.shutdown()
        try:
            SESSION_PATH.unlink()
        except OSError:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

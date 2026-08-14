"""Unit tests for the human-play protocol and sidecar auto-actions.

No engine, no HTTP: fake Controller plus the pure session helpers.
"""
from __future__ import annotations

import sys
from pathlib import Path

from fcode import Direction, EntityType, Environment, GameError, Position

ROOT = Path(__file__).resolve().parents[1]
HUMAN_DIR = ROOT / "bots" / "human"
for path in (ROOT, HUMAN_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from play import (  # noqa: E402
    PlayRuntime,
    PlaySession,
    board_tiles,
    committed_actions_from_log,
    immediate_action,
    infer_symmetry,
    list_play_maps,
    resolve_play_map,
    undo_keep_count,
)
from protocol import apply_action, build_snapshot, legal_actions, select_script_action  # noqa: E402


class FakePlayController:
    def __init__(
        self,
        *,
        kind=EntityType.CORE,
        pos=(4, 4),
        my_id=1,
        team="a",
        round_num=0,
        width=8,
        height=8,
        resources=500,
        ammo=0,
        action_cooldown=0,
        move_cooldown=0,
        env=None,
        buildings=None,
        builders=None,
        spawnable=None,
        movable=None,
        buildable=None,
    ):
        self.kind = kind
        self.pos = Position(*pos)
        self.my_id = my_id
        self.team = team
        self.round_num = round_num
        self.width = width
        self.height = height
        self.resources = resources
        self.ammo = ammo
        self.action_cooldown = action_cooldown
        self.move_cooldown = move_cooldown
        self.vision_radius_sq = {
            EntityType.CORE: 36,
            EntityType.BUILDER_BOT: 20,
            EntityType.GUNNER: 13,
            EntityType.SENTINEL: 32,
            EntityType.LAUNCHER: 26,
        }.get(kind, 20)
        self.env = dict(env or {})
        self.buildings = dict(buildings or {})
        self.builders = dict(builders or {})
        self.spawnable = set(spawnable or [])
        self.movable = set(movable or [])
        self.buildable = dict(buildable or {})  # (x, y, kind, facing|None) -> True
        self.spawned = []
        self.moved = None
        self.built = None
        self.converted = None
        self.resigned = None
        self.dots = []
        self.lines = []
        self.rotated = None
        self.launched = None
        self.rotatable = set()
        self.attackable = []
        self.attackable_from = {}
        self.launch_ok = False

    def get_entity_type(self, entity_id=None):
        if entity_id is None:
            return self.kind
        for (_x, _y), (bid, _team, etype) in self.buildings.items():
            if bid == entity_id:
                return etype
        return EntityType.BUILDER_BOT

    def get_position(self, entity_id=None):
        if entity_id is None:
            return self.pos
        for (x, y), (bid, _team, _etype) in self.buildings.items():
            if bid == entity_id:
                return Position(x, y)
        for (x, y), (bid, _team) in self.builders.items():
            if bid == entity_id:
                return Position(x, y)
        return self.pos

    def get_id(self):
        return self.my_id

    def get_team(self, entity_id=None):
        return self.team

    def get_hp(self, entity_id=None):
        return 500 if self.kind == EntityType.CORE else 40

    def get_max_hp(self, entity_id=None):
        return self.get_hp(entity_id)

    def get_action_cooldown(self):
        return self.action_cooldown

    def get_move_cooldown(self):
        return self.move_cooldown

    def get_map_width(self):
        return self.width

    def get_map_height(self):
        return self.height

    def get_current_round(self):
        return self.round_num

    def get_global_resources(self):
        return self.resources

    def get_global_ammo(self):
        return self.ammo

    def get_unit_count(self):
        return 1 + len(self.spawned)

    def get_nearby_tiles(self, dist_sq=None):
        radius = self.vision_radius_sq if dist_sq is None else dist_sq
        tiles = []
        for x in range(self.width):
            for y in range(self.height):
                if (x - self.pos.x) ** 2 + (y - self.pos.y) ** 2 <= radius:
                    tiles.append(Position(x, y))
        return tiles

    def get_vision_radius_sq(self, entity_id=None):
        return self.vision_radius_sq

    def get_nearby_entities(self, dist_sq=None):
        return [self.my_id]

    def get_tile_env(self, pos):
        if not (0 <= pos.x < self.width and 0 <= pos.y < self.height):
            raise GameError("oob")
        return self.env.get((pos.x, pos.y), Environment.EMPTY)

    def get_tile_building_id(self, pos):
        rec = self.buildings.get((pos.x, pos.y))
        return rec[0] if rec else None

    def get_tile_builder_bot_id(self, pos):
        rec = self.builders.get((pos.x, pos.y))
        return rec[0] if rec else None

    def get_direction(self, entity_id=None):
        raise GameError("no direction")

    def get_stored_resource(self, entity_id=None):
        return None

    def can_spawn(self, pos):
        return (pos.x, pos.y) in self.spawnable

    def spawn_builder(self, pos):
        if not self.can_spawn(pos):
            raise GameError("illegal spawn")
        self.spawned.append((pos.x, pos.y))

    def can_move(self, direction):
        return direction.value in self.movable or direction in self.movable

    def move(self, direction):
        if not self.can_move(direction):
            raise GameError("illegal move")
        self.moved = direction
        dx, dy = direction.delta()
        self.pos = Position(self.pos.x + dx, self.pos.y + dy)

    def can_build(self, kind, pos, extra=None):
        facing = extra.value if hasattr(extra, "value") else extra
        return (
            (pos.x, pos.y, kind.value, facing) in self.buildable
            or (pos.x, pos.y, kind.value, None) in self.buildable
        )

    def build(self, kind, pos, extra=None):
        if not self.can_build(kind, pos, extra):
            raise GameError("illegal build")
        self.built = (kind, pos, extra)

    def can_fire(self, pos):
        return False

    def can_heal(self, pos):
        return False

    def can_destroy(self, pos):
        return False

    def can_convert_ammo(self, amount):
        return amount > 0 and amount <= self.resources

    def convert_ammo(self, amount):
        if not self.can_convert_ammo(amount):
            raise GameError("illegal convert")
        self.converted = amount
        self.resources -= amount
        self.ammo += amount

    def can_rotate(self, direction):
        return direction.value in self.rotatable or direction in self.rotatable

    def rotate(self, direction):
        if not self.can_rotate(direction):
            raise GameError("illegal rotate")
        self.rotated = direction

    def get_attackable_tiles(self):
        return [p if isinstance(p, Position) else Position(*p) for p in self.attackable]

    def get_attackable_tiles_from(self, pos, direction, turret_type):
        dtype = direction.value if hasattr(direction, "value") else direction
        ttype = turret_type.value if hasattr(turret_type, "value") else turret_type
        tiles = self.attackable_from.get((pos.x, pos.y, dtype, ttype), [])
        return [p if isinstance(p, Position) else Position(*p) for p in tiles]

    def can_launch(self, bot_pos, target):
        return bool(self.launch_ok)

    def launch(self, bot_pos, target):
        if not self.can_launch(bot_pos, target):
            raise GameError("illegal launch")
        self.launched = (bot_pos, target)

    def get_conveyor_cost(self):
        return 3

    def get_splitter_cost(self):
        return 6

    def get_harvester_cost(self):
        return 20

    def get_barrier_cost(self):
        return 3

    def get_gunner_cost(self):
        return 20

    def get_sentinel_cost(self):
        return 30

    def get_launcher_cost(self):
        return 20

    def get_builder_bot_cost(self):
        return 30

    def resign(self, message=None):
        self.resigned = message

    def self_destruct(self):
        self.resigned = "self_destruct"

    def draw_indicator_dot(self, pos, r, g, b):
        self.dots.append((pos, r, g, b))

    def draw_indicator_line(self, a, dest, r, g, b):
        self.lines.append((a, dest))


def test_core_snapshot_lists_spawn_tiles():
    ct = FakePlayController(spawnable={(4, 3), (5, 4)})
    snap = build_snapshot(ct)
    assert snap["unit"]["type"] == "core"
    spawns = {(p["x"], p["y"]) for p in snap["legal"]["spawns"]}
    assert spawns == {(4, 3), (5, 4)}
    assert 10 in snap["legal"]["convert_amounts"]


def test_apply_spawn_and_convert():
    ct = FakePlayController(spawnable={(4, 3)})
    assert apply_action(ct, {"op": "spawn", "x": 4, "y": 3})["ok"] is True
    assert ct.spawned == [(4, 3)]
    assert apply_action(ct, {"op": "convert_ammo", "amount": 10})["ok"] is True
    assert ct.converted == 10
    assert ct.ammo == 10


def test_illegal_action_becomes_failure_not_exception():
    ct = FakePlayController(spawnable=set())
    result = apply_action(ct, {"op": "spawn", "x": 0, "y": 0})
    assert result["ok"] is False
    assert ct.spawned == []


def test_builder_moves_and_builds_conveyor():
    ct = FakePlayController(
        kind=EntityType.BUILDER_BOT,
        pos=(2, 2),
        movable={"east"},
        buildable={(3, 2, "conveyor", "east"): True},
    )
    moves = legal_actions(ct)["moves"]
    assert any(m["direction"] == "east" for m in moves)
    assert apply_action(ct, {"op": "move", "direction": "east"})["ok"] is True
    assert ct.pos == Position(3, 2)
    ct = FakePlayController(
        kind=EntityType.BUILDER_BOT,
        pos=(2, 2),
        buildable={(3, 2, "conveyor", "east"): True},
    )
    result = apply_action(ct, {"op": "build", "kind": "conveyor", "x": 3, "y": 2, "direction": "east"})
    assert result["ok"] is True
    assert ct.built[0] == EntityType.CONVEYOR
    assert ct.built[2] == Direction.EAST


def test_conveyor_and_splitter_previews_show_flow():
    ct = FakePlayController(
        kind=EntityType.BUILDER_BOT,
        pos=(2, 2),
        buildable={
            (3, 2, "conveyor", "east"): True,
            (3, 2, "splitter", "east"): True,
        },
    )
    builds = legal_actions(ct)["builds"]
    conveyor = next(b for b in builds if b["kind"] == "conveyor")
    assert conveyor["previews"]["east"]["outputs"] == [{"x": 4, "y": 2}]
    splitter = next(b for b in builds if b["kind"] == "splitter")
    east = splitter["previews"]["east"]
    assert east["inputs"] == [{"x": 2, "y": 2}]
    assert {(t["x"], t["y"]) for t in east["outputs"]} == {(4, 2), (3, 1), (3, 3)}


def test_gunner_build_preview_includes_hypothetical_reach():
    ct = FakePlayController(
        kind=EntityType.BUILDER_BOT,
        pos=(4, 4),
        buildable={(4, 3, "gunner", "north"): True},
    )
    ct.attackable_from[(4, 3, "north", "gunner")] = [(4, 2), (4, 1), (4, 0)]
    gunner = next(b for b in legal_actions(ct)["builds"] if b["kind"] == "gunner")
    assert gunner["previews"]["north"]["reach"] == [
        {"x": 4, "y": 2}, {"x": 4, "y": 1}, {"x": 4, "y": 0},
    ]


def test_wait_and_unknown_ops_are_safe():
    ct = FakePlayController()
    assert apply_action(ct, {"op": "wait"})["ok"] is True
    assert apply_action(ct, {"op": "skip_round"})["ok"] is True
    assert apply_action(ct, {"op": "nope"})["ok"] is False


def test_script_selector_consumes_matching_unit_and_skips_stale():
    actions = [
        {"round": 0, "unit_type": "core", "unit_id": 1, "position": [4, 4], "op": "spawn", "x": 4, "y": 3},
        {"round": 1, "unit_type": "builder_bot", "unit_id": 2, "position": [4, 3], "op": "move", "direction": "east"},
    ]
    action, index = select_script_action(actions, 0, 0, "core", 1, (4, 4))
    assert action["op"] == "spawn"
    assert index == 1
    # Later unit, stale round-0 already consumed.
    action, index = select_script_action(actions, index, 1, "builder_bot", 2, (4, 3))
    assert action["op"] == "move"
    assert action["direction"] == "east"
    # Wrong unit waits without consuming.
    action, index = select_script_action(actions, 1, 1, "core", 1, (4, 4))
    assert action["op"] == "wait"
    assert index == 1


def test_immediate_action_resigns_at_until_round():
    snap = {"round": 40, "unit": {"type": "core", "id": 1, "x": 4, "y": 4}}
    auto = immediate_action(
        snap, skip_until_round=-1, skip_rest_round=-1, until_round=40,
        script=[], script_index=0,
    )
    assert auto[0]["op"] == "resign"


def test_immediate_action_skips_rest_of_round():
    snap = {"round": 3, "unit": {"type": "builder_bot", "id": 2, "x": 1, "y": 1}}
    auto = immediate_action(
        snap, skip_until_round=-1, skip_rest_round=3, until_round=0,
        script=[], script_index=0,
    )
    assert auto[0]["op"] == "wait"


def test_immediate_action_replays_script():
    snap = {"round": 0, "unit": {"type": "core", "id": 1, "x": 4, "y": 4}}
    script = [{"round": 0, "unit_type": "core", "unit_id": 1, "position": [4, 4], "op": "spawn", "x": 4, "y": 3}]
    auto = immediate_action(
        snap, skip_until_round=-1, skip_rest_round=-1, until_round=0,
        script=script, script_index=0,
    )
    assert auto[0]["op"] == "spawn"
    assert auto[1] == 1


def test_ore_tiles_show_up_in_snapshot():
    ct = FakePlayController(env={(5, 4): Environment.ORE_TITANIUM}, width=8, height=8)
    snap = build_snapshot(ct)
    ore = [t for t in snap["tiles"] if t["env"] == "ore_titanium"]
    assert any(t["x"] == 5 and t["y"] == 4 for t in ore)
    assert snap["vision_radius_sq"] == 36


def test_builder_snapshot_uses_game_vision_radius():
    ct = FakePlayController(
        kind=EntityType.BUILDER_BOT,
        pos=(0, 0),
        width=12,
        height=12,
        env={(10, 10): Environment.ORE_TITANIUM},
    )
    snap = build_snapshot(ct)
    assert snap["vision_radius_sq"] == 20
    seen = {(t["x"], t["y"]) for t in snap["tiles"]}
    assert (0, 0) in seen
    assert (4, 2) in seen  # 16 <= 20
    assert (10, 10) not in seen


def test_resolve_play_map_accepts_stem_and_rejects_unknown():
    catalog = {
        "maps": [
            {"stem": "nordkap", "path": "maps/nordkap.map26"},
            {"stem": "small-8x8-open", "path": "maps/small-8x8-open.map26"},
        ],
    }
    assert resolve_play_map("nordkap", catalog) == "maps/nordkap.map26"
    assert resolve_play_map("nordkap.map26", catalog) == "maps/nordkap.map26"
    assert resolve_play_map("maps/small-8x8-open.map26", catalog).endswith("small-8x8-open.map26")
    try:
        resolve_play_map("../secret", catalog)
    except ValueError as exc:
        assert "unknown map" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_list_play_maps_includes_repo_maps():
    catalog = list_play_maps()
    stems = {entry["stem"] for entry in catalog["maps"]}
    assert stems
    assert "nordkap" in stems or "small-8x8-open" in stems
    sample = catalog["maps"][0]
    assert sample["path"].startswith("maps/")
    assert sample["path"].endswith(".map26")
    if "nordkap" in stems:
        assert resolve_play_map("nordkap", catalog) == "maps/nordkap.map26"


def test_runtime_lobby_then_start():
    catalog = {
        "maps": [{"stem": "nordkap", "path": "maps/nordkap.map26"}],
    }
    runtime = PlayRuntime(maps=catalog, defaults={"seed": 1, "until": 0, "opponent": "idle", "side": "A", "vision": "unit"})
    assert runtime.public_state()["status"] == "lobby"
    assert runtime.request_start({})["ok"] is False
    started = runtime.request_start({"map": "nordkap", "seed": 7, "until": 40})
    assert started == {"ok": True, "map": "maps/nordkap.map26"}
    assert runtime.start_event.is_set()
    assert runtime.start_config["seed"] == 7
    assert runtime.start_config["until"] == 40
    assert runtime.public_state()["status"] == "starting"


class _DummySession:
    def __init__(self):
        self.game_over = False
        self.result = None
        self.status = "your_turn"

    def finish(self, result):
        self.game_over = True
        self.result = result
        self.status = "game_over"


def test_runtime_restart_queues_same_map():
    catalog = {
        "maps": [{"stem": "nordkap", "path": "maps/nordkap.map26"}],
    }
    runtime = PlayRuntime(
        maps=catalog,
        defaults={"seed": 1, "until": 0, "opponent": "idle", "side": "A", "vision": "unit"},
    )
    assert runtime.request_restart()["ok"] is False
    runtime.request_start({"map": "nordkap", "seed": 7, "until": 40})
    dummy = _DummySession()
    runtime.session = dummy
    runtime.start_event.clear()
    out = runtime.request_restart()
    assert out == {"ok": True, "map": "maps/nordkap.map26"}
    assert dummy.game_over is True
    assert dummy.result == {"restarted": True}
    assert runtime.session is None
    assert runtime.start_config["seed"] == 7
    assert runtime.start_event.is_set()
    assert runtime.public_state()["status"] == "starting"


def test_runtime_lobby_clears_match():
    catalog = {
        "maps": [{"stem": "nordkap", "path": "maps/nordkap.map26"}],
    }
    runtime = PlayRuntime(
        maps=catalog,
        defaults={"seed": 1, "until": 0, "opponent": "idle", "side": "A", "vision": "unit"},
    )
    runtime.request_start({"map": "nordkap", "seed": 3})
    runtime.session = _DummySession()
    out = runtime.request_lobby()
    assert out == {"ok": True}
    assert runtime.session is None
    assert runtime.start_config is None
    assert runtime.public_state()["status"] == "lobby"
    assert runtime.last_config["seed"] == 3


def test_runtime_start_blocked_while_running():
    catalog = {
        "maps": [{"stem": "nordkap", "path": "maps/nordkap.map26"}],
    }
    runtime = PlayRuntime(
        maps=catalog,
        defaults={"seed": 1, "until": 0, "opponent": "idle", "side": "A", "vision": "unit"},
    )
    runtime.request_start({"map": "nordkap"})
    runtime.session = _DummySession()
    blocked = runtime.request_start({"map": "nordkap"})
    assert blocked["ok"] is False
    assert "already running" in blocked["error"]


def test_board_tiles_unit_mode_is_live_vision_only():
    snapshot = {
        "tiles": [{"x": 1, "y": 1, "env": "empty", "bot": {"id": 2, "type": "builder_bot"}}],
    }
    known = {
        (1, 1): {"x": 1, "y": 1, "env": "empty", "bot": {"id": 2}},
        (5, 5): {"x": 5, "y": 5, "env": "ore_titanium", "building": {"id": 9}},
    }
    unit_view = board_tiles(snapshot, known, "unit")
    assert {(t["x"], t["y"]) for t in unit_view} == {(1, 1)}
    memory = board_tiles(snapshot, known, "memory")
    by_pos = {(t["x"], t["y"]): t for t in memory}
    assert "bot" in by_pos[(1, 1)]
    assert by_pos[(5, 5)]["env"] == "ore_titanium"
    assert "building" not in by_pos[(5, 5)]
    assert by_pos[(5, 5)]["remembered"] is True


def test_infer_symmetry_guesses_unseen_mirror_when_unique():
    width, height = 8, 6
    left = {
        (0, 0): "wall", (1, 0): "empty", (2, 0): "empty", (3, 0): "wall",
        (0, 1): "empty", (1, 1): "wall", (2, 1): "ore_titanium", (3, 1): "empty",
        (0, 2): "empty", (1, 2): "empty", (2, 2): "wall", (3, 2): "wall",
        (0, 3): "wall", (1, 3): "wall", (2, 3): "empty", (3, 3): "empty",
        (0, 4): "empty", (1, 4): "wall", (2, 4): "wall", (3, 4): "empty",
        (0, 5): "wall", (1, 5): "empty", (2, 5): "wall", (3, 5): "ore_titanium",
    }
    known = {}
    for (x, y), env in left.items():
        known[(x, y)] = {"x": x, "y": y, "env": env}
        mx = width - 1 - x
        known[(mx, y)] = {"x": mx, "y": y, "env": env}
    hidden = (7, 0)
    del known[hidden]
    info = infer_symmetry(known, width, height, (1, 1))
    assert info["confident"] is True
    assert info["survivors"] == ["reflect_x"]
    guessed = {(t["x"], t["y"]): t for t in info["tiles"]}
    assert guessed[hidden]["env"] == "wall"
    assert guessed[hidden]["guessed"] is True


def test_infer_symmetry_marks_enemy_core_under_rotate_180():
    known = {
        (0, 0): {"x": 0, "y": 0, "env": "wall"},
        (9, 5): {"x": 9, "y": 5, "env": "wall"},
        (0, 5): {"x": 0, "y": 5, "env": "ore_titanium"},
        (9, 0): {"x": 9, "y": 0, "env": "ore_titanium"},
    }
    info = infer_symmetry(known, 10, 6, (1, 1))
    assert info["survivors"] == ["rotate_180"]
    cores = {(t["x"], t["y"]) for t in info["tiles"] if t.get("guessed_core")}
    assert cores == {(7, 3), (8, 3), (7, 4), (8, 4)}
    assert all(t["core_confident"] for t in info["tiles"] if t.get("guessed_core"))


def test_infer_symmetry_keeps_multiple_core_hypotheses_until_ruled_out():
    known = {(0, 0): {"x": 0, "y": 0, "env": "wall"}}
    info = infer_symmetry(known, 10, 6, (1, 1))
    assert len(info["survivors"]) == 3
    assert info["confident"] is False
    cores = [t for t in info["tiles"] if t.get("guessed_core")]
    assert cores
    assert not any(t["core_confident"] for t in cores)


def test_board_tiles_appends_symmetry_guesses_in_unit_mode():
    snapshot = {"tiles": [{"x": 0, "y": 0, "env": "wall"}]}
    known = {
        (0, 0): {"x": 0, "y": 0, "env": "wall"},
        (9, 5): {"x": 9, "y": 5, "env": "wall"},
        (0, 5): {"x": 0, "y": 5, "env": "ore_titanium"},
        (9, 0): {"x": 9, "y": 0, "env": "ore_titanium"},
    }
    painted = board_tiles(
        snapshot, known, "unit", width=10, height=6, our_core=(1, 1),
    )
    by_pos = {(t["x"], t["y"]): t for t in painted}
    assert by_pos[(0, 0)].get("guessed") is not True
    assert by_pos[(7, 3)]["guessed_core"] is True
    assert by_pos[(7, 3)]["guessed"] is True


def test_gunner_can_rotate_and_fire():
    ct = FakePlayController(kind=EntityType.GUNNER, pos=(4, 4))
    ct.attackable = [(4, 1), (4, 2), (4, 3)]
    ct.rotatable = {"north", "east"}
    ct.can_fire = lambda pos: (pos.x, pos.y) == (4, 1)
    legal = legal_actions(ct)
    assert any(r["direction"] == "north" for r in legal["rotates"])
    assert {"x": 4, "y": 1} in legal["fires"]
    assert {"x": 4, "y": 2} in legal["attackable"]
    assert apply_action(ct, {"op": "rotate", "direction": "east"})["ok"] is True
    assert ct.rotated == Direction.EAST


def test_launcher_lists_adjacent_bots_and_landings():
    ct = FakePlayController(kind=EntityType.LAUNCHER, pos=(4, 4), width=10, height=10)
    ct.builders[(4, 3)] = (9, "them")
    ct.attackable = [(1, 1), (8, 8)]
    ct.launch_ok = True
    legal = legal_actions(ct)
    assert any(b["x"] == 4 and b["y"] == 3 for b in legal["launch_bots"])
    bot = next(b for b in legal["launch_bots"] if b["x"] == 4)
    assert bot["landings"]
    result = apply_action(ct, {"op": "launch", "bot_x": 4, "bot_y": 3, "x": 1, "y": 1})
    assert result["ok"] is True
    assert ct.launched[1] == Position(1, 1)


def test_committed_actions_skip_waits():
    log = [
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "spawn", "x": 4, "y": 3}},
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "wait"}},
        {"round": 1, "unit_id": 2, "unit_type": "builder_bot", "position": [4, 3],
         "action": {"op": "move", "direction": "east"}},
    ]
    actions = committed_actions_from_log(log)
    assert [a["op"] for a in actions] == ["spawn", "move"]
    assert actions[0]["unit_id"] == 1
    assert actions[1]["direction"] == "east"


def test_undo_keep_count_drops_last_or_jumps():
    assert undo_keep_count(0) is None
    assert undo_keep_count(3) == 2
    assert undo_keep_count(3, count=2) == 1
    assert undo_keep_count(3, keep=1) == 1
    assert undo_keep_count(3, keep=0) == 0
    assert undo_keep_count(3, keep=3) is None
    assert undo_keep_count(3, keep=9) is None


def _play_runtime_with_log(log, *, script=None, script_index=0):
    catalog = {
        "maps": [{"stem": "nordkap", "path": "maps/nordkap.map26"}],
    }
    runtime = PlayRuntime(
        maps=catalog,
        defaults={"seed": 1, "until": 0, "opponent": "idle", "side": "A", "vision": "unit"},
    )
    runtime.request_start({"map": "nordkap", "seed": 1})
    session = PlaySession(
        map_name="nordkap.map26",
        seed=1,
        side="A",
        opponent="idle",
        until_round=0,
        script=script or [],
        manual_turrets=False,
    )
    session.log = list(log)
    session.script_index = script_index
    runtime.session = session
    return runtime, session


def test_runtime_undo_drops_last_action_and_queues_replay():
    log = [
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "spawn", "x": 4, "y": 3}},
        {"round": 1, "unit_id": 2, "unit_type": "builder_bot", "position": [4, 3],
         "action": {"op": "move", "direction": "east"}},
    ]
    runtime, session = _play_runtime_with_log(log)
    runtime.start_event.clear()
    out = runtime.request_undo({"count": 1})
    assert out == {"ok": True, "kept": 1, "undone": 1}
    assert session.game_over is True
    assert runtime.session is None
    assert [a["op"] for a in runtime.pending_script] == ["spawn"]
    assert runtime.start_event.is_set()
    script = runtime.consume_script(None)
    assert [a["op"] for a in script] == ["spawn"]
    assert runtime.pending_script is None


def test_runtime_undo_keep_jumps_to_log_index():
    log = [
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "spawn", "x": 4, "y": 3}},
        {"round": 1, "unit_id": 2, "unit_type": "builder_bot", "position": [4, 3],
         "action": {"op": "move", "direction": "east"}},
        {"round": 1, "unit_id": 2, "unit_type": "builder_bot", "position": [5, 3],
         "action": {"op": "build", "kind": "conveyor", "x": 6, "y": 3, "direction": "east"}},
    ]
    runtime, _session = _play_runtime_with_log(log)
    out = runtime.request_undo({"keep": 1})
    assert out["ok"] is True
    assert out["kept"] == 1
    assert runtime.pending_script[0]["op"] == "spawn"


def test_runtime_undo_uses_full_script_while_rewinding():
    script = [
        {"round": 0, "unit_type": "core", "unit_id": 1, "op": "spawn", "x": 4, "y": 3},
        {"round": 1, "unit_type": "builder_bot", "unit_id": 2, "op": "move", "direction": "east"},
        {"round": 2, "unit_type": "builder_bot", "unit_id": 2, "op": "build", "kind": "harvester", "x": 5, "y": 3},
    ]
    log = [
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "spawn", "x": 4, "y": 3}},
    ]
    runtime, session = _play_runtime_with_log(log, script=script, script_index=1)
    assert session.is_rewinding() is True
    assert session.public_state()["can_undo"] is False
    out = runtime.request_undo({"count": 1})
    assert out["ok"] is True
    assert out["kept"] == 2
    assert [a["op"] for a in runtime.pending_script] == ["spawn", "move"]


def test_runtime_restart_clears_pending_undo_script():
    log = [
        {"round": 0, "unit_id": 1, "unit_type": "core", "position": [4, 4],
         "action": {"op": "spawn", "x": 4, "y": 3}},
    ]
    runtime, _session = _play_runtime_with_log(log)
    runtime.request_undo({"count": 1})
    runtime.request_restart()
    assert runtime.pending_script is None

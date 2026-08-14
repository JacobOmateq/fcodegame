"""Turn snapshot, legal-action mask, and action application for the human bot.

Kept free of I/O so unit tests can drive it with a fake Controller. The live
Player in main.py is a thin wrapper around these functions plus the play.py
sidecar.
"""
from __future__ import annotations

from typing import Any

from fcode import Direction, EntityType, Environment, GameError, Position

CARDINALS = (Direction.NORTH, Direction.EAST, Direction.SOUTH, Direction.WEST)
ALL_DIRS = tuple(d for d in Direction if d != Direction.CENTRE)

BUILD_KINDS = (
    ("conveyor", EntityType.CONVEYOR, True),
    ("splitter", EntityType.SPLITTER, True),
    ("harvester", EntityType.HARVESTER, False),
    ("barrier", EntityType.BARRIER, False),
    ("gunner", EntityType.GUNNER, True),
    ("sentinel", EntityType.SENTINEL, True),
    ("launcher", EntityType.LAUNCHER, False),
)

CONVERT_PRESETS = (10, 20, 50, 100, 200)


def enum_value(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def parse_direction(name: str | None) -> Direction | None:
    if not name:
        return None
    try:
        return Direction(name)
    except ValueError:
        return None


def parse_entity_type(name: str) -> EntityType | None:
    try:
        return EntityType(name)
    except ValueError:
        lookup = {kind.value: kind for kind in EntityType}
        return lookup.get(name)


def _safe(call, default=None):
    try:
        return call()
    except (GameError, ValueError, TypeError, AttributeError):
        return default


def _in_bounds(ct, pos: Position) -> bool:
    return 0 <= pos.x < ct.get_map_width() and 0 <= pos.y < ct.get_map_height()


def _pos_dict(pos: Position) -> dict[str, int]:
    return {"x": pos.x, "y": pos.y}


def _entity_brief(ct, entity_id: int) -> dict[str, Any] | None:
    if entity_id is None:
        return None
    kind = _safe(lambda: ct.get_entity_type(entity_id))
    pos = _safe(lambda: ct.get_position(entity_id))
    team = _safe(lambda: ct.get_team(entity_id))
    hp = _safe(lambda: ct.get_hp(entity_id))
    max_hp = _safe(lambda: ct.get_max_hp(entity_id))
    facing = _safe(lambda: ct.get_direction(entity_id))
    stored = _safe(lambda: ct.get_stored_resource(entity_id))
    brief = {
        "id": entity_id,
        "type": enum_value(kind) if kind is not None else "unknown",
        "team": enum_value(team) if team is not None else None,
        "hp": hp,
        "max_hp": max_hp,
    }
    if pos is not None:
        brief["x"] = pos.x
        brief["y"] = pos.y
    if facing is not None:
        brief["facing"] = enum_value(facing)
    if stored is not None:
        brief["stored"] = enum_value(stored)
    return brief


def _tile_info(ct, pos: Position, my_team) -> dict[str, Any]:
    env = _safe(lambda: ct.get_tile_env(pos), Environment.EMPTY)
    building_id = _safe(lambda: ct.get_tile_building_id(pos))
    bot_id = _safe(lambda: ct.get_tile_builder_bot_id(pos))
    info: dict[str, Any] = {
        "x": pos.x,
        "y": pos.y,
        "env": enum_value(env) if env is not None else "empty",
    }
    if building_id is not None:
        info["building"] = _entity_brief(ct, building_id)
    if bot_id is not None:
        info["bot"] = _entity_brief(ct, bot_id)
    return info


def _orthogonal_neighbors(ct, pos: Position) -> list[Position]:
    tiles = []
    for direction in CARDINALS:
        dest = pos.add(direction)
        if _in_bounds(ct, dest):
            tiles.append(dest)
    return tiles


def _can_build(ct, kind: EntityType, pos: Position, facing: Direction | None) -> bool:
    extra = facing if facing is not None else None
    return bool(_safe(lambda: ct.can_build(kind, pos, extra), False))


def _attack_preview(ct, pos: Position, direction: Direction, turret_type: EntityType) -> list[dict[str, int]]:
    tiles = _safe(lambda: ct.get_attackable_tiles_from(pos, direction, turret_type), []) or []
    return [_pos_dict(tile) for tile in tiles]


def _build_preview(ct, name: str, entity_type: EntityType, tile: Position, facing_name: str) -> dict[str, Any]:
    direction = parse_direction(facing_name)
    preview: dict[str, Any] = {"direction": facing_name}
    if direction is None:
        return preview
    if name in ("gunner", "sentinel"):
        preview["reach"] = _attack_preview(ct, tile, direction, entity_type)
        return preview
    if name == "conveyor":
        dest = tile.add(direction)
        preview["outputs"] = [_pos_dict(dest)] if _in_bounds(ct, dest) else []
        return preview
    if name == "splitter":
        back = direction.opposite()
        incoming = tile.add(back)
        preview["inputs"] = [_pos_dict(incoming)] if _in_bounds(ct, incoming) else []
        outputs = []
        for cardinal in CARDINALS:
            if cardinal == back:
                continue
            dest = tile.add(cardinal)
            if _in_bounds(ct, dest):
                outputs.append({**_pos_dict(dest), "direction": enum_value(cardinal)})
        preview["outputs"] = outputs
    return preview


def legal_actions(ct) -> dict[str, Any]:
    """Structured legal-action mask for the acting unit."""
    kind = ct.get_entity_type()
    pos = ct.get_position()
    legal: dict[str, Any] = {
        "wait": True,
        "skip_round": True,
        "resign": kind == EntityType.CORE,
        "self_destruct": kind == EntityType.BUILDER_BOT,
        "moves": [],
        "spawns": [],
        "builds": [],
        "attacks": [],
        "heals": [],
        "destroys": [],
        "fires": [],
        "rotates": [],
        "launch_bots": [],
        "launch_landings": [],
        "attackable": [],
        "convert_amounts": [],
    }

    if kind == EntityType.CORE:
        if _safe(lambda: ct.get_action_cooldown(), 1) == 0:
            for tile in _safe(lambda: ct.get_nearby_tiles(dist_sq=8), []):
                if _safe(lambda: ct.can_spawn(tile), False):
                    legal["spawns"].append(_pos_dict(tile))
        resources = _safe(lambda: ct.get_global_resources(), 0) or 0
        for amount in CONVERT_PRESETS:
            if amount <= resources and _safe(lambda: ct.can_convert_ammo(amount), False):
                legal["convert_amounts"].append(amount)
        if resources > 0 and resources not in legal["convert_amounts"]:
            if _safe(lambda: ct.can_convert_ammo(resources), False):
                legal["convert_amounts"].append(resources)
        return legal

    if kind == EntityType.BUILDER_BOT:
        if _safe(lambda: ct.get_move_cooldown(), 1) == 0:
            for direction in CARDINALS:
                if _safe(lambda: ct.can_move(direction), False):
                    dest = pos.add(direction)
                    legal["moves"].append({
                        "direction": enum_value(direction),
                        "x": dest.x,
                        "y": dest.y,
                    })
        action_ready = _safe(lambda: ct.get_action_cooldown(), 1) == 0
        for tile in _orthogonal_neighbors(ct, pos):
            if action_ready:
                for name, entity_type, needs_facing in BUILD_KINDS:
                    if needs_facing:
                        facings = [
                            enum_value(direction)
                            for direction in ALL_DIRS
                            if _can_build(ct, entity_type, tile, direction)
                        ]
                        if facings:
                            # Conveyors/splitters are cardinal-only in practice;
                            # still report whatever can_build accepted.
                            legal["builds"].append({
                                "kind": name,
                                "x": tile.x,
                                "y": tile.y,
                                "directions": facings,
                                "previews": {
                                    facing: _build_preview(ct, name, entity_type, tile, facing)
                                    for facing in facings
                                },
                            })
                    elif _can_build(ct, entity_type, tile, None):
                        legal["builds"].append({
                            "kind": name,
                            "x": tile.x,
                            "y": tile.y,
                            "directions": None,
                        })
                if _safe(lambda: ct.can_fire(tile), False):
                    legal["attacks"].append(_pos_dict(tile))
                if _safe(lambda: ct.can_heal(tile), False):
                    legal["heals"].append(_pos_dict(tile))
            if _safe(lambda: ct.can_destroy(tile), False):
                legal["destroys"].append(_pos_dict(tile))
        return legal

    if kind in (EntityType.GUNNER, EntityType.SENTINEL):
        for tile in _safe(lambda: ct.get_attackable_tiles(), []) or []:
            legal["attackable"].append(_pos_dict(tile))
            if _safe(lambda: ct.can_fire(tile), False):
                legal["fires"].append(_pos_dict(tile))
        if kind == EntityType.GUNNER:
            for direction in ALL_DIRS:
                if _safe(lambda: ct.can_rotate(direction), False):
                    dest = pos.add(direction)
                    legal["rotates"].append({
                        "direction": enum_value(direction),
                        "x": dest.x,
                        "y": dest.y,
                        "reach": _attack_preview(ct, pos, direction, EntityType.GUNNER),
                    })
        return legal

    if kind == EntityType.LAUNCHER:
        my_team = ct.get_team()
        attackable = list(_safe(lambda: ct.get_attackable_tiles(), []) or [])
        for tile in attackable:
            legal["attackable"].append(_pos_dict(tile))
        for direction in ALL_DIRS:
            neighbor = pos.add(direction)
            if not _in_bounds(ct, neighbor):
                continue
            bot_id = _safe(lambda: ct.get_tile_builder_bot_id(neighbor))
            if bot_id is None:
                continue
            team = _safe(lambda: ct.get_team(bot_id))
            landings = []
            for tile in attackable:
                if _safe(lambda: ct.can_launch(neighbor, tile), False):
                    landings.append(_pos_dict(tile))
            legal["launch_bots"].append({
                "x": neighbor.x,
                "y": neighbor.y,
                "team": enum_value(team) if team is not None else None,
                "friendly": team == my_team,
                "landings": landings,
            })
        seen = set()
        for bot in legal["launch_bots"]:
            for landing in bot["landings"]:
                key = (landing["x"], landing["y"])
                if key not in seen:
                    seen.add(key)
                    legal["launch_landings"].append(landing)
        return legal

    return legal


def build_snapshot(ct) -> dict[str, Any]:
    """Serialize this unit's observation for the play UI."""
    kind = ct.get_entity_type()
    pos = ct.get_position()
    team = ct.get_team()
    tiles = []
    for tile in _safe(lambda: ct.get_nearby_tiles(), []):
        tiles.append(_tile_info(ct, tile, team))
    entities = []
    for entity_id in _safe(lambda: ct.get_nearby_entities(), []):
        brief = _entity_brief(ct, entity_id)
        if brief is not None:
            entities.append(brief)
    snapshot = {
        "round": _safe(lambda: ct.get_current_round(), 0),
        "width": ct.get_map_width(),
        "height": ct.get_map_height(),
        "resources": _safe(lambda: ct.get_global_resources(), 0),
        "ammo": _safe(lambda: ct.get_global_ammo(), 0),
        "unit_count": _safe(lambda: ct.get_unit_count(), 1),
        "unit": {
            "id": ct.get_id(),
            "type": enum_value(kind),
            "team": enum_value(team),
            "x": pos.x,
            "y": pos.y,
            "hp": _safe(lambda: ct.get_hp()),
            "max_hp": _safe(lambda: ct.get_max_hp()),
            "action_cooldown": _safe(lambda: ct.get_action_cooldown(), 0),
            "move_cooldown": _safe(lambda: ct.get_move_cooldown(), 0),
            "facing": enum_value(facing) if (facing := _safe(lambda: ct.get_direction())) else None,
        },
        "tiles": tiles,
        "entities": entities,
        "legal": legal_actions(ct),
        "vision_radius_sq": _safe(lambda: ct.get_vision_radius_sq()),
        "costs": {
            "conveyor": _safe(lambda: ct.get_conveyor_cost()),
            "splitter": _safe(lambda: ct.get_splitter_cost()),
            "harvester": _safe(lambda: ct.get_harvester_cost()),
            "barrier": _safe(lambda: ct.get_barrier_cost()),
            "gunner": _safe(lambda: ct.get_gunner_cost()),
            "sentinel": _safe(lambda: ct.get_sentinel_cost()),
            "launcher": _safe(lambda: ct.get_launcher_cost()),
            "builder_bot": _safe(lambda: ct.get_builder_bot_cost()),
            "rotate": 10,
        },
    }
    return snapshot


def apply_action(ct, action: dict[str, Any] | None) -> dict[str, Any]:
    """Execute a UI/script action. Never raises; illegal ops become wait."""
    action = action or {"op": "wait"}
    op = action.get("op") or "wait"
    if op in ("wait", "skip_round", "skip_until", "auto"):
        return {"ok": True, "op": op if op == "auto" else "wait"}

    pos = ct.get_position()
    target = _action_position(action)

    try:
        if op == "spawn":
            if target is None or not ct.can_spawn(target):
                return {"ok": False, "op": op, "error": "cannot spawn there"}
            ct.spawn_builder(target)
        elif op == "move":
            direction = parse_direction(action.get("direction"))
            if direction is None or not ct.can_move(direction):
                return {"ok": False, "op": op, "error": "cannot move that way"}
            ct.move(direction)
            target = pos.add(direction)
        elif op == "build":
            kind = parse_entity_type(action.get("kind") or "")
            facing = parse_direction(action.get("direction"))
            if kind is None or target is None:
                return {"ok": False, "op": op, "error": "missing build target"}
            extra = facing
            if not ct.can_build(kind, target, extra):
                return {"ok": False, "op": op, "error": f"cannot build {enum_value(kind)}"}
            ct.build(kind, target, extra)
        elif op == "attack":
            if target is None or not ct.can_fire(target):
                return {"ok": False, "op": op, "error": "cannot attack there"}
            ct.fire(target)
        elif op == "fire":
            if target is None or not ct.can_fire(target):
                return {"ok": False, "op": op, "error": "cannot fire there"}
            ct.fire(target)
        elif op == "heal":
            if target is None or not ct.can_heal(target):
                return {"ok": False, "op": op, "error": "cannot heal there"}
            ct.heal(target)
        elif op == "destroy":
            if target is None or not ct.can_destroy(target):
                return {"ok": False, "op": op, "error": "cannot destroy there"}
            ct.destroy(target)
        elif op == "convert_ammo":
            amount = int(action.get("amount") or 0)
            if amount <= 0 or not ct.can_convert_ammo(amount):
                return {"ok": False, "op": op, "error": "cannot convert that amount"}
            ct.convert_ammo(amount)
        elif op == "rotate":
            direction = parse_direction(action.get("direction"))
            if direction is None or not ct.can_rotate(direction):
                return {"ok": False, "op": op, "error": "cannot rotate that way"}
            ct.rotate(direction)
        elif op == "launch":
            bot_pos = _pair_position(action.get("bot_x"), action.get("bot_y"))
            if bot_pos is None or target is None or not ct.can_launch(bot_pos, target):
                return {"ok": False, "op": op, "error": "cannot launch there"}
            ct.launch(bot_pos, target)
        elif op == "self_destruct":
            ct.self_destruct()
        elif op == "resign":
            ct.resign(action.get("message") or "human opening ended")
        else:
            return {"ok": False, "op": op, "error": f"unknown op {op}"}
    except GameError as exc:
        return {"ok": False, "op": op, "error": str(exc)}

    _mark_action(ct, pos, target)
    result = {"ok": True, "op": op}
    if target is not None:
        result["x"] = target.x
        result["y"] = target.y
    return result


def _action_position(action: dict[str, Any]) -> Position | None:
    return _pair_position(action.get("x"), action.get("y"))


def _pair_position(x, y) -> Position | None:
    if x is None or y is None:
        return None
    try:
        return Position(int(x), int(y))
    except (TypeError, ValueError):
        return None


def _mark_action(ct, origin: Position, target: Position | None) -> None:
    _safe(lambda: ct.draw_indicator_dot(origin, 80, 255, 120))
    if target is not None and target != origin:
        _safe(lambda: ct.draw_indicator_line(origin, target, 80, 255, 120))
        _safe(lambda: ct.draw_indicator_dot(target, 255, 200, 60))


def select_script_action(
    actions: list[dict[str, Any]],
    index: int,
    round_num: int,
    unit_type: str,
    unit_id: int,
    position: tuple[int, int],
) -> tuple[dict[str, Any], int]:
    """Return the next scripted action for this unit-turn, and the new index.

    Actions are consumed in recorded order. A wait is returned (without
    consuming) when the next record is for a later round or a different unit.
    Stale earlier-round records are skipped.
    """
    i = index
    while i < len(actions) and int(actions[i].get("round", 0)) < round_num:
        i += 1
    if i >= len(actions):
        return {"op": "wait"}, i
    nxt = actions[i]
    if int(nxt.get("round", 0)) > round_num:
        return {"op": "wait"}, i
    if nxt.get("unit_type") and nxt["unit_type"] != unit_type:
        return {"op": "wait"}, i
    recorded_id = nxt.get("unit_id")
    if recorded_id is not None and int(recorded_id) != int(unit_id):
        return {"op": "wait"}, i
    recorded_pos = nxt.get("position")
    if recorded_pos is not None and tuple(recorded_pos) != tuple(position):
        return {"op": "wait"}, i
    return dict(nxt), i + 1


def auto_turret_action(ct) -> bool:
    """Fire a gunner/sentinel if a legal enemy tile is in line. Return True if fired."""
    kind = ct.get_entity_type()
    my_team = ct.get_team()
    if kind == EntityType.GUNNER:
        target = _safe(lambda: ct.get_gunner_target())
        if target is not None and _tile_has_enemy(ct, target, my_team) and _safe(lambda: ct.can_fire(target), False):
            ct.fire(target)
            _mark_action(ct, ct.get_position(), target)
            return True
        return False
    if kind == EntityType.SENTINEL:
        origin = ct.get_position()
        tiles = _safe(lambda: ct.get_attackable_tiles(), []) or []
        tiles = sorted(tiles, key=lambda tile: origin.distance_squared(tile))
        for tile in tiles:
            if _tile_has_enemy(ct, tile, my_team) and _safe(lambda: ct.can_fire(tile), False):
                ct.fire(tile)
                _mark_action(ct, origin, tile)
                return True
    return False


def _tile_has_enemy(ct, pos: Position, my_team) -> bool:
    building_id = _safe(lambda: ct.get_tile_building_id(pos))
    if building_id is not None and _safe(lambda: ct.get_team(building_id)) != my_team:
        return True
    bot_id = _safe(lambda: ct.get_tile_builder_bot_id(pos))
    if bot_id is not None and _safe(lambda: ct.get_team(bot_id)) != my_team:
        return True
    return False

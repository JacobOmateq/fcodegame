"""Human-controlled bot. Speaks to play.py over HTTP.

Each unit — core, builders, gunners, sentinels, and launchers — posts its
observation and waits for one action. If the sidecar is missing, the unit
waits so a stray `fcode run human idle` does not hang or crash.
"""
from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from fcode import GameError

from protocol import apply_action, auto_turret_action, build_snapshot

_SESSION_ENV = "FCODE_PLAY_SESSION"
_URL_ENV = "FCODE_PLAY_URL"
_DEFAULT_SESSION = Path(__file__).resolve().parents[2] / ".play_session"


class Player:
    def run(self, ct) -> None:
        try:
            self._run(ct)
        except GameError:
            return

    def _run(self, ct) -> None:
        session = _load_session()
        snapshot = build_snapshot(ct)
        action = _request_action(session, snapshot)
        if action.get("op") == "auto":
            auto_turret_action(ct)
            return
        result = apply_action(ct, action)
        # Convert ammo / destroy do not have to end the turn. Ask again when
        # the sidecar says so, so an opening can convert then spawn.
        while result.get("ok") and action.get("op") in ("convert_ammo", "destroy") and not action.get("done"):
            snapshot = build_snapshot(ct)
            snapshot["continued"] = True
            action = _request_action(session, snapshot)
            if not action or action.get("op") in ("wait", "skip_round", "auto", None):
                if action and action.get("op") == "auto":
                    auto_turret_action(ct)
                break
            result = apply_action(ct, action)


def _load_session() -> dict:
    path = Path(os.environ.get(_SESSION_ENV, _DEFAULT_SESSION))
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text())
        except Exception:
            data = {}
    url = os.environ.get(_URL_ENV)
    if url:
        data["url"] = url
    return data


def _request_action(session: dict, snapshot: dict) -> dict:
    url = session.get("url")
    if not url:
        return {"op": "wait"}
    payload = json.dumps(snapshot).encode("utf-8")
    request = urllib.request.Request(
        url.rstrip("/") + "/api/turn",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=3600) as response:
            body = json.loads(response.read().decode("utf-8"))
    except Exception:
        return {"op": "wait"}
    if not isinstance(body, dict):
        return {"op": "wait"}
    return body

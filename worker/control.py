"""Local pause switch shared by worker processes on this machine.

The flag lives in data/worker_control.json. It is not a database setting and
does not require the dashboard. A missing file means processing is running.
"""

import json

from app.config import PROJECT_ROOT

CONTROL_PATH = PROJECT_ROOT / "data" / "worker_control.json"


def is_paused() -> bool:
    if not CONTROL_PATH.exists():
        return False
    try:
        payload = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return False
    return bool(isinstance(payload, dict) and payload.get("paused"))


def set_paused(paused: bool) -> None:
    CONTROL_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONTROL_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"paused": paused}), encoding="utf-8")
    temporary.replace(CONTROL_PATH)

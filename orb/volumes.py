import json
import logging
from pathlib import Path

from orb.engine_wire import hold_lock
from orb.finite import is_finite
from orb.state import config_root, read_json, write_json

log = logging.getLogger("orb")

VOLUME_MIN, VOLUME_MAX, VOLUME_NORMAL = 0.5, 3.0, 1.0
LOCK_WAIT_S = 2.0


def clamp_volume(value: float) -> float:
    return round(min(VOLUME_MAX, max(VOLUME_MIN, float(value))), 2)


def volumes_path(home: Path) -> Path:
    return config_root(home) / "volumes.json"


def voice_key(configured, current: str | None) -> str:
    if configured is None:
        return current or ""
    return configured if isinstance(configured, str) else json.dumps(configured, sort_keys=True)


def volume_for(home: Path, engine: str, voice: str) -> float:
    voices = (read_json(volumes_path(home)) or {}).get(engine)
    value = voices.get(voice) if isinstance(voices, dict) else None
    return clamp_volume(value) if is_finite(value) else VOLUME_NORMAL


def save_volume(home: Path, engine: str, voice: str, volume: float) -> None:
    path = volumes_path(home)
    lock = hold_lock(path.with_suffix(".lock"), LOCK_WAIT_S)
    if lock is None:
        log.warning("the volume of %s was not saved: another orb kept %s locked", voice or engine, path.name)
        return
    with lock:
        saved = read_json(path) or {}
        voices = saved.get(engine) if isinstance(saved.get(engine), dict) else {}
        write_json(path, {**saved, engine: {**voices, voice: clamp_volume(volume)}})

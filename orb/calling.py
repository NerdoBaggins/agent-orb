import json
from pathlib import Path

from orb.call import Record, record_data, record_from
from orb.config import ConfigError
from orb.state import config_root, write_json


def record_path(home: Path) -> Path:
    return config_root(home) / "call.json"


def read_record(home: Path) -> Record:
    path = record_path(home)
    try:
        return record_from(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return record_from({})
    except (OSError, ValueError) as e:
        raise ConfigError(f"call record {path} cannot be used: {e}")


def write_record(home: Path, record: Record) -> None:
    path = record_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, record_data(record))

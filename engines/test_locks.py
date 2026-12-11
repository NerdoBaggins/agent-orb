import json
import re
import tomllib
from pathlib import Path

import pytest

ENGINES = Path(__file__).parent
SCRIPT_BLOCK = re.compile(r"^# /// script\n(.*?)^# ///$", re.MULTILINE | re.DOTALL)


def normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def inline_dependencies(engine: Path) -> set[str]:
    block = SCRIPT_BLOCK.search(engine.read_text(encoding="utf-8")).group(1)
    metadata = tomllib.loads("\n".join(line.removeprefix("#").removeprefix(" ") for line in block.splitlines()))
    return {normal(re.match(r"[A-Za-z0-9_.-]+", dep).group(0)) for dep in metadata.get("dependencies", [])}


DEPENDENT = sorted(p for p in ENGINES.glob("*/*/engine.py") if inline_dependencies(p))


@pytest.mark.parametrize("engine", DEPENDENT, ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}")
def test_an_engine_with_dependencies_runs_only_from_a_lock_that_names_them(engine):
    lock = engine.with_name("engine.py.lock")
    assert lock.is_file()
    locked = tomllib.loads(lock.read_text(encoding="utf-8"))["manifest"]["requirements"]
    assert {normal(r["name"]) for r in locked} == inline_dependencies(engine)
    assert "--locked" in json.loads(engine.with_name("engine.json").read_text(encoding="utf-8"))["run"]


def test_every_shipped_engine_that_downloads_packages_is_checked():
    assert {f"{p.parent.parent.name}/{p.parent.name}" for p in DEPENDENT} >= {
        "capture/livekit", "stt/moonshine", "tts/kokoro", "vad/silero", "voiceprint/resemblyzer"}

import subprocess
import sys
import time
from pathlib import Path

from conftest import BROWSER_SLOTS, try_lock

ROOT_CONFTEST = Path(__file__).parent.parent / "conftest.py"
SHARED_SLOTS = 'SLOTS_DIR = Path(tempfile.gettempdir()) / "agent-orb-browser-slots"'
WORKERS = BROWSER_SLOTS + 2
HELD = """
import asyncio
import time

import pytest
from playwright.async_api import async_playwright

pytestmark = pytest.mark.browser


async def connect():
    async with async_playwright() as p:
        with pytest.raises(Exception):
            await p.chromium.connect("ws://127.0.0.1:1")


@pytest.mark.parametrize("n", range({workers}))
def test_holds_a_browser(n):
    asyncio.run(connect())
    start = time.time()
    time.sleep(3)
    with open({out!r}, "a", encoding="utf-8") as f:
        f.write(f"{{start}} {{time.time()}}\\n")
"""


def most_at_once(spans):
    edges = sorted([(start, 1) for start, _ in spans] + [(end, -1) for _, end in spans])
    level = peak = 0
    for _, step in edges:
        level += step
        peak = max(peak, level)
    return peak


def test_more_workers_than_slots_never_hold_more_browsers_than_slots(pytester, tmp_path):
    out = tmp_path / "spans.txt"
    conftest = ROOT_CONFTEST.read_text(encoding="utf-8")
    assert SHARED_SLOTS in conftest
    pytester.makeconftest(conftest.replace(SHARED_SLOTS, f"SLOTS_DIR = Path({str(tmp_path / 'slots')!r})"))
    pytester.makepyfile(test_held=HELD.format(workers=WORKERS, out=str(out)))
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-n", str(WORKERS))
    result.assert_outcomes(passed=WORKERS)
    spans = [tuple(map(float, line.split())) for line in out.read_text(encoding="utf-8").splitlines()]
    assert most_at_once(spans) <= BROWSER_SLOTS


HOLDER = """
import sys, time
from pathlib import Path
from conftest import browser_slot
with browser_slot(Path(sys.argv[1]), slots=1):
    print("held", flush=True)
    time.sleep(60)
"""


def taken(folder):
    with open(folder / "slot0", "a+b") as slot:
        slot.seek(0)
        return not try_lock(slot)


def test_a_slot_held_by_a_killed_process_is_free_again(tmp_path):
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(tmp_path)], cwd=ROOT_CONFTEST.parent, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert taken(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    deadline = time.monotonic() + 10
    while taken(tmp_path) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not taken(tmp_path)

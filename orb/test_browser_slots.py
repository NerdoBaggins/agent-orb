from pathlib import Path

from conftest import BROWSER_SLOTS

ROOT_CONFTEST = Path(__file__).parent.parent / "conftest.py"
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
    pytester.makeconftest(ROOT_CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(test_held=HELD.format(workers=WORKERS, out=str(out)))
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", "-n", str(WORKERS))
    result.assert_outcomes(passed=WORKERS)
    spans = [tuple(map(float, line.split())) for line in out.read_text(encoding="utf-8").splitlines()]
    assert most_at_once(spans) <= BROWSER_SLOTS

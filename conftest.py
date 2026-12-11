import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from playwright._impl.browser_type import BrowserType

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

pytest_plugins = ["pytester"]

STARTS_A_BROWSER = ("launch", "launch_persistent_context", "connect", "connect_over_cdp")
running = {}


def refused_unless_marked(name):
    start = getattr(BrowserType, name)

    async def guarded(self, *args, **kwargs):
        item = running.get("item")
        if item is not None and item.get_closest_marker("browser") is None:
            pytest.fail(f"{item.nodeid} started a browser without the browser marker: give its module pytestmark = pytest.mark.browser")
        running["started"] = True
        return await start(self, *args, **kwargs)

    return guarded


for name in STARTS_A_BROWSER:
    setattr(BrowserType, name, refused_unless_marked(name))


BROWSER_SLOTS = 4
SLOTS_DIR = Path(tempfile.gettempdir()) / "agent-orb-browser-slots"


def try_lock(slot):
    try:
        if sys.platform == "win32":
            msvcrt.locking(slot.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextmanager
def browser_slot(folder=SLOTS_DIR, slots=BROWSER_SLOTS):
    folder.mkdir(exist_ok=True)
    while True:
        for i in range(slots):
            slot = open(folder / f"slot{i}", "a+b")
            slot.seek(0)
            if try_lock(slot):
                with slot:
                    yield
                return
            slot.close()
        time.sleep(0.05)


@pytest.fixture(scope="session", autouse=True)
def uv_cache_in_basetemp(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("UV_CACHE_DIR", str(tmp_path_factory.mktemp("uv-cache")))
        yield


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    running.update(item=item, started=False)
    try:
        if item.get_closest_marker("browser") is None:
            return (yield)
        with browser_slot():
            return (yield)
    finally:
        running.clear()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    result = yield
    if item.get_closest_marker("browser") is not None and not running.get("started"):
        pytest.fail(f"{item.nodeid} has the browser marker but started no browser: move it to a module without the marker")
    return result

import asyncio

import pytest
from aiohttp import web

from orb.test_server import TOKEN, make

pytestmark = [pytest.mark.browser, pytest.mark.timeout(60)]

pytest.importorskip("playwright.async_api")

from orb.test_panel_bridge import SNAPSHOT_APPLIED, browser, playwright  # noqa: E402

IDLE_SESSION = {"type": "session", "busy": False, "doing": None, "feed": [], "order": [], "unread": 0}


async def handled_so_far(server, page, marker):
    await server.notify("info", marker)
    await page.wait_for_function("(marker) => document.getElementById('notice').textContent === marker", arg=marker, timeout=5000)


async def caption_after_stop_and_end(tmp_path, start, end):
    server = make(tmp_path, voice=True)
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.port = site._server.sockets[0].getsockname()[1]
    try:
        async with playwright.async_playwright() as p:
            b = await browser(p)
            page = await b.new_page()
            await page.goto(f"http://127.0.0.1:{server.port}/?token={TOKEN}")
            await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
            await server.broadcast(start)
            await handled_so_far(server, page, "the turn started")
            await page.click("#stop")
            stopping = await page.text_content("#caption")
            await server.broadcast(end)
            await handled_so_far(server, page, "the turn ended")
            ended = await page.text_content("#caption")
            await b.close()
    finally:
        await runner.cleanup()
    return stopping, ended


@pytest.mark.parametrize("start, end", [
    ({"type": "state", "state": "thinking"}, {"type": "state", "state": "idle"}),
    ({**IDLE_SESSION, "busy": True}, IDLE_SESSION),
], ids=["orb turn", "outside turn"])
def test_a_turn_ending_after_stop_clears_the_stopping_caption_before_the_stop_timer(tmp_path, start, end):
    stopping, ended = asyncio.run(caption_after_stop_and_end(tmp_path, start, end))
    assert stopping == "stopping…"
    assert ended != "stopping…"

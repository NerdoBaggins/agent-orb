import asyncio
import base64
import contextlib

import pytest
from aiohttp import ClientSession, web

from orb.test_server import TOKEN, make
from orb.test_server_widgets import installed_widget

pytestmark = [pytest.mark.browser, pytest.mark.timeout(90)]

pytest.importorskip("playwright.async_api")

from orb.test_panel_bridge import browser, playwright  # noqa: E402

OPENER = """<!doctype html><body style="margin:0;padding:0">
<button id="go" style="width:60px;height:30px" onclick="open_('detail.html')">go</button>
<button id="out" style="width:60px;height:30px" onclick="open_('../other/index.html')">out</button>
<div id="said"></div>
<script>function open_(file, title = "Standup") {
  return orb.popout(file, {title}).then(() => { said.textContent = "opened"; }, (e) => { said.textContent = e.message; });
}</script></body>"""
DETAIL = """<!doctype html><html><head></head><body style="margin:0">
<h1 id="title">no data</h1><div id="state"></div><div id="reply"></div>
<button id="send">send</button><button id="speak">speak</button><button id="again">again</button>
<script>
  orb.on("data", (d) => { title.textContent = d.title; });
  orb.on("state", (s) => { state.textContent = s; });
  send.onclick = () => orb.send("about this").then((r) => { reply.textContent = r; });
  speak.onclick = () => orb.speak("a long sentence to read ".repeat(40));
  again.onclick = () => orb.popout("detail.html", {title: "From the pop-out"});
</script></body></html>"""
AFTER_POPOUT = {
    "send": "orb.send('after the popout', {speak: false})",
    "speak": "orb.speak('after the popout')",
    "command": "orb.command('compact').catch((e) => { document.body.dataset.refused = e.message; })",
}
NOT_ITS_FILE = "orb.popout shows one of the page's own .html files"
UNCLICKED = """<!doctype html><body><script>setInterval(() => {
  parent.postMessage({ orb: "popout", id: Math.random(), file: "detail.html" }, "*");
}, 50);</script></body>"""


@contextlib.asynccontextmanager
async def orb_with_widget(tmp_path, html=OPENER):
    server = make(tmp_path, voice=True)
    folder = installed_widget(server, html=html, size={"width": 200, "height": 100})
    (folder / "detail.html").write_text(DETAIL, encoding="utf-8")
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.port = site._server.sockets[0].getsockname()[1]
    try:
        async with playwright.async_playwright() as p:
            b = await browser(p)
            page = await b.new_page(viewport={"width": 1400, "height": 900})
            await page.goto(f"http://127.0.0.1:{server.port}/?token={TOKEN}")
            await page.wait_for_timeout(500)
            await turn(server, "widget", {"name": "context", "on": True})
            await page.wait_for_selector(".widget iframe")
            await page.wait_for_timeout(500)
            yield server, page
            await b.close()
    finally:
        await runner.cleanup()


async def turn(server, path, body):
    async with ClientSession() as s:
        await s.post(f"http://127.0.0.1:{server.port}/{path}", params={"token": TOKEN}, json=body)


def opener(page):
    return next(f for f in page.frames if f.url.endswith("/context/index.html"))


async def shown(popup, title="Standup"):
    for _ in range(100):
        for frame in popup.frames:
            with contextlib.suppress(playwright.Error):
                if frame is not popup.main_frame and await frame.evaluate("document.getElementById('title')?.textContent") == title:
                    return frame
        await asyncio.sleep(0.1)
    pytest.fail(f"the window never showed {title!r}")


async def pop_out(page):
    async with page.expect_popup() as opening:
        await opener(page).click("#go")
    popup = await opening.value
    return popup, await shown(popup)


async def text_becomes(frame, selector, text):
    await frame.wait_for_function("([s, t]) => document.querySelector(s).textContent === t", arg=[selector, text])


async def gone(popup):
    for _ in range(50):
        if popup.is_closed():
            return True
        await asyncio.sleep(0.1)
    return False


def run(check):
    async def go(tmp_path, **kw):
        async with orb_with_widget(tmp_path, **kw) as (server, page):
            await check(server, page)

    return go


def test_a_click_opens_the_pages_file_in_a_window_with_the_data_the_api_and_the_openers_sandbox(tmp_path):
    async def check(server, page):
        popup, frame = await pop_out(page)
        await text_becomes(opener(page), "#said", "opened")
        sandbox = "document.querySelector('iframe').sandbox.value"
        assert await popup.evaluate(sandbox) == await page.evaluate(sandbox)
        assert await frame.evaluate("self.origin") == "null"
        assert await frame.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--orb-bg').trim()") != ""
        await server.set_state("thinking")
        await text_becomes(frame, "#state", "thinking")

    asyncio.run(run(check)(tmp_path))


def test_a_window_opened_while_the_orb_is_busy_starts_with_that_state_and_has_the_keyboard_in_its_page(tmp_path):
    async def check(server, page):
        await server.set_state("thinking")
        popup, frame = await pop_out(page)
        await text_becomes(frame, "#state", "thinking")
        await popup.wait_for_function("document.activeElement.tagName === 'IFRAME'")

    asyncio.run(run(check)(tmp_path))


def test_a_send_from_the_window_is_marked_as_the_openers_and_gets_its_reply(tmp_path):
    async def check(server, page):
        _, frame = await pop_out(page)
        await frame.click("#send")
        await page.wait_for_timeout(500)
        assert [text for text, _ in server.link.sent] == ['[sent by the orb widget "context", not spoken] about this']
        await turn(server, "reply", {"req": server.link.sent[0][1], "text": "It is short."})
        await text_becomes(frame, "#reply", "It is short.")

    asyncio.run(run(check)(tmp_path))


def test_a_page_nobody_clicked_opens_no_window_though_another_page_was_clicked(tmp_path):
    async def check(server, page):
        await turn(server, "panel", {"name": "p", "title": "p", "files": {"index.html": base64.b64encode(b"<button id=b>b</button>").decode()}})
        await page.wait_for_selector("iframe.panel-body")
        panel = next(f for f in page.frames if f.url.endswith("/p/index.html"))
        await panel.click("#b")
        await page.wait_for_timeout(500)
        assert page.context.pages == [page]

    asyncio.run(run(check)(tmp_path, html=UNCLICKED))


def test_later_clicks_and_a_call_from_the_window_reuse_the_one_window(tmp_path):
    async def check(server, page):
        popups = []
        page.on("popup", lambda popup: popups.append(popup))
        popup, frame = await pop_out(page)
        await frame.click("#again")
        await shown(popup, "From the pop-out")
        await opener(page).click("#go")
        await shown(popup)
        assert len(popups) == 1

    asyncio.run(run(check)(tmp_path))


def test_a_window_the_user_reloaded_works_again_at_the_next_click(tmp_path):
    async def check(server, page):
        popup, _ = await pop_out(page)
        await popup.reload()
        await on_go(opener(page), "() => open_('detail.html', 'Again')")
        await opener(page).click("#go")
        frame = await shown(popup, "Again")
        await frame.click("#send")
        await page.wait_for_timeout(500)
        assert len(server.link.sent) == 1

    asyncio.run(run(check)(tmp_path))


def test_a_file_outside_the_pages_folder_is_refused_and_opens_nothing(tmp_path):
    async def check(server, page):
        popups = []
        page.on("popup", lambda popup: popups.append(popup))
        await opener(page).click("#out")
        await text_becomes(opener(page), "#said", NOT_ITS_FILE)
        assert popups == []

    asyncio.run(run(check)(tmp_path))


def test_a_window_the_browser_refuses_rejects_the_call(tmp_path):
    async def check(server, page):
        await page.evaluate("window.open = () => null")
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", "the pop-out window was blocked")

    asyncio.run(run(check)(tmp_path))


def test_escape_in_the_window_ends_speech_first_and_then_closes_it_without_ending_a_turn(tmp_path):
    async def check(server, page):
        popup, frame = await pop_out(page)
        server.tts.seconds_per_word = 0.5
        await frame.click("#speak")
        await text_becomes(frame, "#state", "speaking")
        await popup.keyboard.press("Escape")
        await text_becomes(frame, "#state", "idle")
        assert not popup.is_closed()
        await frame.click("#send")
        await text_becomes(frame, "#state", "thinking")
        with contextlib.suppress(playwright.Error):
            await popup.keyboard.press("Escape")
        assert await gone(popup)
        await page.wait_for_timeout(500)
        assert server.state == "thinking"
        assert server.pending

    asyncio.run(run(check)(tmp_path))


def test_escape_on_the_window_itself_closes_it(tmp_path):
    async def check(server, page):
        popup, _ = await pop_out(page)
        await popup.evaluate("document.activeElement.blur()")
        with contextlib.suppress(playwright.Error):
            await popup.keyboard.press("Escape")
        assert await gone(popup)

    asyncio.run(run(check)(tmp_path))


async def on_go(frame, handler):
    await frame.evaluate(f"() => {{ document.getElementById('go').onclick = {handler}; }}")


async def popout_then(frame, call):
    await frame.evaluate(f"""() => {{
      const b = document.body.appendChild(document.createElement("button"));
      b.id = "both";
      b.textContent = "both";
      b.style.cssText = "position:fixed;right:0;bottom:0";
      b.onclick = () => {{ orb.popout("detail.html", {{title: "Standup"}}); {call}; }};
    }}""")
    await frame.click("#both")


async def reaches_the_server(server, frame, call):
    if call == "send":
        assert [text.endswith("after the popout") for text, _ in server.link.sent] == [True]
    elif call == "speak":
        assert server.tts.rendered == ["after the popout"]
    else:
        refused = await frame.evaluate("document.body.dataset.refused || ''")
        assert "click or key press" not in refused


@pytest.mark.parametrize("call", AFTER_POPOUT)
def test_a_call_made_after_popout_in_the_click_that_opens_the_window_is_not_lost(tmp_path, call):
    async def check(server, page):
        async with page.expect_popup():
            await popout_then(opener(page), AFTER_POPOUT[call])
        await page.wait_for_timeout(1000)
        await reaches_the_server(server, opener(page), call)

    asyncio.run(run(check)(tmp_path))


def test_a_send_made_after_popout_by_the_page_the_window_is_about_to_replace_reaches_the_session(tmp_path):
    async def check(server, page):
        popup, frame = await pop_out(page)
        await popout_then(frame, AFTER_POPOUT["send"])
        await page.wait_for_timeout(1000)
        await reaches_the_server(server, None, "send")

    asyncio.run(run(check)(tmp_path))


def test_a_second_popout_in_the_click_that_opens_the_window_is_the_one_shown(tmp_path):
    async def check(server, page):
        await on_go(opener(page), "() => { open_('detail.html', 'first'); open_('detail.html', 'second'); }")
        async with page.expect_popup() as opening:
            await opener(page).click("#go")
        await shown(await opening.value, "second")
        await text_becomes(opener(page), "#said", "opened")
        assert len(page.context.pages) == 2

    asyncio.run(run(check)(tmp_path))


def test_a_file_the_page_does_not_have_is_refused_and_opens_nothing(tmp_path):
    async def check(server, page):
        popups = []
        page.on("popup", lambda popup: popups.append(popup))
        await on_go(opener(page), "() => open_('nope.html')")
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", NOT_ITS_FILE)
        assert popups == []

    asyncio.run(run(check)(tmp_path))


def test_a_call_waits_on_no_request_to_the_server(tmp_path):
    async def check(server, page):
        async def never(route):
            await asyncio.Event().wait()

        await page.route("**/detail.html?popout=1", lambda route: never(route) if route.request.method == "HEAD" else route.continue_())
        async with page.expect_popup(timeout=5000):
            await opener(page).click("#go")
        await text_becomes(opener(page), "#said", "opened")

    asyncio.run(run(check)(tmp_path))


def test_a_malformed_name_is_refused_and_leaves_later_calls_working(tmp_path):
    async def check(server, page):
        await on_go(opener(page), "() => open_('\\ud800.html')")
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", NOT_ITS_FILE)
        await on_go(opener(page), "() => open_('detail.html')")
        async with page.expect_popup(timeout=5000):
            await opener(page).click("#go")

    asyncio.run(run(check)(tmp_path))


def test_a_click_after_the_orb_said_it_is_stopping_opens_no_window(tmp_path):
    async def check(server, page):
        popups = []
        page.on("popup", lambda popup: popups.append(popup))
        await server.broadcast({"type": "closing"})
        await page.wait_for_timeout(300)
        await opener(page).click("#go")
        await page.wait_for_timeout(1000)
        assert popups == []

    asyncio.run(run(check)(tmp_path))


def test_a_page_closed_before_its_window_is_opened_gets_none(tmp_path):
    async def check(server, page):
        popups = []
        page.on("popup", lambda popup: popups.append(popup))
        await page.evaluate(DELAY_DEFERRED_WORK)
        await opener(page).click("#go")
        await turn(server, "widget", {"name": "context", "on": False})
        await page.wait_for_selector(".widget", state="detached")
        await page.wait_for_timeout(2500)
        assert popups == []

    asyncio.run(run(check)(tmp_path))


def test_a_panel_shown_again_with_another_file_can_pop_it_out(tmp_path):
    async def check(server, page):
        async def show(**files):
            encoded = {f"{name}.html": base64.b64encode(text.encode()).decode() for name, text in files.items()}
            await turn(server, "panel", {"name": "report", "title": "report", "files": encoded})
            await page.wait_for_timeout(1000)

        await show(index=OPENER)
        await show(index=OPENER, detail=DETAIL)
        panel = next(f for f in page.frames if "/report/index.html" in f.url)
        async with page.expect_popup(timeout=5000) as opening:
            await panel.click("#go")
        await shown(await opening.value)

    asyncio.run(run(check)(tmp_path))


async def reloaded(page):
    popup, _ = await pop_out(page)
    await popup.reload()
    await page.wait_for_timeout(500)
    return popup


DELAY_DEFERRED_WORK = """() => {
  const later = window.setTimeout;
  window.setTimeout = (fn, ms, ...rest) => later(fn, ms === 0 ? 2000 : ms, ...rest);
}"""


def test_a_state_change_before_a_reloaded_window_is_redrawn_raises_no_error(tmp_path):
    async def check(server, page):
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        await page.evaluate(DELAY_DEFERRED_WORK)
        await reloaded(page)
        await server.set_state("thinking")
        await page.wait_for_function("document.body.dataset.state === 'thinking'")
        await page.wait_for_timeout(300)
        assert errors == []

    asyncio.run(run(check)(tmp_path))


def test_a_reloaded_window_shows_its_page_again_with_its_data(tmp_path):
    async def check(server, page):
        popup = await reloaded(page)
        await shown(popup)

    asyncio.run(run(check)(tmp_path))


def test_escape_still_closes_a_reloaded_window(tmp_path):
    async def check(server, page):
        popup = await reloaded(page)
        await popup.evaluate("document.activeElement.blur()")
        with contextlib.suppress(playwright.Error):
            await popup.keyboard.press("Escape")
        assert await gone(popup)

    asyncio.run(run(check)(tmp_path))


async def widget_off(server, page):
    await turn(server, "widget", {"name": "context", "on": False})


async def orb_reloaded(server, page):
    await page.reload()


async def orb_stopping(server, page):
    await server.broadcast({"type": "closing"})


@pytest.mark.parametrize("end", [widget_off, orb_reloaded, orb_stopping])
def test_the_window_closes_with_what_runs_it(tmp_path, end):
    async def check(server, page):
        popup, _ = await pop_out(page)
        await end(server, page)
        assert await gone(popup)

    asyncio.run(run(check)(tmp_path))


def test_a_panels_window_closes_when_the_panel_does(tmp_path):
    async def check(server, page):
        files = {name: base64.b64encode(text.encode()).decode() for name, text in (("index.html", OPENER), ("detail.html", DETAIL))}
        await turn(server, "panel", {"name": "report", "title": "report", "files": files})
        await page.wait_for_selector("iframe.panel-body")
        await page.wait_for_timeout(500)
        panel = next(f for f in page.frames if f.url.endswith("/report/index.html"))
        async with page.expect_popup() as opening:
            await panel.click("#go")
        popup = await opening.value
        frame = await shown(popup)
        await frame.click("#send")
        await page.wait_for_timeout(500)
        assert [text for text, _ in server.link.sent] == ['[sent by the orb panel "report", not spoken] about this']
        await turn(server, "panel/close", {"name": "report"})
        assert await gone(popup)

    asyncio.run(run(check)(tmp_path))

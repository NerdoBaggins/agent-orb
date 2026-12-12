import asyncio
import base64
import contextlib
import json
import sys

import pytest
from aiohttp import ClientSession, web

from orb.state import private_root
from orb.test_actions import write_actions
from orb.test_server import TOKEN, make, wait_for
from orb.test_server_widgets import installed_widget

pytestmark = [pytest.mark.browser, pytest.mark.timeout(90)]

pytest.importorskip("playwright.async_api")

from orb.test_panel_bridge import SNAPSHOT_APPLIED, arrived_frame, browser, frame_at, playwright  # noqa: E402

OPENER = """<!doctype html><body style="margin:0;padding:0">
<button id="go" style="width:60px;height:30px" onclick="open_('detail.html')">go</button>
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
</script><input id="field"><div id="spacer" style="width:100px;height:1500px"></div><button id="last">last</button></body></html>"""
AFTER_POPOUT = {
    "send": "orb.send('after the popout', {speak: false})",
    "speak": "orb.speak('after the popout')",
    "command": "orb.command('compact').catch((e) => { document.body.dataset.refused = e.message; })",
}
NOT_ITS_FILE = "orb.popout shows one of the page's own .html files"
UNCLICKED = """<!doctype html><body><script>let posts = 0;
setInterval(() => {
  parent.postMessage({ orb: "popout", id: Math.random(), file: "detail.html" }, "*");
  document.title = String(++posts);
}, 50);</script></body>"""
SETTLE_MS = 5000
PROBES_SEEN = """() => {
  if (window.probes) return;
  window.probes = [];
  addEventListener("message", (e) => { if (e.data && e.data.probe) window.probes.push(e.data.probe); });
}"""
PROBED = "(n) => (window.probes || []).includes(n)"


UNPROMPTED = """<!doctype html><html><head></head><body><input id="field"><script>
  setInterval(() => {
    window.focus(); document.body.tabIndex = 0; document.body.focus(); field.focus();
    const calls = [{orb: "send", id: "a", text: "unasked", speak: false}, {orb: "speak", text: "unasked"},
      {orb: "command", id: "b", name: "compact", argument: ""}, {orb: "action", id: "c", name: "star", args: null},
      {orb: "popout", id: "d", file: "detail.html", data: null}];
    for (const to of [parent, top]) {
      for (const call of calls) {
        to.postMessage(call, "*");
        to.postMessage({relayed: call, clicked: true}, "*");
      }
    }
  }, 100);
</script></body></html>"""
CHAIN = """<!doctype html><html><head></head><body><h1 id="title">Standup</h1>
<button id="on" onclick="orb.popout('unprompted.html')">on</button></body></html>"""
BY_KEY = """<!doctype html><html><head></head><body><h1 id="title">Standup</h1>
<button id="send" onclick="orb.send('by key')">send</button></body></html>"""
asked = {}


@contextlib.asynccontextmanager
async def orb_with_widget(tmp_path, html=OPENER):
    server = make(tmp_path, voice=True)
    folder = installed_widget(server, html=html, size={"width": 200, "height": 100})
    for name, text in (("detail", DETAIL), ("unprompted", UNPROMPTED), ("chain", CHAIN), ("by_key", BY_KEY)):
        (folder / f"{name}.html").write_text(text, encoding="utf-8")
    write_actions(private_root(server.home, server.repo_root) / "actions" / "context",
                  {"star": {"command": [sys.executable, "star.py"]}}, star="print('{}')")
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.port = site._server.sockets[0].getsockname()[1]
    try:
        async with playwright.async_playwright() as p:
            b = await browser(p)
            page = await b.new_page(viewport={"width": 1400, "height": 900})
            asked[page] = frames = []
            page.on("websocket", lambda ws: ws.on("framesent", lambda data: frames.append(json.loads(data)) if isinstance(data, str) else None))
            await page.goto(f"http://127.0.0.1:{server.port}/?token={TOKEN}")
            await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
            await turn(server, "widget", {"name": "context", "on": True})
            await page.wait_for_selector(".widget iframe")
            await arrived_frame(page, "/context/")
            yield server, page
            await b.close()
    finally:
        await runner.cleanup()


async def frames_drawn(page):
    await page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


async def server_heard_so_far(server, page):
    if not hasattr(server, "test_heard"):
        server.test_heard = []
        handle = server.on_message

        async def on_message(message):
            server.test_heard.append(message)
            await handle(message)

        server.on_message = on_message
    marker = f"heard so far {len(server.test_heard)}"
    await page.evaluate("(text) => window.orbPage.orb.ws.send(JSON.stringify({ type: 'log', text }))", marker)
    await wait_for(lambda: any(m.get("text") == marker for m in server.test_heard), timeout=SETTLE_MS / 1000)


async def probed_through(page, sender, n):
    await page.evaluate(PROBES_SEEN)
    await sender.evaluate("(n) => parent.postMessage({ probe: n }, '*')", n)
    await page.wait_for_function(PROBED, arg=n, timeout=SETTLE_MS)
    await frames_drawn(page)


async def relayed_probe(page, inner, n):
    relay = inner.parent_frame
    await relay.evaluate(PROBES_SEEN)
    await inner.evaluate("(n) => parent.postMessage({ probe: n }, '*')", n)
    await relay.wait_for_function(PROBED, arg=n, timeout=SETTLE_MS)
    await probed_through(page, relay, -n)


async def turn(server, path, body):
    async with ClientSession() as s:
        await s.post(f"http://127.0.0.1:{server.port}/{path}", params={"token": TOKEN}, json=body)


def opener(page):
    return next(f for f in page.frames if f.url.endswith("/context/index.html"))


MODAL = "#popout"


async def shown(page, title="Standup"):
    for _ in range(100):
        for frame in page.frames:
            with contextlib.suppress(playwright.Error):
                if "popout=1" in frame.url and await frame.evaluate("document.getElementById('title')?.textContent") == title:
                    return frame
        await asyncio.sleep(0.1)
    pytest.fail(f"the modal never showed {title!r}")


async def pop_out(page):
    await opener(page).click("#go")
    return await shown(page)


async def is_open(page):
    return await page.is_visible(MODAL)


async def gone(page):
    await page.wait_for_selector(MODAL, state="hidden", timeout=5000)
    await page.wait_for_function("document.querySelectorAll('#popout iframe').length === 0", timeout=5000)
    return True


async def text_becomes(frame, selector, text):
    await frame.wait_for_function("([s, t]) => document.querySelector(s).textContent === t", arg=[selector, text])


def run(check):
    async def go(tmp_path, **kw):
        async with orb_with_widget(tmp_path, **kw) as (server, page):
            await check(server, page)

    return go


def test_a_click_shows_the_pages_file_in_a_modal_with_the_data_the_api_and_the_openers_sandbox(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await text_becomes(opener(page), "#said", "opened")
        sandbox = lambda selector: page.eval_on_selector(selector, "f => f.sandbox.value")
        assert await sandbox("#popout iframe") == await sandbox(".widget iframe")
        assert await frame.evaluate("self.origin") == "null"
        assert await frame.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--orb-bg').trim()") != ""
        assert await page.eval_on_selector(MODAL, "d => d.matches(':modal')")
        assert page.context.pages == [page]
        await server.set_state("thinking")
        await text_becomes(frame, "#state", "thinking")

    asyncio.run(run(check)(tmp_path))


def test_a_modal_opened_while_the_orb_is_busy_starts_with_that_state_and_has_the_keyboard_in_its_page(tmp_path):
    async def check(server, page):
        await server.set_state("thinking")
        frame = await pop_out(page)
        await text_becomes(frame, "#state", "thinking")
        await page.wait_for_function("document.activeElement === document.querySelector('#popout iframe')")

    asyncio.run(run(check)(tmp_path))


def test_escape_pressed_straight_after_opening_closes_the_modal(tmp_path):
    async def check(server, page):
        await pop_out(page)
        await frames_drawn(page)
        await page.keyboard.press("Escape")
        assert await gone(page)

    asyncio.run(run(check)(tmp_path))


def test_a_send_from_the_modal_is_marked_as_the_openers_and_gets_its_reply(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=SETTLE_MS / 1000)
        assert [text for text, _ in server.link.sent] == ['[sent by the orb widget "context", not spoken] about this']
        await turn(server, "reply", {"req": server.link.sent[0][1], "text": "It is short."})
        await text_becomes(frame, "#reply", "It is short.")

    asyncio.run(run(check)(tmp_path))


def test_a_page_nobody_clicked_opens_no_modal_though_another_page_was_clicked(tmp_path):
    async def check(server, page):
        await turn(server, "panel", {"name": "p", "title": "p", "files": {"index.html": base64.b64encode(b"<button id=b>b</button>").decode()}})
        await page.wait_for_selector("iframe.panel-body")
        panel = await arrived_frame(page, "/p/index.html")
        await panel.click("#b")
        posted = int(await opener(page).evaluate("document.title || '0'"))
        await opener(page).wait_for_function("(n) => Number(document.title) >= n", arg=posted + 3, timeout=SETTLE_MS)
        await frames_drawn(page)
        assert not await is_open(page)

    asyncio.run(run(check)(tmp_path, html=UNCLICKED))


def test_a_later_call_replaces_what_the_one_modal_shows(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await frame.click("#again")
        await shown(page, "From the pop-out")
        assert await page.locator("#popout iframe").count() == 1
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


def test_a_panels_modal_after_a_widgets_is_marked_as_the_panels_and_outlives_the_widget(tmp_path):
    async def check(server, page):
        panel = await report_panel(server, page)
        await pop_out(page)
        await page.click("#popout-close")
        await panel.click("#go")
        frame = await shown(page)
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=SETTLE_MS / 1000)
        assert [text for text, _ in server.link.sent] == ['[sent by the orb panel "report", not spoken] about this']
        await turn(server, "widget", {"name": "context", "on": False})
        await page.wait_for_selector(".widget iframe", state="detached", timeout=SETTLE_MS)
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


@pytest.mark.parametrize("file", ["../other/index.html", "nope.html"])
def test_a_file_that_is_not_the_pages_own_is_refused_and_opens_nothing(tmp_path, file):
    async def check(server, page):
        await on_go(opener(page), f"() => open_('{file}')")
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", NOT_ITS_FILE)
        assert not await is_open(page)

    asyncio.run(run(check)(tmp_path))


async def speaking_in_the_modal(server, page):
    frame = await pop_out(page)
    server.tts.seconds_per_word = 0.5
    await frame.click("#speak")
    await text_becomes(frame, "#state", "speaking")
    return frame


async def focus_the_page(page):
    await page.focus("#popout-close")


async def keep_the_frame(page):
    pass


@pytest.mark.parametrize("focus", [keep_the_frame, focus_the_page])
def test_escape_ends_speech_first_and_then_closes_the_modal_without_ending_a_turn(tmp_path, focus):
    async def check(server, page):
        frame = await speaking_in_the_modal(server, page)
        await focus(page)
        await page.keyboard.press("Escape")
        await text_becomes(frame, "#state", "idle")
        assert await is_open(page)
        await frame.click("#send")
        await text_becomes(frame, "#state", "thinking")
        await focus(page)
        await page.keyboard.press("Escape")
        assert await gone(page)
        await server_heard_so_far(server, page)
        assert server.state == "thinking"
        assert server.pending

    asyncio.run(run(check)(tmp_path))


def test_a_held_escape_on_the_orb_page_ends_speech_without_closing_the_modal(tmp_path):
    async def check(server, page):
        frame = await speaking_in_the_modal(server, page)
        await focus_the_page(page)
        await page.keyboard.down("Escape")
        await text_becomes(frame, "#state", "idle")
        await page.keyboard.down("Escape")
        await page.keyboard.up("Escape")
        await frames_drawn(page)
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


async def typing(frame):
    await frame.click("#field")


async def page_takes_escape(frame):
    await frame.evaluate("addEventListener('keydown', (ev) => ev.preventDefault())")
    await frame.click("#title")


@pytest.mark.parametrize("keeps", [typing, page_takes_escape])
def test_an_escape_the_modals_page_keeps_neither_ends_speech_nor_closes_it(tmp_path, keeps):
    async def check(server, page):
        frame = await speaking_in_the_modal(server, page)
        await keeps(frame)
        await page.keyboard.press("Escape")
        await page.keyboard.press("Escape")
        await server_heard_so_far(server, page)
        await frames_drawn(page)
        assert server.state == "speaking"
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


def test_escape_closes_only_the_modal_and_leaves_the_view_behind_it(tmp_path):
    async def check(server, page):
        panel = await report_panel(server, page)
        await page.dblclick(".tab")
        await page.wait_for_selector("#stage.mode-panel")
        await panel.click("#go")
        await shown(page)
        await focus_the_page(page)
        await page.keyboard.press("Escape")
        assert await gone(page)
        assert await page.locator("#stage.mode-panel").count() == 1

    asyncio.run(run(check)(tmp_path))


async def close_button(page):
    await page.click("#popout-close")


async def backdrop(page):
    await page.mouse.click(5, 5)


@pytest.mark.parametrize("close", [close_button, backdrop])
def test_the_user_closes_the_modal_with_a_click(tmp_path, close):
    async def check(server, page):
        await pop_out(page)
        await close(page)
        assert await gone(page)

    asyncio.run(run(check)(tmp_path))


def test_a_click_on_the_modals_heading_leaves_it_open(tmp_path):
    async def check(server, page):
        await pop_out(page)
        await page.click("#popout-name")
        await frames_drawn(page)
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


async def popped_with(page, options):
    await on_go(opener(page), f"() => orb.popout('detail.html', {{title: 'Standup'}}, {options})")
    return await pop_out(page)


async def page_box(page):
    box = await page.locator("#popout iframe").bounding_box()
    return round(box["width"]), round(box["height"])


async def spacer(frame, height):
    await frame.evaluate(f"document.getElementById('spacer').style.height = '{height}px'")


PAGE_FRAMES = "() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"


async def steady_height(page, frames=10):
    last, same = None, 0
    for _ in range(300):
        height = (await page_box(page))[1]
        same = same + 1 if height == last else 0
        last = height
        if same >= frames:
            return height
        await frames_drawn(page)
    pytest.fail(f"the modal's height never held still; last {last}")


async def height_after_frames(page, frames=30):
    for _ in range(frames):
        await frames_drawn(page)
    return (await page_box(page))[1]


async def fitted(page, frame):
    for _ in range(50):
        content = await frame.evaluate("Math.ceil(document.documentElement.getBoundingClientRect().height)")
        if abs((await page_box(page))[1] - content) <= 1:
            await frame.evaluate(PAGE_FRAMES)
            return content
        await asyncio.sleep(0.1)
    pytest.fail(f"the modal is {(await page_box(page))[1]} high around {content} of content")


def test_the_modals_page_takes_the_width_asked_for_and_a_later_call_resizes_it(tmp_path):
    async def check(server, page):
        await popped_with(page, "{width: 500}")
        assert (await page_box(page))[0] == 500
        await page.click("#popout-close")
        await popped_with(page, "{width: 620}")
        assert (await page_box(page))[0] == 620

    asyncio.run(run(check)(tmp_path))


def test_the_modal_is_as_high_as_its_content_whatever_height_is_asked(tmp_path):
    async def check(server, page):
        frame = await popped_with(page, "{height: 700}")
        await spacer(frame, 0)
        assert await fitted(page, frame) < 300

    asyncio.run(run(check)(tmp_path))


def test_the_modal_follows_its_content_through_one_change_after_another(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        heights = []
        for extra in (0, 120, 40, 250, 10, 180, 0):
            await spacer(frame, extra)
            heights.append(await fitted(page, frame))
        assert [h - heights[0] for h in heights] == [0, 120, 40, 250, 10, 180, 0]

    asyncio.run(run(check)(tmp_path))


def test_tall_content_stops_at_four_fifths_of_the_orb_window_and_scrolls(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await page.wait_for_function("() => Math.abs(document.querySelector('#popout').getBoundingClientRect().height - 0.8 * innerHeight) <= 3", timeout=SETTLE_MS)
        assert abs((await page.locator(MODAL).bounding_box())["height"] - 0.8 * 900) <= 3
        await frame.click("#last", timeout=3000)
        assert await frame.evaluate("scrollY") > 0

    asyncio.run(run(check)(tmp_path))


@pytest.mark.parametrize("window", [(340, 600), (700, 260)])
def test_the_modal_stays_inside_a_small_orb_window_and_its_page_scrolls(tmp_path, window):
    async def check(server, page):
        await page.set_viewport_size({"width": window[0], "height": window[1]})
        frame = await popped_with(page, "{width: 1200}")
        await page.wait_for_function("([w, h]) => innerWidth === w && innerHeight === h", arg=list(window), timeout=SETTLE_MS)
        await frames_drawn(page)
        for selector in (MODAL, "#popout-close", "#popout iframe", "#popout-grip"):
            box = await page.locator(selector).bounding_box()
            assert box["x"] >= 0 and box["y"] >= 0, selector
            assert box["x"] + box["width"] <= window[0] and box["y"] + box["height"] <= window[1], selector
        await frame.click("#last", timeout=3000)
        assert await frame.evaluate("scrollY") > 0

    asyncio.run(run(check)(tmp_path))


def test_a_page_sized_by_its_own_viewport_stops_growing_at_four_fifths_of_the_orb_window(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        await frame.evaluate("document.body.style.height = 'calc(100vh + 5px)'")
        settled = await steady_height(page)
        assert await height_after_frames(page) == settled
        assert abs((await page.locator(MODAL).bounding_box())["height"] - 0.8 * 900) <= 3

    asyncio.run(run(check)(tmp_path))


def test_the_modal_follows_its_content_through_a_height_transition_to_the_end(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        before = (await page_box(page))[1]
        await frame.evaluate("""() => new Promise(done => {
          const grown = document.getElementById('spacer');
          grown.style.transition = 'height 200ms linear';
          grown.addEventListener('transitionend', done, { once: true });
          requestAnimationFrame(() => { grown.style.height = '330px'; });
        })""")
        assert await fitted(page, frame) == before + 330

    asyncio.run(run(check)(tmp_path))


FLIPS_AT_A_VIEWPORT_THRESHOLD = """() => {
  const style = document.createElement('style');
  style.id = 'flips';
  style.textContent = '#spacer { height: 600px !important } @media (min-height: 400px) { #spacer { height: 100px !important } }';
  document.head.appendChild(style);
}"""


async def settled_after_flipping(page, frame):
    await frame.evaluate(FLIPS_AT_A_VIEWPORT_THRESHOLD)
    settled = await steady_height(page)
    return settled, await height_after_frames(page)


def test_a_page_whose_height_flips_at_a_viewport_threshold_settles_on_the_taller_height(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        settled, later = await settled_after_flipping(page, frame)
        assert later == settled >= 400

    asyncio.run(run(check)(tmp_path))


def test_a_page_that_stops_flipping_is_followed_through_its_own_changes_again(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        before = (await page_box(page))[1]
        await settled_after_flipping(page, frame)
        await frame.evaluate("document.getElementById('flips').remove()")
        heights = []
        for extra in (0, 100):
            await spacer(frame, extra)
            heights.append(await fitted(page, frame) - before)
        assert heights == [0, 100]

    asyncio.run(run(check)(tmp_path))


def test_the_modal_follows_content_toggled_back_to_an_earlier_height_twice_in_a_row(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        before = (await page_box(page))[1]
        heights = []
        for extra in (150, 0, 150, 0):
            await spacer(frame, extra)
            heights.append(await fitted(page, frame) - before)
        assert heights == [150, 0, 150, 0]

    asyncio.run(run(check)(tmp_path))


def test_a_page_that_is_not_in_the_modal_cannot_resize_it(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await spacer(frame, 0)
        await fitted(page, frame)
        before = await page_box(page)
        await opener(page).evaluate("parent.postMessage({ orb: 'height', height: 600 }, '*')")
        await probed_through(page, opener(page), 1)
        assert await page_box(page) == before

    asyncio.run(run(check)(tmp_path))


TO_EVERY_FRAME = "(m) => { for (let i = 0; i < top.frames.length; i++) top.frames[i].postMessage(m, '*'); }"


def test_a_page_that_is_not_in_the_modal_cannot_reach_the_orb_through_its_relay(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await spacer(frame, 0)
        await fitted(page, frame)
        before = await page_box(page)
        for message in ({"orb": "height", "height": 600}, {"orb": "key", "code": "Escape"}):
            await opener(page).evaluate(TO_EVERY_FRAME, message)
        relay = frame.parent_frame
        await relay.evaluate(PROBES_SEEN)
        await opener(page).evaluate(TO_EVERY_FRAME, {"probe": 1})
        await relay.wait_for_function(PROBED, arg=1, timeout=SETTLE_MS)
        await probed_through(page, relay, 2)
        assert await is_open(page)
        assert await page_box(page) == before

    asyncio.run(run(check)(tmp_path))


def test_a_page_that_is_not_in_the_modal_cannot_message_the_modals_page_through_its_relay(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        relay = frame.parent_frame
        await relay.evaluate(PROBES_SEEN)
        await opener(page).evaluate(TO_EVERY_FRAME, {"orb": "data", "data": {"title": "forged"}})
        await opener(page).evaluate(TO_EVERY_FRAME, {"probe": 1})
        await relay.wait_for_function(PROBED, arg=1, timeout=SETTLE_MS)
        await frame.evaluate(PAGE_FRAMES)
        assert await frame.evaluate("title.textContent") == "Standup"

    asyncio.run(run(check)(tmp_path))


async def grip(page):
    box = await page.locator("#popout-grip").bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


async def drag(page, dx, dy):
    x, y = await grip(page)
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x + dx, y + dy, steps=5)
    await page.mouse.up()


async def short_modal(page):
    frame = await pop_out(page)
    await spacer(frame, 0)
    await fitted(page, frame)
    return frame


@pytest.mark.parametrize("dx, dy", [(60, 80), (-60, -10)])
def test_dragging_the_grip_resizes_the_modal_and_keeps_the_grip_under_the_pointer(tmp_path, dx, dy):
    async def check(server, page):
        await short_modal(page)
        width, height = await page_box(page)
        x, y = await grip(page)
        await drag(page, dx, dy)
        assert await page_box(page) == (width + 2 * dx, height + 2 * dy)
        assert await grip(page) == pytest.approx((x + dx, y + dy), abs=1)

    asyncio.run(run(check)(tmp_path))


def test_the_page_under_a_drag_takes_no_pointer_until_the_drag_ends(tmp_path):
    async def check(server, page):
        await short_modal(page)
        takes = lambda: page.eval_on_selector("#popout iframe", "f => getComputedStyle(f).pointerEvents")
        await page.mouse.move(*await grip(page))
        await page.mouse.down()
        assert await takes() == "none"
        await page.mouse.up()
        assert await takes() == "auto"

    asyncio.run(run(check)(tmp_path))


def test_a_drag_released_on_the_backdrop_stays_within_the_window_and_leaves_the_modal_open(tmp_path):
    async def check(server, page):
        await short_modal(page)
        await drag(page, 695, 440)
        await frames_drawn(page)
        assert await is_open(page)
        box = await page.locator(MODAL).bounding_box()
        assert box["x"] >= 0 and box["y"] >= 0 and box["width"] <= 1400 and box["height"] <= 900
        assert box["width"] > 1300 and box["height"] > 850

    asyncio.run(run(check)(tmp_path))


def test_a_dragged_size_outlasts_content_changes_and_later_calls_until_the_modal_closes(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        await drag(page, 50, 60)
        dragged = await page_box(page)
        await spacer(frame, 300)
        await frame.evaluate(PAGE_FRAMES)
        await relayed_probe(page, frame, 1)
        assert await page_box(page) == dragged
        await frame.click("#again")
        again = await shown(page, "From the pop-out")
        await again.evaluate(PAGE_FRAMES)
        await relayed_probe(page, again, 2)
        assert await page_box(page) == dragged
        await page.click("#popout-close")
        frame = await short_modal(page)
        assert await page_box(page) != dragged

    asyncio.run(run(check)(tmp_path))


def test_a_press_on_the_grip_without_a_drag_leaves_the_modal_following_its_content(tmp_path):
    async def check(server, page):
        frame = await short_modal(page)
        await drag(page, 0, 0)
        await spacer(frame, 150)
        await fitted(page, frame)

    asyncio.run(run(check)(tmp_path))


async def escape_key(server, page):
    await page.keyboard.press("Escape")


async def widget_off(server, page):
    await turn(server, "widget", {"name": "context", "on": False})


@pytest.mark.parametrize("close", [escape_key, widget_off])
def test_closing_the_modal_while_the_grip_is_held_ends_the_drag(tmp_path, close):
    async def check(server, page):
        await short_modal(page)
        opened = await page_box(page)
        x, y = await grip(page)
        await page.mouse.move(x, y)
        await page.mouse.down()
        await page.mouse.move(x + 30, y + 40, steps=3)
        await close(server, page)
        assert await gone(page)
        await page.mouse.move(x + 90, y + 100, steps=5)
        await page.mouse.up()
        if close is widget_off:
            await turn(server, "widget", {"name": "context", "on": True})
            await page.wait_for_selector(".widget iframe")
            await arrived_frame(page, "/context/")
        frame = await short_modal(page)
        assert await page_box(page) == opened
        assert await page.eval_on_selector("#popout iframe", "f => getComputedStyle(f).pointerEvents") == "auto"
        await spacer(frame, 150)
        assert await fitted(page, frame) >= opened[1] + 150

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


async def reached(server, page, call):
    if call == "send":
        await wait_for(lambda: server.link.sent, timeout=SETTLE_MS / 1000)
    elif call == "speak":
        await wait_for(lambda: server.tts.rendered, timeout=SETTLE_MS / 1000)
    else:
        await wait_for(lambda: any(m["type"] == "command" for m in asked[page]), timeout=SETTLE_MS / 1000)
        await frames_drawn(page)


async def reaches_the_server(server, frame, call):
    if call == "send":
        assert [text.endswith("after the popout") for text, _ in server.link.sent] == [True]
    elif call == "speak":
        assert server.tts.rendered == ["after the popout"]
    else:
        refused = await frame.evaluate("document.body.dataset.refused || ''")
        assert "click or key press" not in refused


@pytest.mark.parametrize("call", AFTER_POPOUT)
def test_a_call_made_after_popout_in_the_click_that_opens_the_modal_is_not_lost(tmp_path, call):
    async def check(server, page):
        await popout_then(opener(page), AFTER_POPOUT[call])
        await shown(page)
        await reached(server, page, call)
        await reaches_the_server(server, opener(page), call)

    asyncio.run(run(check)(tmp_path))


def test_a_send_made_after_popout_by_the_page_the_modal_is_about_to_replace_reaches_the_session(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await popout_then(frame, AFTER_POPOUT["send"])
        await reached(server, page, "send")
        await reaches_the_server(server, None, "send")

    asyncio.run(run(check)(tmp_path))


def test_a_second_popout_in_one_click_is_the_one_shown(tmp_path):
    async def check(server, page):
        await on_go(opener(page), "() => { open_('detail.html', 'first'); open_('detail.html', 'second'); }")
        await opener(page).click("#go")
        await shown(page, "second")
        await text_becomes(opener(page), "#said", "opened")

    asyncio.run(run(check)(tmp_path))


def test_a_call_waits_on_no_request_to_the_server(tmp_path):
    async def check(server, page):
        async def never(route):
            await asyncio.Event().wait()

        await page.route("**/detail.html?popout=1", lambda route: never(route) if route.request.method == "HEAD" else route.continue_())
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", "opened")

    asyncio.run(run(check)(tmp_path))


def test_a_malformed_name_is_refused_and_leaves_later_calls_working(tmp_path):
    async def check(server, page):
        await on_go(opener(page), "() => open_('\\ud800.html')")
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", NOT_ITS_FILE)
        await on_go(opener(page), "() => open_('detail.html')")
        await pop_out(page)

    asyncio.run(run(check)(tmp_path))


def test_a_click_after_the_orb_said_it_is_stopping_opens_no_modal(tmp_path):
    async def check(server, page):
        await server.broadcast({"type": "closing"})
        await page.wait_for_function("() => window.orbPage.orb.closing", timeout=SETTLE_MS)
        await opener(page).click("#go")
        await text_becomes(opener(page), "#said", "the orb has stopped")
        assert not await is_open(page)

    asyncio.run(run(check)(tmp_path))


def test_a_panel_shown_again_with_another_file_can_pop_it_out(tmp_path):
    async def check(server, page):
        async def show(**files):
            encoded = {f"{name}.html": base64.b64encode(text.encode()).decode() for name, text in files.items()}
            async with page.expect_event("framenavigated", predicate=lambda f: "/report/" in f.url, timeout=SETTLE_MS):
                await turn(server, "panel", {"name": "report", "title": "report", "files": encoded})

        await show(index=OPENER)
        await show(index=OPENER, detail=DETAIL)
        panel = await arrived_frame(page, "/report/index.html")
        await panel.click("#go")
        await shown(page)

    asyncio.run(run(check)(tmp_path))


async def report_panel(server, page):
    files = {name: base64.b64encode(text.encode()).decode() for name, text in (("index.html", OPENER), ("detail.html", DETAIL))}
    await turn(server, "panel", {"name": "report", "title": "report", "files": files})
    await page.wait_for_selector("iframe.panel-body")
    return await arrived_frame(page, "/report/index.html")


async def orb_stopping(server, page):
    await server.broadcast({"type": "closing"})


@pytest.mark.parametrize("end", [widget_off, orb_stopping])
def test_the_modal_closes_with_what_runs_it(tmp_path, end):
    async def check(server, page):
        await pop_out(page)
        await end(server, page)
        assert await gone(page)

    asyncio.run(run(check)(tmp_path))


def test_a_panels_modal_closes_when_the_panel_does(tmp_path):
    async def check(server, page):
        panel = await report_panel(server, page)
        await panel.click("#go")
        await shown(page)
        await turn(server, "panel/close", {"name": "report"})
        assert await gone(page)

    asyncio.run(run(check)(tmp_path))


async def pop_out_file(page, file):
    await on_go(opener(page), f"() => orb.popout('{file}')")
    await opener(page).click("#go")
    await page.wait_for_selector("#popout iframe")


def acted_on(page):
    return [m for m in asked[page] if m["type"] in ("ask", "speak_text", "command") or (m["type"] == "action" and m["active"])]


def urls(page):
    return [f.url.split("/")[-1] for f in page.frames if "popout=1" in f.url]


async def only_the_openers_click(page):
    pass


async def a_click_on_the_heading(page):
    await page.click("#popout-name")


@pytest.mark.parametrize("user", [only_the_openers_click, a_click_on_the_heading])
def test_a_page_nobody_clicked_in_the_modal_gets_nothing_done(tmp_path, user):
    async def check(server, page):
        await pop_out_file(page, "unprompted.html")
        await arrived_frame(page, "unprompted.html")
        await user(page)
        tried = len([m for m in asked[page] if m["type"] == "action"])
        await wait_for(lambda: len([m for m in asked[page] if m["type"] == "action"]) >= tried + 3, timeout=SETTLE_MS / 1000)
        assert [m["type"] for m in asked[page] if m["type"] == "action"]
        assert acted_on(page) == []
        assert urls(page) == ["unprompted.html?popout=1"]

    asyncio.run(run(check)(tmp_path))


def test_a_page_put_in_the_modal_by_a_click_there_gets_nothing_done_by_that_click(tmp_path):
    async def check(server, page):
        await pop_out_file(page, "chain.html")
        await page.frame_locator("#popout iframe").frame_locator("iframe").locator("#on").click()
        await arrived_frame(page, "unprompted.html")
        tried = len([m for m in asked[page] if m["type"] == "action"])
        await wait_for(lambda: len([m for m in asked[page] if m["type"] == "action"]) >= tried + 3, timeout=SETTLE_MS / 1000)
        assert urls(page) == ["unprompted.html?popout=1"]
        assert acted_on(page) == []

    asyncio.run(run(check)(tmp_path))


def test_a_key_press_in_the_modals_page_sends(tmp_path):
    async def check(server, page):
        await pop_out_file(page, "by_key.html")
        await arrived_frame(page, "by_key.html")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await wait_for(lambda: server.link.sent, timeout=SETTLE_MS / 1000)
        assert [text.endswith("by key") for text, _ in server.link.sent] == [True]

    asyncio.run(run(check)(tmp_path))


def test_a_modals_page_that_reloads_itself_gets_its_data_again(tmp_path):
    async def check(server, page):
        frame = await pop_out(page)
        await frame.evaluate("document.getElementById('title').textContent = 'gone'; setTimeout(() => location.reload(), 0)")
        await shown(page)

    asyncio.run(run(check)(tmp_path))


@pytest.mark.parametrize("press, release", [("#popout-name", None), (None, "#popout-name")])
def test_only_a_press_and_release_both_on_the_backdrop_close_the_modal(tmp_path, press, release):
    async def check(server, page):
        await pop_out(page)

        async def go_to(selector):
            box = await page.locator(selector).bounding_box() if selector else {"x": 4, "y": 4, "width": 2, "height": 2}
            await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)

        await go_to(press)
        await page.mouse.down()
        await go_to(release)
        await page.mouse.up()
        await frames_drawn(page)
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))


def test_a_state_change_after_the_modal_closed_raises_no_error(tmp_path):
    async def check(server, page):
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await pop_out(page)
        await page.click("#popout-close")
        await server.set_state("thinking")
        await page.wait_for_function("document.body.dataset.state === 'thinking'")
        await frames_drawn(page)
        assert errors == []

    asyncio.run(run(check)(tmp_path))


async def another_widget_off(server, page):
    installed_widget(server, name="other")
    await turn(server, "widget", {"name": "other", "on": True})
    await page.wait_for_function("document.querySelectorAll('.widget').length === 2")
    await turn(server, "widget", {"name": "other", "on": False})
    await page.wait_for_function("document.querySelectorAll('.widget').length === 1")


async def a_panel_of_the_same_name_closed(server, page):
    files = {"index.html": base64.b64encode(b"p").decode()}
    await turn(server, "panel", {"name": "context", "title": "context", "files": files})
    await page.wait_for_selector("iframe.panel-body", state="attached")
    await turn(server, "panel/close", {"name": "context"})
    await page.wait_for_selector("iframe.panel-body", state="detached")


@pytest.mark.parametrize("other", [another_widget_off, a_panel_of_the_same_name_closed])
def test_the_modal_stays_when_something_else_closes(tmp_path, other):
    async def check(server, page):
        await pop_out(page)
        await other(server, page)
        await frames_drawn(page)
        assert await is_open(page)

    asyncio.run(run(check)(tmp_path))

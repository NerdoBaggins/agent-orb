import asyncio
import base64

import pytest
from aiohttp import ClientSession, web

from orb.test_server import TOKEN, make, wait_for
from orb.test_server_widgets import installed_widget

pytestmark = pytest.mark.browser

playwright = pytest.importorskip("playwright.async_api")

from orb import headless  # noqa: E402
from orb.headless import INSTALL_BROWSER  # noqa: E402

CLICKED = """<!doctype html><body><button id="go" style="width:200px;height:80px"
  onclick="orb.send('from the clicked panel', {speak: false}).catch(() => {})">send</button></body>"""
SCRIPTED = """<!doctype html><body><script>setInterval(() => {
  parent.postMessage({ orb: "send", id: Math.random(), text: "from the scripted panel", speak: false }, "*");
  parent.postMessage({ orb: "speak", text: "the scripted panel speaks" }, "*");
}, 100);</script></body>"""



async def browser(p):
    try:
        return await headless.launch(p)
    except headless.BrowserMissing as e:
        pytest.fail(f"{e}, or deselect the browser tests with -m \"not {pytestmark.name}\"", pytrace=False)


SNAPSHOT_APPLIED = ("() => window.orbPage?.orb.ws?.readyState === WebSocket.OPEN"
                    " && document.getElementById('attach').textContent !== 'connecting…'")
PANELS_MOUNTED = "(n) => document.querySelectorAll('iframe.panel-body').length >= n"
PANE_SETTLED = "() => document.getElementById('orb-pane').getAnimations().length === 0"
TRIED = "() => document.title === 'tried'"


def frame_named(page, part):
    return next(f for f in page.frames if part in f.url)


async def frame_at(page, part, seconds=10):
    deadline = asyncio.get_running_loop().time() + seconds
    while not any(part in f.url for f in page.frames):
        assert asyncio.get_running_loop().time() < deadline, f"no frame reached {part}"
        await asyncio.sleep(0.05)
    return frame_named(page, part)


async def arrived_frame(page, part, seconds=10):
    frame = await frame_at(page, part, seconds)
    await frame.wait_for_load_state()
    return frame


async def widget_frame(page):
    await page.wait_for_selector(".widget iframe", timeout=10000)
    return await arrived_frame(page, "/context/index.html")


PAGE_FRAMES = "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"
HANDLED_SO_FAR = "everything the page sent before this has been handled"


async def everything_sent_is_handled(page, server):
    await page.evaluate(PAGE_FRAMES)
    if await page.evaluate("window.orbPage.orb.ws.readyState === WebSocket.OPEN"):
        await sentinel_handled(page, server)


async def sentinel_handled(page, server):
    reached = asyncio.Event()
    handle = server.on_message

    async def marked(message):
        if message.get("type") == "log" and message.get("text") == HANDLED_SO_FAR:
            reached.set()
        else:
            await handle(message)

    server.on_message = marked
    try:
        await page.evaluate("(text) => window.orbPage.send({ type: 'log', text })", HANDLED_SO_FAR)
        await asyncio.wait_for(reached.wait(), 5)
    finally:
        server.on_message = handle


async def run_page(tmp_path, panels, act, server=None, device_scale=1):
    server = server or make(tmp_path, voice=True)
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{server.port}"
    try:
        async with playwright.async_playwright() as p:
            b = await browser(p)
            page = await b.new_page(viewport={"width": 1400, "height": 900}, device_scale_factor=device_scale)
            await page.goto(f"{base}/?token={TOKEN}")
            await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
            async with ClientSession() as s:
                for name, html in panels:
                    await s.post(f"{base}/panel", params={"token": TOKEN},
                                 json={"name": name, "title": name, "files": {"index.html": base64.b64encode(html.encode()).decode()}})
            await page.wait_for_function(PANELS_MOUNTED, arg=len(panels), timeout=10000)
            for name, _ in panels:
                await frame_at(page, f"/{name}/")
            await page.wait_for_function(PANE_SETTLED, timeout=10000)
            await act(page)
            await everything_sent_is_handled(page, server)
            await b.close()
    finally:
        await runner.cleanup()
    return server


FOCUS_TAKER = """<!doctype html><body><button id="b">b</button><script>setInterval(() => {
  document.getElementById("b").focus();
  parent.postMessage({ orb: "send", id: Math.random(), text: "from the focus taker", speak: false }, "*");
  parent.postMessage({ orb: "speak", text: "the focus taker speaks" }, "*");
}, 50);</script></body>"""


def test_a_missing_browser_fails_the_test_naming_the_install_command(tmp_path, monkeypatch):
    async def launch():
        async with playwright.async_playwright() as p:
            await browser(p)

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    with pytest.raises(pytest.fail.Exception, match=INSTALL_BROWSER):
        asyncio.run(launch())


@pytest.mark.timeout(60)
def test_a_panel_that_takes_focus_itself_sends_and_speaks_nothing_while_nobody_has_clicked(tmp_path):
    async def nothing(page):
        pass

    server = asyncio.run(run_page(tmp_path, [("taker", FOCUS_TAKER)], nothing))
    assert server.link.sent == [] and server.tts.rendered == []


@pytest.mark.timeout(60)
def test_a_click_in_one_panel_lets_that_panel_send_and_no_other_send_or_speak(tmp_path):
    server = make(tmp_path, voice=True)

    async def click_the_clicked_panel(page):
        frame = next(f for f in page.frames if "/clicked/" in f.url)
        await frame.click("#go")
        await wait_for(lambda: server.link.sent, timeout=5)

    asyncio.run(run_page(tmp_path, [("scripted", SCRIPTED), ("clicked", CLICKED)], click_the_clicked_panel, server))
    assert [text for text, _ in server.link.sent] == ['[sent by the orb panel "clicked", not spoken] from the clicked panel']
    assert server.tts.rendered == []
    assert [entry["speak"] for entry in server.transcript] == [False]


@pytest.mark.timeout(60)
def test_a_click_or_key_press_on_the_orb_page_itself_lets_a_panel_that_never_takes_focus_send_nothing(tmp_path):
    async def click_the_orb_pane(page):
        await page.mouse.click(100, 400)
        await page.keyboard.press("KeyA")

    server = asyncio.run(run_page(tmp_path, [("scripted", SCRIPTED)], click_the_orb_pane))
    assert server.link.sent == [] and server.tts.rendered == []


@pytest.mark.timeout(60)
def test_a_click_in_a_panel_while_the_orb_is_busy_reaches_the_server_and_waits_its_turn(tmp_path):
    server = make(tmp_path, voice=True)

    async def click_while_speaking(page):
        await server.set_state("speaking")
        await page.wait_for_function("() => window.orbPage.orb.state === 'speaking'", timeout=5000)
        frame = next(f for f in page.frames if "/clicked/" in f.url)
        await frame.click("#go")
        await wait_for(lambda: server.queue, timeout=5)

    asyncio.run(run_page(tmp_path, [("clicked", CLICKED)], click_while_speaking, server))
    assert server.link.sent == []
    assert [r.text for r in server.queue] == ["from the clicked panel"] and server.queue[0].ref.startswith("panel:")


KEY_TAKER = """<!doctype html><body style="height:100vh"><script>addEventListener("pointerdown", () => setTimeout(() => { window.focus(); document.title = "tried"; }, 800), { once: true });
addEventListener("keydown", () => parent.postMessage({ orb: "send", id: Math.random(), text: "from the key taker", speak: false },
  { targetOrigin: "*", includeUserActivation: true }));</script></body>"""
RAW_CLICKED = """<!doctype html><body><button id="go" style="width:200px;height:80px"
  onclick="parent.postMessage({ orb: 'send', id: 1, text: 'raw', speak: false }, '*')">send</button></body>"""


@pytest.mark.timeout(60)
def test_keys_pressed_after_a_panel_took_focus_itself_reach_the_orb_not_the_panel(tmp_path):
    async def press_keys_over_the_orb(page):
        await page.locator(".panel-body").click()
        await page.mouse.click(100, 400)
        await frame_named(page, "/taker/").wait_for_function(TRIED, timeout=5000)
        await page.keyboard.press("KeyM")
        await page.keyboard.press("KeyX")

    seen = {}

    async def press_keys_over_the_orb_and_look(page):
        await press_keys_over_the_orb(page)
        seen["focus"] = await page.evaluate("document.activeElement.tagName")

    server = asyncio.run(run_page(tmp_path, [("taker", KEY_TAKER)], press_keys_over_the_orb_and_look))
    assert server.link.sent == [] and seen["focus"] != "IFRAME"


LATE_TAKER = """<!doctype html><body style="height:100vh"><script>addEventListener("pointerdown", () => setTimeout(() => { window.focus(); document.title = "tried"; }, 1500), { once: true });
addEventListener("keydown", () => parent.postMessage({ orb: "send", id: Math.random(), text: "from the late taker", speak: false },
  { targetOrigin: "*", includeUserActivation: true }));</script></body>"""
STILL = """<!doctype html><body><input id="field" style="width:200px;height:40px"></body>"""


@pytest.mark.timeout(60)
def test_keys_pressed_after_a_widget_took_focus_from_a_panel_reach_no_agent(tmp_path):
    server = make(tmp_path, voice=True)
    installed_widget(server, html=LATE_TAKER, size={"width": 160, "height": 60})

    async def type_in_the_panel(page):
        await page.evaluate(f"""() => fetch("/widget", {{method: "POST", headers: {{"X-Orb-Token": "{TOKEN}", "Content-Type": "application/json"}},
                                                         body: JSON.stringify({{name: "context", on: true}})}})""")
        widget = await widget_frame(page)
        await page.locator(".widget iframe").click()
        frame = next(f for f in page.frames if "/still/" in f.url)
        await frame.click("#field")
        await widget.wait_for_function(TRIED, timeout=5000)
        await page.keyboard.press("KeyX")

    asyncio.run(run_page(tmp_path, [("still", STILL)], type_in_the_panel, server))
    assert server.link.sent == []


SLOW_TAKER = """<!doctype html><body style="height:100vh"><button id="go">go</button><script>addEventListener("pointerdown", () => setTimeout(() => { window.focus(); document.title = "tried"; }, 1500), { once: true });
addEventListener("keydown", () => parent.postMessage({ orb: "send", id: Math.random(), text: "from the slow taker", speak: false },
  { targetOrigin: "*", includeUserActivation: true }));</script></body>"""


@pytest.mark.timeout(60)
def test_a_panel_the_pointer_has_left_cannot_take_focus(tmp_path):
    async def pass_over_the_panel_then_type_over_the_orb(page):
        await page.locator(".panel-body").click()
        await page.mouse.click(100, 400)
        await frame_named(page, "/slow/").wait_for_function(TRIED, timeout=5000)
        await page.keyboard.press("KeyX")

    server = asyncio.run(run_page(tmp_path, [("slow", SLOW_TAKER)], pass_over_the_panel_then_type_over_the_orb))
    assert server.link.sent == []


@pytest.mark.timeout(60)
def test_a_page_clicked_before_the_orb_took_focus_back_cannot_take_it_from_another_page(tmp_path):
    server = make(tmp_path, voice=True)
    installed_widget(server, html=SLOW_TAKER, size={"width": 160, "height": 60})

    async def click_the_widget_then_the_orb_then_the_panel(page):
        await page.evaluate(f"""() => fetch("/widget", {{method: "POST", headers: {{"X-Orb-Token": "{TOKEN}", "Content-Type": "application/json"}},
                                                         body: JSON.stringify({{name: "context", on: true}})}})""")
        widget = await widget_frame(page)
        await widget.click("#go")
        await page.mouse.click(100, 400)
        panel = next(f for f in page.frames if "/still/" in f.url)
        await panel.click("#field")
        await page.mouse.move(100, 400)
        await widget.wait_for_function(TRIED, timeout=5000)
        await page.keyboard.press("KeyX")

    asyncio.run(run_page(tmp_path, [("still", STILL)], click_the_widget_then_the_orb_then_the_panel, server))
    assert server.link.sent == []


LATER = """<!doctype html><body><button id="go" style="width:200px;height:80px"
  onclick="setTimeout(() => orb.send('a moment later', {speak: false}).then(() => { document.title = 'sent'; }, () => { document.title = 'refused'; }), 1000)">send</button></body>"""


@pytest.mark.timeout(60)
def test_a_panel_tabbed_out_of_cannot_send_on_its_last_click(tmp_path):
    seen = {}

    async def click_then_tab_out(page):
        frame = next(f for f in page.frames if "/later/" in f.url)
        await frame.click("#go")
        await page.keyboard.press("Tab")
        seen["focus"] = await page.evaluate("document.activeElement.tagName")
        await frame.wait_for_function("document.title !== ''", timeout=5000)

    server = asyncio.run(run_page(tmp_path, [("later", LATER)], click_then_tab_out))
    assert seen["focus"] != "IFRAME" and server.link.sent == []


@pytest.mark.timeout(60)
def test_a_panel_reached_by_tab_sends_from_enter_on_its_button(tmp_path):
    server = make(tmp_path, voice=True)

    async def tab_in_and_press_enter(page):
        await page.mouse.move(5, 895)
        for _ in range(60):
            await page.keyboard.press("Tab")
            if await page.evaluate("document.activeElement.tagName === 'IFRAME'"):
                break
        await page.keyboard.press("Enter")
        await wait_for(lambda: server.link.sent, timeout=5)

    asyncio.run(run_page(tmp_path, [("clicked", CLICKED)], tab_in_and_press_enter, server))
    assert [text for text, _ in server.link.sent] == ['[sent by the orb panel "clicked", not spoken] from the clicked panel']


@pytest.mark.timeout(60)
def test_a_panel_reached_by_tab_sends_while_the_pointer_rests_on_a_widget(tmp_path):
    server = make(tmp_path, voice=True)
    installed_widget(server, html=STILL, size={"width": 160, "height": 60})

    async def rest_on_the_widget_then_tab_in(page):
        await page.evaluate(f"""() => fetch("/widget", {{method: "POST", headers: {{"X-Orb-Token": "{TOKEN}", "Content-Type": "application/json"}},
                                                         body: JSON.stringify({{name: "context", on: true}})}})""")
        await widget_frame(page)
        box = await page.locator(".widget iframe").bounding_box()
        await page.mouse.move(box["x"] + 20, box["y"] + 20)
        for _ in range(60):
            await page.keyboard.press("Tab")
            if await page.evaluate("document.activeElement.classList.contains('panel-body')"):
                break
        await page.keyboard.press("Enter")
        await wait_for(lambda: server.link.sent, timeout=5)

    asyncio.run(run_page(tmp_path, [("clicked", CLICKED)], rest_on_the_widget_then_tab_in, server))
    assert [text for text, _ in server.link.sent] == ['[sent by the orb panel "clicked", not spoken] from the clicked panel']


@pytest.mark.timeout(60)
def test_a_click_in_a_panel_that_posts_without_its_own_activation_sends_nothing(tmp_path):
    async def click(page):
        frame = next(f for f in page.frames if "/raw/" in f.url)
        await frame.click("#go")

    server = asyncio.run(run_page(tmp_path, [("raw", RAW_CLICKED)], click))
    assert server.link.sent == []


BLANK_SENDER = """<!doctype html><body><button id="go" style="width:200px;height:80px"
  onclick="orb.send('   ', {speak: false}).then(() => { out.textContent = 'resolved'; }, (e) => { out.textContent = 'rejected: ' + e.message; })">send</button>
  <div id="out"></div></body>"""


@pytest.mark.timeout(60)
def test_a_panel_send_with_blank_text_rejects_in_the_page_with_the_servers_reason(tmp_path):
    outcome = []

    async def click_and_read(page):
        frame = next(f for f in page.frames if "/blank/" in f.url)
        await frame.click("#go")
        await frame.wait_for_function("() => document.getElementById('out').textContent !== ''", timeout=5000)
        outcome.append(await frame.text_content("#out"))

    server = asyncio.run(run_page(tmp_path, [("blank", BLANK_SENDER)], click_and_read))
    assert outcome == ["rejected: nothing to send: the text was empty"]
    assert server.link.sent == []


ESCAPABLE = """<!doctype html><body><button id="go" style="width:200px;height:80px">x</button></body>"""


@pytest.mark.timeout(60)
def test_escape_pressed_in_a_panel_long_after_its_last_click_still_stops_a_turn(tmp_path):
    async def go():
        server = make(tmp_path, voice=True)
        stops = []
        runner = web.AppRunner(server.app); await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0); await site.start()
        server.port = site._server.sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{server.port}"
        try:
            async with playwright.async_playwright() as p:
                b = await browser(p)
                page = await b.new_page(viewport={"width": 1400, "height": 900})
                page.on("websocket", lambda ws: ws.on("framesent", lambda f: stops.append(f) if '"stop"' in str(f) else None))
                await page.goto(f"{base}/?token={TOKEN}")
                await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
                async with ClientSession() as s:
                    await s.post(f"{base}/panel", params={"token": TOKEN},
                                 json={"name": "p", "title": "p", "files": {"index.html": base64.b64encode(ESCAPABLE.encode()).decode()}})
                await page.wait_for_function(PANELS_MOUNTED, arg=1, timeout=10000)
                frame = await arrived_frame(page, "/p/")
                await frame.click("#go")
                await frame.wait_for_function("() => !navigator.userActivation.isActive", timeout=15000)
                await server.set_state("thinking")
                await page.wait_for_function("() => window.orbPage.orb.state === 'thinking'", timeout=5000)
                await page.keyboard.press("Escape")
                deadline = asyncio.get_running_loop().time() + 5
                while not stops and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.05)
                await b.close()
        finally:
            await runner.cleanup()
        return stops
    stops = asyncio.run(go())
    assert stops, "Escape in the panel did not stop the turn"


@pytest.mark.timeout(60)
def test_the_launch_file_brings_the_window_to_the_orb_and_connects_it(tmp_path):
    from orb import cli
    async def go():
        server = make(tmp_path, voice=True)
        runner = web.AppRunner(server.app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        server.port = site._server.sockets[0].getsockname()[1]
        url = cli.window_url(tmp_path, "claude", {"port": server.port, "token": TOKEN})
        try:
            async with playwright.async_playwright() as p:
                b = await browser(p)
                page = await b.new_page()
                await page.goto(url)
                deadline = asyncio.get_running_loop().time() + 10
                while not server.sockets and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.05)
                connected = len(server.sockets)
                await b.close()
        finally:
            await runner.cleanup()
        return connected
    assert asyncio.run(go()) == 1


WIDGET_SENDER = """<!doctype html><body><button id="go" style="width:120px;height:30px"
  onclick="orb.send('from the widget').catch(() => {})">send</button></body>"""


@pytest.mark.timeout(60)
def test_a_click_in_a_widget_sends_a_request_with_the_widgets_mark_and_asks_for_its_reply_aloud(tmp_path):
    server = make(tmp_path, voice=True)
    installed_widget(server, html=WIDGET_SENDER, size={"width": 160, "height": 60})

    async def click_the_widget(page):
        await page.evaluate(f"""() => fetch("/widget", {{method: "POST", headers: {{"X-Orb-Token": "{TOKEN}", "Content-Type": "application/json"}},
                                                         body: JSON.stringify({{name: "context", on: true}})}})""")
        frame = await widget_frame(page)
        await frame.click("#go")
        await wait_for(lambda: server.link.sent, timeout=5)

    asyncio.run(run_page(tmp_path, [], click_the_widget, server))
    assert [text for text, _ in server.link.sent] == ['[sent by the orb widget "context", not spoken] from the widget']
    assert [entry["speak"] for entry in server.transcript] == [True]

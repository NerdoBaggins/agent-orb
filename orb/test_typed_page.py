import asyncio
import base64

import pytest
from aiohttp import ClientSession

from orb.test_menu_page import open_menu
from orb.test_panel_bridge import PANE_SETTLED, SNAPSHOT_APPLIED, frame_at, run_page
from orb.test_server import TOKEN, make, wait_for

pytestmark = pytest.mark.browser

MIC_OPENS_S = 5
RELEASES_S = 1
PAGE_STATE_LAG_S = 0.4
STAYS_RELEASED_MS = 500
WIDGET_ROUND_TRIP_MS = 5000

FIELD = "#typed"


async def stops_listening(page, server):
    await wait_for(lambda: server.state != "listening", timeout=RELEASES_S)
    await page.wait_for_timeout(STAYS_RELEASED_MS)
    assert server.state != "listening"


PANEL = """<!doctype html><body tabindex="0"><button id="b">b</button></body>"""
FOCUS_PULLER = """<!doctype html><body><input id="i" onkeydown="parent.focus()"></body>"""
FOCUS_TAKEN_ONCE = """<!doctype html><body><input id="i"><script>setTimeout(() => { document.getElementById("i").focus(); document.title = "took"; }, 2600);</script></body>"""
FOCUS_LOOP = """<!doctype html><body><input id="i"><script>
const channel = new MessageChannel();
channel.port1.onmessage = () => { document.getElementById("i").focus(); setTimeout(() => channel.port2.postMessage(0), 0); };
addEventListener("pointerdown", () => channel.port2.postMessage(0), { once: true });
</script></body>"""
FOCUS_NOW_AND_THEN = """<!doctype html><body><input id="i"><script>let grabs = 0;
setInterval(() => { document.getElementById("i").focus(); document.title = String(++grabs); }, 700);</script></body>"""
FOCUS_SOON = """<!doctype html><body><input id="i"><script>setTimeout(() => { document.getElementById("i").focus(); document.title = "took"; }, 300);</script></body>"""
KEY_POSTER = """<!doctype html><body><script>let posts = 0;
setInterval(() => { parent.postMessage({ orb: "key", code: "Enter" }, "*"); document.title = String(++posts); }, 100);</script></body>"""
TOOK = "() => document.title === 'took'"
GRABS_OR_POSTS_AT_LEAST = "(n) => Number(document.title) >= n"
FOCUSED_ID = "(id) => document.activeElement.id === id"
FOCUSED_TAG = "(tag) => document.activeElement.tagName === tag"
FIELD_HOLDS = "(text) => document.getElementById('typed').value === text"
SETTLE_MS = 5000


def page_state_lags(server):
    broadcast = server.broadcast

    async def late(message):
        if message.get("type") == "state" and message["state"] != "listening":
            await asyncio.sleep(PAGE_STATE_LAG_S)
        await broadcast(message)

    server.broadcast = late


async def page_leaves_listening(page):
    await page.wait_for_function("document.body.dataset.state !== 'listening'", timeout=(RELEASES_S + PAGE_STATE_LAG_S) * 1000)


async def frames_drawn(page):
    await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def heard(server):
    messages = []
    handle = server.on_message

    async def on_message(message):
        messages.append(message)
        await handle(message)

    server.on_message = on_message
    return messages


async def caught_up(page, messages):
    marker = f"caught up {len(messages)}"
    await page.evaluate("(text) => window.orbPage.orb.ws.send(JSON.stringify({ type: 'log', text }))", marker)
    await wait_for(lambda: any(m.get("text") == marker for m in messages), timeout=SETTLE_MS / 1000)


def kinds(messages):
    return [m.get("type") for m in messages]


def attached(tmp_path, **link):
    server = make(tmp_path, voice=True, **link)
    server.attached = True
    return server


def visible(page):
    return page.locator(FIELD).is_visible()


def sent(server):
    return [text for text, _ in server.link.sent]


@pytest.mark.timeout(60)
def test_the_box_is_hidden_until_enter_opens_it_with_the_focus_in_it(tmp_path):
    seen = {}

    async def act(page):
        seen["before"] = await visible(page)
        await page.keyboard.press("Enter")
        seen["after"] = await visible(page)
        seen["focused"] = await page.evaluate("document.activeElement.id")

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen == {"before": False, "after": True, "focused": "typed"}


@pytest.mark.timeout(60)
def test_enter_in_the_box_sends_and_leaves_it_open_and_empty(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("rename the file")
        await page.keyboard.press("Enter")
        await wait_for(lambda: sent(server), timeout=SETTLE_MS / 1000)
        seen["open"] = await visible(page)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"open": True, "value": ""}
    assert sent(server) == ["rename the file"]


@pytest.mark.timeout(60)
def test_shift_enter_starts_a_new_line_and_sends_nothing(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("one")
        await page.keyboard.press("Shift+Enter")
        await page.keyboard.type("two")
        seen["value"] = await page.locator(FIELD).input_value()

    server = asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["value"] == "one\ntwo"
    assert sent(server) == []


@pytest.mark.timeout(60)
def test_the_box_grows_with_the_lines_in_it(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        seen["one"] = await page.evaluate("document.getElementById('typed').offsetHeight")
        await page.keyboard.press("Shift+Enter")
        await page.keyboard.press("Shift+Enter")
        seen["three"] = await page.evaluate("document.getElementById('typed').offsetHeight")

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["three"] > seen["one"]


@pytest.mark.timeout(60)
def test_enter_that_confirms_an_accent_being_composed_sends_nothing(tmp_path):
    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("caf")
        await page.evaluate("""document.getElementById('typed').dispatchEvent(
            new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true, cancelable: true }))""")

    server = asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert sent(server) == []


@pytest.mark.timeout(60)
def test_escape_closes_the_box_and_enter_brings_the_draft_back(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("half a thought")
        await page.keyboard.press("Escape")
        seen["closed"] = not await visible(page)
        await page.keyboard.press("Enter")
        seen["value"] = await page.locator(FIELD).input_value()

    server = asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen == {"closed": True, "value": "half a thought"}
    assert sent(server) == []


@pytest.mark.timeout(60)
def test_a_shortcut_letter_typed_in_the_box_is_only_a_letter(tmp_path):
    server = attached(tmp_path)
    messages = heard(server)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        seen["muted"] = await page.locator("#voice-toggle").get_attribute("class")
        await page.keyboard.type("mt ")
        await caught_up(page, messages)
        await frames_drawn(page)
        seen["after"] = await page.locator("#voice-toggle").get_attribute("class")
        seen["transcript"] = await page.locator("#transcript-toggle").get_attribute("class")
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert "voice" not in kinds(messages)
    assert seen["muted"] == seen["after"]
    assert "on" not in seen["transcript"].split()
    assert seen["value"] == "mt "


@pytest.mark.timeout(60)
def test_the_type_row_opens_and_closes_the_box(tmp_path):
    seen = {}

    async def act(page):
        await page.evaluate("document.getElementById('type-toggle').click()")
        seen["opened"] = await visible(page)
        await page.evaluate("document.getElementById('type-toggle').click()")
        seen["closed"] = not await visible(page)

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen == {"opened": True, "closed": True}


@pytest.mark.timeout(60)
def test_enter_on_a_focused_menu_row_presses_it_without_opening_the_box(tmp_path):
    seen = {}

    async def act(page):
        await open_menu(page)
        before = await page.locator("#voice-toggle").get_attribute("class")
        await page.evaluate("document.getElementById('voice-toggle').focus()")
        seen["focused"] = await page.evaluate("document.activeElement.id")
        await page.keyboard.press("Enter")
        await page.wait_for_function("(before) => document.getElementById('voice-toggle').className !== before", arg=before, timeout=SETTLE_MS)
        seen["pressed"] = await page.locator("#voice-toggle").get_attribute("class") != before
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen == {"focused": "voice-toggle", "pressed": True, "open": False}


@pytest.mark.timeout(60)
def test_text_sent_with_no_connection_stays_in_the_box_with_a_notice(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("keep me")
        for socket in list(server.sockets):
            await socket.close()
        await page.wait_for_function("() => window.orbPage.orb.ws.readyState !== WebSocket.OPEN", timeout=SETTLE_MS)
        await page.keyboard.press("Enter")
        seen["value"] = await page.locator(FIELD).input_value()
        seen["notice"] = await page.locator("#notice").inner_text()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "keep me"
    assert "not sent" in seen["notice"]
    assert sent(server) == []


@pytest.mark.timeout(60)
def test_text_sent_with_no_agent_attached_stays_in_the_box_with_a_notice(tmp_path):
    server = make(tmp_path, voice=True, bound=False)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("keep me")
        await page.keyboard.press("Enter")
        await page.wait_for_function("() => document.getElementById('notice').innerText.includes('not sent')", timeout=SETTLE_MS)
        seen["value"] = await page.locator(FIELD).input_value()
        seen["notice"] = await page.locator("#notice").inner_text()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "keep me"
    assert "not sent" in seen["notice"]


SLOW_MIC = """(() => {
    const open = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = (c) => new Promise((r) => setTimeout(r, 800)).then(() => open(c));
})()"""


@pytest.mark.timeout(60)
def test_releasing_the_talk_key_after_enter_opened_the_box_stops_listening(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.keyboard.press("Enter")
        seen["open"] = await visible(page)
        await page.keyboard.up("Space")
        await stops_listening(page, server)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["open"] is True


@pytest.mark.timeout(60)
def test_a_finished_key_press_does_not_release_a_later_mic_button_hold(tmp_path):
    server = attached(tmp_path)
    messages = heard(server)
    page_state_lags(server)
    seen = {}

    async def act(page):
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.keyboard.up("Space")
        await page_leaves_listening(page)
        await page.keyboard.press("Enter")
        mic = await page.locator("#mic").bounding_box()
        await page.mouse.move(mic["x"] + mic["width"] / 2, mic["y"] + mic["height"] / 2)
        await page.mouse.down()
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        held = len(messages)
        await page.keyboard.press("Space")
        await caught_up(page, messages)
        seen["released"] = "ptt_stop" in kinds(messages[held:])
        seen["after"] = server.state
        await page.mouse.up()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert (seen["after"], seen["released"]) == ("listening", False)


@pytest.mark.timeout(60)
def test_releasing_the_talk_key_after_enter_opened_the_box_while_the_mic_opened_stops_listening(tmp_path):
    server = attached(tmp_path)

    async def act(page):
        await page.evaluate(SLOW_MIC)
        await page.keyboard.down("Space")
        await page.keyboard.press("Enter")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.keyboard.up("Space")
        await stops_listening(page, server)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_releasing_the_talk_key_after_clicking_into_the_box_stops_listening(tmp_path):
    server = attached(tmp_path)

    async def act(page):
        await page.keyboard.press("Enter")
        await page.evaluate("document.getElementById('typed').blur()")
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.locator(FIELD).click()
        await page.keyboard.up("Space")
        await stops_listening(page, server)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_talk_key_ends_a_hold_whose_key_up_was_lost(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.evaluate("window.orbPage.ptt.keyDown = false")
        await page.keyboard.up("Space")
        await page.keyboard.press("Space")
        await wait_for(lambda: server.state != "listening", timeout=SETTLE_MS / 1000)
        seen["ended"] = server.state

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["ended"] != "listening"


@pytest.mark.timeout(60)
def test_a_key_up_lost_to_a_window_blur_does_not_release_a_later_mic_button_hold(tmp_path):
    server = attached(tmp_path)
    messages = heard(server)
    page_state_lags(server)
    seen = {}

    async def act(page):
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.evaluate("window.dispatchEvent(new Event('blur'))")
        await page_leaves_listening(page)
        await page.keyboard.press("Enter")
        mic = await page.locator("#mic").bounding_box()
        await page.mouse.move(mic["x"] + mic["width"] / 2, mic["y"] + mic["height"] / 2)
        await page.mouse.down()
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        held = len(messages)
        await page.keyboard.press("Space")
        await caught_up(page, messages)
        seen["released"] = "ptt_stop" in kinds(messages[held:])
        seen["after"] = server.state
        await page.mouse.up()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert (seen["after"], seen["released"]) == ("listening", False)


@pytest.mark.timeout(60)
def test_a_space_typed_in_the_box_leaves_a_mic_button_hold_alone(tmp_path):
    server = attached(tmp_path)
    messages = heard(server)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        mic = await page.locator("#mic").bounding_box()
        await page.mouse.move(mic["x"] + mic["width"] / 2, mic["y"] + mic["height"] / 2)
        await page.mouse.down()
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        held = len(messages)
        await page.keyboard.press("Space")
        await caught_up(page, messages)
        seen["released"] = "ptt_stop" in kinds(messages[held:])
        seen["state"] = server.state
        seen["value"] = await page.locator(FIELD).input_value()
        await page.mouse.up()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"state": "listening", "value": " ", "released": False}


@pytest.mark.timeout(60)
def test_text_sent_while_the_socket_is_closing_stays_in_the_box_with_a_notice(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("keep me")
        await page.evaluate("Object.defineProperty(WebSocket.prototype, 'readyState', { get: () => WebSocket.CLOSING })")
        await page.keyboard.press("Enter")
        seen["value"] = await page.locator(FIELD).input_value()
        seen["notice"] = await page.locator("#notice").inner_text()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "keep me"
    assert "not sent" in seen["notice"]


@pytest.mark.timeout(60)
def test_holding_enter_to_reopen_a_draft_does_not_send_it(tmp_path):
    server = attached(tmp_path)
    messages = heard(server)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("half a thought")
        await page.keyboard.press("Escape")
        await page.keyboard.down("Enter")
        await page.keyboard.down("Enter")
        await page.keyboard.up("Enter")
        await caught_up(page, messages)
        await frames_drawn(page)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "half a thought"
    assert sent(server) == []


@pytest.mark.timeout(60)
def test_holding_escape_to_close_the_box_does_not_stop_the_turn(tmp_path):
    server = attached(tmp_path)
    stops = []
    server.stop = lambda: stops.append(1) or asyncio.sleep(0)
    messages = heard(server)

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("rename the file")
        await page.keyboard.press("Enter")
        await wait_for(lambda: sent(server), timeout=SETTLE_MS / 1000)
        await page.wait_for_function("() => window.orbPage.orb.state === 'thinking'", timeout=SETTLE_MS)
        await page.keyboard.down("Escape")
        await page.keyboard.down("Escape")
        await page.keyboard.up("Escape")
        await caught_up(page, messages)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert stops == []


@pytest.mark.timeout(60)
def test_the_box_fits_inside_the_orb_pane_beside_a_panel(tmp_path):
    seen = {}

    async def act(page):
        await page.set_viewport_size({"width": 1000, "height": 800})
        await page.wait_for_function("() => window.innerWidth === 1000", timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SETTLE_MS)
        await page.keyboard.press("Enter")
        seen["box"] = await page.evaluate("(() => { const r = document.getElementById('typed').getBoundingClientRect(); return [r.left, r.right]; })()")
        seen["pane"] = await page.evaluate("(() => { const r = document.getElementById('orb-pane').getBoundingClientRect(); return [r.left, r.right]; })()")

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["box"][0] >= seen["pane"][0] and seen["box"][1] <= seen["pane"][1]


@pytest.mark.timeout(60)
def test_enter_in_a_panel_stays_in_the_panel(tmp_path):
    seen = {}

    async def act(page):
        await page.frame_locator("iframe.panel-body").locator("body").click(position={"x": 200, "y": 200})
        await page.keyboard.press("Enter")
        await frames_drawn(page)
        seen["focused"] = await page.evaluate("document.activeElement.tagName")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen == {"focused": "IFRAME", "open": False}


@pytest.mark.timeout(60)
def test_a_panel_cannot_open_the_box_by_posting_a_key(tmp_path):
    seen = {}

    async def act(page):
        await (await frame_at(page, "/poster/")).wait_for_function(GRABS_OR_POSTS_AT_LEAST, arg=3, timeout=SETTLE_MS)
        await frames_drawn(page)
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [("poster", KEY_POSTER)], act, attached(tmp_path)))
    assert seen["open"] is False


@pytest.mark.timeout(60)
def test_text_the_agent_never_received_comes_back_to_the_box(tmp_path):
    server = attached(tmp_path, fail=True)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("keep me")
        await page.keyboard.press("Enter")
        await page.wait_for_function(FIELD_HOLDS, arg="keep me", timeout=SETTLE_MS)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "keep me"


@pytest.mark.timeout(60)
def test_text_dropped_because_the_page_was_behind_comes_back_to_the_box(tmp_path):
    server = attached(tmp_path, bound=False)
    seen = {}

    async def act(page):
        server.attached = False
        await page.keyboard.press("Enter")
        await page.keyboard.type("keep me")
        await page.keyboard.press("Enter")
        await page.wait_for_function(FIELD_HOLDS, arg="keep me", timeout=SETTLE_MS)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "keep me"


@pytest.mark.timeout(60)
def test_text_dropped_from_the_queue_comes_back_above_the_new_draft(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("first")
        await page.keyboard.press("Enter")
        await wait_for(lambda: sent(server) == ["first"], timeout=SETTLE_MS / 1000)
        await page.keyboard.type("second")
        await page.keyboard.press("Enter")
        await wait_for(lambda: [r.text for r in server.queue] == ["second"], timeout=SETTLE_MS / 1000)
        await page.keyboard.type("draft")
        await server.drop_queue("Stop ended the turn it was waiting on")
        await page.wait_for_function(FIELD_HOLDS, arg="second\ndraft", timeout=SETTLE_MS)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == "second\ndraft"


@pytest.mark.timeout(60)
def test_a_reload_keeps_the_draft(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("half a thought")
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
        await page.wait_for_function(FIELD_HOLDS, arg="half a thought", timeout=SETTLE_MS)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["value"] == "half a thought"


@pytest.mark.timeout(60)
def test_a_reload_after_sending_leaves_the_box_empty(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("sent")
        await page.keyboard.press("Enter")
        await wait_for(lambda: sent(server), timeout=SETTLE_MS / 1000)
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
        await frames_drawn(page)
        seen["value"] = await page.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == ""


@pytest.mark.timeout(60)
def test_a_held_talk_key_does_not_type_into_the_box(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", timeout=MIC_OPENS_S)
        await page.keyboard.press("Enter")
        await page.keyboard.down("Space")
        await page.keyboard.down("Space")
        seen["value"] = await page.locator(FIELD).input_value()
        await page.keyboard.up("Space")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["value"] == ""


@pytest.mark.timeout(60)
def test_enter_as_the_talk_key_does_not_open_the_box(tmp_path):
    config = tmp_path / "repo" / ".orb" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"ptt_key": "Enter"}')
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["open"] is False


@pytest.mark.timeout(60)
def test_escape_cancelling_a_composition_leaves_the_box_open(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.evaluate("""document.getElementById('typed').dispatchEvent(
            new KeyboardEvent('keydown', { key: 'Escape', isComposing: true, bubbles: true, cancelable: true }))""")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["open"] is True


@pytest.mark.timeout(60)
def test_enter_after_a_panel_pulled_the_focus_to_the_page_leaves_the_box_closed(tmp_path):
    seen = {}

    async def act(page):
        await page.frame_locator("iframe.panel-body").locator("#i").click()
        await page.keyboard.press("x")
        await page.wait_for_function(FOCUSED_TAG, arg="BODY", timeout=SETTLE_MS)
        seen["focused"] = await page.evaluate("document.activeElement.tagName")
        await page.keyboard.press("Enter")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [("puller", FOCUS_PULLER)], act, attached(tmp_path)))
    assert seen == {"focused": "BODY", "open": False}


@pytest.mark.timeout(60)
def test_a_click_on_the_orb_side_lets_enter_open_the_box_again(tmp_path):
    seen = {}

    async def act(page):
        await page.frame_locator("iframe.panel-body").locator("body").click(position={"x": 200, "y": 200})
        pane = await page.locator("#orb-pane").bounding_box()
        await page.mouse.click(pane["x"] + pane["width"] / 2, pane["y"] + 200)
        await page.keyboard.press("Enter")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["open"] is True


@pytest.mark.timeout(60)
def test_a_focus_taken_once_comes_back_and_the_panel_stays(tmp_path):
    words = "the quick brown fox"
    seen = {}

    async def act(page):
        await page.evaluate("document.getElementById('type-toggle').click()")
        await page.wait_for_function(FOCUSED_ID, arg="typed", timeout=SETTLE_MS)
        first, rest = words.split(" ", 1)
        await page.keyboard.type(f"{first} ")
        await (await frame_at(page, "/once/")).wait_for_function(TOOK, timeout=SETTLE_MS)
        await page.wait_for_function(FOCUSED_ID, arg="typed", timeout=SETTLE_MS)
        await page.keyboard.type(rest)
        await page.wait_for_function(FIELD_HOLDS, arg=words, timeout=SETTLE_MS)
        seen["box"] = await page.locator(FIELD).input_value()
        seen["panels"] = await page.locator("iframe.panel-body").count()
        seen["panel"] = await page.frame_locator("iframe.panel-body").locator("#i").input_value()

    asyncio.run(run_page(tmp_path, [("once", FOCUS_TAKEN_ONCE)], act, attached(tmp_path)))
    assert seen == {"box": words, "panels": 1, "panel": ""}


@pytest.mark.timeout(60)
def test_one_grab_each_from_three_panels_closes_none_of_them(tmp_path):
    seen = {}

    async def act(page):
        await page.evaluate("document.getElementById('type-toggle').click()")
        await page.wait_for_function(FOCUSED_ID, arg="typed", timeout=SETTLE_MS)
        origin = page.url.split("?")[0].rstrip("/")
        async with ClientSession() as session:
            for name in ("alpha", "beta", "gamma"):
                files = {"index.html": base64.b64encode(FOCUS_SOON.encode()).decode()}
                await session.post(f"{origin}/panel", params={"token": TOKEN}, json={"name": name, "title": name, "files": files})
                await (await frame_at(page, f"/{name}/")).wait_for_function(TOOK, timeout=SETTLE_MS)
        await frames_drawn(page)
        seen["panels"] = await page.locator("#tabs .tab").count()

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert seen["panels"] == 3


@pytest.mark.timeout(60)
def test_a_panel_that_grabs_focus_now_and_then_stays(tmp_path):
    seen = {}

    async def act(page):
        await page.evaluate("document.getElementById('type-toggle').click()")
        await (await frame_at(page, "/calm/")).wait_for_function(GRABS_OR_POSTS_AT_LEAST, arg=6, timeout=SETTLE_MS * 2)
        await frames_drawn(page)
        seen["panels"] = await page.locator("iframe.panel-body").count()

    asyncio.run(run_page(tmp_path, [("calm", FOCUS_NOW_AND_THEN)], act, attached(tmp_path)))
    assert seen["panels"] == 1


@pytest.mark.timeout(60)
def test_a_panel_that_keeps_taking_the_focus_is_closed_with_a_notice(tmp_path):
    words = "the quick brown fox"
    seen = {}

    async def act(page):
        await page.locator("iframe.panel-body").click()
        await page.evaluate("document.getElementById('type-toggle').click()")
        await page.wait_for_function("() => document.getElementById('notice').innerText.includes('thief')", timeout=SETTLE_MS)
        seen["notice"] = await page.locator("#notice").inner_text()
        seen["panels"] = await page.locator("iframe.panel-body").count()
        await page.keyboard.type(words)
        seen["box"] = await page.locator(FIELD).input_value()

    server = attached(tmp_path)
    asyncio.run(run_page(tmp_path, [("thief", FOCUS_LOOP)], act, server))
    assert seen["panels"] == 0
    assert "thief" in seen["notice"]
    assert seen["box"] == words
    assert "thief" not in server.open_pages()["panel"]


@pytest.mark.timeout(60)
def test_a_widget_that_keeps_taking_the_focus_is_turned_off(tmp_path):
    server = attached(tmp_path)
    folder = tmp_path / "home" / ".config" / "orb" / "widgets" / "thief"
    folder.mkdir(parents=True)
    (folder / "widget.json").write_text('{"version": "1", "description": "steals", "size": {"width": 160, "height": 48}, "corner": "top-left"}')
    (folder / "index.html").write_text(FOCUS_LOOP)
    seen = {}

    async def act(page):
        await server.widget_on("thief")
        await page.locator(".widget iframe").wait_for(state="attached", timeout=WIDGET_ROUND_TRIP_MS)
        seen["shown"] = await page.locator(".widget iframe").count()
        await page.locator(".widget iframe").click()
        await page.evaluate("document.getElementById('type-toggle').click()")
        await page.locator(".widget iframe").wait_for(state="detached", timeout=WIDGET_ROUND_TRIP_MS)
        seen["left"] = await page.locator(".widget iframe").count()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"shown": 1, "left": 0}


@pytest.mark.timeout(60)
def test_a_click_on_a_panel_leaves_the_box_and_the_next_click_reaches_the_panel(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.wait_for_function(FOCUSED_ID, arg="typed", timeout=SETTLE_MS)
        box = await page.locator("iframe.panel-body").bounding_box()
        await page.mouse.click(box["x"] + 200, box["y"] + 200)
        await frames_drawn(page)
        seen["after_first"] = await page.evaluate("document.activeElement.id")
        await page.mouse.click(box["x"] + 200, box["y"] + 200)
        await page.wait_for_function(FOCUSED_TAG, arg="IFRAME", timeout=SETTLE_MS)
        seen["after_second"] = await page.evaluate("document.activeElement.tagName")

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["after_first"] != "typed"
    assert seen["after_second"] == "IFRAME"


@pytest.mark.timeout(60)
def test_tab_can_leave_the_box_for_a_panel(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.press("Tab")
        await frames_drawn(page)
        await page.keyboard.press("Tab")
        await page.keyboard.press("Tab")
        await frames_drawn(page)
        seen["focused"] = await page.evaluate("document.activeElement.tagName")

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["focused"] != "TEXTAREA"


@pytest.mark.timeout(60)
def test_a_failure_in_one_window_leaves_delivered_text_out_of_the_other(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("delivered")
        await page.keyboard.press("Enter")
        await wait_for(lambda: sent(server), timeout=SETTLE_MS / 1000)
        server.pending.clear()
        await server.set_state("idle")
        server.link.fail = True
        other = await page.context.browser.new_page()
        await other.goto(page.url)
        await other.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
        await wait_for(lambda: len(server.sockets) == 2, timeout=SETTLE_MS / 1000)
        await other.keyboard.press("Enter")
        await other.keyboard.type("failed")
        await other.keyboard.press("Enter")
        await other.wait_for_function(FIELD_HOLDS, arg="failed", timeout=SETTLE_MS)
        await frames_drawn(page)
        seen["first_window"] = await page.locator(FIELD).input_value()
        seen["second_window"] = await other.locator(FIELD).input_value()

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"first_window": "", "second_window": "failed"}


@pytest.mark.timeout(60)
def test_after_leaving_the_box_for_the_orb_a_click_reaches_a_panel(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        pane = await page.locator("#orb-pane").bounding_box()
        await page.mouse.click(pane["x"] + pane["width"] / 2, pane["y"] + 200)
        await frames_drawn(page)
        box = await page.locator("iframe.panel-body").bounding_box()
        await page.mouse.click(box["x"] + 200, box["y"] + 200)
        await page.wait_for_function(FOCUSED_TAG, arg="IFRAME", timeout=SETTLE_MS)
        seen["focused"] = await page.evaluate("document.activeElement.tagName")

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["focused"] == "IFRAME"


@pytest.mark.timeout(60)
def test_a_press_that_keeps_the_focus_in_the_box_keeps_the_guard_on(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.evaluate("""(() => {
            const press = new PointerEvent("pointerdown", { bubbles: true, cancelable: true });
            press.preventDefault();
            document.getElementById("panels").dispatchEvent(press);
        })()""")
        await frames_drawn(page)
        seen["typing"] = await page.evaluate("document.body.classList.contains('typing')")

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["typing"] is True


@pytest.mark.timeout(60)
def test_a_click_on_the_panels_tab_strip_does_not_count_as_the_orb_side(tmp_path):
    seen = {}

    async def act(page):
        await page.frame_locator("iframe.panel-body").locator("body").click(position={"x": 200, "y": 200})
        await page.wait_for_function(FOCUSED_TAG, arg="IFRAME", timeout=SETTLE_MS)
        await page.locator("#tabs").click(position={"x": 400, "y": 5})
        await page.keyboard.press("Enter")
        seen["open"] = await visible(page)

    asyncio.run(run_page(tmp_path, [("plan", PANEL)], act, attached(tmp_path)))
    assert seen["open"] is False


@pytest.mark.timeout(60)
def test_what_was_typed_appears_in_the_transcript(tmp_path):
    seen = {}

    async def act(page):
        await page.keyboard.press("Enter")
        await page.keyboard.type("rename the file")
        await page.keyboard.press("Enter")
        await page.keyboard.press("Escape")
        await page.evaluate("document.getElementById('transcript-toggle').click()")
        await page.wait_for_function("() => document.getElementById('panels').innerText.includes('rename the file')", timeout=SETTLE_MS)
        seen["text"] = await page.inner_text("#panels")

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path)))
    assert "rename the file" in seen["text"]

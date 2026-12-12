import asyncio
import base64

import pytest
from aiohttp import ClientSession, web

from orb import PLUGIN_ROOT, agents, releases
from orb.test_panel_bridge import SNAPSHOT_APPLIED, browser
from orb.test_server import TOKEN, make, wait_for

pytestmark = pytest.mark.browser

playwright = pytest.importorskip("playwright.async_api")

CHANGELOG = PLUGIN_ROOT / "CHANGELOG.md"
TITLES = "[...document.querySelectorAll('#builtin-releases h3')].map(h => h.textContent)"
OPEN = "document.getElementById('releases-toggle').classList.contains('on')"


SETTLE_MS = 5000
MARKS_SEEN = """() => {
  if (window.marks) return;
  window.marks = [];
  window.orbPage.orb.ws.addEventListener("message", (e) => {
    if (typeof e.data !== "string") return;
    const m = JSON.parse(e.data);
    if (m.type === "test-mark") window.marks.push(m.n);
  });
}"""
PANEL_CALLS = """() => {
  window.panelCalls = [];
  const sent = window.fetch;
  window.fetch = (url, options) => { if (String(url).startsWith("/panel")) window.panelCalls.push(String(url)); return sent(url, options); };
}"""


def heard(server):
    messages = []
    handle = server.on_message

    async def on_message(message):
        messages.append(message)
        await handle(message)

    server.on_message = on_message
    return messages


async def server_caught_up(page, messages):
    marker = f"caught up {len(messages)}"
    await page.evaluate("(text) => window.orbPage.orb.ws.send(JSON.stringify({ type: 'log', text }))", marker)
    await wait_for(lambda: any(m.get("text") == marker for m in messages), timeout=SETTLE_MS / 1000)


async def page_caught_up(server, page):
    await page.evaluate(MARKS_SEEN)
    mark = await page.evaluate("window.marks.length")
    await server.broadcast({"type": "test-mark", "n": mark})
    await page.wait_for_function("(n) => window.marks.includes(n)", arg=mark, timeout=SETTLE_MS)


def title(release):
    return f"{release['version']} — {release['date']}" if release["date"] else release["version"]


async def releases_page(tmp_path, act, prepare=None):
    server = make(tmp_path)
    runner = web.AppRunner(server.app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    server.port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{server.port}"
    try:
        async with playwright.async_playwright() as p:
            b = await browser(p)
            page = await b.new_page(viewport={"width": 1400, "height": 900})
            page.orb_server = server
            if prepare:
                await prepare(page)
            await page.goto(f"{base}/?token={TOKEN}")
            await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
            seen = await act(page, base)
            await b.close()
    finally:
        await runner.cleanup()
    return server, seen


@pytest.mark.timeout(60)
def test_pressing_r_lists_every_release_with_its_date_and_lights_the_bar_button(tmp_path):
    async def press_r(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases h3")
        return await page.evaluate(f"() => [{TITLES}, {OPEN}]")

    _, (titles, lit) = asyncio.run(releases_page(tmp_path, press_r))
    assert titles == [title(r) for r in releases.load(CHANGELOG)] and lit is True


@pytest.mark.timeout(60)
def test_pressing_r_again_closes_the_panel_and_puts_the_bar_button_out(tmp_path):
    async def press_twice(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases h3")
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases", state="detached")
        return await page.evaluate(f"() => [{OPEN}, document.querySelectorAll('#tabs .tab').length]")

    server, (lit, tabs) = asyncio.run(releases_page(tmp_path, press_twice))
    assert lit is False and tabs == 0 and "releases" not in server.panels


@pytest.mark.timeout(60)
def test_the_release_notes_button_opens_the_release_notes_panel(tmp_path):
    async def click_button(page, base):
        await page.evaluate("() => document.getElementById('releases-toggle').click()")
        await page.wait_for_selector("#builtin-releases h3")
        return await page.evaluate("() => document.querySelector('#tabs .tab-title').textContent")

    _, tab = asyncio.run(releases_page(tmp_path, click_button))
    assert tab == "Release notes"


@pytest.mark.timeout(60)
def test_every_release_and_change_has_a_speaker_button_and_a_heading_has_none(tmp_path):
    async def count(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases h3")
        return await page.evaluate("""() => [...document.querySelectorAll('#builtin-releases > div:not(.rn-zoom)')].map(
          row => [row.classList[0], row.querySelectorAll('.rn-explain').length])""")

    _, rows = asyncio.run(releases_page(tmp_path, count))
    assert {kind for kind, _ in rows} == {"rn-release", "rn-section", "rn-entry"}
    assert all(n == (0 if kind == "rn-section" else 1) for kind, n in rows)


@pytest.mark.timeout(60)
def test_the_text_size_controls_carry_no_speaker_button(tmp_path):
    async def count(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-zoom button")
        return await page.evaluate("() => document.querySelectorAll('#builtin-releases .rn-zoom .rn-explain').length")

    _, speakers = asyncio.run(releases_page(tmp_path, count))
    assert speakers == 0


@pytest.mark.timeout(60)
def test_every_speaker_button_has_an_accessible_name(tmp_path):
    async def names(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases h3")
        return await page.evaluate("() => [...document.querySelectorAll('#builtin-releases .rn-explain')].map(b => b.getAttribute('aria-label'))")

    _, labels = asyncio.run(releases_page(tmp_path, names))
    assert labels and all(labels)


@pytest.mark.timeout(60)
def test_clicking_explain_on_a_change_asks_the_agent_to_explain_it_marked_as_the_releases_panels(tmp_path):
    async def click_first_change(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-entry")
        text = await page.evaluate("() => document.querySelector('#builtin-releases .rn-entry span').textContent")
        await page.click("#builtin-releases .rn-entry .rn-explain")
        await wait_for(lambda: page.orb_server.link.sent, timeout=SETTLE_MS / 1000)
        return text

    server, entry = asyncio.run(releases_page(tmp_path, click_first_change))
    sent = server.link.sent[0][0]
    assert sent.startswith('[sent by the orb panel "releases", not spoken] Explain this agent-orb change') and entry in sent
    assert server.transcript[0]["speak"] is True


@pytest.mark.timeout(60)
def test_showing_the_panel_again_redraws_it_from_the_data_it_was_sent(tmp_path, monkeypatch):
    reads = iter([[{"version": "1.0.0", "date": "2026-01-02", "sections": [{"heading": "Added", "entries": ["first"]}]}],
                  [{"version": "2.0.0", "date": None, "sections": [{"heading": "Fixed", "entries": ["second"]}]}]])
    monkeypatch.setattr(releases, "load", lambda path: next(reads))

    async def show_twice(page, base):
        async with ClientSession() as s:
            await s.post(f"{base}/panel", params={"token": TOKEN}, json={"name": "releases", "title": "Release notes"})
            await page.wait_for_selector("#builtin-releases h3")
            first = await page.evaluate(f"() => {TITLES}")
            await s.post(f"{base}/panel", params={"token": TOKEN}, json={"name": "releases", "title": "Release notes"})
            await page.wait_for_function("() => document.querySelector('#builtin-releases h3').textContent === '2.0.0'")
        return first, await page.evaluate(f"() => {TITLES}")

    _, (first, second) = asyncio.run(releases_page(tmp_path, show_twice))
    assert first == ["1.0.0 — 2026-01-02"] and second == ["2.0.0"]


@pytest.mark.timeout(60)
def test_r_opens_nothing_with_alt_meta_or_ctrl_held_or_while_typing_in_a_text_field(tmp_path):
    async def press(page, base):
        await page.evaluate(PANEL_CALLS)
        await page.keyboard.press("Alt+r")
        await page.keyboard.press("Meta+r")
        await page.evaluate("() => dispatchEvent(new KeyboardEvent('keydown', {code: 'KeyR', ctrlKey: true, bubbles: true}))")
        await page.evaluate("() => { const box = document.createElement('input'); box.id = 'typing'; document.body.appendChild(box); box.focus(); }")
        await page.keyboard.press("r")
        await page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        return await page.evaluate("() => [window.panelCalls.length, document.getElementById('typing').value]")

    _, (opens, typed) = asyncio.run(releases_page(tmp_path, press))
    assert opens == 0 and typed == "r"


@pytest.mark.timeout(60)
def test_a_changelog_with_no_releases_says_so_instead_of_showing_an_empty_panel(tmp_path, monkeypatch):
    monkeypatch.setattr(releases, "load", lambda path: [])

    async def press_r(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases")
        await page.wait_for_function("() => document.getElementById('builtin-releases').textContent.includes('No release notes')")
        return await page.evaluate("() => [...document.getElementById('builtin-releases').childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('')")

    _, text = asyncio.run(releases_page(tmp_path, press_r))
    assert text == "No release notes were found."


ENTRY_SIZE = "() => getComputedStyle(document.querySelector('#builtin-releases .rn-entry')).fontSize"


@pytest.mark.timeout(60)
def test_the_larger_and_smaller_text_buttons_step_the_size_of_the_changes(tmp_path):
    async def resize(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-entry")
        sizes = [await page.evaluate(ENTRY_SIZE)]
        await page.click("#builtin-releases [aria-label='Larger text']")
        sizes.append(await page.evaluate(ENTRY_SIZE))
        await page.click("#builtin-releases [aria-label='Smaller text']")
        await page.click("#builtin-releases [aria-label='Smaller text']")
        sizes.append(await page.evaluate(ENTRY_SIZE))
        return sizes

    _, sizes = asyncio.run(releases_page(tmp_path, resize))
    assert sizes == ["16px", "18px", "14px"]


@pytest.mark.timeout(60)
def test_the_chosen_text_size_is_still_there_after_the_page_reloads(tmp_path):
    async def reload(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-entry")
        await page.click("#builtin-releases [aria-label='Larger text']")
        await page.click("#builtin-releases [aria-label='Larger text']")
        await page.reload()
        await page.wait_for_selector("#builtin-releases .rn-entry")
        return await page.evaluate(ENTRY_SIZE)

    _, size = asyncio.run(releases_page(tmp_path, reload))
    assert size == "20px"


@pytest.mark.timeout(60)
def test_the_panel_still_lists_the_releases_when_the_browser_will_not_store_the_size(tmp_path):
    async def block(page):
        await page.add_init_script("Object.defineProperty(window, 'localStorage', {get() { throw new Error('blocked'); }})")

    async def open_and_enlarge(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-entry")
        await page.click("#builtin-releases [aria-label='Larger text']")
        return await page.evaluate(ENTRY_SIZE)

    _, size = asyncio.run(releases_page(tmp_path, open_and_enlarge, prepare=block))
    assert size == "18px"


@pytest.mark.timeout(60)
def test_every_other_change_in_a_section_is_shaded_so_the_rows_can_be_told_apart(tmp_path, monkeypatch):
    monkeypatch.setattr(releases, "load", lambda path: [
        {"version": "1.0.0", "date": "2026-01-02", "sections": [{"heading": "Fixed", "entries": ["one", "two", "three"]}]}])

    async def shades(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-entry")
        return await page.evaluate("() => [...document.querySelectorAll('#builtin-releases .rn-entry')].map(r => getComputedStyle(r).backgroundColor)")

    _, (first, second, third) = asyncio.run(releases_page(tmp_path, shades))
    assert first == third != second


@pytest.mark.timeout(60)
def test_the_shading_is_strong_enough_to_see_against_the_panel(tmp_path, monkeypatch):
    monkeypatch.setattr(releases, "load", lambda path: [
        {"version": "1.0.0", "date": "2026-01-02", "sections": [{"heading": "Fixed", "entries": ["one", "two"]}]}])

    async def pixels(page, base):
        await page.keyboard.press("r")
        await page.wait_for_selector("#builtin-releases .rn-stripe")
        colours = []
        for row in await page.query_selector_all("#builtin-releases .rn-entry"):
            shot = base64.b64encode(await row.screenshot()).decode()
            colours.append(await page.evaluate("""async (shot) => {
              const image = new Image();
              image.src = 'data:image/png;base64,' + shot;
              await image.decode();
              const canvas = document.createElement('canvas');
              canvas.width = image.width; canvas.height = image.height;
              const context = canvas.getContext('2d');
              context.drawImage(image, 0, 0);
              return [...context.getImageData(3, Math.floor(image.height / 2), 1, 1).data].slice(0, 3);
            }""", shot))
        return colours

    _, (plain, striped) = asyncio.run(releases_page(tmp_path, pixels))
    assert max(abs(a - b) for a, b in zip(plain, striped)) >= 20


SPEAKERS = "#builtin-releases .rn-explain"
STOP_BUTTONS = "() => [...document.querySelectorAll('#builtin-releases .rn-explain')].map(b => b.classList.contains('stop'))"


async def open_releases(page):
    await page.keyboard.press("r")
    await page.wait_for_selector(SPEAKERS)


async def reverted(page):
    await page.wait_for_function("() => !document.querySelector('#builtin-releases .rn-explain.stop')", timeout=10000)


@pytest.mark.timeout(60)
def test_the_speaker_of_the_change_being_explained_becomes_a_stop_button_and_the_others_stay_speakers(tmp_path):
    async def click_second(page, base):
        await open_releases(page)
        await page.locator(SPEAKERS).nth(1).click()
        return await page.evaluate(STOP_BUTTONS), await page.locator(SPEAKERS).nth(1).get_attribute("aria-label")

    _, (stops, label) = asyncio.run(releases_page(tmp_path, click_second))
    assert stops.count(True) == 1 and stops[1] is True and label == "Stop explaining"


@pytest.mark.timeout(60)
def test_the_stop_button_turns_back_into_a_speaker_once_the_explanation_has_been_given(tmp_path):
    async def explain_and_answer(page, base):
        await open_releases(page)
        await page.locator(SPEAKERS).nth(1).click()
        server = page.orb_server
        while not server.link.sent:
            await asyncio.sleep(0.05)
        await server.deliver_reply(server.link.sent[0][1], "It is a panel.")
        await reverted(page)
        return await page.locator(SPEAKERS).nth(1).get_attribute("aria-label")

    _, label = asyncio.run(releases_page(tmp_path, explain_and_answer))
    assert label == "Explain this aloud"


@pytest.mark.timeout(60)
def test_pressing_the_stop_button_stops_the_orb_asks_nothing_more_and_turns_it_back_into_a_speaker(tmp_path):
    async def press_twice(page, base):
        await open_releases(page)
        stops = []
        server = page.orb_server
        original = server.stop

        async def record():
            stops.append(1)
            await original()

        server.stop = record
        messages = heard(server)
        server.link.interrupt = lambda: agents.Stopped.ABORTED
        await page.locator(SPEAKERS).nth(1).click()
        while not server.link.sent:
            await asyncio.sleep(0.05)
        await page.locator(SPEAKERS).nth(1).click()
        await reverted(page)
        await server_caught_up(page, messages)
        return stops, len([m for m in messages if m.get("type") == "ask"])

    _, (stops, sent) = asyncio.run(releases_page(tmp_path, press_twice))
    assert stops and sent == 1


@pytest.mark.timeout(60)
@pytest.mark.parametrize("outcome, back", [(agents.Stopped.ABORTED, True), (agents.Stopped.STILL_WAITING, False)])
def test_stopping_the_orb_from_elsewhere_turns_the_stop_button_back_only_when_the_agent_stops(tmp_path, outcome, back):
    async def escape(page, base):
        await open_releases(page)
        server = page.orb_server
        server.link.interrupt = lambda: outcome
        messages = heard(server)
        await page.locator(SPEAKERS).nth(1).click()
        while not server.link.sent:
            await asyncio.sleep(0.05)
        await page.wait_for_function("() => document.body.dataset.state === 'thinking'")
        await page.keyboard.press("Escape")
        await server_caught_up(page, messages)
        await wait_for(lambda: any(m.get("type") == "stop" for m in messages), timeout=SETTLE_MS / 1000)
        await page_caught_up(server, page)
        return await page.evaluate(STOP_BUTTONS)

    _, stops = asyncio.run(releases_page(tmp_path, escape))
    assert any(stops) is not back


@pytest.mark.timeout(60)
def test_a_request_that_cannot_be_delivered_turns_the_stop_button_back_into_a_speaker(tmp_path):
    async def undeliverable(page, base):
        await open_releases(page)
        page.orb_server.link.fail = True
        await page.locator(SPEAKERS).nth(1).click()
        await reverted(page)
        return await page.locator(SPEAKERS).nth(1).get_attribute("aria-label")

    _, label = asyncio.run(releases_page(tmp_path, undeliverable))
    assert label == "Explain this aloud"


GLYPHS = "() => [...document.querySelectorAll('#builtin-releases .rn-explain')].map(b => getComputedStyle(b, '::before').content.replace(/\"/g, ''))"


@pytest.mark.timeout(60)
def test_every_button_shows_a_speaker_and_the_one_being_explained_shows_a_stop_square(tmp_path):
    async def glyphs(page, base):
        await open_releases(page)
        before = await page.evaluate(GLYPHS)
        await page.locator(SPEAKERS).nth(1).click()
        return before, await page.evaluate(GLYPHS)

    _, (before, after) = asyncio.run(releases_page(tmp_path, glyphs))
    assert set(before) == {"🔊"} and after[1] == "■" and set(after[:1] + after[2:]) == {"🔊"}


async def explaining_second(page):
    await open_releases(page)
    await page.locator(SPEAKERS).nth(1).click()
    server = page.orb_server
    while not server.link.sent:
        await asyncio.sleep(0.05)
    await page.wait_for_function("() => document.body.dataset.state === 'thinking'")
    return server


@pytest.mark.timeout(60)
def test_pressing_stop_while_the_agent_cannot_be_stopped_leaves_the_button_a_stop_until_it_has_spoken(tmp_path):
    async def press_stop(page, base):
        server = await explaining_second(page)
        server.link.interrupt = lambda: agents.Stopped.STILL_WAITING
        messages = heard(server)
        await page.locator(SPEAKERS).nth(1).click()
        await server_caught_up(page, messages)
        await page_caught_up(server, page)
        return await page.evaluate(STOP_BUTTONS)

    _, stops = asyncio.run(releases_page(tmp_path, press_stop))
    assert stops[1] is True and stops.count(True) == 1


@pytest.mark.timeout(60)
def test_while_one_change_is_being_explained_the_other_speakers_are_greyed_out_until_it_is_over(tmp_path):
    DISABLED = "() => [...document.querySelectorAll('#builtin-releases .rn-explain')].map(b => b.disabled)"

    async def explain(page, base):
        server = await explaining_second(page)
        during = await page.evaluate(DISABLED)
        await server.deliver_reply(server.link.sent[0][1], "A panel.")
        await reverted(page)
        return during, await page.evaluate(DISABLED)

    _, (during, after) = asyncio.run(releases_page(tmp_path, explain))
    assert during[1] is False and during.count(True) == len(during) - 1 and not any(after)


@pytest.mark.timeout(60)
def test_an_idle_that_comes_before_the_reply_does_not_turn_the_stop_button_back(tmp_path):
    async def idle_early(page, base):
        server = await explaining_second(page)
        await server.set_state("idle")
        await page_caught_up(server, page)
        return await page.evaluate(STOP_BUTTONS)

    _, stops = asyncio.run(releases_page(tmp_path, idle_early))
    assert stops[1] is True


@pytest.mark.timeout(60)
def test_the_stop_button_waits_for_the_orb_to_be_idle_after_the_reply(tmp_path):
    async def reply_then_idle(page, base):
        server = await explaining_second(page)
        ref = server.transcript[0]["ref"]
        await server.broadcast({"type": "reply", "req": server.link.sent[0][1], "text": "A panel.", "ref": ref})
        await page_caught_up(server, page)
        while_busy = await page.evaluate(STOP_BUTTONS)
        await server.set_state("idle")
        await reverted(page)
        return while_busy

    _, while_busy = asyncio.run(releases_page(tmp_path, reply_then_idle))
    assert while_busy[1] is True


@pytest.mark.timeout(60)
def test_a_reply_or_an_interruption_for_another_request_leaves_the_stop_button_alone(tmp_path):
    async def other_request(page, base):
        server = await explaining_second(page)
        await server.broadcast({"type": "reply", "req": "x", "text": "t", "ref": "releases:999"})
        await server.broadcast({"type": "interrupted", "req": "x", "ref": "releases:999"})
        await server.set_state("idle")
        await page_caught_up(server, page)
        return await page.evaluate(STOP_BUTTONS)

    _, stops = asyncio.run(releases_page(tmp_path, other_request))
    assert stops[1] is True

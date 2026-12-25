import asyncio
import base64

import pytest

from orb.test_panel_bridge import frame_at, run_page
from orb.test_server import TOKEN, make, wait_for

pytestmark = pytest.mark.browser

DB = """<div class="orb-card" data-orb-question="Which database?">
  <button data-orb-option="Postgres" id="pg">Postgres</button><button data-orb-option id="lite">SQLite</button>
  <button id="explain" onclick="document.title = 'explained'">explain</button></div>"""
DB_DECIDED = """<div class="orb-card" data-orb-question="Which database?" data-orb-decided>
  <button data-orb-option="Postgres" id="pg">Postgres</button><p>Postgres, 14:05</p></div>"""
CHECKS = """<div data-orb-question="Which checks?" data-orb-many>
  <button data-orb-option="lint" id="lint">lint</button><button data-orb-option="types" id="types">types</button></div>"""
SEND = '<button data-orb-send id="send">Send</button>'
ASKS = f"<!doctype html><body><form>{DB}{CHECKS}{SEND}</form></body>"
SENT = '[sent by the orb panel "asks", not spoken] My choices:\n- Which database? → Postgres'
STATE = """() => ({
  picked: [...document.querySelectorAll('[aria-pressed="true"]')].map(e => e.id),
  send: document.getElementById("send").disabled ? "off" : "on",
  locked: document.getElementById("send").getAttribute("aria-busy") === "true"})"""


async def show(page, html):
    """Replaces the open panel, as `orb panel show` does, and returns its frame once the new page has loaded."""
    frame = await frame_at(page, "/asks/")
    await frame.evaluate("() => { window.old = true; }")
    await page.request.post(f"{page.url.split('/?')[0]}/panel?token={TOKEN}", data={
        "name": "asks", "title": "asks", "files": {"index.html": base64.b64encode(html.encode()).decode()}})
    await frame.wait_for_function("() => !window.old && document.readyState === 'complete'")
    return frame


def asks(tmp_path, act, html=ASKS, server=None):
    server = server or make(tmp_path, voice=True)

    async def go(page):
        await act(page, await frame_at(page, "/asks/"), server)

    asyncio.run(run_page(tmp_path, [("asks", html)], go, server))


@pytest.mark.timeout(60)
def test_picks_go_in_one_send_that_locks_the_panel_until_its_update(tmp_path):
    async def act(page, frame, server):
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}
        await frame.click("#lite")
        await frame.click("#pg")
        await frame.click("#explain")
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}
        assert server.link.sent == []
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        await frame.click("#lite", force=True)
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "off", "locked": True}
        frame = await show(page, f"<!doctype html><body>{DB_DECIDED}{CHECKS}{SEND}</body>")
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}
        assert not await frame.is_visible("#pg")
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_unsent_picks_survive_a_reload_of_the_panel(tmp_path):
    async def act(page, frame, server):
        for option in ("#pg", "#lint", "#types"):
            await frame.click(option)
        frame = await show(page, ASKS)
        assert await frame.evaluate(STATE) == {"picked": ["pg", "lint", "types"], "send": "on", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_picks_survive_the_page_redrawing_its_questions(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.evaluate("() => { document.body.innerHTML = document.body.innerHTML.replaceAll('aria-pressed', 'data-was'); }")
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_question_taken_off_the_page_is_not_sent_and_one_only_hidden_is(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.click("#lint")
        await frame.evaluate("""() => {
          document.querySelector('[data-orb-question="Which checks?"]').remove();
          document.querySelector('[data-orb-question="Which database?"]').hidden = true; }""")
        await frame.wait_for_function("() => document.getElementById('send').dataset.orbCount === '1'")
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_an_option_picks_inside_a_card_that_stops_its_clicks(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}

    asks(tmp_path, act, html=f'<!doctype html><body><div onclick="event.stopPropagation()">{DB}</div>{SEND}</body>')


@pytest.mark.timeout(60)
def test_a_refused_send_gives_the_picks_back(tmp_path):
    server = make(tmp_path, voice=True)
    ask = server.ask

    async def refused(text, speak=True, ref=None, **rest):
        await server.notify("error", "not sent: this page already has a request waiting", ref)

    server.ask = refused

    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.click("#send")
        await frame.wait_for_function("() => !document.getElementById('send').disabled")
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}
        server.ask = ask
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act, server=server)

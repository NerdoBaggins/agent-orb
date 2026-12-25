import asyncio
import base64

import pytest

from orb.test_panel_bridge import arrived_frame, everything_sent_is_handled, run_page
from orb.test_server import TOKEN, make, wait_for

pytestmark = pytest.mark.browser

DB = """<div class="orb-card" data-orb-question="Which database?">
  <button data-orb-option="Postgres" id="pg">Postgres</button><button data-orb-option="SQLite" id="lite">SQLite</button>
  <button type="button" id="explain" onclick="document.title = 'explained'">explain</button></div>"""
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


async def post_panel(page, html, **others):
    await page.request.post(f"{page.url.split('/?')[0]}/panel?token={TOKEN}", data={
        "name": "asks", "title": "asks", "files": {
            name: base64.b64encode(text.encode()).decode() for name, text in {"index.html": html, **others}.items()}})


async def replace_panel(page, html):
    frame = await arrived_frame(page, "/asks/")
    await frame.evaluate("() => { window.old = true; }")
    await post_panel(page, html)
    await frame.wait_for_function("() => !window.old && document.readyState === 'complete'")
    return frame


def asks(tmp_path, act, html=ASKS, server=None):
    server = server or make(tmp_path, voice=True)

    async def go(page):
        await act(page, await arrived_frame(page, "/asks/"), server)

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
        assert await frame.evaluate("document.title") == "explained"
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        await frame.click("#lite", force=True)
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "off", "locked": True}
        frame = await replace_panel(page, f"<!doctype html><body>{DB_DECIDED}{CHECKS}{SEND}</body>")
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}
        assert not await frame.is_visible("#pg")
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_unsent_picks_survive_a_reload_of_the_panel(tmp_path):
    async def act(page, frame, server):
        for option in ("#pg", "#lint", "#types"):
            await frame.click(option)
        frame = await replace_panel(page, ASKS)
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


def panel(*parts, head=""):
    return f"<!doctype html><head>{head}</head><body>{''.join(parts)}</body>"


@pytest.mark.timeout(60)
def test_picks_survive_the_panel_reloading_itself(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.evaluate("() => { window.old = true; }")
        await frame.click("#reload")
        await frame.wait_for_function("() => !window.old && document.querySelector('[aria-pressed=\"true\"]')")
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}

    asks(tmp_path, act, html=panel("<form>", DB, SEND, '<button id="reload">refresh</button></form>'))


@pytest.mark.timeout(60)
def test_a_site_the_panel_leads_to_can_neither_read_nor_replace_the_picks(tmp_path):
    other_site = """<p id="other"></p><script>
      window.told = [];
      addEventListener("message", (ev) => { if (ev.data.orb === "choices") told.push(ev.data); });
      const kept = { picks: [["Which database?", ["SQLite"]]], sent: false };
      parent.postMessage({ orb: "choices", page: location.href, kept }, "*");
      parent.postMessage({ orb: "choices", kept }, "*");
      parent.postMessage({ orb: "choices", page: location.href }, "*");
    </script>"""

    async def act(page, frame, server):
        await page.route("https://other.example/", lambda route: route.fulfill(content_type="text/html", body=other_site))
        await frame.click("#pg")
        await frame.click("#away")
        await frame.wait_for_selector("#other", state="attached", timeout=10000)
        await everything_sent_is_handled(page, server)
        assert await frame.evaluate("[told, name, location.hash, document.referrer]") == [[], "", "", ""]
        await post_panel(page, asking)
        frame = await arrived_frame(page, "/asks/")
        await frame.wait_for_selector('[aria-pressed="true"]', timeout=5000)
        assert await frame.evaluate(STATE) == {"picked": ["pg"], "send": "on", "locked": False}

    asking = panel(DB, SEND, '<a id="away" href="https://other.example/">more</a>')
    asks(tmp_path, act, html=asking)


@pytest.mark.timeout(60)
def test_closing_the_panel_drops_its_picks(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await page.click(".tab .tab-close")
        await wait_for(lambda: "asks" not in server.panels, timeout=5)
        await post_panel(page, ASKS)
        frame = await arrived_frame(page, "/asks/")
        await everything_sent_is_handled(page, server)
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_the_keyboard_picks_the_focused_option_and_presses_send(tmp_path):
    async def act(page, frame, server):
        await frame.click("#explain")
        for control in ("#pg", "#send"):
            await frame.focus(control)
            await page.keyboard.press("Enter")
        await wait_for(lambda: server.link.sent, timeout=5)
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_sent_pick_whose_question_the_update_removed_is_not_there_when_it_is_asked_again(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        await replace_panel(page, panel(CHECKS, SEND))
        await everything_sent_is_handled(page, server)
        frame = await replace_panel(page, ASKS)
        await everything_sent_is_handled(page, server)
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_question_decided_while_picked_is_not_picked_when_it_opens_again(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        for change in ("setAttribute('data-orb-decided', '')", "removeAttribute('data-orb-decided')"):
            await frame.evaluate(f"document.querySelector('.orb-card').{change}")
            await frame.wait_for_function("() => document.getElementById('send').disabled")
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("element, attribute, value", [
    (".orb-card", "data-orb-question", "Which other database?"), ("#pg", "data-orb-option", "MySQL")])
def test_a_page_that_renames_what_it_asks_shows_the_old_pick_no_more(tmp_path, element, attribute, value):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.evaluate("([element, name, value]) => document.querySelector(element).setAttribute(name, value)",
                             [element, attribute, value])
        await frame.wait_for_function("() => document.getElementById('send').disabled")
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_name_written_over_several_lines_is_sent_on_one(tmp_path):
    async def act(page, frame, server):
        await frame.click("#pg")
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        assert [text for text, _ in server.link.sent] == [SENT]

    asks(tmp_path, act, html=panel('<div data-orb-question="Which\n  database?"><button id="pg" data-orb-option=" Postgres\n">x</button></div>', SEND))


STYLE = """(id) => { const el = document.getElementById(id), style = getComputedStyle(el);
  return { outline: style.outlineColor, line: style.outlineStyle, opacity: style.opacity, border: style.borderColor,
           after: getComputedStyle(el, "::after").content }; }"""


@pytest.mark.timeout(60)
def test_decided_questions_are_marked_whatever_border_the_theme_or_the_page_gives_them(tmp_path):
    boxes = "".join(f'<div class="{style}" id="{name}" data-orb-question="{name}?" {decided}></div>' for style in ("orb-card", "plain")
                    for name, decided in ((f"{style}-open", ""), (f"{style}-ok", "data-orb-decided"), (f"{style}-against", 'data-orb-decided="against"')))

    async def act(page, frame, server):
        for style in ("orb-card", "plain"):
            seen = {name: await frame.evaluate(STYLE, f"{style}-{name}") for name in ("open", "ok", "against")}
            assert (seen["ok"]["outline"], seen["against"]["outline"]) == ("rgb(0, 255, 0)", "rgb(255, 0, 0)")
            assert (seen["open"]["line"], seen["ok"]["line"], seen["against"]["line"]) == ("none", "solid", "solid")

    asks(tmp_path, act, html=panel(boxes, head="<style>:root { --orb-ok: #0f0; --orb-warn: #f00 } .orb-card { border-color: #00f }</style>"))


@pytest.mark.timeout(60)
def test_a_pick_the_count_and_the_lock_can_be_seen(tmp_path):
    async def act(page, frame, server):
        unpicked = await frame.evaluate(STYLE, "pg")
        await frame.click("#pg")
        await page.mouse.move(0, 0)
        assert (await frame.evaluate(STYLE, "pg"))["border"] != unpicked["border"]
        assert (await frame.evaluate(STYLE, "send"))["after"] == '" (1)"'
        await frame.click("#pg")
        assert (await frame.evaluate(STYLE, "send"))["after"] == "none"
        await frame.click("#pg")
        await frame.click("#send")
        await wait_for(lambda: server.link.sent, timeout=5)
        assert float((await frame.evaluate(STYLE, "lite"))["opacity"]) < float(unpicked["opacity"])
        assert "waiting" in (await frame.evaluate(STYLE, "send"))["after"]
        frame = await replace_panel(page, panel(DB_DECIDED, CHECKS, SEND))
        assert (await frame.evaluate(STYLE, "send"))["after"] == "none"

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_only_the_orb_can_give_a_panel_its_picks(tmp_path):
    async def act(page, frame, server):
        await frame.evaluate("""() => {
          window.told = false;
          addEventListener("message", () => { window.told = true; });
          postMessage({ orb: "choices", kept: { picks: [["Which database?", ["SQLite"]]], sent: false } }, "*"); }""")
        await frame.wait_for_function("() => window.told")
        assert await frame.evaluate(STATE) == {"picked": [], "send": "off", "locked": False}

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_pop_out_with_questions_opens_without_an_error_and_leaves_the_panels_picks(tmp_path):
    async def act(page, frame, server):
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await post_panel(page, asking, **{"more.html": panel(CHECKS)})
        frame = await arrived_frame(page, "/asks/index.html")
        await frame.click("#pg")
        await frame.click("#more")
        await (await arrived_frame(page, "/asks/more.html")).click("#lint")
        await everything_sent_is_handled(page, server)
        await page.keyboard.press("Escape")
        frame = await replace_panel(page, asking)
        await frame.wait_for_selector('[aria-pressed="true"]', timeout=5000)
        assert (await frame.evaluate(STATE), errors) == ({"picked": ["pg"], "send": "on", "locked": False}, [])

    asking = panel(DB, SEND, """<button id="more" onclick="orb.popout('more.html')">more</button>""")
    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_pick_made_while_the_panel_is_still_loading_joins_the_ones_before_the_reload(tmp_path):
    async def act(page, frame, server):
        release = asyncio.Event()

        async def hold(route):
            await release.wait()
            await route.fulfill(content_type="text/javascript", body="")

        await page.route("**/slow.js", hold)
        await frame.click("#pg")
        await frame.evaluate("() => { window.old = true; }")
        await post_panel(page, panel(DB, CHECKS, SEND, '<script src="slow.js"></script>'))
        await frame.wait_for_function("() => !window.old && document.getElementById('lint')")
        assert await frame.evaluate("document.readyState") == "loading"
        await frame.click("#lint")
        release.set()
        await frame.wait_for_function("() => document.readyState === 'complete'")
        await everything_sent_is_handled(page, server)
        assert (await frame.evaluate(STATE))["picked"] == ["pg", "lint"]

    asks(tmp_path, act)


@pytest.mark.timeout(60)
def test_a_decided_questions_options_are_hidden_whatever_the_page_styles_them_as(tmp_path):
    async def act(page, frame, server):
        assert not await frame.is_visible("#styled")

    asks(tmp_path, act, html=panel('<div data-orb-question="q" data-orb-decided><button id="styled" data-orb-option="a" style="display: block">a</button></div>'))


@pytest.mark.timeout(60)
def test_an_option_outside_any_question_is_ignored_and_the_others_still_work(tmp_path):
    async def act(page, frame, server):
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await frame.click("#stray")
        await frame.click("#pg")
        assert (await frame.evaluate(STATE), errors) == ({"picked": ["pg"], "send": "on", "locked": False}, [])

    asks(tmp_path, act, html=panel('<button data-orb-option="Postgres" id="stray">?</button>', DB, SEND))

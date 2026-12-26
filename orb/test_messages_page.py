import asyncio
import struct

import pytest

from orb.test_menu_page import open_menu, show_widget, with_widget
from orb.test_panel_bridge import frame_at, run_page
from orb.test_server import BACKGROUND, make, skinned
from orb.test_server_widgets import installed_widget
from orb.volumes import save_volume

pytestmark = pytest.mark.browser

SETTLE_MS = 5000
SAMPLE_RATE = 16000
LONG_SENTENCE_S = 5
WAKE_REOPEN_MS = 4500

DATA_SHOWN = """<!doctype html><body><div id="out">none</div>
<script>orb.on("data", (d) => { out.textContent = d.title; });</script></body>"""
ACTIONS = """<!doctype html><body>
<button id="action" style="width:200px;height:60px"
  onclick="orb.action('missing', {}).then(() => { out.textContent = 'resolved'; }, (e) => { out.textContent = 'rejected: ' + e.message; })">a</button>
<button id="command" style="width:200px;height:60px"
  onclick="orb.command('clear').then(() => { out.textContent = 'resolved'; }, (e) => { out.textContent = 'rejected: ' + e.message; })">c</button>
<div id="out">waiting</div></body>"""


async def frame_of(page, name):
    return await frame_at(page, f"/{name}/")


async def bridged_frame(page, name):
    frame = await frame_at(page, f"/{name}/")
    await frame.wait_for_function("() => window.orb", timeout=10000)
    return frame


MARKS_SEEN = """() => {
  if (window.marks) return;
  window.marks = [];
  window.orbPage.orb.ws.addEventListener("message", (e) => {
    if (typeof e.data !== "string") return;
    const m = JSON.parse(e.data);
    if (m.type === "test-mark") window.marks.push(m.n);
  });
}"""


async def told(server, page, message):
    await page.evaluate(MARKS_SEEN)
    mark = await page.evaluate("window.marks.length")
    await server.broadcast(message)
    await server.broadcast({"type": "test-mark", "n": mark})
    await page.wait_for_function("(n) => window.marks.includes(n)", arg=mark, timeout=SETTLE_MS)


def silence(seconds):
    samples = int(SAMPLE_RATE * seconds)
    return struct.pack("<I", SAMPLE_RATE) + struct.pack(f"<{samples}f", *([0.0] * samples))


@pytest.mark.timeout(60)
def test_a_side_answer_shows_as_the_notice(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "side", "answer": "two agents are running"})
        seen["notice"] = await page.text_content("#notice")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["notice"] == "two agents are running"


@pytest.mark.timeout(60)
def test_a_waiting_message_while_thinking_names_what_the_request_waits_for_in_the_hint(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await server.set_state("thinking")
        await told(server, page, {"type": "waiting", "text": "/compact"})
        seen["hint"] = await page.text_content("#hint")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["hint"] == "waiting for /compact to finish"


@pytest.mark.timeout(60)
def test_an_attached_message_saying_detached_shows_its_reason_over_the_orb(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "attached", "attached": False, "text": "the session went away"})
        seen["trouble"] = await page.text_content("#link-trouble")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["trouble"] == "the session went away"



@pytest.mark.timeout(60)
def test_an_attached_message_naming_its_session_shows_the_name_over_the_orb(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "attached", "attached": True, "text": "Attached: Copilot · Catch Up Session",
                                  "note": "Copilot · Catch Up Session"})
        seen["named"] = await page.text_content("#link-note") if await page.is_visible("#link-note") else None
        await told(server, page, {"type": "attached", "attached": True, "text": "Attached: Copilot · Catch Up Session", "note": ""})
        seen["unnamed"] = await page.is_visible("#link-note")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"named": "Copilot · Catch Up Session", "unnamed": False}


PLACED = """() => {
  const label = document.getElementById("link-note").getBoundingClientRect();
  const pane = document.getElementById("orb-pane").getBoundingClientRect();
  return { left: Math.round(label.left - pane.left), bottom: Math.round(pane.bottom - label.bottom),
           parent: document.getElementById("link-note").parentElement.id, chosen: document.getElementById("label-select").value };
}"""


@pytest.mark.timeout(60)
def test_a_session_label_placed_bottom_left_sits_in_that_corner_of_the_orb_pane(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "attached", "attached": True, "text": "Attached: Copilot · Catch Up Session",
                                  "note": "Copilot · Catch Up Session"})
        await told(server, page, {"type": "label_place", "place": "bottom-left"})
        seen.update(await page.evaluate(PLACED))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"left": 12, "bottom": 12, "parent": "orb-pane", "chosen": "bottom-left"}


@pytest.mark.timeout(60)
def test_a_session_label_placed_under_the_orb_sits_with_the_controls(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "attached", "attached": True, "text": "Attached: Copilot · Catch Up Session",
                                  "note": "Copilot · Catch Up Session"})
        await told(server, page, {"type": "label_place", "place": "under-orb"})
        seen.update(await page.evaluate(PLACED))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert (seen["parent"], seen["chosen"]) == ("controls", "under-orb")


NAMED = {"type": "attached", "attached": True, "text": "Attached: Copilot · Catch Up Session", "note": "Copilot · Catch Up Session"}
RECTS = """() => Object.fromEntries(["link-note", "notice", "orb-pane"].map((id) => {
  const r = document.getElementById(id).getBoundingClientRect();
  return [id, { top: r.top, bottom: r.bottom, right: r.right }];
}))"""


@pytest.mark.timeout(60)
def test_a_session_label_at_the_top_sits_clear_of_a_notice(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, NAMED)
        await told(server, page, {"type": "notice", "level": "info", "text": "two agents are running"})
        seen.update(await page.evaluate(RECTS))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert 0 <= seen["link-note"]["top"] - seen["notice"]["bottom"] < 12


@pytest.mark.timeout(60)
def test_a_speed_message_moves_the_slider_and_its_reading(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "speed", "value": 1.3})
        seen["speed"] = (await page.input_value("#speed"), await page.text_content("#speed-value"))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["speed"] == ("1.3", "1.30×")


@pytest.mark.timeout(60)
def test_a_volume_message_moves_the_slider_its_reading_and_the_players_gain(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "volume", "value": 2.4})
        seen["volume"] = (await page.input_value("#volume"), await page.text_content("#volume-value"))
        seen["gain"] = await page.evaluate("() => { const p = window.orbPage.player; p.ensure(); return p.input.gain.value; }")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["volume"] == ("2.4", "240%")
    assert seen["gain"] == pytest.approx(0.8)


@pytest.mark.timeout(60)
def test_turning_a_quiet_voice_up_raises_the_level_the_orb_moves_to(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        for volume in (1, 3):
            await told(server, page, {"type": "volume", "value": volume})
            await page.evaluate("""() => {
                const player = window.orbPage.player;
                player.start();
                player.play(Float32Array.from({ length: 48000 }, (_, i) => 0.05 * Math.sin(i / 6)), 24000);
            }""")
            await page.wait_for_function("() => window.orbPage.player.level() > 0.02", timeout=5000)
            await page.wait_for_timeout(200)
            seen[volume] = await page.evaluate("() => window.orbPage.player.level()")
            await page.evaluate("() => window.orbPage.player.stop()")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen[1] == pytest.approx(0.106, rel=0.1)
    assert seen[3] == pytest.approx(3 * seen[1], rel=0.2)


GAIN = "() => { const p = window.orbPage.player; p.ensure(); return p.input.gain.value; }"
VOLUME_SHOWN = """() => [document.getElementById("volume").value, document.getElementById("volume-value").textContent]"""


@pytest.mark.timeout(60)
def test_dragging_the_volume_slider_saves_it_and_turns_the_player_up(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await open_menu(page)
        await page.fill("#volume", "2.1")
        seen["gain"] = await page.evaluate(GAIN)
        async with asyncio.timeout(SETTLE_MS / 1000):
            while server.volume != 2.1:
                await asyncio.sleep(0.02)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["gain"] == pytest.approx(0.7)


@pytest.mark.timeout(60)
def test_a_voice_picked_right_after_the_slider_is_released_leaves_the_volume_with_the_voice_before(tmp_path):
    server = make(tmp_path, voice=True)
    server.voice_menu = {"voices": [{"id": "ann", "name": "Ann"}, {"id": "bob", "name": "Bob"}], "current": "ann"}
    seen = {}

    async def act(page):
        await page.evaluate("""() => {
          const set = (id, value, events) => {
            const control = document.getElementById(id);
            control.value = value;
            for (const name of events) control.dispatchEvent(new Event(name, { bubbles: true }));
          };
          set("volume", "2.1", ["input", "change"]);
          set("voice-select", "bob", ["change"]);
        }""")
        await page.wait_for_function("() => document.getElementById('volume').value === '1'", timeout=SETTLE_MS)
        seen["bob"] = server.volume
        await page.select_option("#voice-select", "ann", force=True)
        await page.wait_for_function("() => document.getElementById('volume').value === '2.1'", timeout=SETTLE_MS)
        seen["ann"] = server.volume

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"bob": 1.0, "ann": 2.1}


@pytest.mark.timeout(60)
def test_a_window_opened_on_a_saved_volume_shows_and_plays_it(tmp_path):
    server = make(tmp_path, voice=True)
    save_volume(tmp_path / "home", "fake", "", 2.4)
    seen = {}

    async def act(page):
        seen["shown"] = await page.evaluate(VOLUME_SHOWN)
        seen["gain"] = await page.evaluate(GAIN)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["shown"] == ["2.4", "240%"]
    assert seen["gain"] == pytest.approx(0.8)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("message", [
    {"type": "voices", "voices": None, "volume": 1.8},
    {"type": "speak_start", "sentences": 1, "volume": 1.8},
])
def test_a_message_carrying_the_voices_volume_moves_the_slider_and_the_gain(tmp_path, message):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, message)
        seen["shown"] = await page.evaluate(VOLUME_SHOWN)
        seen["gain"] = await page.evaluate(GAIN)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["shown"] == ["1.8", "180%"]
    assert seen["gain"] == pytest.approx(0.6)


@pytest.mark.timeout(60)
def test_the_volume_slider_is_off_while_there_is_no_speech_engine(tmp_path):
    server = make(tmp_path)
    seen = {}

    async def act(page):
        seen["without"] = await page.is_disabled("#volume")
        await told(server, page, {**server.speech_message(), "engines": {"stt": None, "tts": {"name": "fake", "fallback_reason": None}}})
        seen["with"] = await page.is_disabled("#volume")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"without": True, "with": False}


@pytest.mark.timeout(60)
def test_a_voices_message_refills_the_voice_picker_with_the_current_voice_selected(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "voices", "voices": {"current": "bella", "voices": [{"id": "adam", "label": "Adam"}, {"id": "bella", "label": "Bella"}]}})
        seen["voices"] = await page.evaluate("""() => {
          const s = document.getElementById("voice-select");
          return [[...s.options].map((o) => o.textContent), s.value];
        }""")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["voices"] == [["Adam", "Bella"], "bella"]


@pytest.mark.timeout(60)
def test_a_capture_message_with_a_reason_says_server_capture_is_off(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "capture", "capture": {"source": "browser", "reason": "no microphone found"}})
        seen["notice"] = await page.text_content("#notice")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["notice"] == "server capture off: no microphone found"


@pytest.mark.timeout(60)
def test_the_enrollment_box_says_it_is_getting_ready_then_shows_the_phrase_and_closes_when_done(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "enroll", "loading": True})
        seen["loading"] = [await page.is_visible("#enroll-box"), await page.text_content("#enroll-how"),
                           await page.text_content("#enroll-phrase"), await page.text_content("#enroll-count")]
        await told(server, page, {"type": "enroll", "index": 1, "total": 5, "phrase": "the quick brown fox"})
        seen["reading"] = [await page.text_content(f"#enroll-{part}") for part in ("title", "how", "phrase", "count")]
        seen["notice"] = await page.text_content("#notice")
        await told(server, page, {"type": "enroll", "done": True})
        seen["done"] = await page.is_visible("#enroll-box")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["loading"] == [True, "Getting ready…", "", ""]
    assert seen["reading"] == ["Learning your voice", "Hold the talk button or Space and read this aloud.",
                               "the quick brown fox", "2 of 5"]
    assert "the quick brown fox" not in seen["notice"] and seen["done"] is False


@pytest.mark.timeout(60)
def test_while_the_wake_word_listens_a_microphone_that_ended_is_opened_again(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "wake", "wake": {"phrase": "hey orb"}})
        await page.wait_for_function("window.orbPage.ptt.live()")
        await page.evaluate("window.orbPage.ptt.stream.getTracks().forEach((t) => t.stop())")
        seen["ended"] = await page.evaluate("window.orbPage.ptt.live()")
        await page.wait_for_function("window.orbPage.ptt.live()", timeout=WAKE_REOPEN_MS * 2)
        seen["reopened"] = await page.evaluate("window.orbPage.ptt.live()")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"ended": False, "reopened": True}


@pytest.mark.timeout(60)
def test_a_level_message_sets_the_microphone_level_the_orb_is_drawn_with(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "level", "level": 0.12})
        seen["level"] = await page.evaluate("window.orbPage.ptt.micLevel")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["level"] == 0.12


@pytest.mark.timeout(60)
def test_a_skin_message_naming_another_skin_reloads_the_page(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.evaluate("window.beforeReload = true")
        async with page.expect_event("load", timeout=SETTLE_MS):
            await server.broadcast({"type": "skin", "name": "another"})
        seen["kept"] = await page.evaluate("window.beforeReload === true")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["kept"] is False


@pytest.mark.timeout(60)
def test_a_theme_message_naming_another_theme_reloads_the_page(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.evaluate("window.beforeReload = true")
        async with page.expect_event("load", timeout=SETTLE_MS):
            await server.broadcast({"type": "theme", "name": "another"})
        seen["kept"] = await page.evaluate("window.beforeReload === true")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["kept"] is False


@pytest.mark.timeout(60)
def test_a_skin_message_naming_the_skin_shown_keeps_the_page(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.evaluate("window.beforeReload = true")
        await told(server, page, {"type": "skin", "name": server.skin.name})
        seen["kept"] = await page.evaluate("window.beforeReload === true")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["kept"] is True


@pytest.mark.timeout(60)
def test_a_theme_message_naming_the_theme_shown_keeps_the_page(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.evaluate("window.beforeReload = true")
        await told(server, page, {"type": "theme", "name": server.theme.name})
        seen["kept"] = await page.evaluate("window.beforeReload === true")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["kept"] is True


@pytest.mark.timeout(60)
def test_a_skin_option_message_selects_the_new_choice_in_its_picker(tmp_path):
    skinned(tmp_path, BACKGROUND)
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "skin_option", "option": "background", "value": "eye"})
        seen["choice"] = await page.input_value('#skin-options select[data-option="background"]')

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["choice"] == "eye"


@pytest.mark.timeout(60)
def test_a_speak_start_message_cuts_off_the_sentence_still_playing(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await server.broadcast_bytes(silence(LONG_SENTENCE_S))
        await page.wait_for_function("window.orbPage.player.sources.size > 0", timeout=SETTLE_MS)
        seen["before"] = await page.evaluate("window.orbPage.player.sources.size")
        await told(server, page, {"type": "speak_start"})
        seen["after"] = await page.evaluate("window.orbPage.player.sources.size")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"before": 1, "after": 0}


@pytest.mark.timeout(60)
def test_a_speak_stop_message_silences_the_sentence_playing(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await server.broadcast_bytes(silence(LONG_SENTENCE_S))
        await page.wait_for_function("window.orbPage.player.sources.size > 0", timeout=SETTLE_MS)
        seen["before"] = await page.evaluate("window.orbPage.player.sources.size")
        await told(server, page, {"type": "speak_stop"})
        seen["after"] = await page.evaluate("window.orbPage.player.sources.size")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"before": 1, "after": 0}


@pytest.mark.timeout(60)
def test_a_panel_data_message_reaches_the_panels_page(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "panel_data", "name": "shown", "data": {"title": "fresh"}, "at": 1})
        frame = await frame_of(page, "shown")
        await frame.wait_for_function("() => document.getElementById('out').textContent !== 'none'", timeout=SETTLE_MS)
        seen["out"] = await frame.text_content("#out")

    asyncio.run(run_page(tmp_path, [("shown", DATA_SHOWN)], act, server))
    assert seen["out"] == "fresh"


@pytest.mark.timeout(60)
def test_a_feed_status_message_marks_the_panels_tab_stale_with_the_reason(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "feed_status", "kind": "panel", "name": "shown", "error": "gen.py exited 1"})
        seen["tab"] = await page.evaluate("""() => {
          const tab = document.querySelector(".tab.stale");
          return tab && tab.title;
        }""")

    asyncio.run(run_page(tmp_path, [("shown", DATA_SHOWN)], act, server))
    assert seen["tab"] == "not refreshed: gen.py exited 1"


@pytest.mark.timeout(60)
def test_an_action_result_settles_the_panels_orb_action(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        frame = await bridged_frame(page, "acts")
        await frame.click("#action")
        await frame.wait_for_function("() => document.getElementById('out').textContent !== 'waiting'", timeout=SETTLE_MS)
        seen["out"] = await frame.text_content("#out")

    asyncio.run(run_page(tmp_path, [("acts", ACTIONS)], act, server))
    assert seen["out"].startswith("rejected: ")


@pytest.mark.timeout(60)
def test_a_command_result_settles_the_panels_orb_command(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        frame = await bridged_frame(page, "acts")
        await frame.click("#command")
        await frame.wait_for_function("() => document.getElementById('out').textContent !== 'waiting'", timeout=SETTLE_MS)
        seen["out"] = await frame.text_content("#out")

    asyncio.run(run_page(tmp_path, [("acts", ACTIONS)], act, server))
    assert seen["out"].startswith("rejected: ")


@pytest.mark.timeout(60)
def test_a_widget_data_message_reaches_the_widgets_page(tmp_path):
    server = make(tmp_path, voice=True)
    installed_widget(server, "clock", html=DATA_SHOWN)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await told(server, page, {"type": "widget_data", "name": "clock", "data": {"title": "fresh"}, "at": 1})
        frame = await frame_of(page, "clock")
        await frame.wait_for_function("() => document.getElementById('out').textContent !== 'none'", timeout=SETTLE_MS)
        seen["out"] = await frame.text_content("#out")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["out"] == "fresh"


@pytest.mark.timeout(60)
def test_a_widget_place_message_moves_the_widget_to_that_fraction_of_the_pane(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await told(server, page, {"type": "widget_place", "name": "clock", "x": 0.5, "y": 0.5, "width": 160, "height": 80})
        seen["at"] = await page.evaluate("""() => {
          const pane = document.getElementById("orb-pane").getBoundingClientRect();
          const w = document.querySelector(".widget");
          return [parseFloat(w.style.left) / pane.width, parseFloat(w.style.top) / pane.height];
        }""")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["at"] == [pytest.approx(0.5, abs=0.01), pytest.approx(0.5, abs=0.01)]


@pytest.mark.timeout(60)
def test_a_widgets_installed_message_relists_the_widgets_in_the_menu(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await told(server, page, {"type": "widgets_installed", "installed": [{"name": "meter", "scope": "global", "description": "d"}], "missing": []})
        seen["rows"] = await page.evaluate("[...document.querySelectorAll('#widgets-list .widget-name')].map((c) => c.textContent)")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["rows"] == ["meter"]

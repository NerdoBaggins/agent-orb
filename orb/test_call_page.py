import asyncio
import json
import re
from datetime import datetime

import numpy as np
import pytest
from aiohttp import ClientSession

from orb import calling
from orb import server as server_module
from orb.call import Pair
from orb.calling import read_record
from orb.config import load_for
from orb.server import audio_frame
from orb.state import config_root
from orb.test_menu_page import open_menu, open_settings
from orb.test_panel_bridge import SNAPSHOT_APPLIED, everything_sent_is_handled, frame_named, run_page
from orb.test_popout_page import asked, is_open, orb_with_widget, pop_out, text_becomes
from orb.test_server import TOKEN, FakeCapture, InterruptibleLink, wait_for, waker_for
from orb.test_server_call import call_load_held_back, chunk, configure, held_back, server_for
from orb.test_waking import write_voiceprints
from orb.waking import SERVER_CAPTURE_MIC, load_voiceprints

pytestmark = pytest.mark.browser

ENGINE_WAIT_S = 10.0
CALL_KEY = "KeyL"
TODAYS_MIC = {"deviceId": {"exact": "default"}, "channelCount": 1, "echoCancellation": True, "noiseSuppression": True}

WATCHED_PAGE = """(() => {
  const devices = navigator.mediaDevices, open = devices.getUserMedia.bind(devices);
  window.mics = [];
  devices.getUserMedia = async (constraints) => {
    const mic = { audio: constraints.audio };
    window.mics.push(mic);
    mic.stream = await open(constraints);
    return mic.stream;
  };
  const start = OscillatorNode.prototype.start;
  window.sounded = [];
  OscillatorNode.prototype.start = function (...args) {
    this.addEventListener("ended", () => window.sounded.push(this.frequency.value));
    const sounds = JSON.parse(sessionStorage.getItem("sounds") || "[]");
    if (!sounds.length || !(args[0] > this.context.currentTime)) sounds.push([]);
    sounds.at(-1).push(this.frequency.value);
    sessionStorage.setItem("sounds", JSON.stringify(sounds));
    return start.apply(this, args);
  };
  Object.defineProperty(window, "orbSkin", {
    configurable: true,
    get() { return this.watchedSkin; },
    set(skin) {
      const draw = skin.draw;
      skin.draw = (ctx, frame) => { window.drawn = frame.state; return draw(ctx, frame); };
      this.watchedSkin = skin;
    },
  });
})()"""
SOUNDS = "JSON.parse(sessionStorage.getItem('sounds') || '[]')"
ENDABLE = "#call.on:not(.settling)"
STARTING = ("() => document.getElementById('call').classList.contains('starting')"
            " && document.getElementById('call-indicator').textContent.startsWith('starting the call…')"
            " && !document.getElementById('call-indicator').hidden")
NOT_STARTING = "() => !document.getElementById('call').classList.contains('starting')"
MICS_CLOSED = "() => window.mics.every((m) => m.stream.getTracks().every((t) => t.readyState === 'ended'))"
DEFAULT_LABELS = """async () => {
  const all = await navigator.mediaDevices.enumerateDevices();
  const label = (kind) => all.find((d) => d.kind === kind && d.deviceId === "default")?.label ?? "";
  return { input: label("audioinput"), output: label("audiooutput") };
}"""


def call_server(tmp_path, call=None, record_auth=False, wake=None, **kw):
    configure(tmp_path, call=call, record_auth=record_auth, **(wake or {}))
    path = config_root(tmp_path / "home") / "config.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "call_key": CALL_KEY}), encoding="utf-8")
    server = server_for(tmp_path, **kw)
    server.attached = True
    return server


def messages_to(server):
    received = []
    handle, handle_call = server.on_message, server.call_message

    async def on_message(message):
        received.append(message)
        await handle(message)

    async def call_message(window, message):
        received.append(message)
        await handle_call(window, message)

    server.on_message, server.call_message = on_message, call_message
    return received


def frames_to(server):
    sizes = []
    handle = server.audio_frame

    async def audio_frame(data, window):
        sizes.append(len(data) // 4)
        await handle(data, window)

    server.audio_frame = audio_frame
    return sizes


async def watched(page):
    await page.add_init_script(WATCHED_PAGE)
    await page.reload()
    await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)


def sound_of(tones):
    steps = list(zip(tones, tones[1:]))
    if steps and all(first < then for first, then in steps):
        return "start"
    if steps and all(first > then for first, then in steps):
        return "end"
    return None


async def heard(page, *names):
    await page.wait_for_function(f"(count) => {SOUNDS}.length >= count", arg=len(names), timeout=5000)
    assert [sound_of(tones) for tones in await page.evaluate(SOUNDS)] == list(names)


async def drawn(page, state):
    await page.wait_for_function("(state) => window.drawn === state", arg=state, timeout=5000)


async def shown(page, element):
    await page.wait_for_selector(f"#{element}", state="visible", timeout=5000)


async def gone(page, element):
    await page.wait_for_selector(f"#{element}", state="hidden", timeout=5000)


async def call_is_on(page, server):
    await wait_for(lambda: server.call is not None, ENGINE_WAIT_S)
    await shown(page, "call-indicator")
    await page.wait_for_selector(ENDABLE, timeout=5000)
    await wait_for(lambda: server.tts.rendered and server.state == "idle", ENGINE_WAIT_S)


async def call_is_over(page, server):
    await wait_for(lambda: server.call is None, ENGINE_WAIT_S)
    await gone(page, "call-indicator")


async def start_call(page, server):
    await page.click("#call", timeout=5000)
    await call_is_on(page, server)


@pytest.mark.timeout(60)
def test_with_call_mode_off_there_is_no_call_button_the_call_key_does_nothing_and_push_to_talk_records(tmp_path):
    server = call_server(tmp_path, call={"on": False})
    received = messages_to(server)

    async def act(page):
        await watched(page)
        assert await page.locator("#call").count() == 1
        assert await page.locator("#call").is_hidden()
        await page.keyboard.press(CALL_KEY)
        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening", ENGINE_WAIT_S)
        assert await page.evaluate("window.mics.map((m) => m.audio)") == [TODAYS_MIC]
        assert not [m for m in received if m["type"].startswith("call_")] and server.call is None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_phone_button_and_the_call_key_start_and_end_a_call_whose_indicator_stays_through_every_state(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        assert await page.evaluate("document.getElementById('call')?.parentElement === document.getElementById('mic').parentElement")
        assert await page.locator("#call-indicator").is_hidden()
        await drawn(page, "idle")

        await start_call(page, server)
        await drawn(page, "call")
        await heard(page, "start")
        (asked,) = [m for m in received if m["type"] == "call_start"]
        labels = await page.evaluate(DEFAULT_LABELS)
        assert labels["input"] and {"input": asked["input"], "output": asked["output"]} == labels

        for state, skin_state in (("speaking", "speaking"), ("listening", "listening"), ("idle", "call")):
            await server.set_state(state)
            await drawn(page, skin_state)
            assert await page.locator("#call-indicator").is_visible(), state

        await page.click("#call", timeout=5000)
        await call_is_over(page, server)
        await drawn(page, "idle")
        await heard(page, "start", "end")
        await page.wait_for_function(MICS_CLOSED, timeout=5000)

        await page.keyboard.press(CALL_KEY)
        await call_is_on(page, server)
        await page.keyboard.press(CALL_KEY)
        await call_is_over(page, server)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_mute_key_mutes_and_unmutes_the_calls_mic_and_after_the_call_mutes_the_orbs_voice_again(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await start_call(page, server)
        assert await page.locator("#call-muted").is_hidden()

        await page.keyboard.press("KeyM")
        await shown(page, "call-muted")
        assert server.call.muted and server.voice
        assert await page.locator("#call-indicator").is_visible()

        await page.keyboard.press("KeyM")
        await gone(page, "call-muted")
        assert not server.call.muted and server.voice

        await page.click("#call", timeout=5000)
        await call_is_over(page, server)
        await page.keyboard.press("KeyM")
        await wait_for(lambda: not server.voice)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_muted_idle_call_is_still_drawn_as_a_call(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await drawn(page, "call")

        await page.keyboard.press("KeyM")
        await shown(page, "call-muted")
        await page.evaluate("window.drawn = null")

        await page.wait_for_function("() => window.drawn !== null", timeout=5000)
        assert await page.evaluate("window.drawn") == "call" and server.state == "idle"

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_starting_a_call_while_a_reply_plays_leaves_it_playing(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        server.tts.seconds_per_word = 2.0
        await speech_under_way(page, server)
        await page.wait_for_function("() => window.orbPage.player.sources.size > 0", timeout=5000)
        await page.evaluate("window.playing = [...window.orbPage.player.sources]")

        await page.click("#call", timeout=5000)
        await page.wait_for_selector(ENDABLE, timeout=10000)
        await everything_sent_is_handled(page, server)

        assert server.call is not None
        assert await page.evaluate("window.playing.every((s) => window.orbPage.player.sources.has(s))")
        assert await page.evaluate(PLAYING)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_call_indicator_stays_while_a_reply_is_held(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await start_call(page, server)
        await whole_reply(server, 4.0)
        await server.set_state("listening")

        await hold_playback(page, server)
        await page.wait_for_function("() => window.orbPage.orb.paused", timeout=5000)

        assert await page.locator("#call-indicator").is_visible()

    asyncio.run(run_page(tmp_path, [], act, server))


MUTE_LABELS = """() => ({ title: document.getElementById("voice-toggle").title,
  badge: document.getElementById("key-mute").textContent })"""


@pytest.mark.timeout(60)
def test_during_a_call_the_menus_mute_says_it_silences_the_orb_and_the_mute_keys_badge_says_it_mutes_the_mic(tmp_path):
    server = call_server(tmp_path)

    async def during_the_call(page, title_starts):
        await page.wait_for_function("() => document.getElementById('voice-toggle').title.includes('microphone')",
                                     timeout=5000)
        labels = await page.evaluate(MUTE_LABELS)
        assert labels["title"].startswith(title_starts) and "(M)" not in labels["title"]
        assert "M" in labels["badge"] and "mic" in labels["badge"]

    async def act(page):
        assert await page.evaluate(MUTE_LABELS) == {"title": "Mute the orb's speech (M)", "badge": "M"}

        await start_call(page, server)
        await during_the_call(page, "Mute the orb's speech")

        await server.set_voice(False)
        await page.wait_for_function("() => document.getElementById('voice-label').textContent === 'Unmute'",
                                     timeout=5000)
        await during_the_call(page, "Unmute the orb's speech")

        await page.click("#call", timeout=5000)
        await call_is_over(page, server)
        assert await page.evaluate(MUTE_LABELS) == {"title": "Unmute the orb's speech (M)", "badge": "M"}

    asyncio.run(run_page(tmp_path, [], act, server))


async def the_mic_ends(page, server):
    await page.evaluate("""() => {
      for (const track of window.mics.at(-1).stream.getAudioTracks()) { track.stop(); track.dispatchEvent(new Event("ended")); }
    }""")


async def the_socket_closes(page, server):
    before = set(server.sockets)
    for socket in before:
        await socket.close()
    await wait_for(lambda: server.sockets - before, ENGINE_WAIT_S)
    await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)


async def the_window_reloads(page, server):
    await page.reload()
    await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("cause, sounds", [
    pytest.param(the_socket_closes, ("start", "end"), id="socket-closes"),
    pytest.param(the_window_reloads, ("start",), id="window-reloads"),
])
def test_losing_the_socket_or_the_page_leaves_the_call_off_with_an_end_sound_if_the_page_is_there(
        tmp_path, cause, sounds):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await heard(page, "start")

        await cause(page, server)

        await call_is_over(page, server)
        await heard(page, *sounds)
        await page.wait_for_function(MICS_CLOSED, timeout=5000)
        assert not of_type(received, "call_end")

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_requested_call_takes_the_wake_words_mic_in_small_chunks_and_gives_it_back_as_it_was(tmp_path):
    server = call_server(tmp_path, waker=waker_for())
    sizes = frames_to(server)

    async def frames_of_one_size():
        sizes.clear()
        await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)
        return set(sizes)

    async def act(page):
        await watched(page)
        assert await frames_of_one_size() == {1280}

        (window,) = server.sockets
        await server.request_call(window)
        await call_is_on(page, server)
        assert await frames_of_one_size() == {480}
        assert await page.evaluate("window.mics.at(-1).audio") == {**TODAYS_MIC, "autoGainControl": False}
        assert await page.evaluate("window.mics.slice(0, -1).every((m) => m.stream.getTracks()[0].readyState === 'ended')")

        await page.click("#call", timeout=5000)
        await call_is_over(page, server)
        await page.wait_for_function("() => !('autoGainControl' in window.mics.at(-1).audio)", timeout=10000)
        await wait_for(lambda: sizes and sizes[-1] == 1280, ENGINE_WAIT_S)
        assert await frames_of_one_size() == {1280}
        assert await page.evaluate("window.mics.at(-1).audio") == TODAYS_MIC

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_during_a_call_holding_the_talk_key_or_the_mic_button_stops_and_records_nothing(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    def kinds():
        return [m["type"] for m in received]

    async def act(page):
        await watched(page)
        await start_call(page, server)

        await page.keyboard.down("Space")
        await wait_for(lambda: kinds().count("stop") == 1)
        await page.keyboard.up("Space")
        await page.click("#mic", timeout=5000)
        await wait_for(lambda: kinds().count("stop") == 2)

        assert not {"ptt_start", "ptt_stop"} & set(kinds())
        assert server.recording is None and server.call is not None
        assert await page.evaluate("window.mics.length") == 1

    asyncio.run(run_page(tmp_path, [], act, server))


def frames_heard_as_said(server):
    speech_left = []
    handle = server.audio_frame

    async def audio_frame(data, window):
        await handle(chunk(speech=1.0 if speech_left and speech_left.pop() else 0.0), window)

    server.audio_frame = audio_frame
    return speech_left


@pytest.mark.timeout(60)
def test_after_a_spoken_end_call_holding_the_talk_key_records(tmp_path):
    server = call_server(tmp_path, stt_text="End call.")
    speech_left = frames_heard_as_said(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        speech_left.extend([True] * 10)
        await call_is_over(page, server)

        await page.keyboard.down("Space")
        await wait_for(lambda: server.state == "listening" and server.recording is not None, ENGINE_WAIT_S)
        await page.keyboard.up("Space")

    asyncio.run(run_page(tmp_path, [], act, server))


PLAYER_TIME = "window.orbPage.player.ctx.currentTime"
HELD = "() => window.orbPage.player.ctx.state === 'suspended'"
PLAYING = "() => window.orbPage.player.ctx.state === 'running'"


def of_type(received, kind):
    return [m for m in received if m["type"] == kind]


async def reply_audio(server, seconds):
    await server.broadcast_bytes(audio_frame(np.zeros(int(8000 * seconds), dtype=np.float32), 8000))


async def reply_begins(server):
    await server.broadcast({"type": "speak_start", "sentences": 1})


async def reply_ends(server):
    await server.broadcast({"type": "speak_end"})


async def whole_reply(server, seconds):
    await reply_begins(server)
    await reply_audio(server, seconds)
    await reply_ends(server)


async def hold_playback(page, server):
    await server.broadcast({"type": "speak_pause"})
    await page.wait_for_function(HELD, timeout=5000)


async def outlast(page, seconds):
    await page.evaluate("window.reference = new AudioContext()")
    await page.wait_for_function("(seconds) => window.reference.currentTime >= seconds", arg=seconds, timeout=10000)


@pytest.mark.timeout(60)
def test_a_held_reply_keeps_its_place_and_the_page_says_how_far_into_the_reply_that_is(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await start_call(page, server)
        await page.wait_for_function(f"() => {PLAYER_TIME} >= 2", timeout=10000)
        began = await page.evaluate(PLAYER_TIME)
        await whole_reply(server, 4.0)
        await page.wait_for_function(f"(at) => {PLAYER_TIME} >= at", arg=began + 0.8, timeout=5000)

        await hold_playback(page, server)
        await wait_for(lambda: of_type(received, "speak_paused"))
        place = await page.evaluate(PLAYER_TIME)
        await outlast(page, 1.0)

        assert await page.evaluate(PLAYER_TIME) == pytest.approx(place, abs=0.05)
        (said,) = of_type(received, "speak_paused")
        assert 0.5 <= said["at_s"] <= place - began + 0.05

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("audio_first", [0.3, 0.0], ids=["held-mid-reply", "held-before-any-audio"])
def test_a_held_reply_stays_held_as_more_audio_arrives_and_is_reported_played_only_after_it_resumes(tmp_path, audio_first):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await start_call(page, server)
        received.clear()
        await reply_begins(server)
        if audio_first:
            await reply_audio(server, audio_first)
        await hold_playback(page, server)

        await reply_audio(server, 0.3)
        await reply_ends(server)
        await outlast(page, 1.5)
        assert await page.evaluate(HELD)
        assert not of_type(received, "played")

        await server.broadcast({"type": "speak_resume"})
        await page.wait_for_function(PLAYING, timeout=5000)
        await wait_for(lambda: of_type(received, "played"))

    asyncio.run(run_page(tmp_path, [], act, server))


async def the_stop_button(page, server):
    await page.click("#stop", timeout=5000)


async def the_talk_key(page, server):
    await page.keyboard.down("Space")
    await page.keyboard.up("Space")


async def the_server_stopping_speech(page, server):
    await server.broadcast({"type": "speak_stop"})


@pytest.mark.timeout(60)
@pytest.mark.parametrize("stop", [the_stop_button, the_talk_key, the_server_stopping_speech, the_socket_closes],
                         ids=["stop-button", "talk-key", "speak-stop", "socket-closes"])
def test_stopping_a_held_reply_clears_the_hold_so_the_next_reply_plays(tmp_path, stop):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await start_call(page, server)
        await server.set_state("listening")
        await whole_reply(server, 4.0)
        await hold_playback(page, server)

        await stop(page, server)

        await page.wait_for_function(PLAYING, timeout=5000)
        received.clear()
        await whole_reply(server, 0.3)
        await wait_for(lambda: of_type(received, "played"))

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_start_and_end_call_sounds_play_out_while_the_reply_is_held(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.wait_for_function("(count) => window.sounded.length >= count", arg=2, timeout=5000)
        await whole_reply(server, 4.0)
        await hold_playback(page, server)

        for name in ("end", "start"):
            await page.evaluate("window.sounded = []")
            await server.broadcast({"type": "sound", "name": name})
            await page.wait_for_function("() => window.sounded.length >= 2", timeout=5000)
            assert sound_of(await page.evaluate("window.sounded")) == name
        assert await page.evaluate(HELD)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_working_tone_and_the_prompt_chime_play_their_notes_and_the_tone_is_the_quieter(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.wait_for_function("(count) => window.sounded.length >= count", arg=2, timeout=5000)

        await page.evaluate("""() => {
          const createGain = BaseAudioContext.prototype.createGain;
          BaseAudioContext.prototype.createGain = function () {
            const gain = createGain.call(this);
            window.gains.push(gain);
            return gain;
          };
        }""")
        loudness = {}
        for name, notes in (("working", [392]), ("asking", [880, 659.25, 880])):
            await page.evaluate("window.sounded = [], window.gains = []")
            await server.broadcast({"type": "sound", "name": name})
            await page.wait_for_function("(count) => window.sounded.length >= count", arg=len(notes), timeout=5000)
            assert await page.evaluate("window.sounded") == pytest.approx(notes, abs=0.01)
            loudness[name] = await page.evaluate("Math.max(...window.gains.map((gain) => gain.gain.value))")
        assert 0 < loudness["working"] < loudness["asking"]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_stop_is_on_screen_while_a_reply_is_held_and_pressing_it_tells_the_server_and_takes_it_away(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await start_call(page, server)
        await whole_reply(server, 4.0)
        await server.set_state("listening")
        await page.wait_for_function("() => window.orbPage.orb.state === 'listening'", timeout=5000)
        assert await page.locator("#stop").is_hidden()

        await server.broadcast({"type": "speak_pause"})
        await shown(page, "stop")
        await page.click("#stop", timeout=5000)

        await wait_for(lambda: of_type(received, "stop"))
        await gone(page, "stop")

    asyncio.run(run_page(tmp_path, [], act, server))


async def the_default_device_changes(page, server):
    await page.evaluate("navigator.mediaDevices.dispatchEvent(new Event('devicechange'))")


async def the_mics_device_goes_away(page, server):
    await page.evaluate("""() => {
      for (const track of window.mics.at(-1).stream.getAudioTracks()) { track.stop(); track.dispatchEvent(new Event("ended")); }
      setTimeout(() => navigator.mediaDevices.dispatchEvent(new Event("devicechange")), 50);
    }""")


async def a_burst_of_device_changes(page, server):
    await page.evaluate("() => [1, 2, 3].forEach(() => navigator.mediaDevices.dispatchEvent(new Event('devicechange')))")


def device_names(received):
    return [{"input": m["input"], "output": m["output"]} for m in of_type(received, "call_devices")]


UNNAMED = {"input": "", "output": ""}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("change", [the_default_device_changes, the_mics_device_goes_away, a_burst_of_device_changes],
                         ids=["default-changes", "mic-device-goes-away", "burst"])
def test_a_device_change_during_a_call_reopens_the_mic_and_sends_the_devices_without_ending_the_call(tmp_path, change):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)

        await change(page, server)

        await wait_for(lambda: len(of_type(received, "call_devices")) >= 2 or of_type(received, "call_end"),
                       ENGINE_WAIT_S)
        await outlast(page, 3.0)
        assert not of_type(received, "call_end") and server.call is not None
        assert device_names(received) == [UNNAMED, await page.evaluate(DEFAULT_LABELS)]
        assert await page.evaluate("window.mics.length") == 2
        assert await page.evaluate("window.mics[0].stream.getTracks()[0].readyState") == "ended"
        assert await page.evaluate("window.mics[1].audio") == {**TODAYS_MIC, "autoGainControl": False}
        sizes.clear()
        await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)
        assert set(sizes) == {480}

    asyncio.run(run_page(tmp_path, [], act, server))


THE_MIC_STOPS_SENDING = "() => window.orbPage.ptt.ctx.suspend()"
A_SKEWABLE_CLOCK = """() => {
  const now = performance.now.bind(performance);
  window.skew = 0;
  performance.now = () => now() + window.skew;
}"""
THE_NEXT_MIC_HANGS = """() => {
  const devices = navigator.mediaDevices, open = devices.getUserMedia;
  devices.getUserMedia = () => { devices.getUserMedia = open; window.hung = true; return new Promise(() => {}); };
}"""
NO_MIC_IS_FOUND = """() => {
  const devices = navigator.mediaDevices, open = devices.getUserMedia;
  window.tries = 0;
  window.letMicsBeFound = () => { devices.getUserMedia = open; };
  devices.getUserMedia = async () => { window.tries += 1; throw new DOMException("gone", "NotFoundError"); };
}"""
RECONNECTING = "() => document.getElementById('notice').textContent.includes('reconnecting')"


async def frames_arrive_again(sizes):
    sizes.clear()
    await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)


@pytest.mark.timeout(60)
def test_a_call_mic_whose_track_ends_is_opened_again_without_ending_the_call(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)

        await the_mic_ends(page, server)

        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await frames_arrive_again(sizes)
        assert not of_type(received, "call_end") and server.call is not None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_mic_that_cannot_be_reopened_is_tried_again_quietly_until_it_opens(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(NO_MIC_IS_FOUND)

        await the_default_device_changes(page, server)

        await page.wait_for_function("() => window.tries >= 3", timeout=10000)
        await page.evaluate("window.letMicsBeFound()")
        await frames_arrive_again(sizes)
        assert not of_type(received, "call_end") and server.call is not None
        assert not [m for m in of_type(received, "log") if "not available" in m["text"]]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_gap_in_the_calls_audio_is_said_once_and_the_next_gap_is_said_again(tmp_path):
    server = call_server(tmp_path)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(NO_MIC_IS_FOUND)
        await the_mic_ends(page, server)
        await page.evaluate("window.skew += 2000")
        await page.wait_for_function(RECONNECTING, timeout=5000)
        await page.evaluate("document.getElementById('notice').textContent = ''")

        for _ in range(2):
            tries = await page.evaluate("window.tries")
            await page.evaluate("window.skew += 1000")
            await page.wait_for_function("(tries) => window.tries > tries", arg=tries, timeout=5000)

        assert await page.text_content("#notice") == ""
        await page.evaluate("window.letMicsBeFound()")
        await page.evaluate("window.skew += 1000")
        await frames_arrive_again(sizes)
        await outlast(page, 0.5)
        await page.evaluate(NO_MIC_IS_FOUND)
        await the_mic_ends(page, server)
        await page.evaluate("window.skew += 2000")
        await page.wait_for_function(RECONNECTING, timeout=5000)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("meanwhile, shown_after", [
    pytest.param(None, "", id="still-showing"),
    pytest.param("something else", "something else", id="another-notice-took-its-place"),
])
def test_the_reconnecting_notice_goes_when_audio_returns_and_no_other_notice_does(tmp_path, meanwhile, shown_after):
    server = call_server(tmp_path)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(NO_MIC_IS_FOUND)
        await the_mic_ends(page, server)
        await page.evaluate("window.skew += 2000")
        await page.wait_for_function(RECONNECTING, timeout=5000)
        if meanwhile:
            await server.notify("info", meanwhile)
            await text_becomes(page, "#notice", meanwhile)

        await page.evaluate("window.letMicsBeFound()")
        await page.evaluate("window.skew += 1000")
        await frames_arrive_again(sizes)
        await outlast(page, 0.6)

        assert await page.text_content("#notice") == shown_after

    asyncio.run(run_page(tmp_path, [], act, server))


THE_NEXT_WORKLET_HANGS = """() => {
  const add = AudioWorklet.prototype.addModule;
  AudioWorklet.prototype.addModule = function () {
    AudioWorklet.prototype.addModule = add;
    window.workletHung = true;
    return new Promise(() => {});
  };
}"""


@pytest.mark.timeout(60)
def test_an_open_abandoned_while_its_worklet_loads_leaves_its_mic_off_at_once_and_after_the_call(tmp_path):
    server = call_server(tmp_path)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(THE_NEXT_WORKLET_HANGS)
        await the_mic_ends(page, server)
        await page.wait_for_function("() => window.workletHung", timeout=5000)

        await page.evaluate("window.skew += 3000")

        await frames_arrive_again(sizes)
        assert await page.evaluate(LIVE_MICS) == [False, False, True]
        await server.end_call(server.call)
        await page.wait_for_function(MICS_CLOSED, timeout=5000)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_each_reopen_of_the_calls_mic_is_logged_with_how_it_ended_and_a_burst_of_device_changes_once(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    def logged(pattern):
        return [m["text"] for m in of_type(received, "log") if re.fullmatch(pattern, m["text"])]

    async def until_logged(pattern):
        await wait_for(lambda: logged(pattern), ENGINE_WAIT_S)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        assert not logged("call mic.*")

        await a_burst_of_device_changes(page, server)
        await until_logged(r'call mic: opened in \d+ ms, muted=false, ".+"')
        assert len(logged("call mic: devicechange")) == 1 and logged("call mic: started")

        await page.evaluate(NO_MIC_IS_FOUND)
        await the_mic_ends(page, server)
        await until_logged(r"call mic: failed in \d+ ms, NotFoundError: gone")
        await page.evaluate("window.letMicsBeFound()")
        await frames_arrive_again(sizes)

        await page.evaluate(HOLD_MICS_BACK)
        opened = await page.evaluate("window.mics.length")
        await the_mic_ends(page, server)
        await page.wait_for_function(MICS_OPENED, arg=opened + 1, timeout=5000)
        await page.evaluate("window.skew += 3000")
        await until_logged(r"call mic: abandoned after \d+ ms")
        await page.evaluate("window.letMicsOpen()")
        await until_logged(r'call mic: late, opened in \d+ ms, muted=false, ".+"')

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_reopen_that_hangs_for_three_seconds_is_abandoned_and_started_again(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(THE_NEXT_MIC_HANGS)
        await the_mic_ends(page, server)
        await page.wait_for_function("() => window.hung", timeout=5000)

        await page.evaluate("window.skew += 3000")

        await frames_arrive_again(sizes)
        assert not of_type(received, "call_end") and server.call is not None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_reopen_that_is_slow_but_under_three_seconds_is_left_to_finish(tmp_path):
    server = call_server(tmp_path)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(HOLD_MICS_BACK)
        await the_mic_ends(page, server)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)

        await page.evaluate("window.skew += 2000")
        await outlast(page, 0.6)

        assert await page.evaluate("window.mics.length") == 2
        await page.evaluate("window.letMicsOpen()")
        await frames_arrive_again(sizes)
        assert await page.evaluate("window.mics.length") == 2

    asyncio.run(run_page(tmp_path, [], act, server))


THE_CLOCK_STOPS = """() => {
  const at = performance.now();
  performance.now = () => at;
}"""


@pytest.mark.timeout(60)
def test_a_call_stays_on_when_frames_stop_the_first_reopen_hangs_and_the_device_change_comes_late(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(THE_NEXT_MIC_HANGS)
        await page.evaluate(THE_MIC_STOPS_SENDING)
        await page.wait_for_function("() => window.hung", timeout=5000)
        await page.evaluate(THE_CLOCK_STOPS)

        await the_default_device_changes(page, server)

        await frames_arrive_again(sizes)
        assert not of_type(received, "call_end") and server.call is not None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_new_devices_are_named_even_when_the_reopen_after_the_change_hangs(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(NAMED_DEVICES, ["Old mic", "Old speaker"])
        await page.evaluate(THE_NEXT_MIC_HANGS)

        await the_default_device_changes(page, server)

        await wait_for(lambda: len(device_names(received)) == 2, ENGINE_WAIT_S)
        assert device_names(received) == [UNNAMED, {"input": "Old mic", "output": "Old speaker"}]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_call_that_ends_with_an_abandoned_reopen_and_its_retry_still_in_flight_leaves_no_mic_open(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(A_SKEWABLE_CLOCK)
        await page.evaluate(HOLD_MICS_BACK)
        await the_mic_ends(page, server)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await page.evaluate("window.skew += 3000")
        await page.wait_for_function(MICS_OPENED, arg=3, timeout=5000)

        await server.end_call(server.call)
        await gone(page, "call-indicator")
        await settle_after_letting_mics_open(page)

        assert not any(await page.evaluate(LIVE_MICS))

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_call_mic_that_stops_sending_is_reopened_again_and_again_without_ending_the_call(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)

        for opened in (2, 3):
            await page.evaluate(THE_MIC_STOPS_SENDING)
            await page.wait_for_function("(opened) => window.mics.length === opened", arg=opened, timeout=5000)
            sizes.clear()
            await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)

        assert not of_type(received, "call_end") and server.call is not None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_silent_muted_call_holding_a_reply_keeps_its_mic_while_frames_still_arrive(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)

        await page.evaluate("() => { window.mics.at(-1).stream.getAudioTracks()[0].enabled = false; }")
        await page.keyboard.press("KeyM")
        await shown(page, "call-muted")
        await server.broadcast({"type": "speak_pause"})
        await outlast(page, 2.0)

        assert await page.evaluate("window.mics.length") == 1

    asyncio.run(run_page(tmp_path, [], act, server))


NAMED_DEVICES = """(names) => {
  window.names = names;
  navigator.mediaDevices.enumerateDevices = async () => ["audioinput", "audiooutput"].map(
    (kind, i) => ({ kind, deviceId: "default", label: window.names[i] }));
}"""


@pytest.mark.timeout(60)
def test_names_that_change_after_the_devices_settle_are_read_again_and_sent(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(NAMED_DEVICES, ["Old mic", "Old speaker"])

        await the_default_device_changes(page, server)
        await wait_for(lambda: len(device_names(received)) == 2, ENGINE_WAIT_S)
        await page.evaluate("window.names = ['New mic', 'New speaker']")

        await wait_for(lambda: len(device_names(received)) == 3, ENGINE_WAIT_S)
        assert device_names(received) == [UNNAMED, {"input": "Old mic", "output": "Old speaker"},
                                          {"input": "New mic", "output": "New speaker"}]
        assert "can't tell" not in await page.text_content("#notice")

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_devices_that_stay_without_names_are_said_to_leave_the_call_listening_between_replies(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(NAMED_DEVICES, ["", ""])

        await the_default_device_changes(page, server)

        await page.wait_for_function("() => document.getElementById('notice').textContent.includes(\"can't tell\")",
                                     timeout=10000)
        assert not server.call.talk_over

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_device_change_while_the_call_is_starting_has_its_names_read_again_once_the_call_is_asked_for(tmp_path):
    server = call_server(tmp_path, wake={"pairs": (Pair("Old mic", "Old speaker"),)})
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await page.evaluate(NAMED_DEVICES, ["Old mic", "Old speaker"])
        await page.evaluate(HOLD_MICS_BACK)
        await page.click("#call", timeout=5000)
        await page.wait_for_function(MICS_OPENED, arg=1, timeout=5000)
        await the_default_device_changes(page, server)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await page.evaluate("window.letMicsOpen()")
        await call_is_on(page, server)

        await page.evaluate("window.names = ['New mic', 'New speaker']")

        await wait_for(lambda: device_names(received), ENGINE_WAIT_S)
        assert device_names(received) == [{"input": "New mic", "output": "New speaker"}]
        await wait_for(lambda: not server.call.talk_over, ENGINE_WAIT_S)

    asyncio.run(run_page(tmp_path, [], act, server))


NAMES_SENT_ARE_TIMED = """() => {
  const send = WebSocket.prototype.send;
  window.namesSentAt = [];
  WebSocket.prototype.send = function (data) {
    if (typeof data === "string" && data.includes('"call_devices"')) window.namesSentAt.push(performance.now());
    return send.call(this, data);
  };
}"""


@pytest.mark.timeout(60)
def test_a_second_device_change_keeps_the_first_ones_reopen_from_sending_names_before_the_devices_settle(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        await page.evaluate(NAMED_DEVICES, ["Old mic", "Old speaker"])
        await page.evaluate(HOLD_MICS_BACK)
        await the_default_device_changes(page, server)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await page.evaluate(NAMES_SENT_ARE_TIMED)

        changed_at = await page.evaluate("""() => {
          const at = performance.now();
          navigator.mediaDevices.dispatchEvent(new Event("devicechange"));
          window.letMicsOpen();
          return at;
        }""")

        await page.wait_for_function("() => window.namesSentAt.length > 0", timeout=10000)
        assert await page.evaluate("window.namesSentAt[0]") - changed_at >= 450

    asyncio.run(run_page(tmp_path, [], act, server))


async def asked_by_the_button(page, server):
    await page.click("#call", timeout=5000)


async def asked_by_the_call_key(page, server):
    await page.keyboard.press(CALL_KEY)


async def asked_by_voice(page, server):
    (window,) = server.sockets
    await server.request_call(window)


async def offer_waits_with_the_mic_closed(page, server):
    await shown(page, "call-offer")
    await page.wait_for_function(MICS_CLOSED, timeout=5000)
    assert server.call is None
    assert await page.locator("#call-indicator").is_hidden()


@pytest.mark.timeout(60)
@pytest.mark.parametrize("ask", [asked_by_the_button, asked_by_the_call_key, asked_by_voice], ids=["button", "key", "voice"])
def test_the_offer_shows_however_a_call_is_asked_for_with_the_mic_closed_and_declining_starts_the_call(tmp_path, ask):
    server = call_server(tmp_path, record_auth=None)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        assert await page.locator("#call-offer").is_hidden()

        await ask(page, server)
        await offer_waits_with_the_mic_closed(page, server)
        await page.click("#call-offer-decline", timeout=5000)

        await gone(page, "call-offer")
        await call_is_on(page, server)
        assert [m["accept"] for m in of_type(received, "call_offer")] == [False]
        assert read_record(tmp_path / "home").voice_auth is False

    asyncio.run(run_page(tmp_path, [], act, server))


async def read_the_phrase(page, server, index):
    await page.wait_for_function("(index) => window.orbPage.orb.enrolling?.index === index && window.orbPage.orb.state === 'idle'",
                                 arg=index, timeout=10000)
    await page.keyboard.down("Space")
    await wait_for(lambda: sum(frame.size for frame in server.recording or []) >= 8000, ENGINE_WAIT_S)
    await page.keyboard.up("Space")


@pytest.mark.timeout(60)
def test_accepting_with_no_voice_enrolled_reads_the_phrases_with_push_to_talk_and_then_the_call_starts(tmp_path):
    server = call_server(tmp_path, record_auth=None)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await page.click("#call", timeout=5000)
        await offer_waits_with_the_mic_closed(page, server)

        await page.click("#call-offer-accept", timeout=5000)
        await gone(page, "call-offer")
        await page.wait_for_function("() => window.orbPage.orb.enrolling?.index === 0", timeout=10000)
        await page.wait_for_function(MICS_CLOSED, timeout=5000)
        await shown(page, "enroll-box")
        for index in range(5):
            await read_the_phrase(page, server, index)

        await gone(page, "enroll-box")
        await call_is_on(page, server)
        assert server.call.voice_auth and read_record(tmp_path / "home").voice_auth is True
        assert [m["accept"] for m in of_type(received, "call_offer")] == [True]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_losing_the_socket_while_the_offer_is_up_takes_it_away_and_saves_nothing(tmp_path):
    server = call_server(tmp_path, record_auth=None)

    async def act(page):
        await watched(page)
        await page.click("#call", timeout=5000)
        await offer_waits_with_the_mic_closed(page, server)

        await the_socket_closes(page, server)

        await gone(page, "call-offer")
        await page.wait_for_function(MICS_CLOSED, timeout=5000)
        assert server.call is None and read_record(tmp_path / "home").voice_auth is None

    asyncio.run(run_page(tmp_path, [], act, server))


async def starting_is_over(page):
    await page.wait_for_function(NOT_STARTING, timeout=10000)
    await gone(page, "call-indicator")


@pytest.mark.timeout(60)
@pytest.mark.parametrize("ask", [asked_by_the_button, asked_by_voice], ids=["button", "voice"])
def test_the_call_shows_as_starting_while_it_loads_and_stops_showing_it_when_refused(tmp_path, monkeypatch, ask):
    server = call_server(tmp_path, wake={"vad": "missing"})
    entered, release = call_load_held_back(monkeypatch)

    async def act(page):
        await ask(page, server)
        await wait_for(entered.is_set, ENGINE_WAIT_S)
        await page.wait_for_function(STARTING, timeout=5000)

        release.set()

        await starting_is_over(page)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_call_stops_showing_as_starting_when_the_first_call_question_is_asked(tmp_path, monkeypatch):
    server = call_server(tmp_path, record_auth=None)
    held, entered, release = held_back(calling.offer_due)
    monkeypatch.setattr(calling, "offer_due", held)

    async def act(page):
        await page.click("#call", timeout=5000)
        await wait_for(entered.is_set, ENGINE_WAIT_S)
        await page.wait_for_function(STARTING, timeout=5000)

        release.set()

        await shown(page, "call-offer")
        await starting_is_over(page)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_call_stops_showing_as_starting_when_the_connection_is_lost(tmp_path, monkeypatch):
    server = call_server(tmp_path)
    entered, release = call_load_held_back(monkeypatch)

    async def act(page):
        await page.click("#call", timeout=5000)
        await wait_for(entered.is_set, ENGINE_WAIT_S)
        await page.wait_for_function(STARTING, timeout=5000)

        for socket in set(server.sockets):
            socket._writer.transport.abort()

        await starting_is_over(page)
        release.set()

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("press", [asked_by_the_button, asked_by_the_call_key], ids=["button", "key"])
def test_a_second_press_just_after_the_call_starts_leaves_it_on_and_a_later_one_ends_it(tmp_path, press):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await press(page, server)
        await page.wait_for_selector("#call.on", timeout=10000)

        await press(page, server)

        await everything_sent_is_handled(page, server)
        assert not of_type(received, "call_end") and server.call is not None
        await page.wait_for_selector(ENDABLE, timeout=5000)
        await press(page, server)
        await call_is_over(page, server)

    asyncio.run(run_page(tmp_path, [], act, server))


async def reading_the_first_phrase(page):
    await page.wait_for_function("() => window.orbPage.orb.enrolling?.index === 0", timeout=10000)
    await shown(page, "enroll-box")


@pytest.mark.timeout(60)
def test_cancel_in_the_enrollment_box_closes_it_and_starts_no_call(tmp_path):
    server = call_server(tmp_path, record_auth=None)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await page.click("#call", timeout=5000)
        await offer_waits_with_the_mic_closed(page, server)
        await page.click("#call-offer-accept", timeout=5000)
        await reading_the_first_phrase(page)
        received.clear()

        await page.click("#enroll-cancel", timeout=5000)

        await gone(page, "enroll-box")
        await text_becomes(page, "#notice", "enrollment cancelled; nothing was saved")
        await everything_sent_is_handled(page, server)
        await page.wait_for_function(NOT_STARTING, timeout=10000)
        await everything_sent_is_handled(page, server)
        assert not of_type(received, "call_start")
        assert server.call is None and read_record(tmp_path / "home").voice_auth is None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_window_that_reloads_during_an_enrollment_shows_the_box_again(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await server.begin_enrolling()
        await reading_the_first_phrase(page)

        await the_window_reloads(page, server)

        await reading_the_first_phrase(page)
        assert await page.text_content("#enroll-count") == "1 of 5"

    asyncio.run(run_page(tmp_path, [], act, server))


async def hold_the_talk_key(page):
    await page.keyboard.down("Space")


async def hold_the_talk_button(page):
    await page.hover("#mic", timeout=5000)
    await page.mouse.down()


@pytest.mark.timeout(60)
@pytest.mark.parametrize("hold", [hold_the_talk_key, hold_the_talk_button], ids=["key", "button"])
def test_holding_to_talk_while_the_orb_says_how_to_enroll_records_the_phrase(tmp_path, hold):
    server = call_server(tmp_path)
    server.tts.seconds_per_word = 2.0

    async def act(page):
        await server.begin_enrolling()
        await reading_the_first_phrase(page)
        await page.wait_for_function("() => window.orbPage.orb.state === 'speaking'", timeout=10000)

        await hold(page)

        await wait_for(lambda: sum(frame.size for frame in server.recording or []) >= 8000, ENGINE_WAIT_S)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_holding_to_talk_while_the_enrollment_gets_ready_is_refused_and_the_reply_plays_on(tmp_path, monkeypatch):
    server = call_server(tmp_path)
    server.tts.seconds_per_word = 1.0
    held, _, release = held_back(server_module.Voiceprint)
    monkeypatch.setattr(server_module, "Voiceprint", held)

    async def act(page):
        enrolling = asyncio.create_task(server.begin_enrolling())
        await page.wait_for_function("() => window.orbPage.orb.enrolling?.loading", timeout=10000)
        await server.speak_text("one two three four five six seven eight nine ten eleven twelve")
        await page.wait_for_function("() => window.orbPage.player.sources.size > 0", timeout=10000)

        await page.keyboard.down("Space")

        await page.wait_for_function("() => document.getElementById('notice').textContent.includes(\"can't listen\")",
                                     timeout=5000)
        assert await page.evaluate("window.orbPage.player.sources.size > 0")
        assert not server.speaking.done() and server.recording is None
        await page.keyboard.up("Space")
        release.set()
        await enrolling

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_in_a_small_window_the_enrollment_box_fits_above_the_talk_button(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await page.set_viewport_size({"width": 500, "height": 300})
        await server.begin_enrolling()
        await reading_the_first_phrase(page)

        box = await page.locator("#enroll-box").bounding_box()
        mic = await page.locator("#mic").bounding_box()

        assert box["y"] >= 0 and box["x"] >= 0 and box["x"] + box["width"] <= 500
        assert box["y"] + box["height"] <= mic["y"] and mic["y"] + mic["height"] <= 300

    asyncio.run(run_page(tmp_path, [], act, server))


def setting(element):
    return f"#builtin-settings #{element}"


@pytest.mark.timeout(60)
def test_the_settings_page_shows_each_call_setting_saves_a_change_and_gives_back_a_refused_one(tmp_path):
    server = call_server(tmp_path)

    def saved():
        return load_for(server.repo_root, tmp_path / "home")["call"]

    async def act(page):
        await open_settings(page)
        assert await page.is_checked(setting("call-mode"))
        assert await page.input_value(setting("call-idle")) == "300"
        assert not await page.is_checked(setting("call-voice-auth"))

        await page.click(setting("call-mode"))
        await wait_for(lambda: server.config["call"]["on"] is False)
        assert saved()["on"] is False
        await gone(page, "call")
        await page.click(setting("call-mode"))
        await shown(page, "call")

        await page.fill(setting("call-idle"), "45")
        await page.press(setting("call-idle"), "Tab")
        await wait_for(lambda: server.config["call"]["idle_s"] == 45)
        assert saved()["idle_s"] == 45

        await page.click(setting("call-voice-auth"))
        await page.wait_for_function("() => document.getElementById('notice').textContent.includes('under Calls')",
                                     timeout=5000)
        await page.wait_for_function("() => !document.getElementById('call-voice-auth').checked", timeout=5000)
        assert read_record(tmp_path / "home").voice_auth is False

    asyncio.run(run_page(tmp_path, [], act, server))


def voiceprint_rows(page):
    return page.locator(setting("voiceprints") + " > *")


async def rows_become(page, count):
    await page.wait_for_function("(count) => document.querySelector('#builtin-settings #voiceprints')?.children.length === count",
                                 arg=count, timeout=5000)


def delete_of(row, mic):
    return row.get_by_role("button", name=re.compile(f"Delete.*{mic}", re.I))


@pytest.mark.timeout(60)
def test_the_settings_list_each_voiceprint_by_microphone_with_its_local_time_and_delete_the_one_pressed(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    vector = [1.0, 0.0, 0.0, 0.0]
    years = {"studio": 2020, "Default - Glasses": 2023, "": 2022, "airpods": 2021}
    path = write_voiceprints(tmp_path / "home", *((mic, vector) for mic in years))
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["voiceprints"]:
        entry["made"] = f"{years[entry['mic']]}-03-04T05:07:00+05:45"
    path.write_text(json.dumps(data), encoding="utf-8")
    local_minute = f":{datetime.fromisoformat('2020-03-04T05:07:00+05:45').astimezone().minute:02d}"

    async def act(page):
        await open_settings(page)
        await rows_become(page, 4)
        rows = voiceprint_rows(page)
        shown_as = [("airpods", "2021"), ("Glasses", "2023"), ("studio", "2020"), ("unknown microphone", "2022")]
        for number, (mic, year) in enumerate(shown_as):
            text = await rows.nth(number).inner_text()
            assert mic in text and "Default - " not in text, text
            assert year in text and local_minute in text and "+05:45" not in text, text
            assert await delete_of(rows.nth(number), mic).count() == 1

        await delete_of(rows.nth(1), "Glasses").click(timeout=5000)

        await rows_become(page, 3)
        assert {m["mic"] for m in of_type(received, "voiceprint_delete")} == {"Default - Glasses"}
        assert "Glasses" not in await page.inner_text(setting("voiceprints"))
        assert [entry.mic for entry in load_voiceprints(tmp_path / "home", "fake")] == ["airpods", "studio", ""]

        await delete_of(rows.nth(2), "unknown microphone").click(timeout=5000)

        await rows_become(page, 2)
        assert [entry.mic for entry in load_voiceprints(tmp_path / "home", "fake")] == ["airpods", "studio"]

    asyncio.run(run_page(tmp_path, [], act, server))


async def calls_lines(page):
    text = await page.inner_text("#builtin-settings section:has(#voiceprints)")
    return {line.strip() for line in text.splitlines() if line.strip()}


@pytest.mark.timeout(60)
def test_the_only_voiceprint_cannot_be_deleted_while_only_my_voice_is_answered_and_the_page_says_why(tmp_path):
    server = call_server(tmp_path, record_auth=True)
    vector = [1.0, 0.0, 0.0, 0.0]
    write_voiceprints(tmp_path / "home", ("airpods", vector), ("studio", vector))

    async def act(page):
        await open_settings(page)
        await rows_become(page, 2)
        rows = voiceprint_rows(page)
        assert await delete_of(rows.nth(0), "airpods").is_enabled()
        assert await delete_of(rows.nth(1), "studio").is_enabled()
        with_two = await calls_lines(page)

        await delete_of(rows.nth(0), "airpods").click(timeout=5000)

        await rows_become(page, 1)
        assert await delete_of(rows.nth(0), "studio").is_disabled()
        assert any("voice" in line.lower() for line in await calls_lines(page) - with_two)

        await page.click(setting("call-voice-auth"))

        await page.wait_for_function("() => !document.querySelector('#builtin-settings #voiceprints button').disabled",
                                     timeout=5000)
        assert not any("voice" in line.lower() for line in await calls_lines(page) - with_two)

    asyncio.run(run_page(tmp_path, [], act, server))


async def microphone_named(page, label):
    await page.evaluate(NAMED_DEVICES, [label, "Speakers"])


@pytest.mark.timeout(60)
def test_the_enroll_button_names_the_microphone_in_use_and_follows_a_device_change(tmp_path):
    server = call_server(tmp_path)
    write_voiceprints(tmp_path / "home", ("Default - Glasses", [1.0, 0.0, 0.0, 0.0]))
    button = setting("voiceprint-enroll")

    async def act(page):
        await page.add_init_script(f'({NAMED_DEVICES})(["Default - Desk mic", "Speakers"])')
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
        await open_settings(page)
        await text_becomes(page, button, "Enroll on Desk mic")

        for label, words in (("Default - Glasses", "Enroll again on Glasses"), ("", "Enroll my voice"),
                             ("Default - Webcam", "Enroll on Webcam")):
            await microphone_named(page, label)
            await the_default_device_changes(page, server)
            await text_becomes(page, button, words)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_deleting_this_microphones_voiceprint_takes_again_off_the_enroll_button(tmp_path):
    server = call_server(tmp_path)
    write_voiceprints(tmp_path / "home", ("Default - Glasses", [1.0, 0.0, 0.0, 0.0]))
    button = setting("voiceprint-enroll")

    async def act(page):
        await page.add_init_script(f'({NAMED_DEVICES})(["Default - Glasses", "Speakers"])')
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
        await open_settings(page)
        await text_becomes(page, button, "Enroll again on Glasses")

        await delete_of(voiceprint_rows(page).nth(0), "Glasses").click(timeout=5000)

        await text_becomes(page, button, "Enroll on Glasses")

    asyncio.run(run_page(tmp_path, [], act, server))


NAMES_CHANGE_AFTER_THE_DEVICES = """([microphone, delay]) => {
  navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
  setTimeout(() => { window.names = [microphone, "Speakers"]; }, delay);
}"""


@pytest.mark.timeout(60)
@pytest.mark.parametrize("in_a_call, delay_ms", [(False, 100), (True, 1500)], ids=["outside-a-call", "during-a-call"])
def test_the_enroll_button_takes_a_microphone_name_that_changes_shortly_after_the_devices_do(tmp_path, in_a_call, delay_ms):
    server = call_server(tmp_path)
    button = setting("voiceprint-enroll")

    async def act(page):
        await page.add_init_script(f'({NAMED_DEVICES})(["Default - Desk mic", "Speakers"])')
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
        if in_a_call:
            await start_call(page, server)
        await open_settings(page)
        await text_becomes(page, button, "Enroll on Desk mic")

        await page.evaluate(NAMES_CHANGE_AFTER_THE_DEVICES, ["Default - Webcam", delay_ms])

        await text_becomes(page, button, "Enroll on Webcam")

    asyncio.run(run_page(tmp_path, [], act, server))


HELD_NAMINGS = """() => {
  window.heldNamings = [];
  navigator.mediaDevices.enumerateDevices = () => new Promise((resolve) => window.heldNamings.push((microphone) => resolve(
    ["audioinput", "audiooutput"].map((kind, i) => ({ kind, deviceId: "default", label: [microphone, "Speakers"][i] })))));
}"""


@pytest.mark.timeout(60)
def test_an_out_of_date_microphone_name_that_arrives_late_does_not_replace_a_newer_one(tmp_path):
    server = call_server(tmp_path)
    button = setting("voiceprint-enroll")

    async def act(page):
        await open_settings(page)
        await microphone_named(page, "Default - Desk mic")
        await the_default_device_changes(page, server)
        await text_becomes(page, button, "Enroll on Desk mic")
        await page.evaluate(HELD_NAMINGS)
        await the_default_device_changes(page, server)
        await the_default_device_changes(page, server)
        await page.wait_for_function("() => window.heldNamings.length === 2", timeout=5000)

        await page.evaluate("() => window.heldNamings[1]('Default - Webcam')")
        await text_becomes(page, button, "Enroll on Webcam")
        await page.evaluate("() => window.heldNamings[0]('Default - Glasses')")

        assert await page.text_content(button) == "Enroll on Webcam"

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_enroll_button_opens_a_usable_box_and_the_phrases_held_there_save_and_list_this_microphone(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)
    write_voiceprints(tmp_path / "home", ("studio", [1.0, 0.0, 0.0, 0.0]))

    async def act(page):
        await open_settings(page)
        await microphone_named(page, "Default - Desk mic")
        await the_default_device_changes(page, server)
        await text_becomes(page, setting("voiceprint-enroll"), "Enroll on Desk mic")

        await page.click(setting("voiceprint-enroll"))

        await reading_the_first_phrase(page)
        assert [m["type"] for m in of_type(received, "enroll")][:1] == ["enroll"]
        assert (await page.text_content("#enroll-phrase")).strip()
        for index in range(5):
            await page.wait_for_function(
                "(index) => window.orbPage.orb.enrolling?.index === index && window.orbPage.orb.state === 'idle'",
                arg=index, timeout=10000)
            await hold_the_talk_button(page)
            await wait_for(lambda: sum(frame.size for frame in server.recording or []) >= 8000, ENGINE_WAIT_S)
            await page.mouse.up()

        await gone(page, "enroll-box")
        await rows_become(page, 2)
        assert "Desk mic" in await voiceprint_rows(page).nth(0).inner_text()
        assert [m["input"] for m in of_type(received, "ptt_start")] == ["Default - Desk mic"] * 5
        assert [entry.mic for entry in load_voiceprints(tmp_path / "home", "fake")] == ["Default - Desk mic", "studio"]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_each_held_phrase_sends_the_label_the_microphone_has_at_that_press(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await server.begin_enrolling()
        await reading_the_first_phrase(page)
        await microphone_named(page, "Default - Desk mic")
        await read_the_phrase(page, server, 0)
        await page.wait_for_function("() => window.orbPage.orb.enrolling?.index === 1 && window.orbPage.orb.state === 'idle'",
                                     timeout=10000)

        await microphone_named(page, "Default - Glasses")
        await page.keyboard.down("Space")
        await wait_for(lambda: len(of_type(received, "ptt_start")) == 2, ENGINE_WAIT_S)
        await page.keyboard.up("Space")

        assert [m.get("input") for m in of_type(received, "ptt_start")] == ["Default - Desk mic", "Default - Glasses"]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("enrolled, words", [
    ("Default - Desk mic", "Enroll my voice"),
    (SERVER_CAPTURE_MIC, f"Enroll again on {SERVER_CAPTURE_MIC}"),
], ids=["none-for-server-capture", "one-for-server-capture"])
def test_with_server_capture_the_enroll_button_speaks_of_server_capture_and_no_browser_microphone(tmp_path, enrolled, words):
    server = call_server(tmp_path, capture=FakeCapture())
    write_voiceprints(tmp_path / "home", (enrolled, [1.0, 0.0, 0.0, 0.0]))

    async def act(page):
        await page.add_init_script(f'({NAMED_DEVICES})(["Default - Desk mic", "Speakers"])')
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
        await open_settings(page)
        await rows_become(page, 1)

        await the_default_device_changes(page, server)

        assert await page.text_content(setting("voiceprint-enroll")) == words

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_with_server_capture_a_held_phrase_sends_no_browser_microphone_label(tmp_path):
    server = call_server(tmp_path, capture=FakeCapture())
    received = messages_to(server)

    async def act(page):
        await microphone_named(page, "Default - Desk mic")
        await server.begin_enrolling()
        await reading_the_first_phrase(page)
        await page.wait_for_function("() => window.orbPage.orb.state === 'idle'", timeout=10000)

        await page.keyboard.down("Space")

        await wait_for(lambda: of_type(received, "ptt_start"), ENGINE_WAIT_S)
        await page.keyboard.up("Space")
        assert of_type(received, "ptt_start") == [{"type": "ptt_start", "input": ""}]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_opening_the_settings_lists_a_voiceprint_saved_since_the_page_connected(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        write_voiceprints(tmp_path / "home", ("studio", [1.0, 0.0, 0.0, 0.0]))

        await open_settings(page)

        await rows_become(page, 1)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_the_list_says_there_are_no_voiceprints_only_when_it_is_empty(tmp_path):
    server = call_server(tmp_path)
    write_voiceprints(tmp_path / "home", ("studio", [1.0, 0.0, 0.0, 0.0]))

    async def act(page):
        await open_settings(page)
        await rows_become(page, 1)
        empty = page.locator("#builtin-settings").get_by_text("No voiceprints yet.")
        assert not await empty.is_visible()

        await delete_of(voiceprint_rows(page).nth(0), "studio").click(timeout=5000)

        await rows_become(page, 0)
        assert await empty.is_visible()

    asyncio.run(run_page(tmp_path, [], act, server))


HELD_DEVICE_LIST = """() => {
  window.heldLists = [];
  navigator.mediaDevices.enumerateDevices = () => new Promise((resolve) => window.heldLists.push(() => resolve([])));
}"""


@pytest.mark.timeout(60)
def test_releasing_while_the_microphones_label_is_still_being_read_records_nothing(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await server.begin_enrolling()
        await reading_the_first_phrase(page)
        await page.wait_for_function("() => window.orbPage.orb.state === 'idle'", timeout=10000)
        await page.evaluate(HELD_DEVICE_LIST)
        await page.keyboard.down("Space")
        await page.wait_for_function("() => window.heldLists.length === 1", timeout=5000)
        await page.keyboard.up("Space")

        await page.evaluate("() => window.heldLists.forEach((resolve) => resolve())")

        await everything_sent_is_handled(page, server)
        assert not of_type(received, "ptt_start") and server.recording is None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_push_to_talk_outside_enrolling_names_no_microphone_and_does_not_wait_for_the_device_list(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await page.evaluate(HELD_DEVICE_LIST)

        await page.keyboard.down("Space")

        await wait_for(lambda: of_type(received, "ptt_start"), ENGINE_WAIT_S)
        await page.keyboard.up("Space")
        assert of_type(received, "ptt_start") == [{"type": "ptt_start"}]

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_clicking_enroll_while_a_panel_fills_the_window_splits_it_to_show_the_box(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await open_settings(page)
        await page.dblclick("#tabs .tab", timeout=5000)
        await page.wait_for_selector("#stage.mode-panel", timeout=5000)

        await page.click(setting("voiceprint-enroll"), timeout=5000)

        await page.wait_for_selector("#stage.mode-split", timeout=5000)
        await reading_the_first_phrase(page)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_voice_authentication_set_in_the_wake_settings_is_shown_on_and_fixed_and_keeps_the_last_voiceprint(tmp_path):
    server = call_server(tmp_path, wake={"voice_auth": True})
    write_voiceprints(tmp_path / "home", ("studio", [1.0, 0.0, 0.0, 0.0]))

    async def act(page):
        await open_settings(page)
        await rows_become(page, 1)
        assert await delete_of(voiceprint_rows(page).nth(0), "studio").is_disabled()
        assert await page.is_checked(setting("call-voice-auth"))
        assert await page.is_disabled(setting("call-voice-auth"))
        assert "wake.voice_auth" in await page.text_content(setting("call-voice-auth-note"))

    asyncio.run(run_page(tmp_path, [], act, server))


def echo_messages_to(server):
    received = []
    handle, handle_call = server.on_message, server.call_message

    async def on_message(message):
        if message["type"].startswith("echo_"):
            received.append(message)
        else:
            await handle(message)

    async def call_message(window, message):
        if message["type"].startswith("echo_"):
            received.append(message)
        else:
            await handle_call(window, message)

    server.on_message, server.call_message = on_message, call_message
    return received


async def the_result_arrives(page, server, received):
    await server.broadcast({"type": "echo_test", "phase": "done", "result": "passed"})
    await page.wait_for_function("() => document.getElementById('echo-test-status').textContent.includes('passed')",
                                 timeout=5000)


async def the_settings_are_closed(page, server, received):
    await open_menu(page)
    await page.click("#settings-toggle")
    await wait_for(lambda: of_type(received, "echo_test_end"), ENGINE_WAIT_S)


async def the_connection_is_lost(page, server, received):
    await the_socket_closes(page, server)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("ending", [the_result_arrives, the_settings_are_closed, the_connection_is_lost],
                         ids=["result", "settings-closed", "socket-lost"])
def test_the_echo_test_button_opens_the_mic_as_each_pass_needs_and_gives_it_back_however_it_ends(tmp_path, ending):
    server = call_server(tmp_path)
    received = echo_messages_to(server)
    sizes = frames_to(server)

    async def mic_for(page, phase):
        await server.broadcast({"type": "echo_test", "phase": phase})
        await wait_for(lambda: {"type": "echo_test_ready", "phase": phase} in received, ENGINE_WAIT_S)
        sizes.clear()
        await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)
        assert set(sizes) == {480}
        return await page.evaluate("window.mics.at(-1).audio")

    async def act(page):
        await watched(page)
        await open_settings(page)
        await page.click(setting("echo-test"))
        await wait_for(lambda: of_type(received, "echo_test"), ENGINE_WAIT_S)
        (asked,) = of_type(received, "echo_test")
        labels = await page.evaluate(DEFAULT_LABELS)
        assert labels["input"] and {"input": asked["input"], "output": asked["output"]} == labels

        call_mic = {**TODAYS_MIC, "autoGainControl": False}
        assert await mic_for(page, "uncancelled") == {**call_mic, "echoCancellation": False}
        assert await mic_for(page, "cancelled") == call_mic

        await ending(page, server, received)

        await page.wait_for_function(MICS_CLOSED, timeout=5000)

    asyncio.run(run_page(tmp_path, [], act, server))


QUESTION_GONE = "() => document.getElementById('echo-headphones').hidden"


async def asked_about_headphones(page, server, received):
    await open_settings(page)
    await page.click(setting("echo-test"))
    await wait_for(lambda: of_type(received, "echo_test"), ENGINE_WAIT_S)
    await server.broadcast({"type": "echo_test", "phase": "unheard"})
    await shown(page, "echo-headphones")


@pytest.mark.timeout(60)
def test_a_device_change_cancels_a_running_echo_test_at_once(tmp_path):
    server = call_server(tmp_path)
    received = echo_messages_to(server)

    async def act(page):
        await watched(page)
        await open_settings(page)
        await page.click(setting("echo-test"))
        await wait_for(lambda: of_type(received, "echo_test"), ENGINE_WAIT_S)

        still_running = await page.evaluate("""() => {
          navigator.mediaDevices.dispatchEvent(new Event("devicechange"));
          return document.getElementById("echo-test").disabled;
        }""")

        assert not still_running
        await wait_for(lambda: of_type(received, "echo_test_end"), ENGINE_WAIT_S)
        await server.broadcast({"type": "echo_test", "phase": "unheard"})
        await server.notify("info", "sent after the question")
        await page.wait_for_function(
            "() => document.getElementById('notice').textContent.includes('sent after the question')", timeout=5000)
        assert await page.evaluate(QUESTION_GONE)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("button, heard", [("echo-headphones-yes", True), ("echo-headphones-no", False)],
                         ids=["yes", "no"])
def test_the_headphones_question_is_answered_with_the_current_devices_once_the_mic_is_given_back(tmp_path, button, heard):
    server = call_server(tmp_path)
    received = echo_messages_to(server)

    async def act(page):
        await watched(page)
        await asked_about_headphones(page, server, received)
        assert "headphones" in await page.text_content(setting("echo-test-status"))
        await page.wait_for_function(MICS_CLOSED, timeout=5000)
        await page.evaluate(NAMED_DEVICES, ["New mic", "New speaker"])

        await page.click(setting(button))

        await wait_for(lambda: of_type(received, "echo_test_headphones"), ENGINE_WAIT_S)
        assert of_type(received, "echo_test_headphones") == [
            {"type": "echo_test_headphones", "heard": heard, "input": "New mic", "output": "New speaker"}]
        assert await page.evaluate(QUESTION_GONE)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_headphones_question_for_a_test_this_window_is_not_running_is_not_shown(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await server.broadcast({"type": "echo_test", "phase": "unheard"})
        await server.broadcast({"type": "notice", "level": "info", "text": "after it"})
        await text_becomes(page, "#notice", "after it")

        assert await page.evaluate(QUESTION_GONE)

    asyncio.run(run_page(tmp_path, [], act, server))


async def a_call_is_asked_for(page, server):
    (window,) = server.sockets
    await server.request_call(window)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("ending, withdrawn", [
    pytest.param(the_settings_are_closed, 1, id="settings-closed"),
    pytest.param(lambda page, server, received: the_default_device_changes(page, server), 1, id="devices-change"),
    pytest.param(lambda page, server, received: a_call_is_asked_for(page, server), 1, id="call-starts"),
    pytest.param(the_connection_is_lost, 0, id="connection-lost"),
    pytest.param(lambda page, server, received: page.click(setting("echo-test")), 0, id="run-again"),
])
def test_the_headphones_question_goes_away_unanswered(tmp_path, ending, withdrawn):
    server = call_server(tmp_path)
    received = echo_messages_to(server)

    async def act(page):
        await asked_about_headphones(page, server, received)
        received.clear()

        await ending(page, server, received)

        await page.wait_for_function(QUESTION_GONE, timeout=5000)
        await everything_sent_is_handled(page, server)
        assert len(of_type(received, "echo_test_end")) == withdrawn
        assert not of_type(received, "echo_test_headphones")

    asyncio.run(run_page(tmp_path, [], act, server))


LONG_SPEECH = "one two three four five six seven eight nine ten"
STOPPER = ("stopper", "<button id='stop-speech' onclick='orb.stop()'>Stop speaking</button>")


async def page_is_speaking(page):
    await page.wait_for_function("() => window.orbPage.orb.state === 'speaking'", timeout=10000)


async def speech_under_way(page, server):
    await server.speak_text(LONG_SPEECH)
    await page_is_speaking(page)


def the_agent_gets_busy(server):
    server.session = {**server.session, "busy": True}


async def the_transcripts_stop(page, server):
    async with ClientSession() as s:
        await s.post(f"http://127.0.0.1:{server.port}/panel", params={"token": TOKEN},
                     json={"name": "transcript", "title": "Transcript"})
    await page.click("#builtin-transcript .tr-say", timeout=10000)
    await page_is_speaking(page)
    the_agent_gets_busy(server)
    await page.click("#builtin-transcript .tr-say.stop", timeout=5000)


async def a_panels_stop(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await frame_named(page, "/stopper/").click("#stop-speech", timeout=5000)


async def stop_explaining(page, server):
    await open_settings(page)
    await page.locator("#builtin-settings .rn-explain").first.click(timeout=5000)
    await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
    async with ClientSession() as s:
        await s.post(f"http://127.0.0.1:{server.port}/reply", params={"token": TOKEN},
                     json={"req": server.link.sent[-1][1], "text": LONG_SPEECH})
    await page_is_speaking(page)
    the_agent_gets_busy(server)
    await page.click("#builtin-settings .rn-explain.stop", timeout=5000)


async def escape_while_speaking(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await page.keyboard.press("Escape")


async def escape_while_paused(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await server.broadcast({"type": "speak_pause"})
    await page.wait_for_function(HELD, timeout=5000)
    await page.keyboard.press("Escape")


async def the_stop_button_over_a_paused_reply(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await server.broadcast({"type": "speak_pause"})
    await page.wait_for_function(HELD, timeout=5000)
    await page.click("#stop", timeout=5000)


async def the_mic_button_over_speech(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await page.click("#mic", timeout=5000)


async def space_over_speech(page, server):
    await speech_under_way(page, server)
    the_agent_gets_busy(server)
    await page.keyboard.down("Space")
    await page.keyboard.up("Space")


@pytest.mark.timeout(60)
@pytest.mark.parametrize("control, interrupts", [
    pytest.param(the_transcripts_stop, 0, id="transcript-stop"),
    pytest.param(a_panels_stop, 0, id="panel-stop"),
    pytest.param(stop_explaining, 0, id="stop-explaining"),
    pytest.param(escape_while_speaking, 0, id="escape-speaking"),
    pytest.param(escape_while_paused, 0, id="escape-paused"),
    pytest.param(the_stop_button_over_a_paused_reply, 1, id="stop-button"),
    pytest.param(the_mic_button_over_speech, 1, id="mic-button"),
    pytest.param(space_over_speech, 1, id="space"),
])
def test_during_a_call_a_control_that_only_ends_speech_never_interrupts_the_agent_and_stop_does(
        tmp_path, control, interrupts):
    server = call_server(tmp_path)
    server.link = InterruptibleLink()
    server.transcript.append({"req": "a", "request": "first", "reply": LONG_SPEECH, "status": "answered"})

    async def act(page):
        await start_call(page, server)
        server.call.mute(True)
        server.tts.seconds_per_word = 2.0

        await control(page, server)

        await wait_for(lambda: server.speaking.done(), ENGINE_WAIT_S)
        await everything_sent_is_handled(page, server)
        assert server.link.interrupts == interrupts
        assert server.call is not None

    asyncio.run(run_page(tmp_path, [STOPPER] if control is a_panels_stop else [], act, server))


@pytest.mark.timeout(60)
def test_a_call_setting_changed_elsewhere_while_this_windows_call_loads_leaves_its_mic_open(tmp_path, monkeypatch):
    server = call_server(tmp_path)
    sizes = frames_to(server)
    entered, release = call_load_held_back(monkeypatch)

    async def act(page):
        await watched(page)
        await page.click("#call", timeout=5000)
        await wait_for(entered.is_set, ENGINE_WAIT_S)

        await server.set_call_setting("idle_s", 45)
        await page.wait_for_function("() => window.orbPage.orb.call.idle_s === 45", timeout=5000)
        state = await page.evaluate("window.mics.at(-1).stream.getTracks()[0].readyState")
        release.set()

        assert state == "live"
        await call_is_on(page, server)
        sizes.clear()
        await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)
        assert set(sizes) == {480}

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_refusal_of_this_windows_own_call_closes_the_mic_it_opened_for_it(tmp_path, monkeypatch):
    server = call_server(tmp_path, wake={"vad": "missing"})
    entered, release = call_load_held_back(monkeypatch)

    async def act(page):
        await watched(page)
        await page.click("#call", timeout=5000)
        await wait_for(entered.is_set, ENGINE_WAIT_S)
        assert await page.evaluate("window.mics.at(-1).stream.getTracks()[0].readyState") == "live"

        release.set()

        await page.wait_for_function("() => document.getElementById('notice').textContent.includes('vad')", timeout=10000)
        await page.wait_for_function(MICS_CLOSED, timeout=5000)

    asyncio.run(run_page(tmp_path, [], act, server))


HOLD_MICS_BACK = """() => {
  const devices = navigator.mediaDevices, open = devices.getUserMedia;
  let letThrough;
  const gate = new Promise((resolve) => { letThrough = resolve; });
  window.letMicsOpen = () => { devices.getUserMedia = open; letThrough(); };
  devices.getUserMedia = async (constraints) => { const stream = await open(constraints); await gate; return stream; };
}"""
MICS_OPENED = "(count) => window.mics.length === count && window.mics.every((m) => m.stream)"
LIVE_MICS = "() => window.mics.map((m) => m.stream.getTracks().some((t) => t.readyState === 'live'))"


async def settings_closed_while_opening(page, server):
    await open_settings(page)
    await page.evaluate(HOLD_MICS_BACK)
    await page.click(setting("echo-test"))
    await page.wait_for_function(MICS_OPENED, arg=1, timeout=5000)
    await open_menu(page)
    await page.click("#settings-toggle")
    await page.wait_for_selector("#builtin-settings", state="hidden", timeout=5000)


async def server_lost_while_opening(page, server):
    await page.evaluate(HOLD_MICS_BACK)
    await page.click("#call", timeout=5000)
    await page.wait_for_function(MICS_OPENED, arg=1, timeout=5000)
    await the_socket_closes(page, server)


async def call_dropped_while_opening(page, server):
    await start_call(page, server)
    await page.evaluate(HOLD_MICS_BACK)
    await the_default_device_changes(page, server)
    await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
    await server.end_call(server.call)
    await gone(page, "call-indicator")


async def settle_after_letting_mics_open(page):
    await page.evaluate("window.letMicsOpen()")
    await outlast(page, 1.0)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("given_up", [settings_closed_while_opening, server_lost_while_opening, call_dropped_while_opening])
def test_a_mic_opening_that_is_given_up_with_the_wake_word_off_leaves_no_mic_open(tmp_path, given_up):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await given_up(page, server)

        await settle_after_letting_mics_open(page)

        await page.wait_for_function("() => window.mics.every((m) => m.stream)", timeout=5000)
        assert not any(await page.evaluate(LIVE_MICS))

    asyncio.run(run_page(tmp_path, [], act, server))


NO_RECONNECT = """() => {
  window.WebSocket = class { static OPEN = 1; constructor() { this.readyState = 0; } send() {} close() {} };
}"""


async def the_server_vanishes(page, server):
    await page.evaluate(NO_RECONNECT)


async def the_server_says_it_is_closing(page, server):
    await server.broadcast({"type": "closing"})


@pytest.mark.timeout(60)
@pytest.mark.parametrize("leaving", [the_server_vanishes, the_server_says_it_is_closing])
def test_the_server_going_away_for_good_closes_the_calls_mic(tmp_path, leaving):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await start_call(page, server)

        await leaving(page, server)
        for socket in set(server.sockets):
            await socket.close()

        await page.wait_for_function(MICS_CLOSED, timeout=5000)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_socket_lost_while_the_calls_mic_opens_sends_no_call_start(tmp_path):
    server = call_server(tmp_path, waker=waker_for())
    received = messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await wait_for(lambda: sizes, ENGINE_WAIT_S)
        await page.evaluate(HOLD_MICS_BACK)
        await page.click("#call", timeout=5000)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await the_socket_closes(page, server)

        await settle_after_letting_mics_open(page)

        assert not of_type(received, "call_start") and server.call is None

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_mic_that_cannot_be_opened_for_a_call_sends_no_call_start(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await page.evaluate("""() => {
          navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("gone", "NotFoundError"); };
        }""")

        await page.click("#call", timeout=5000)

        await page.wait_for_function("() => document.getElementById('notice').textContent.includes('microphone')",
                                     timeout=5000)
        await outlast(page, 0.5)
        assert not of_type(received, "call_start") and server.call is None

    asyncio.run(run_page(tmp_path, [], act, server))


HOLD_DEVICE_LIST_BACK = """() => {
  const devices = navigator.mediaDevices, list = devices.enumerateDevices.bind(devices);
  let letThrough;
  const gate = new Promise((resolve) => { letThrough = resolve; });
  window.letDevicesList = letThrough;
  devices.enumerateDevices = async () => { window.listing = true; await gate; return list(); };
}"""


async def mic_running(page):
    await page.wait_for_function("() => !!window.orbPage.ptt.node", timeout=5000)
    await page.evaluate("window.orbPage.ptt.ctx.resume()")


@pytest.mark.timeout(60)
def test_no_audio_leaves_the_page_before_the_call_has_been_asked_for(tmp_path):
    server = call_server(tmp_path)
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await page.evaluate(HOLD_DEVICE_LIST_BACK)
        await page.click("#call", timeout=5000)
        await page.wait_for_function("() => window.listing", timeout=5000)
        await mic_running(page)
        await outlast(page, 1.0)

        assert sizes == []

        await page.evaluate("window.letDevicesList()")
        await call_is_on(page, server)
        await wait_for(lambda: sizes, ENGINE_WAIT_S)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_window_refused_a_call_because_another_window_took_one_first_shows_that_call_and_gives_back_its_mic(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await page.evaluate(HOLD_DEVICE_LIST_BACK)
        await page.click("#call", timeout=5000)
        await page.wait_for_function("() => window.listing", timeout=5000)
        other = await page.context.browser.new_page()
        await other.goto(page.url)
        await other.wait_for_function(SNAPSHOT_APPLIED, timeout=10000)
        await start_call(other, server)
        theirs = server.call

        await page.evaluate("window.letDevicesList()")
        await page.wait_for_function(MICS_CLOSED, timeout=5000)

        assert await page.locator("#call-indicator").is_visible()
        assert server.call is theirs

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_no_audio_leaves_the_page_before_an_echo_reading_is_ready(tmp_path):
    server = call_server(tmp_path)
    received = echo_messages_to(server)
    sizes = frames_to(server)

    async def act(page):
        await open_settings(page)
        await page.click(setting("echo-test"))
        await wait_for(lambda: of_type(received, "echo_test"), ENGINE_WAIT_S)
        await mic_running(page)
        await outlast(page, 1.0)

        assert sizes == []

        await server.broadcast({"type": "echo_test", "phase": "uncancelled"})
        await wait_for(lambda: sizes, ENGINE_WAIT_S)

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
@pytest.mark.parametrize("wake_word", [False, True], ids=["wake-word-off", "wake-word-on"])
def test_a_call_that_ends_while_its_mic_reopens_hears_nothing_more_from_the_page(tmp_path, wake_word):
    server = call_server(tmp_path, waker=waker_for() if wake_word else None)
    received = messages_to(server)

    async def act(page):
        await watched(page)
        await start_call(page, server)
        opened = await page.evaluate("window.mics.length")
        await page.evaluate(HOLD_MICS_BACK)
        await the_default_device_changes(page, server)
        await page.wait_for_function(MICS_OPENED, arg=opened + 1, timeout=5000)
        await server.end_call(server.call)
        await gone(page, "call-indicator")

        await settle_after_letting_mics_open(page)

        assert device_names(received) == [UNNAMED] and not of_type(received, "call_end")

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_a_hold_released_before_the_audio_has_suspended_reports_no_position(tmp_path):
    server = call_server(tmp_path)
    received = messages_to(server)

    async def act(page):
        await start_call(page, server)

        await page.evaluate("() => { window.orbPage.player.hold(); window.orbPage.player.release(); }")
        await outlast(page, 1.0)

        assert not of_type(received, "speak_paused")

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(90)
@pytest.mark.parametrize("held", [False, True], ids=["speaking", "paused"])
def test_escape_in_a_popped_out_widget_during_a_call_ends_only_the_speech(tmp_path, held):
    configure(tmp_path)

    async def act():
        async with orb_with_widget(tmp_path) as (server, page):
            await page.click("#call", timeout=5000)
            await call_is_on(page, server)
            server.call.mute(True)
            frame = await pop_out(page)
            server.tts.seconds_per_word = 0.5
            await frame.click("#speak")
            await text_becomes(frame, "#state", "speaking")
            if held:
                await server.set_state("listening")
                await text_becomes(frame, "#state", "listening")
                await server.broadcast({"type": "speak_pause"})
                await page.wait_for_function(HELD, timeout=5000)
            asked[page].clear()

            await page.keyboard.press("Escape")

            stops = lambda: [m["type"] for m in asked[page] if m["type"] in ("stop", "stop_speech")]
            await wait_for(stops, ENGINE_WAIT_S)
            assert stops() == ["stop_speech"] and server.call is not None
            assert await is_open(page)

    asyncio.run(act())


@pytest.mark.timeout(60)
def test_the_wake_word_gets_the_newest_mic_after_an_opening_is_given_up(tmp_path):
    server = call_server(tmp_path, waker=waker_for())
    sizes = frames_to(server)

    async def act(page):
        await watched(page)
        await wait_for(lambda: sizes, ENGINE_WAIT_S)
        await page.evaluate(HOLD_MICS_BACK)
        await page.click("#call", timeout=5000)
        await page.wait_for_function(MICS_OPENED, arg=2, timeout=5000)
        await the_socket_closes(page, server)

        await settle_after_letting_mics_open(page)

        live = await page.evaluate(LIVE_MICS)
        assert live[-1] and sum(live) == 1
        sizes.clear()
        await wait_for(lambda: len(sizes) >= 5, ENGINE_WAIT_S)
        assert set(sizes) == {1280}

    asyncio.run(run_page(tmp_path, [], act, server))


@pytest.mark.timeout(60)
def test_push_to_talk_pressed_after_an_opening_is_given_up_records_from_the_newest_mic(tmp_path):
    server = call_server(tmp_path)

    async def act(page):
        await watched(page)
        await settings_closed_while_opening(page, server)
        await page.keyboard.down("Space")

        await settle_after_letting_mics_open(page)

        await wait_for(lambda: server.recording, ENGINE_WAIT_S)
        live = await page.evaluate(LIVE_MICS)
        assert live[-1] and sum(live) == 1
        await page.keyboard.up("Space")

    asyncio.run(run_page(tmp_path, [], act, server))

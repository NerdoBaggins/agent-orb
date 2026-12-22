import asyncio
import json

import pytest

from orb.state import config_root
from orb.test_panel_bridge import SNAPSHOT_APPLIED, run_page
from orb.test_server import wait_for, waker_for
from orb.test_server_call import configure, server_for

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
  OscillatorNode.prototype.start = function (...args) {
    const tones = JSON.parse(sessionStorage.getItem("tones") || "[]");
    sessionStorage.setItem("tones", JSON.stringify([...tones, this.frequency.value]));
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
TONES = "JSON.parse(sessionStorage.getItem('tones') || '[]')"
MICS_CLOSED = "() => window.mics.every((m) => m.stream.getTracks().every((t) => t.readyState === 'ended'))"
DEFAULT_LABELS = """async () => {
  const all = await navigator.mediaDevices.enumerateDevices();
  const label = (kind) => all.find((d) => d.kind === kind && d.deviceId === "default")?.label ?? "";
  return { input: label("audioinput"), output: label("audiooutput") };
}"""


def call_server(tmp_path, call=None, **kw):
    configure(tmp_path, call=call)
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


async def tones_of(page, *names):
    return await page.evaluate("(names) => names.flatMap((name) => callTones(name)).map(Math.fround)", list(names))


async def heard(page, *names):
    wanted = await tones_of(page, *names)
    await page.wait_for_function(f"(count) => {TONES}.length >= count", arg=len(wanted), timeout=5000)
    assert await page.evaluate(TONES) == wanted


async def drawn(page, state):
    await page.wait_for_function("(state) => window.drawn === state", arg=state, timeout=5000)


async def shown(page, element):
    await page.wait_for_selector(f"#{element}", state="visible", timeout=5000)


async def gone(page, element):
    await page.wait_for_selector(f"#{element}", state="hidden", timeout=5000)


async def call_is_on(page, server):
    await wait_for(lambda: server.call is not None, ENGINE_WAIT_S)
    await shown(page, "call-indicator")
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
@pytest.mark.parametrize("cause, sounds, reported", [
    pytest.param(the_mic_ends, ("start", "end"), ["mic"], id="mic-ends"),
    pytest.param(the_socket_closes, ("start", "end"), [], id="socket-closes"),
    pytest.param(the_window_reloads, ("start",), [], id="window-reloads"),
])
def test_losing_the_mic_the_socket_or_the_page_leaves_the_call_off_with_an_end_sound_if_the_page_is_there(
        tmp_path, cause, sounds, reported):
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
        assert [m["cause"] for m in received if m["type"] == "call_end"] == reported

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

import json

import numpy as np
import pytest

from orb import calling, engines
from orb.call import Pair, Record
from orb.calling import write_record
from orb.state import config_root
from orb.test_server import HOT, TOKEN, FakeCapture, client_for, make, next_message, run, wait_for, wake_frame, waker_for
from orb.waking import save_voiceprint

ENGINE_WAIT_S = 10.0


def chunk(speech=0.0) -> bytes:
    samples = np.zeros(480, dtype=np.float32)
    samples[1] = speech
    return samples.tobytes()


SILENCE, SPEECH = chunk(), chunk(speech=1.0)


class Clock:
    def __init__(self):
        self.now, self.reads = 1000.0, 0

    def __call__(self):
        self.reads += 1
        return self.now

    def advance(self, seconds):
        self.now += seconds

    async def checked(self, server):
        seen = self.reads
        await wait_for(lambda: self.reads >= seen + 3 or server.call is None)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(calling, "clock", clock, raising=False)
    monkeypatch.setattr(calling, "TICK_S", 0.01, raising=False)
    return clock


def configure(tmp_path, call=None, record_auth=False, pairs=(), **wake):
    home = tmp_path / "home"
    config_root(home).mkdir(parents=True, exist_ok=True)
    config = {"call": {"on": True, **(call or {})}, "wake": {"vad": "fake", "voiceprint": "fake", **wake}}
    (config_root(home) / "config.json").write_text(json.dumps(config), encoding="utf-8")
    write_record(home, Record(voice_auth=record_auth, echo_passed=pairs))


def enroll(tmp_path, engine="fake"):
    save_voiceprint(tmp_path / "home", engine, [1.0, 0.0, 0.0, 0.0])


def server_for(tmp_path, **kw):
    return make(tmp_path, **{"voice": True, "stt_text": "", **kw})


def message(kind, **fields):
    return lambda m: isinstance(m, dict) and m.get("type") == kind and all(m.get(k) == v for k, v in fields.items())


START_SOUND, END_SOUND = message("sound", name="start"), message("sound", name="end")
CALL_ON, CALL_OFF = message("call", on=True), message("call", on=False)


async def gather(ws, seen, *wanted):
    while not all(any(want(m) for m in seen) for want in wanted):
        seen.append(await next_message(ws))
    return seen


async def round_trip(server, ws):
    await ws.send_json({"type": "speed", "value": server.speed})
    return await gather(ws, [], message("speed"))


async def window(c):
    ws = await c.ws_connect("/ws", params={"token": TOKEN})
    return ws, await ws.receive_json()


async def ask_to_start(ws):
    await ws.send_json({"type": "call_start", "input": "Mic", "output": "Speakers"})


async def start_call(server, ws):
    await ask_to_start(ws)
    await gather(ws, [], CALL_ON, message("speak_end"))
    await ws.send_json({"type": "played"})
    await wait_for(lambda: server.state == "idle")


async def reply_playing(server, c, ws):
    server.tts.seconds_per_word = 2.0
    await ws.send_json({"type": "ask", "active": True, "text": "hi"})
    await wait_for(lambda: server.link.sent)
    await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": "One sentence only here."})
    await gather(ws, [], message("speak_end"))


async def mic_open_for(server, ws, clock, seconds):
    seen = []
    while seconds > 0:
        clock.advance(min(seconds, 2.0))
        seconds -= 2.0
        await ws.send_bytes(SILENCE)
        seen += await round_trip(server, ws)
        await clock.checked(server)
    return seen


def test_a_call_starts_with_its_sound_and_state_while_the_reply_being_played_carries_on(tmp_path):
    configure(tmp_path)
    off = {"enabled": True, "on": False, "muted": False, "talk_over": False, "idle_s": 300, "sounds": True,
           "voice_auth": False, "key": None}

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, snapshot = await window(c)
            assert snapshot["call"] == off
            await reply_playing(server, c, ws)
            await ask_to_start(ws)
            seen = await gather(ws, [], START_SOUND, CALL_ON)
            seen += await round_trip(server, ws)
            assert [m for m in seen if CALL_ON(m)] == [{"type": "call", **off, "on": True}]
            assert not any(message("speak_stop")(m) for m in seen)
            assert server.state == "speaking" and not server.speaking.done()
            assert server.snapshot()["call"] == {**off, "on": True}
    run(go())


def setting_off(tmp_path, monkeypatch):
    configure(tmp_path, call={"on": False})
    return server_for(tmp_path), "call mode"


def no_voiceprint(tmp_path, monkeypatch):
    configure(tmp_path, record_auth=True)
    return server_for(tmp_path), "voiceprint"


def wake_config_demands_voice_auth(tmp_path, monkeypatch):
    configure(tmp_path, voice_auth=True)
    return server_for(tmp_path), "voiceprint"


def damaged_record(tmp_path, monkeypatch):
    configure(tmp_path)
    path = config_root(tmp_path / "home") / "call.json"
    path.write_text("{nope", encoding="utf-8")
    return server_for(tmp_path), str(path)


def server_capture(tmp_path, monkeypatch):
    configure(tmp_path)
    return server_for(tmp_path, capture=FakeCapture()), "capture"


def detector_does_not_load(tmp_path, monkeypatch):
    configure(tmp_path, vad="missing")
    return server_for(tmp_path), "vad"


def voiceprint_engine_does_not_load(tmp_path, monkeypatch):
    configure(tmp_path, record_auth=True, voiceprint="missing")
    enroll(tmp_path, "missing")
    return server_for(tmp_path), "voiceprint"


def voiceprint_engine_stood_in_for(tmp_path, monkeypatch):
    monkeypatch.setitem(engines.DEFAULT, "voiceprint", "fake")
    configure(tmp_path, record_auth=True, voiceprint="missing")
    enroll(tmp_path, "missing")
    return server_for(tmp_path), "missing"


def speech_engines_off(tmp_path, monkeypatch):
    configure(tmp_path)
    return server_for(tmp_path, voice=False), "speech"


def speech_engines_loading(tmp_path, monkeypatch):
    configure(tmp_path)
    server = server_for(tmp_path, voice=False)
    server.loading = {"stt": "starting", "tts": "starting"}
    return server, "speech"


@pytest.mark.parametrize("arrange", [
    setting_off, no_voiceprint, wake_config_demands_voice_auth, damaged_record, server_capture, detector_does_not_load,
    voiceprint_engine_does_not_load, voiceprint_engine_stood_in_for, speech_engines_off, speech_engines_loading,
])
def test_a_call_that_cannot_run_is_refused_saying_why(tmp_path, monkeypatch, arrange):
    server, why = arrange(tmp_path, monkeypatch)

    async def go():
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            seen = await gather(ws, [], message("notice"), CALL_OFF)
            seen += await round_trip(server, ws)
            assert any(why.lower() in m["text"].lower() for m in seen if message("notice")(m))
            assert not any(START_SOUND(m) or CALL_ON(m) for m in seen)
            assert server.call is None
    run(go())


async def by_the_control(server, ws, clock):
    await ws.send_json({"type": "call_end", "cause": "control"})
    return []


async def by_the_page_losing_the_mic(server, ws, clock):
    await ws.send_json({"type": "call_end", "cause": "mic"})
    return []


async def by_frames_stopping(server, ws, clock):
    clock.advance(2.9)
    await clock.checked(server)
    assert server.call is not None
    clock.advance(0.2)
    return []


async def by_the_detector_dying(server, ws, clock):
    server.call.vad.process.close()
    await ws.send_bytes(SILENCE)
    return await gather(ws, [], lambda m: message("notice")(m) and "vad" in m["text"])


async def by_the_idle_timeout(server, ws, clock):
    seen = await mic_open_for(server, ws, clock, 9.0)
    assert server.call is not None
    return seen + await mic_open_for(server, ws, clock, 2.0)


@pytest.mark.parametrize("end", [
    by_the_control, by_the_page_losing_the_mic, by_frames_stopping, by_the_detector_dying, by_the_idle_timeout,
])
def test_every_way_a_call_ends_sounds_the_end_releases_its_detector_and_gives_back_push_to_talk(tmp_path, clock, end):
    configure(tmp_path, call={"idle_s": 10})

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            detector = server.call.vad
            seen = await end(server, ws, clock)
            await gather(ws, seen, END_SOUND, CALL_OFF)
            assert server.call is None
            await wait_for(lambda: not detector.process.alive, ENGINE_WAIT_S)
            await ws.send_json({"type": "ptt_start"})
            await gather(ws, [], message("state", state="listening"))
    run(go())


async def the_user_speaking(server, c, ws, clock):
    for _ in range(8):
        await ws.send_bytes(SPEECH)
    await round_trip(server, ws)


async def a_reply_playing(server, c, ws, clock):
    await reply_playing(server, c, ws)
    await mic_open_for(server, ws, clock, 20.0)
    assert server.call is not None
    await ws.send_json({"type": "played"})
    await wait_for(lambda: server.state == "idle")


async def a_request_the_agent_is_working_on(server, c, ws, clock):
    await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
    await wait_for(lambda: server.link.sent)
    await mic_open_for(server, ws, clock, 20.0)
    assert server.call is not None
    await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": "Done."})
    await wait_for(lambda: server.state == "idle")


async def a_turn_typed_in_the_terminal(server, c, ws, clock):
    server.session = {**server.session, "busy": True}
    await mic_open_for(server, ws, clock, 20.0)
    assert server.call is not None
    server.session = {**server.session, "busy": False}


@pytest.mark.parametrize("hold", [
    the_user_speaking, a_reply_playing, a_request_the_agent_is_working_on, a_turn_typed_in_the_terminal,
])
def test_the_idle_timeout_counts_afresh_after_the_user_speaks_or_the_orb_or_agent_is_busy(tmp_path, clock, hold):
    configure(tmp_path, call={"idle_s": 10})

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await mic_open_for(server, ws, clock, 8.0)
            await hold(server, c, ws, clock)
            await mic_open_for(server, ws, clock, 9.0)
            assert server.call is not None
            await mic_open_for(server, ws, clock, 2.0)
            await wait_for(lambda: server.call is None)
    run(go())


def test_frames_held_back_by_a_slow_message_on_the_calls_socket_do_not_end_it(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        during = []

        async def slow(place):
            clock.advance(10.0)
            await clock.checked(server)
            during.append(server.call is not None)

        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            server.set_label_place = slow
            await ws.send_json({"type": "label_place", "place": "top"})
            await wait_for(lambda: during)
            await clock.checked(server)
            assert during == [True] and server.call is not None
            clock.advance(3.1)
            await wait_for(lambda: server.call is None)
    run(go())


def test_a_call_ends_when_the_window_that_started_it_closes_and_not_when_another_does(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            owner, _ = await window(c)
            bystander, _ = await window(c)
            watcher, _ = await window(c)
            await start_call(server, owner)
            detector = server.call.vad
            await bystander.close()
            await wait_for(lambda: len(server.sockets) == 2)
            await round_trip(server, owner)
            assert server.call is not None
            await owner.close()
            await gather(watcher, [], CALL_ON, CALL_OFF)
            assert server.call is None
            await wait_for(lambda: not detector.process.alive, ENGINE_WAIT_S)
            _, snapshot = await window(c)
            assert snapshot["call"]["on"] is False
    run(go())


@pytest.mark.parametrize("passed, voice_auth, during_reply", [
    pytest.param(False, False, False, id="replies-only-and-open-to-the-room"),
    pytest.param(True, False, False, id="open-to-the-room"),
    pytest.param(False, True, False, id="replies-only"),
    pytest.param(True, True, False, id="neither"),
    pytest.param(False, False, True, id="during-a-reply"),
])
def test_the_start_of_a_call_shows_and_speaks_one_notice_of_what_applies_and_none_when_nothing_does(
        tmp_path, clock, passed, voice_auth, during_reply):
    configure(tmp_path, record_auth=voice_auth, pairs=(Pair("Mic", "Speakers"),) if passed else ())
    enroll(tmp_path)

    def says(text):
        return ("between replies" in text.lower(), "anyone" in text.lower())

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            if during_reply:
                await reply_playing(server, c, ws)
            await ask_to_start(ws)
            if passed and voice_auth:
                seen = await gather(ws, [], CALL_ON)
                await clock.checked(server)
                seen += await round_trip(server, ws)
                assert not any(message("notice")(m) or message("speak_start")(m) for m in seen)
                assert server.speaking is None and server.tts.rendered == []
                (on,) = [m for m in seen if CALL_ON(m)]
                assert (on["talk_over"], on["voice_auth"]) == (True, True)
                return
            seen = await gather(ws, [], message("notice"), CALL_ON)
            if during_reply:
                seen += await round_trip(server, ws)
                assert says(" ".join(server.tts.rendered)) == (False, False)
                await ws.send_json({"type": "played"})
            await gather(ws, seen, message("speak_end"))
            seen += await round_trip(server, ws)
            (notice,) = [m for m in seen if message("notice")(m)]
            (on,) = [m for m in seen if CALL_ON(m)]
            assert says(notice["text"]) == (not passed, not voice_auth)
            assert says(" ".join(server.tts.rendered)) == (not passed, not voice_auth)
            assert (on["talk_over"], on["voice_auth"]) == (passed, voice_auth)
    run(go())


@pytest.mark.parametrize("enabled", [True, False], ids=["call-mode-on", "call-mode-off"])
def test_start_a_call_after_the_wake_word_asks_that_window_for_a_call_only_with_call_mode_on(tmp_path, enabled):
    configure(tmp_path, call={"on": enabled})

    async def go():
        server = server_for(tmp_path, stt_text="Hey Jarvis, start a call.", waker=waker_for(silence_s=0.0))
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            for frame in (wake_frame(third=0.7), HOT, HOT, wake_frame(second=1.0), wake_frame()):
                await ws.send_bytes(frame)
            if not enabled:
                await wait_for(lambda: server.link.sent)
                assert server.link.sent[0][0] == "start a call."
                assert not any(message("call_requested")(m) for m in await round_trip(server, ws))
                return
            await gather(ws, [], message("call_requested"))
            assert not any(message("call_requested")(m) for m in await round_trip(server, other))
            await wait_for(lambda: server.state == "idle")
            await start_call(server, ws)
            assert server.call is not None and server.link.sent == []
    run(go())


def test_enrolling_a_voice_is_refused_during_a_call(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            refused = await c.post("/enroll", params={"token": TOKEN}, json={})
            assert refused.status >= 400 and "call" in (await refused.text()).lower()
            assert server.enrolling is None and server.call is not None
    run(go())

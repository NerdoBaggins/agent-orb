import asyncio
import gc
import itertools
import json
import logging
import math
import socket
import threading
import time

import numpy as np
import pytest
from aiohttp import ClientConnectorError, ClientSession, WSMsgType

from orb import agents, calling, engines
from orb import capture as capture_module
from orb import server as server_module
from orb.call import ONSET_WINDOWS, Pair, Record
from orb.calling import read_record, write_record
from orb.config import load_for
from orb.server import SilentRender
from orb.state import Ask, config_root
from orb.test_server import (HOT, TOKEN, FakeCapture, FakeStt, FakeTts, FakeWakeEngine, InterruptibleLink, client_for, finish,
                             make, next_message, run, wait_for, wake_frame, waker_for)
from orb.test_waking import write_voiceprints
from orb.waking import load_voiceprints, save_voiceprint

ENGINE_WAIT_S = 10.0
QUIET_LIMIT_S = 5.0
SPEEDS = itertools.cycle([round(0.8 + step / 100, 2) for step in range(60)])


def chunk(speech=0.0, mark=0.0, wake=0.0) -> bytes:
    samples = np.zeros(480, dtype=np.float32)
    samples[0], samples[1], samples[2] = wake, speech, mark
    return samples.tobytes()


def marks(clip) -> set[float]:
    return {round(float(value), 2) for value in clip[2::480]}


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
    config = {"call": {"on": True, **(call or {})},
              "wake": {"vad": "fake", "voiceprint": "fake", "silence_s": 0.3, **wake}}
    (config_root(home) / "config.json").write_text(json.dumps(config), encoding="utf-8")
    write_record(home, Record(voice_auth=record_auth, echo_passed=pairs))


def enroll(tmp_path, engine="fake"):
    save_voiceprint(tmp_path / "home", engine, "Mic", [1.0, 0.0, 0.0, 0.0])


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
    speed = next(SPEEDS)
    await ws.send_json({"type": "speed", "value": speed})
    return await gather(ws, [], message("speed", value=speed))


async def utter(server, ws, clock, mark=0.0):
    for _ in range(10):
        await ws.send_bytes(chunk(speech=1.0, mark=mark))
    seen = await round_trip(server, ws)
    clock.advance(0.5)
    await ws.send_bytes(SILENCE)
    return seen + await round_trip(server, ws)


async def window(c):
    ws = await c.ws_connect("/ws", params={"token": TOKEN})
    return ws, await ws.receive_json()


async def ask_to_start(ws, mic="Mic"):
    await ws.send_json({"type": "call_start", "input": mic, "output": "Speakers"})


async def start_call(server, ws, mic="Mic"):
    await ask_to_start(ws, mic)
    await gather(ws, [], CALL_ON, message("speak_end"))
    await ws.send_json({"type": "played"})
    await wait_for(lambda: server.state == "idle")


async def reply_playing(server, c, ws, text="One sentence only here."):
    server.tts.seconds_per_word = 2.0
    await ws.send_json({"type": "ask", "active": True, "text": "hi"})
    await wait_for(lambda: server.link.sent)
    await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": text})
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
    off = {"enabled": True, "on": False, "muted": False, "talk_over": False, "idle_s": 300,
           "voice_auth": False, "voiceprints": [], "key": None}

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


async def by_frames_stopping(server, ws, clock):
    clock.advance(19.9)
    await clock.checked(server)
    assert server.call is not None
    clock.advance(0.2)
    return []


async def by_the_detector_dying(server, ws, clock):
    server.call.vad.process.close()
    await ws.send_bytes(SILENCE)
    return await gather(ws, [], lambda m: message("notice")(m) and "vad" in m["text"])


async def by_the_idle_timeout(server, ws, clock):
    seen = await mic_open_for(server, ws, clock, 29.0)
    assert server.call is not None
    return seen + await mic_open_for(server, ws, clock, 2.0)


async def by_saying_end_call(server, ws, clock):
    server.stt.text = "End call."
    seen = await utter(server, ws, clock)
    await wait_for(lambda: server.call is None)
    assert server.link.sent == []
    return seen


@pytest.mark.parametrize("end", [
    by_the_control, by_frames_stopping, by_the_detector_dying, by_the_idle_timeout, by_saying_end_call,
])
def test_every_way_a_call_ends_sounds_the_end_releases_its_detector_and_gives_back_push_to_talk(tmp_path, clock, end):
    configure(tmp_path, call={"idle_s": 30})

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
            await wait_for(lambda: server.state == "idle")
            await ws.send_json({"type": "ptt_start"})
            await gather(ws, [], message("state", state="listening"))
    run(go())


async def the_user_speaking(server, c, ws, clock):
    for _ in range(ONSET_WINDOWS):
        await ws.send_bytes(SPEECH)
    await round_trip(server, ws)


async def a_reply_playing(server, c, ws, clock):
    await reply_playing(server, c, ws, "This reply is long enough that all twenty seconds fall well inside its audio.")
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
            clock.advance(20.0)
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
            clock.advance(20.1)
            await wait_for(lambda: server.call is None)
    run(go())


def test_a_call_outlasts_just_under_twenty_seconds_without_audio_and_ends_just_after(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)

            clock.advance(19.9)
            await clock.checked(server)
            assert server.call is not None
            clock.advance(0.2)

            await wait_for(lambda: server.call is None)
    run(go())


def test_audio_that_returns_after_more_than_a_second_is_logged_once_with_the_length_of_the_gap(tmp_path, clock, caplog):
    configure(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)

            for silent_for in (0.0, 0.9, 4.0, 0.0):
                clock.advance(silent_for)
                await ws.send_bytes(SILENCE)
                await round_trip(server, ws)

            assert [r.args for r in caplog.records if r.msg.startswith("call audio returned")] == [(4.0,)]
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


async def in_a_call(server, c):
    ws, _ = await window(c)
    await start_call(server, ws)
    await round_trip(server, ws)
    return ws


def states(seen):
    return [state for state, _ in itertools.groupby(m["state"] for m in seen if message("state")(m))]


def test_what_is_said_in_a_call_is_sent_as_a_prompt_with_the_second_before_it(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            assert server.state == "idle"
            just_over_a_second_before, just_under_a_second_before = chunk(mark=0.2), chunk(mark=0.3)
            for audio in [just_over_a_second_before, SILENCE, SILENCE, just_under_a_second_before, *[SILENCE] * 27]:
                await ws.send_bytes(audio)
            seen = await utter(server, ws, clock, mark=0.5)
            await gather(ws, seen, message("state", state="thinking"))
            await wait_for(lambda: server.link.sent)
            seen += await round_trip(server, ws)
            assert states(seen) == ["listening", "transcribing", "thinking"]
            assert server.link.sent[0][0] == "run the tests"
            assert {0.3, 0.5} <= marks(server.stt.clips[0]) and 0.2 not in marks(server.stt.clips[0])

            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": "All passed."})
            await gather(ws, [], message("speak_end"))
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "idle")
            server.stt.text = "now the linter"
            await utter(server, ws, clock, mark=0.7)
            await wait_for(lambda: len(server.link.sent) == 2)
            assert 0.7 in marks(server.stt.clips[1]) and not {0.3, 0.5} & marks(server.stt.clips[1])
    run(go())


def test_the_voice_check_is_given_the_whole_clip(tmp_path, clock):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            checked, embed = [], server.call.voiceprint.embed
            server.call.voiceprint.embed = lambda samples: checked.append(samples) or embed(samples)

            for _ in range(40):
                await ws.send_bytes(chunk(speech=1.0, mark=ENROLLED))
            await round_trip(server, ws)
            await quiet(server, ws, clock, 0.5)
            await wait_for(lambda: server.link.sent)

            (clip,), (given,) = server.stt.clips, checked
            assert clip.size > 40 * 480
            np.testing.assert_array_equal(given, clip)
    run(go())


def test_speech_while_the_orb_speaks_is_dropped_on_a_device_that_has_not_passed_the_echo_test(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="talking over")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await reply_playing(server, c, ws)
            seen = await utter(server, ws, clock, mark=0.4)
            assert not any(message("speak_stop")(m) or message("state", state="listening")(m) for m in seen)
            assert server.state == "speaking" and server.stt.received == []

            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "idle")
            server.stt.text = "after the reply"
            await utter(server, ws, clock, mark=0.6)
            await wait_for(lambda: len(server.link.sent) == 2)
            assert server.link.sent[1][0] == "after the reply"
            assert len(server.stt.received) == 1 and 0.4 not in marks(server.stt.clips[0])
    run(go())


@pytest.mark.parametrize("text, after_s, sent", [
    pytest.param("One sentence only here.", 0.5, False, id="the-replys-own-words-at-once"),
    pytest.param("One sentence only here.", 1.5, True, id="the-replys-words-after-a-second"),
    pytest.param("Um.", 0.5, False, id="no-words"),
    pytest.param("Yeah.", 0.5, True, id="an-acknowledgement"),
    pytest.param("Do the next one.", 0.5, True, id="other-speech"),
])
def test_the_end_of_a_reply_heard_late_is_not_a_prompt(tmp_path, clock, text, after_s, sent):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await reply_playing(server, c, ws)
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "idle")
            await round_trip(server, ws)
            clock.advance(after_s)
            server.stt.text = text
            await utter(server, ws, clock)
            await wait_for(lambda: len(server.stt.received) == 1)
            if not sent:
                await wait_for(lambda: server.state == "idle")
                clock.advance(2.0)
                server.stt.text = "carry on please"
                await utter(server, ws, clock)
            await wait_for(lambda: len(server.link.sent) == 2)
            assert server.link.sent[1][0] == (text if sent else "carry on please")
    run(go())


def test_audio_from_a_window_that_does_not_own_the_call_is_not_heard_and_does_not_keep_it_open(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            owner = await in_a_call(server, c)
            other, _ = await window(c)
            await utter(server, other, clock, mark=0.4)
            assert server.state == "idle" and server.stt.received == []

            await utter(server, owner, clock, mark=0.6)
            await wait_for(lambda: server.link.sent)
            assert len(server.stt.received) == 1 and 0.4 not in marks(server.stt.clips[0])

            clock.advance(calling.MIC_SILENCE_S - 0.1)
            await other.send_bytes(SILENCE)
            await round_trip(server, other)
            clock.advance(0.2)
            await wait_for(lambda: server.call is None)
    run(go())


def test_a_muted_call_hears_no_prompt_stays_on_and_hears_again_once_unmuted(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            for _ in range(10):
                await ws.send_bytes(chunk(speech=1.0, mark=0.3))
            await gather(ws, [], message("state", state="listening"))
            await ws.send_json({"type": "call_mute", "on": True})
            await gather(ws, [], message("call", on=True, muted=True))
            await wait_for(lambda: server.state == "idle")
            assert server.snapshot()["call"]["muted"] is True
            seen = await utter(server, ws, clock, mark=0.4)
            seen += await mic_open_for(server, ws, clock, 8.0)
            assert not any(message("state", state="listening")(m) for m in seen)
            assert server.call is not None and server.stt.received == []

            await ws.send_json({"type": "call_mute", "on": False})
            await gather(ws, [], message("call", on=True, muted=False))
            await utter(server, ws, clock, mark=0.6)
            await wait_for(lambda: server.link.sent)
            assert server.link.sent[0][0] == "run the tests"
            assert len(server.stt.received) == 1 and not {0.3, 0.4} & marks(server.stt.clips[0])
    run(go())


class RecordingWakeEngine(FakeWakeEngine):
    def __init__(self):
        super().__init__()
        self.frames = []

    def score(self, frame):
        self.frames.append(frame.copy())
        return super().score(frame)


def test_the_wake_word_hears_nothing_during_a_call_and_starts_afresh_after_it(tmp_path):
    configure(tmp_path)

    async def go():
        engine = RecordingWakeEngine()
        waker = waker_for()
        waker.wake = engine
        server = server_for(tmp_path, waker=waker)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_bytes(HOT)
            await round_trip(server, ws)
            await start_call(server, ws)
            heard = len(engine.frames)
            for _ in range(5):
                await ws.send_bytes(chunk(wake=1.0))
            await round_trip(server, ws)
            assert len(engine.frames) == heard and server.state == "idle"

            before = time.monotonic()
            await ws.send_json({"type": "call_end", "cause": "control"})
            await gather(ws, [], END_SOUND, CALL_OFF)
            await ws.send_bytes(HOT)
            await round_trip(server, ws)
            await wait_for(lambda: any(frame[0] >= 0.9 for frame in engine.frames[heard:]))
            since_the_call = engine.frames[heard:]
            live = next(at for at, frame in enumerate(since_the_call) if frame[0] >= 0.9)
            silence = since_the_call[:live]
            assert sum(frame.size for frame in silence) >= 32_000 and not any(frame.any() for frame in silence)
            assert server.waker.health.since >= before
            assert server.state == "idle"
            await ws.send_bytes(HOT)
            await gather(ws, [], message("state", state="wake_word"))
    run(go())


def test_what_is_said_while_the_agent_works_is_sent_when_its_turn_ends(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="also check the logs")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
            await wait_for(lambda: server.link.sent)
            await utter(server, ws, clock)
            await wait_for(lambda: server.queue and server.state == "thinking")
            assert len(server.link.sent) == 1
            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": "Done."})
            await wait_for(lambda: len(server.link.sent) == 2)
            assert server.link.sent[1][0] == "also check the logs"
    run(go())


def test_with_voice_authentication_on_only_the_enrolled_voice_prompts_and_any_voice_ends_the_call(tmp_path, clock, caplog):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)
    enrolled, stranger = 0.1, 0.6
    refused_words = "delete the release branch"
    caplog.set_level(logging.DEBUG)

    async def go():
        server = server_for(tmp_path, stt_text=refused_words)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            seen = await utter(server, ws, clock, mark=stranger)
            await wait_for(lambda: len(server.stt.received) == 1)
            await wait_for(lambda: server.state == "idle")
            seen += await round_trip(server, ws)

            server.stt.text = "run the tests"
            seen += await utter(server, ws, clock, mark=enrolled)
            await wait_for(lambda: server.link.sent)
            seen += await round_trip(server, ws)
            assert [text for text, _ in server.link.sent] == ["run the tests"]
            assert refused_words not in json.dumps([m for m in seen if isinstance(m, dict)])
            assert refused_words not in json.dumps(server.transcript)
            assert refused_words not in caplog.text

            server.stt.text = "End call."
            await utter(server, ws, clock, mark=stranger)
            await wait_for(lambda: server.call is None)
    run(go())


def test_a_reply_that_arrives_mid_sentence_is_spoken_only_once_the_sentence_has_ended(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "ask", "active": True, "text": "hi"})
            await wait_for(lambda: server.link.sent)
            for _ in range(10):
                await ws.send_bytes(SPEECH)
            await gather(ws, [], message("state", state="listening"))
            spoken = len(server.tts.rendered)
            await c.post("/reply", params={"token": TOKEN},
                         json={"req": server.link.sent[0][1], "text": "One sentence only here."})
            seen = await round_trip(server, ws)
            assert not any(message("speak_start")(m) for m in seen)
            assert server.state == "listening" and len(server.tts.rendered) == spoken

            clock.advance(0.5)
            await ws.send_bytes(SILENCE)
            await gather(ws, [], message("speak_end"))
            assert len(server.stt.received) == 1 and server.tts.rendered[spoken:] == ["One sentence only here."]
    run(go())


PASSED = (Pair("Mic", "Speakers"),)
PAUSE, RESUME, SPEAK_STOP = message("speak_pause"), message("speak_resume"), message("speak_stop")
ENROLLED, STRANGER = 0.1, 0.6


def passed_device(tmp_path, **kw):
    configure(tmp_path, pairs=PASSED, silence_s=1.0, **kw)


def any_of(seen, want):
    return any(want(m) for m in seen)


async def join(server, ws, mic="Mic"):
    await ask_to_start(ws, mic)
    seen = await gather(ws, [], CALL_ON)
    return seen + await round_trip(server, ws)


async def speak_up(server, ws, mark=0.0, windows=10):
    for _ in range(windows):
        await ws.send_bytes(chunk(speech=1.0, mark=mark))
    return await round_trip(server, ws)


async def talk_over(server, ws, mark=0.0, at_s=1.0):
    for _ in range(10):
        await ws.send_bytes(chunk(speech=1.0, mark=mark))
    seen = await gather(ws, [], PAUSE)
    await ws.send_json({"type": "speak_paused", "at_s": at_s})
    return seen + await round_trip(server, ws)


async def quiet(server, ws, clock, seconds):
    clock.advance(seconds)
    await ws.send_bytes(SILENCE)
    return await round_trip(server, ws)


async def quiet_until(server, ws, clock, seen, done, step=0.5):
    deadline, stands_still_at = time.monotonic() + ENGINE_WAIT_S, clock.now + QUIET_LIMIT_S
    while not done(seen):
        assert time.monotonic() < deadline, "quiet went by and the expected outcome never came"
        await asyncio.sleep(0.01)
        seen += await quiet(server, ws, clock, step if clock.now < stands_still_at else 0.0)
    return seen


async def say(server, ws, clock, mark=0.0):
    seen = await speak_up(server, ws, mark)
    return seen + await quiet(server, ws, clock, 1.2)


def test_speech_over_a_reply_pauses_it_after_150_ms_and_not_before_and_listens(tmp_path):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)

            early = await speak_up(server, ws, windows=4)
            assert not any_of(early, PAUSE) and server.state == "speaking"

            seen = await speak_up(server, ws, windows=1)
            await gather(ws, seen, PAUSE, message("state", state="listening"))
            seen += await round_trip(server, ws)
            assert not any_of(seen, SPEAK_STOP) and not server.speaking.done()
    run(go())


def test_talking_over_a_reply_and_sending_a_prompt_send_no_sound_while_a_calls_start_and_end_do(tmp_path, clock):
    passed_device(tmp_path)

    def sounds(seen):
        return [m["name"] for m in seen if message("sound")(m)]

    async def go():
        server = server_for(tmp_path, stt_text="use the staging branch")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            started = await gather(ws, [], CALL_ON, message("speak_end"))
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "idle")
            await reply_playing(server, c, ws)

            seen = await talk_over(server, ws)
            await quiet_until(server, ws, clock, seen, lambda s: len(server.link.sent) == 2)
            seen += await round_trip(server, ws)
            await ws.send_json({"type": "call_end", "cause": "control"})
            ended = await gather(ws, [], CALL_OFF)

            assert (sounds(started), sounds(seen), sounds(ended)) == (["start"], [], ["end"])
    run(go())


def resumed_reply(seen):
    return any_of(seen, RESUME)


async def probed_at_the_first_quiet(server, ws, clock):
    last_speech_at = clock.now
    seen = await quiet(server, ws, clock, 0.3)
    return await quiet_until(server, ws, clock, seen, resumed_reply, step=0.02), last_speech_at


async def probed_while_still_speaking(server, ws, clock):
    clock.advance(0.8)
    last_speech_at = clock.now
    await ws.send_bytes(SPEECH)
    await wait_for(lambda: server.stt.received)
    seen = await round_trip(server, ws)
    seen += await quiet(server, ws, clock, 0.1)
    assert not any_of(seen, RESUME)
    seen += await quiet(server, ws, clock, 0.2)
    return await quiet_until(server, ws, clock, seen, resumed_reply, step=0.02), last_speech_at


@pytest.mark.parametrize("probe", [probed_at_the_first_quiet, probed_while_still_speaking])
@pytest.mark.parametrize("heard", ["", "One sentence only here.", "Okay."], ids=["no-words", "echo", "acknowledgement"])
def test_noise_over_a_reply_lets_it_carry_on_within_a_second_and_is_no_prompt(tmp_path, clock, probe, heard):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text=heard)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws)

            resumed, last_speech_at = await probe(server, ws, clock)
            assert clock.now - last_speech_at < 0.8
            await gather(ws, resumed, message("state", state="speaking"))

            assert states(seen + resumed) == ["listening", "speaking"]
            assert not any_of(resumed, SPEAK_STOP) and not server.speaking.done()
            assert len(server.link.sent) == 1
    run(go())


@pytest.mark.parametrize("at_s, echo", [(1.0, False), (13.0, True)], ids=["not-yet-reached", "reached"])
def test_words_from_a_later_sentence_are_an_echo_only_once_playback_was_held_in_that_sentence(tmp_path, clock, at_s, echo):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="remain in the parser")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws, "The build passed on every machine. Two warnings remain in the parser.")
            seen = await talk_over(server, ws, at_s=at_s)

            await quiet_until(server, ws, clock, seen, lambda s: any_of(s, RESUME) or any_of(s, SPEAK_STOP))

            assert (any_of(seen, RESUME), any_of(seen, SPEAK_STOP)) == (echo, not echo)
            assert len(server.link.sent) == (1 if echo else 2)
    run(go())


def test_speech_that_goes_on_past_an_acknowledgement_is_judged_again_and_sent_whole(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="Okay.")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws, mark=0.2)
            clock.advance(0.8)
            await ws.send_bytes(SPEECH)
            await wait_for(lambda: server.stt.received)
            seen += await round_trip(server, ws)

            server.stt.text = "okay stop the build and run the tests"
            seen += await speak_up(server, ws, mark=0.4)
            seen += await quiet(server, ws, clock, 0.3)
            await quiet_until(server, ws, clock, seen, lambda s: len(server.link.sent) == 2)

            assert not any_of(seen, RESUME)
            assert server.link.sent[1][0] == "okay stop the build and run the tests"
            assert {0.2, 0.4} <= marks(server.stt.clips[-1])
    run(go())


class FailingStt(FakeStt):
    def __init__(self, *heard_first):
        super().__init__("")
        self.heard_first = list(heard_first)

    def transcribe(self, samples):
        super().transcribe(samples)
        if self.heard_first:
            return self.heard_first.pop(0)
        raise engines.EngineError("the transcription engine failed")


async def while_the_speech_is_still_open(server, ws, clock, seen):
    seen += await quiet(server, ws, clock, 0.3)
    await quiet_until(server, ws, clock, seen, resumed_reply, step=0.0)


async def once_the_speech_has_ended(server, ws, clock, seen):
    seen += await quiet(server, ws, clock, 0.3)
    await wait_for(lambda: server.stt.received and not server.stt_in_use.locked())
    seen += await round_trip(server, ws)
    assert not any_of(seen, RESUME)
    await quiet_until(server, ws, clock, seen, resumed_reply, step=0.3)


@pytest.mark.parametrize("heard_first, failing", [
    pytest.param((), while_the_speech_is_still_open, id="at-the-probe"),
    pytest.param(("use the staging branch",), once_the_speech_has_ended, id="at-the-clips-end"),
])
def test_a_reply_paused_for_speech_that_cannot_be_transcribed_carries_on_and_the_failure_is_shown(
        tmp_path, clock, heard_first, failing):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.stt = FailingStt(*heard_first)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws)

            await failing(server, ws, clock, seen)

            await gather(ws, seen, message("notice", level="error"))
            assert server.state == "speaking" and not server.speaking.done()
            assert len(server.link.sent) == 1
    run(go())


def test_other_speech_over_a_reply_becomes_the_next_prompt_drops_the_rest_and_interrupts_nothing(tmp_path, clock):
    passed_device(tmp_path)
    reply = "The build passed on every machine. Two warnings remain in the parser. I can fix them next."

    async def go():
        server = server_for(tmp_path, stt_text="use the staging branch")
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws, reply)
            seen = await talk_over(server, ws)
            seen += await quiet(server, ws, clock, 0.3)
            await wait_for(lambda: server.stt.received)
            seen += await round_trip(server, ws)
            assert not any_of(seen, RESUME) and not any_of(seen, SPEAK_STOP)

            await quiet_until(server, ws, clock, seen, lambda s: len(server.link.sent) == 2)
            await gather(ws, seen, SPEAK_STOP)

            assert server.link.sent[1][0] == "use the staging branch"
            assert server.link.interrupts == 0
            assert server.transcript[0]["reply"] == reply
    run(go())


def test_an_acknowledgement_judged_only_when_its_clip_ends_resumes_the_reply_and_sends_nothing(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="Okay.")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws)
            server.stt.transcribe, transcribing, release = held_back(server.stt.transcribe)

            seen += await quiet(server, ws, clock, 0.3)
            await wait_for(transcribing.is_set, ENGINE_WAIT_S)
            seen += await quiet(server, ws, clock, 1.0)
            await gather(ws, seen, message("state", state="transcribing"))
            release.set()
            while not (any_of(seen, RESUME) or any_of(seen, SPEAK_STOP)):
                seen.append(await next_message(ws))
            seen += await round_trip(server, ws)

            assert any_of(seen, RESUME) and not any_of(seen, SPEAK_STOP)
            assert len(server.stt.received) == 2 and len(server.link.sent) == 1
    run(go())


async def speaking_with_nothing_running(server, c, ws, clock):
    await reply_playing(server, c, ws)


async def speaking_with_the_session_busy(server, c, ws, clock):
    await reply_playing(server, c, ws)
    server.session = {**server.session, "busy": True}


async def speaking_with_a_request_pending(server, c, ws, clock):
    server.tts.seconds_per_word = 2.0
    await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
    await wait_for(lambda: server.link.sent)
    server.stt.text = "what did you say?"
    seen = await say(server, ws, clock)
    await gather(ws, seen, message("speak_end"))


async def silent_with_nothing_running(server, c, ws, clock):
    pass


async def silent_with_the_session_busy(server, c, ws, clock):
    server.session = {**server.session, "busy": True}


async def silent_with_a_request_pending(server, c, ws, clock):
    await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
    await wait_for(lambda: server.link.sent)


async def said_over_the_reply(server, ws, clock):
    server.stt.text = "Stop."
    seen = await talk_over(server, ws)
    return await quiet_until(server, ws, clock, seen, lambda s: any_of(s, SPEAK_STOP))


async def button_while_the_reply_is_paused(server, ws, clock):
    seen = await talk_over(server, ws)
    await ws.send_json({"type": "stop"})
    await gather(ws, seen, SPEAK_STOP)
    return seen + await quiet(server, ws, clock, 1.2)


async def said_in_the_quiet(server, ws, clock):
    heard = len(server.stt.received)
    server.stt.text = "Cancel."
    seen = await say(server, ws, clock)
    await wait_for(lambda: len(server.stt.received) > heard and server.state != "transcribing")
    return seen


@pytest.mark.parametrize("agent, stop, interrupts", [
    pytest.param(speaking_with_a_request_pending, said_over_the_reply, 1, id="said-over-speech-request-pending"),
    pytest.param(speaking_with_the_session_busy, said_over_the_reply, 1, id="said-over-speech-session-busy"),
    pytest.param(speaking_with_nothing_running, said_over_the_reply, 0, id="said-over-speech-nothing-running"),
    pytest.param(speaking_with_a_request_pending, button_while_the_reply_is_paused, 1, id="button-request-pending"),
    pytest.param(speaking_with_the_session_busy, button_while_the_reply_is_paused, 1, id="button-session-busy"),
    pytest.param(speaking_with_nothing_running, button_while_the_reply_is_paused, 0, id="button-nothing-running"),
    pytest.param(silent_with_a_request_pending, said_in_the_quiet, 1, id="said-in-quiet-request-pending"),
    pytest.param(silent_with_the_session_busy, said_in_the_quiet, 1, id="said-in-quiet-session-busy"),
    pytest.param(silent_with_nothing_running, said_in_the_quiet, 0, id="said-in-quiet-nothing-running"),
])
def test_stop_during_a_call_drops_paused_speech_and_interrupts_whatever_the_agent_is_doing(
        tmp_path, clock, agent, stop, interrupts):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await agent(server, c, ws, clock)
            sent = list(server.link.sent)

            await stop(server, ws, clock)
            await wait_for(lambda: server.link.interrupts == interrupts)
            await wait_for(lambda: server.speaking is None or server.speaking.done())
            await ws.send_json({"type": "stop"})
            await round_trip(server, ws)

            assert server.link.interrupts == interrupts
            assert server.link.sent == sent and server.call is not None
    run(go())


async def quiet_long_enough_for_a_probe(server, ws, clock):
    heard = len(server.stt.received)
    seen = await quiet(server, ws, clock, 0.35)
    await wait_for(lambda: len(server.stt.received) > heard and not server.stt_in_use.locked())
    await asyncio.sleep(0.05)
    return seen + await round_trip(server, ws)


def assert_only_paused(server, seen):
    assert not any_of(seen, RESUME) and not any_of(seen, SPEAK_STOP) and not server.speaking.done()
    assert server.call is not None and server.link.interrupts == 0


@pytest.mark.parametrize("first, whole", [
    pytest.param("Stop.", "stop using the old config", id="stop"),
    pytest.param("And cool", "and cool the build cache first", id="end-call-as-heard"),
])
def test_a_command_followed_by_more_words_is_sent_whole_without_interrupting_or_ending_the_call(
        tmp_path, clock, first, whole):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text=first)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await speaking_with_the_session_busy(server, c, ws, clock)
            seen = await talk_over(server, ws, mark=0.2)
            seen += await quiet_long_enough_for_a_probe(server, ws, clock)
            assert_only_paused(server, seen)

            server.stt.text = whole
            seen += await speak_up(server, ws, mark=0.4)
            await quiet_until(server, ws, clock, seen, lambda s: server.queue or server.call is None)

            assert server.call is not None and server.link.interrupts == 0
            assert [request.text for request in server.queue] == [whole]
            assert {0.2, 0.4} <= marks(server.stt.clips[-1])
    run(go())


@pytest.mark.parametrize("command, calls_on, interrupts", [("Stop.", True, 1), ("End call.", False, 0)],
                         ids=["stop", "end-call"])
def test_a_clip_that_is_only_a_command_keeps_the_reply_paused_until_it_ends_and_then_acts_from_any_voice(
        tmp_path, clock, command, calls_on, interrupts):
    passed_device(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text=command)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await join(server, ws)
            await speaking_with_the_session_busy(server, c, ws, clock)
            seen = await talk_over(server, ws, mark=STRANGER)
            seen += await quiet_long_enough_for_a_probe(server, ws, clock)
            assert_only_paused(server, seen)

            await quiet_until(server, ws, clock, seen,
                              lambda s: server.link.interrupts == interrupts and (server.call is not None) is calls_on)

            assert len(server.link.sent) == 1
    run(go())


@pytest.mark.parametrize("mark, accepted", [(STRANGER, False), (ENROLLED, True)], ids=["unenrolled", "enrolled"])
def test_with_voice_authentication_on_only_the_enrolled_voice_takes_the_floor_from_a_reply(
        tmp_path, clock, caplog, mark, accepted):
    passed_device(tmp_path, record_auth=True)
    enroll(tmp_path)
    words = "delete the release branch"
    caplog.set_level(logging.DEBUG)

    async def go():
        server = server_for(tmp_path, stt_text=words)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await join(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws, mark=mark)

            await quiet_until(server, ws, clock, seen,
                              lambda s: len(server.link.sent) == 2 if accepted else any_of(s, RESUME))
            seen += await round_trip(server, ws)

            if accepted:
                await gather(ws, seen, SPEAK_STOP)
                assert server.link.sent[1][0] == words
                return
            assert not any_of(seen, SPEAK_STOP) and not server.speaking.done()
            assert len(server.link.sent) == 1
            assert words not in json.dumps([m for m in seen if isinstance(m, dict)])
            assert words not in json.dumps(server.transcript) and words not in caplog.text
    run(go())


UNRECOGNIZED = message("notice", level="info", text="I didn't recognize that voice, so I carried on.")


def said_over_an_only_my_voice_reply(tmp_path, clock, words, mark, until, check, reply="One sentence only here.",
                                     at_s=1.0):
    passed_device(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text=words)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await join(server, ws)
            await reply_playing(server, c, ws, reply)
            server.session = {**server.session, "busy": True}
            seen = await talk_over(server, ws, mark=mark, at_s=at_s)

            await quiet_until(server, ws, clock, seen, lambda s: until(server, s))
            seen += await round_trip(server, ws)
            check(server, seen, [text for text, _ in server.link.sent])

    run(go())


@pytest.mark.parametrize("words", ["Please stop now.", "Cancel that."])
def test_an_unrecognized_voice_saying_stop_over_a_reply_ends_the_speech_and_nothing_else(tmp_path, clock, words):
    def nothing_but_the_speech_ended(server, seen, sent):
        assert len(sent) == 1 and server.link.interrupts == 0 and not server.queue
        assert server.call is not None and server.state != "speaking"
        assert not any_of(seen, RESUME) and not any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, words, STRANGER, lambda server, s: any_of(s, SPEAK_STOP) and server.speaking.done(),
        nothing_but_the_speech_ended)


def test_an_unrecognized_voice_saying_anything_else_over_a_reply_lets_it_carry_on_and_says_why(tmp_path, clock):
    def carried_on(server, seen, sent):
        assert len(sent) == 1 and not any_of(seen, SPEAK_STOP)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "delete the release branch", STRANGER,
        lambda server, s: any_of(s, RESUME) and any_of(s, UNRECOGNIZED), carried_on)


def test_an_echo_of_a_reply_that_says_stop_resumes_it_without_a_notice(tmp_path, clock):
    def carried_on_in_silence(server, seen, sent):
        assert len(sent) == 1 and not any_of(seen, SPEAK_STOP)
        assert any_of(seen, RESUME) and not any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "button to stop the", STRANGER, lambda server, s: any_of(s, RESUME) or any_of(s, SPEAK_STOP),
        carried_on_in_silence, reply="Press the button to stop the music.")


def test_a_refused_voices_stop_that_the_reply_itself_is_saying_does_not_stop_it(tmp_path, clock):
    def judged_as_a_refused_voice_and_carried_on(server, seen, sent):
        assert len(sent) == 1 and not any_of(seen, SPEAK_STOP)
        assert any_of(seen, RESUME) and any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "to stop", STRANGER, lambda server, s: any_of(s, RESUME) or any_of(s, SPEAK_STOP),
        judged_as_a_refused_voice_and_carried_on, reply="Press the button to stop the music.")


def test_a_refused_voices_stop_ends_a_reply_that_said_the_word_well_before_where_it_paused(tmp_path, clock):
    def ended(server, seen, sent):
        assert any_of(seen, SPEAK_STOP) and not any_of(seen, RESUME) and not any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "to stop", STRANGER, lambda server, s: any_of(s, RESUME) or any_of(s, SPEAK_STOP), ended,
        reply="Press the button to stop the music. Then wait a moment. It takes a while.", at_s=24.0)


def test_a_refused_voices_stop_that_a_long_first_sentence_said_pieces_ago_does_not_stop_it(tmp_path, clock):
    def carried_on(server, seen, sent):
        assert len(server.tts.rendered) > 2 and not any_of(seen, SPEAK_STOP)
        assert any_of(seen, RESUME) and any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "to stop", STRANGER, lambda server, s: any_of(s, RESUME) or any_of(s, SPEAK_STOP), carried_on,
        reply="Press the button to stop the music, wait for the light on the front to go out, lift the lid by its "
              "handle, take the disc out by its edges, and put it back in the sleeve it came in.", at_s=70.0)


@pytest.mark.parametrize("mark", [ENROLLED, STRANGER], ids=["the-enrolled-voice", "another-voice"])
def test_a_bare_stop_ends_a_reply_that_says_stop_whoever_says_it(tmp_path, clock, mark):
    def acted_on(server, seen):
        return any_of(seen, SPEAK_STOP) and server.speaking.done() and (server.link.interrupts or server.queue)

    def ended_and_interrupted(server, seen, sent):
        assert server.link.interrupts == 1 and not server.queue
        assert not any_of(seen, RESUME) and len(sent) == 1

    said_over_an_only_my_voice_reply(
        tmp_path, clock, "Stop.", mark, acted_on, ended_and_interrupted, reply="Press the button to stop the music.")


def fell_short(caplog):
    return [r.args for r in caplog.records if str(r.msg).startswith("speech over the reply fell short")]


async def played_to_its_end(server, ws):
    await ws.send_json({"type": "played"})
    await wait_for(lambda: server.speaking.done())


async def dropped_by_stop(server, ws):
    await ws.send_json({"type": "stop"})
    await wait_for(lambda: server.speaking.done())


async def heard_at(server, ws, *levels):
    for level in levels:
        await ws.send_bytes(at_level(-90 if level is None else level))
    await round_trip(server, ws)


@pytest.mark.parametrize("ending", [played_to_its_end, dropped_by_stop])
def test_a_reply_nobody_talked_over_logs_its_longest_short_run_of_speech_once(tmp_path, caplog, ending):
    passed_device(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            server.call.vad.speech = lambda heard: 1.0
            await reply_playing(server, c, ws)

            await heard_at(server, ws, -20, -20, None, -40, -30, -40, -40, None, -25, None)
            await ending(server, ws)

            ((length_ms, loudest),) = fell_short(caplog)
            assert length_ms == 120 and loudest == pytest.approx(-30, abs=0.1)

            await ws.send_json({"type": "ask", "active": True, "text": "hi"})
            await wait_for(lambda: len(server.link.sent) == 2)
            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": "Done."})
            await gather(ws, [], message("speak_end"))
            await ending(server, ws)

            assert len(fell_short(caplog)) == 1
    run(go())


def test_a_single_window_of_speech_over_a_reply_is_not_logged(tmp_path, caplog):
    passed_device(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            server.call.vad.speech = lambda heard: 1.0
            await reply_playing(server, c, ws)

            await heard_at(server, ws, -20, None)
            await played_to_its_end(server, ws)

            assert fell_short(caplog) == []
    run(go())


def test_a_reply_that_was_talked_over_logs_no_short_run_from_before_or_after(tmp_path, clock, caplog):
    passed_device(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path, stt_text="")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            short = [chunk(speech=1.0)] * (ONSET_WINDOWS - 1) + [SILENCE]
            for window_heard in short:
                await ws.send_bytes(window_heard)
            seen = await talk_over(server, ws)
            await quiet_until(server, ws, clock, seen, lambda s: any_of(s, RESUME))

            for window_heard in short:
                await ws.send_bytes(window_heard)
            await round_trip(server, ws)
            await played_to_its_end(server, ws)

            assert fell_short(caplog) == []
    run(go())


def test_an_accepted_voice_saying_stop_in_a_sentence_is_an_ordinary_prompt(tmp_path, clock):
    words = "please stop using the old config"

    def queued_as_said(server, seen, sent):
        assert [request.text for request in server.queue] == [words] and server.link.interrupts == 0
        assert not any_of(seen, UNRECOGNIZED)

    said_over_an_only_my_voice_reply(
        tmp_path, clock, words, ENROLLED, lambda server, s: server.queue and any_of(s, SPEAK_STOP), queued_as_said)


@pytest.mark.parametrize("said", ["delete the release branch", "please stop the deploy"])
def test_a_refusal_outside_a_reply_shows_no_notice_and_logs_the_length_and_word_count_only(
        tmp_path, clock, caplog, said):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)
    caplog.set_level(logging.DEBUG)

    def refusals():
        return [r for r in caplog.records if str(r.msg).startswith("voice refused")]

    async def go():
        server = server_for(tmp_path, stt_text=said)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            seen = await utter(server, ws, clock, mark=STRANGER)
            await wait_for(lambda: refusals() and server.state == "idle")
            seen += await round_trip(server, ws)

            (refusal,) = refusals()
            length_s, words = refusal.args
            assert length_s > 0 and words == 4
            assert not any_of(seen, UNRECOGNIZED) and not any_of(seen, SPEAK_STOP) and server.link.sent == []
            assert said not in caplog.text
    run(go())


@pytest.mark.parametrize("enrolled", [True, False], ids=["with-a-voiceprint", "with-none"])
def test_voice_authentication_turned_on_during_a_call_applies_from_the_next_clip_unless_no_voice_is_enrolled(
        tmp_path, clock, enrolled):
    passed_device(tmp_path)
    if enrolled:
        enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="delete the release branch")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await ws.send_json({"type": "call_setting", "name": "voice_auth", "value": True})
            turned = message("call", voice_auth=True) if enrolled else message("notice", level="error")
            await gather(ws, [], turned)
            assert server.snapshot()["call"]["voice_auth"] is enrolled

            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws, mark=STRANGER)
            await quiet_until(server, ws, clock, seen, lambda s: any_of(s, RESUME) or len(server.link.sent) == 2)

            assert len(server.link.sent) == (1 if enrolled else 2)
    run(go())


def test_changing_the_audio_devices_during_a_call_turns_talk_over_off_and_on(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_json({"type": "call_start", "input": "Mic", "output": "Headphones"})
            await gather(ws, [], CALL_ON, message("speak_end"))
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "idle")
            await reply_playing(server, c, ws)
            assert not any_of(await speak_up(server, ws), PAUSE)

            await ws.send_json({"type": "call_devices", "input": "Mic", "output": "Speakers"})
            await gather(ws, [], message("call", on=True, talk_over=True))
            seen = await talk_over(server, ws)
            await quiet_until(server, ws, clock, seen, lambda s: any_of(s, RESUME), step=0.3)

            await ws.send_json({"type": "call_devices", "input": "Mic", "output": "Headphones"})
            await gather(ws, [], message("call", on=True, talk_over=False))
            assert not any_of(await speak_up(server, ws), PAUSE)
            assert server.state == "speaking"
    run(go())


def test_time_a_reply_is_paused_does_not_count_towards_the_wait_for_its_playback(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws)
            for _ in range(10):
                clock.advance(2.0)
                await ws.send_bytes(SPEECH)
                seen += await round_trip(server, ws)
                await clock.checked(server)
            await quiet_until(server, ws, clock, seen, lambda s: any_of(s, RESUME), step=0.3)

            await mic_open_for(server, ws, clock, 10.0)
            assert server.state == "speaking" and not server.speaking.done()

            await mic_open_for(server, ws, clock, 8.0)
            await wait_for(lambda: server.speaking.done() and server.state == "idle")
    run(go())


def test_muting_while_a_reply_is_paused_lets_it_carry_on(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="use the staging branch")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await talk_over(server, ws)

            await ws.send_json({"type": "call_mute", "on": True})
            await gather(ws, [], RESUME, message("state", state="speaking"))
            seen = await say(server, ws, clock)

            assert not any_of(seen, PAUSE) and not server.speaking.done()
            assert server.stt.received == [] and len(server.link.sent) == 1
    run(go())


class SlowFirstStt(FakeStt):
    def __init__(self):
        super().__init__("run the tests instead")
        self.let_go = threading.Event()

    def transcribe(self, samples):
        text = super().transcribe(samples)
        if len(self.received) > 1:
            return text
        assert self.let_go.wait(ENGINE_WAIT_S)
        return ""


def test_a_probe_that_answers_after_its_clip_was_dropped_changes_nothing(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.stt = SlowFirstStt()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await talk_over(server, ws)
            await quiet(server, ws, clock, 0.3)
            await wait_for(lambda: server.stt.received)
            await ws.send_json({"type": "call_mute", "on": True})
            await gather(ws, [], RESUME)
            await ws.send_json({"type": "call_mute", "on": False})
            await talk_over(server, ws)

            server.stt.let_go.set()
            await wait_for(lambda: not server.stt_in_use.locked())
            seen = await round_trip(server, ws)

            assert not any_of(seen, RESUME) and server.state == "listening"
            await quiet_until(server, ws, clock, seen, lambda s: len(server.link.sent) == 2)
            assert server.link.sent[1][0] == "run the tests instead"
    run(go())


OFFER, CALL_REQUESTED = message("call_offer"), message("call_requested")
ENROLL_DONE = message("enroll", done=True)


def record_of(tmp_path):
    return read_record(tmp_path / "home")


def about_enrollment(m):
    return message("notice")(m) and "enroll" in m["text"].lower()


async def offered(server, ws):
    await ask_to_start(ws)
    seen = await gather(ws, [], OFFER)
    return seen + await round_trip(server, ws)


async def answer(ws, accept):
    await ws.send_json({"type": "call_offer", "accept": accept})


async def read_phrase(server, ws, mic="Mic"):
    await ws.send_json({"type": "ptt_start", "input": mic})
    await gather(ws, [], message("state", state="listening"))
    for _ in range(5):
        await ws.send_bytes(wake_frame(third=0.6))
    await ws.send_json({"type": "ptt_stop"})


async def nothing_is_saved_and_the_offer_comes_again(tmp_path, server, ws, seen, engine="fake"):
    assert not any_of(seen, CALL_REQUESTED) and not any_of(seen, CALL_ON) and server.call is None
    assert server.enrolling is None
    assert record_of(tmp_path).voice_auth is None
    assert load_voiceprints(tmp_path / "home", engine) == []
    await offered(server, ws)


def test_a_call_asked_for_with_voice_authentication_off_and_unanswered_offers_it_and_is_not_on(tmp_path):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            seen = await offered(server, ws)

            assert not any_of(seen, CALL_ON) and not any_of(seen, START_SOUND) and server.call is None
            assert not any_of(await round_trip(server, other), OFFER)

            await ws.close()
            await wait_for(lambda: len(server.sockets) == 1)
            assert server.call is None and record_of(tmp_path).voice_auth is None
            await offered(server, other)
    run(go())


def test_no_offer_is_made_when_the_wake_settings_already_require_voice_authentication(tmp_path):
    configure(tmp_path, record_auth=None, voice_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            seen = await gather(ws, [], CALL_ON)
            seen += await round_trip(server, ws)
            assert not any_of(seen, OFFER) and record_of(tmp_path).voice_auth is None
    run(go())


def test_accepting_with_a_voice_already_enrolled_saves_the_answer_and_asks_for_the_call_at_once(tmp_path):
    configure(tmp_path, record_auth=None, pairs=PASSED)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await offered(server, ws)

            await answer(ws, True)
            seen = await gather(ws, [], CALL_REQUESTED)

            assert server.enrolling is None and not any_of(seen, message("enroll"))
            assert record_of(tmp_path) == Record(voice_auth=True, echo_passed=PASSED)
            await join(server, ws)
            assert server.call.voice_auth
    run(go())


def test_declining_saves_the_answer_starts_the_call_and_the_offer_is_not_made_again(tmp_path):
    configure(tmp_path, record_auth=None, pairs=PASSED)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await offered(server, ws)

            await answer(ws, False)
            await gather(ws, [], CALL_REQUESTED)

            assert record_of(tmp_path) == Record(voice_auth=False, echo_passed=PASSED)
            await start_call(server, ws)
            assert not server.call.voice_auth

            await ws.send_json({"type": "call_end", "cause": "control"})
            await gather(ws, [], CALL_OFF)
            await ask_to_start(ws)
            seen = await gather(ws, [], CALL_ON)
            seen += await round_trip(server, ws)
            assert not any_of(seen, OFFER)
    run(go())


def test_accepting_with_no_voice_enrolled_enrolls_first_then_saves_the_answer_and_asks_for_the_call(tmp_path):
    configure(tmp_path, record_auth=None, pairs=PASSED)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await offered(server, ws)

            await answer(ws, True)
            seen = await gather(ws, [], message("enroll", index=0))
            for read in range(1, 5):
                await read_phrase(server, ws)
                await gather(ws, seen, message("enroll", index=read), message("state", state="idle"))
                seen += await round_trip(server, ws)
            assert not any_of(seen, CALL_REQUESTED) and server.call is None
            assert record_of(tmp_path).voice_auth is None

            await read_phrase(server, ws)
            await gather(ws, [], ENROLL_DONE, CALL_REQUESTED)

            assert [entry.mic for entry in load_voiceprints(tmp_path / "home", "fake")] == ["Mic"]
            assert record_of(tmp_path) == Record(voice_auth=True, echo_passed=PASSED)
            await join(server, ws)
            assert server.call.voice_auth
    run(go())


def user_engine(tmp_path, kind, name, script):
    home = tmp_path / "home" / ".config" / "voice-engines" / kind / name
    home.mkdir(parents=True)
    manifest = {"name": name, "version": "1", "kind": kind, "protocol": 2, "run": ["uv", "run", "--script", "engine.py"]}
    (home / "engine.json").write_text(json.dumps(manifest), encoding="utf-8")
    (home / "engine.py").write_text(script, encoding="utf-8")


def voiceprint_engine_that_fails_to_embed(tmp_path):
    user_engine(tmp_path, "voiceprint", "flaky", (
        "import json, os, sys\nfor line in sys.stdin:\n    op = json.loads(line)['op']\n"
        "    print(json.dumps({'ok': True, 'pid': os.getpid()} if op == 'load' else {'error': 'embed broke'}), flush=True)\n"))


async def the_engine_does_not_load(server, ws, other):
    await answer(ws, True)
    told = await gather(other, [], about_enrollment)
    return told + await gather(ws, [], about_enrollment) + await round_trip(server, ws)


async def the_engine_fails_part_way(server, ws, other):
    await answer(ws, True)
    await gather(ws, [], message("enroll", index=0))
    await read_phrase(server, ws)
    told = await gather(other, [], about_enrollment)
    return told + await gather(ws, [], about_enrollment) + await round_trip(server, ws)


async def the_window_closes_part_way(server, ws, other):
    await answer(ws, True)
    await gather(ws, [], message("enroll", index=0))
    await read_phrase(server, ws)
    await gather(ws, [], message("enroll", index=1), message("state", state="idle"))
    await ws.close()
    return await gather(other, [], about_enrollment)


@pytest.mark.parametrize("engine, enrollment", [
    pytest.param("missing", the_engine_does_not_load, id="engine-does-not-load"),
    pytest.param("flaky", the_engine_fails_part_way, id="engine-fails-part-way"),
    pytest.param("fake", the_window_closes_part_way, id="window-closes-part-way"),
])
def test_an_enrollment_that_fails_or_is_abandoned_starts_nothing_says_why_and_saves_nothing(
        tmp_path, monkeypatch, engine, enrollment):
    monkeypatch.setitem(engines.DEFAULT, "voiceprint", "fake")
    voiceprint_engine_that_fails_to_embed(tmp_path)
    configure(tmp_path, record_auth=None, voiceprint=engine)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await offered(server, ws)

            seen = await enrollment(server, ws, other)

            seen += await round_trip(server, other)
            await nothing_is_saved_and_the_offer_comes_again(tmp_path, server, other, seen, engine)
    run(go())


SHIPPED_CALL = {"on": True, "idle_s": 300}


@pytest.mark.parametrize("arrange, name, value, call_saved, voice_auth_saved, told", [
    pytest.param({}, "on", False, {"on": False}, False, None, id="call-mode-off"),
    pytest.param({}, "idle_s", 45, {"idle_s": 45}, False, None, id="idle-timeout"),
    pytest.param({"enrolled": True}, "voice_auth", True, {}, True, None, id="only-my-voice-on"),
    pytest.param({"record_auth": True}, "voice_auth", False, {}, False, None, id="only-my-voice-off"),
    pytest.param({}, "voice_auth", True, {}, False, "Calls", id="refused-with-no-voiceprint"),
    pytest.param({"voice_auth": True}, "voice_auth", False, {}, False, "wake.voice_auth", id="refused-as-set-elsewhere"),
    pytest.param({}, "idle_s", 0, {}, False, "idle_s", id="refused-idle-timeout-of-nothing"),
])
def test_a_call_setting_is_saved_where_it_belongs_or_refused_saying_why(
        tmp_path, arrange, name, value, call_saved, voice_auth_saved, told):
    arrange = dict(arrange)
    if arrange.pop("enrolled", False):
        enroll(tmp_path)
    configure(tmp_path, pairs=PASSED, **arrange)
    users_file = config_root(tmp_path / "home") / "config.json"
    before = users_file.read_text(encoding="utf-8")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_json({"type": "call_setting", "name": name, "value": value})
            seen = await gather(ws, [], message("notice", level="error") if told else message("call"))
            seen += await round_trip(server, ws)

            assert load_for(server.repo_root, tmp_path / "home")["call"] == {**SHIPPED_CALL, **call_saved}
            assert users_file.read_text(encoding="utf-8") == before
            assert record_of(tmp_path) == Record(voice_auth=voice_auth_saved, echo_passed=PASSED)
            if told:
                assert any(told in m["text"] for m in seen if message("notice")(m))
                return
            shown = server.snapshot()["call"]
            assert shown["enabled"] is call_saved.get("on", True)
            assert shown["idle_s"] == call_saved.get("idle_s", 300)
            assert shown["voice_auth"] is voice_auth_saved
    run(go())


def test_voice_authentication_required_by_the_wake_settings_shows_on_and_says_where_it_is_set(tmp_path):
    configure(tmp_path, voice_auth=True)

    async def go():
        server = server_for(tmp_path)
        shown = server.snapshot()["call"]
        assert shown["voice_auth"] is True and "wake.voice_auth" in shown.get("voice_auth_fixed_by", "")
    run(go())


def echo(phase):
    return message("echo_test", phase=phase)


async def ask_for_an_echo_test(ws, pair=Pair("Mic", "Speakers")):
    await ws.send_json({"type": "echo_test", "input": pair.input, "output": pair.output})


async def passage_heard_as(server, ws, phase, windows, share=None):
    seen = await gather(ws, [], echo(phase))
    await ws.send_json({"type": "echo_test_ready", "phase": phase})
    await gather(ws, seen, message("speak_end"))
    for _ in range(windows):
        await ws.send_bytes(SPEECH)
    heard = 0 if share is None else math.ceil(share * server.sentence_ends[-1] * 16000 / 480)
    for _ in range(max(heard - windows, 1)):
        await ws.send_bytes(SILENCE)
    seen += await round_trip(server, ws)
    await ws.send_json({"type": "played"})
    return seen


async def result_of(ws, seen):
    await gather(ws, seen, echo("done"))
    return next(m for m in seen if echo("done")(m))["result"]


async def echo_test_run(server, ws, uncancelled, cancelled, pair=Pair("Mic", "Speakers"), share=1.0):
    await ask_for_an_echo_test(ws, pair)
    seen = await passage_heard_as(server, ws, "uncancelled", uncancelled)
    if cancelled is not None:
        seen += await passage_heard_as(server, ws, "cancelled", cancelled, share)
    return await result_of(ws, seen), seen


OTHER_PAIR = Pair("Headset", "Headset")
MIC_PAIR = PASSED[0]


@pytest.mark.parametrize("recorded, uncancelled, cancelled, says, passed_after", [
    pytest.param((), ONSET_WINDOWS, ONSET_WINDOWS - 1, "passed", (MIC_PAIR,), id="passed"),
    pytest.param((MIC_PAIR,), 10, 0, "passed", (MIC_PAIR,), id="passed-again-is-recorded-once"),
    pytest.param((OTHER_PAIR,), 10, ONSET_WINDOWS, "echo", (OTHER_PAIR,), id="leaked"),
    pytest.param((OTHER_PAIR, MIC_PAIR), 10, 8, "echo", (OTHER_PAIR,), id="leaked-on-a-recorded-pair-removes-it"),
])
def test_the_echo_test_records_a_pair_only_when_the_orb_is_loud_without_cancellation_and_unheard_with_it(
        tmp_path, caplog, recorded, uncancelled, cancelled, says, passed_after):
    configure(tmp_path, pairs=recorded)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)

            with caplog.at_level("INFO", logger="orb"):
                result, seen = await echo_test_run(server, ws, uncancelled, cancelled)

            assert any(m.startswith(f"echo test with 'Mic' and 'Speakers': {result} (") for m in caplog.messages)

            assert result == "passed" if says == "passed" else says in result.lower() and "passed" not in result.lower()
            assert record_of(tmp_path).echo_passed == passed_after
            passage = server.tts.rendered
            assert passage and passage[:len(passage) // 2] == passage[len(passage) // 2:]
            await wait_for(lambda: server.state == "idle")
            assert server.link.sent == [] and server.stt.received == []
    run(go())


async def unheard(server, ws, pair=MIC_PAIR):
    await ask_for_an_echo_test(ws, pair)
    seen = await passage_heard_as(server, ws, "uncancelled", ONSET_WINDOWS - 1)
    return await gather(ws, seen, echo("unheard"))


async def say_heard_in_headphones(ws, heard, pair=MIC_PAIR):
    await ws.send_json({"type": "echo_test_headphones", "heard": heard, "input": pair.input, "output": pair.output})


@pytest.mark.parametrize("heard, current, says, passed_after", [
    pytest.param(True, MIC_PAIR, "passed", (OTHER_PAIR, MIC_PAIR), id="yes"),
    pytest.param(False, MIC_PAIR, "too quiet", (OTHER_PAIR,), id="no"),
    pytest.param(True, Pair("Built-in", "Built-in"), "changed", (OTHER_PAIR,), id="yes-after-the-devices-changed"),
])
def test_an_unheard_first_passage_is_asked_about_and_only_yes_on_the_tested_pair_passes_it(
        tmp_path, caplog, heard, current, says, passed_after):
    configure(tmp_path, pairs=(OTHER_PAIR,))

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            seen = await unheard(server, ws)
            assert not any_of(seen, echo("done")) and not any_of(seen, echo("cancelled"))

            with caplog.at_level("INFO", logger="orb"):
                await say_heard_in_headphones(ws, heard, current)
                result = await result_of(ws, [])

            assert says in result and record_of(tmp_path).echo_passed == passed_after
            line = f"echo test with {MIC_PAIR.input!r} and {MIC_PAIR.output!r}: {result} ("
            assert any(m.startswith(line) for m in caplog.messages)
    run(go())


def at_level(dbfs, windows=1) -> bytes:
    return np.full(480 * windows, 10 ** (dbfs / 20), dtype=np.float32).tobytes()


async def passage_filled_with(server, ws, phase, *audio):
    seen = await gather(ws, [], echo(phase))
    await ws.send_json({"type": "echo_test_ready", "phase": phase})
    await gather(ws, seen, message("speak_end"))
    for piece in audio:
        await ws.send_bytes(piece)
    seen += await round_trip(server, ws)
    await ws.send_json({"type": "played"})
    return seen


def windows_in_the_passage(server):
    return math.ceil(server.sentence_ends[-1] * 16000 / 480)


def test_a_call_feeds_the_detector_every_window_and_takes_one_below_the_floor_as_no_speech(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            fed = []
            server.call.vad.speech = lambda heard: fed.append(heard) or 1.0

            for _ in range(10):
                await ws.send_bytes(at_level(-90))
            await round_trip(server, ws)

            assert len(fed) == 10 and server.call.recording is None
            for _ in range(ONSET_WINDOWS):
                await ws.send_bytes(at_level(-50))
            await wait_for(lambda: server.call.recording is not None)
    run(go())


def test_a_first_passage_scored_only_below_the_floor_is_unheard_and_asked_about(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await wait_for(lambda: server.echo_test is not None, ENGINE_WAIT_S)
            server.echo_test.vad.speech = lambda heard: 1.0

            await passage_filled_with(server, ws, "uncancelled", at_level(-90, 10))

            await gather(ws, [], echo("unheard"))
    run(go())


def test_a_second_passage_scored_only_below_the_floor_passes_the_echo_test(tmp_path, caplog):
    configure(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await wait_for(lambda: server.echo_test is not None, ENGINE_WAIT_S)
            server.echo_test.vad.speech = lambda heard: 1.0

            seen = await passage_filled_with(server, ws, "uncancelled", at_level(-50, ONSET_WINDOWS))
            await gather(ws, seen, echo("cancelled"))
            await ws.send_json({"type": "echo_test_ready", "phase": "cancelled"})
            await gather(ws, seen, message("speak_end"))
            await ws.send_bytes(at_level(-90, windows_in_the_passage(server)))
            await round_trip(server, ws)
            await ws.send_json({"type": "played"})

            assert await result_of(ws, []) == "passed"
            assert "(loudest speech: uncancelled -50 dBFS, cancelled none)" in caplog.text
    run(go())


def test_the_echo_tests_log_gives_each_passages_loudest_window_that_counted_as_speech(tmp_path, caplog):
    configure(tmp_path)
    caplog.set_level(logging.INFO, logger="orb")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await wait_for(lambda: server.echo_test is not None, ENGINE_WAIT_S)
            server.echo_test.vad.speech = lambda heard: 0.0 if heard[0] > 0.05 else 1.0

            await passage_filled_with(server, ws, "uncancelled", at_level(-50), at_level(-60, ONSET_WINDOWS),
                                      at_level(-20))
            await passage_filled_with(server, ws, "cancelled", at_level(-60, ONSET_WINDOWS))
            await result_of(ws, [])

            assert "(loudest speech: uncancelled -50 dBFS, cancelled -60 dBFS)" in caplog.text
    run(go())


async def the_question_was_never_asked(server, c, ws, other):
    return ws


async def another_window_was_asked(server, c, ws, other):
    await unheard(server, ws)
    return other


async def the_settings_page_closed_on_it(server, c, ws, other):
    await unheard(server, ws)
    await ws.send_json({"type": "echo_test_end"})
    return ws


async def a_call_started_over_it(server, c, ws, other):
    await unheard(server, ws)
    await start_call(server, other)
    await gather(ws, [], echo("done"))
    return ws


async def an_enrollment_started_over_it(server, c, ws, other):
    await unheard(server, ws)
    await c.post("/enroll", params={"token": TOKEN}, json={})
    await gather(ws, [], echo("done"))
    return ws


async def the_test_was_run_again(server, c, ws, other):
    await unheard(server, ws)
    await ask_for_an_echo_test(ws)
    await gather(ws, [], echo("uncancelled"))
    return ws


async def the_test_was_run_in_another_window(server, c, ws, other):
    await unheard(server, ws)
    await ask_for_an_echo_test(other)
    await gather(ws, [], echo("done"))
    return ws


@pytest.mark.parametrize("arrange", [
    the_question_was_never_asked, another_window_was_asked, the_settings_page_closed_on_it, a_call_started_over_it,
    an_enrollment_started_over_it, the_test_was_run_again, the_test_was_run_in_another_window,
])
def test_a_yes_with_no_headphones_question_open_for_that_window_records_nothing(tmp_path, arrange):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            answering = await arrange(server, c, ws, other)

            await say_heard_in_headphones(answering, True)
            seen = await round_trip(server, answering)

            assert record_of(tmp_path).echo_passed == ()
            assert not any(echo("done")(m) and m["result"] == "passed" for m in seen)
    run(go())


def test_the_headphones_question_is_dropped_when_its_window_goes(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await unheard(server, ws)
            (asked,) = server.sockets

            await ws.close()
            await wait_for(lambda: not server.sockets)
            await server.call_message(asked, {"type": "echo_test_headphones", "heard": True,
                                              "input": MIC_PAIR.input, "output": MIC_PAIR.output})

            assert record_of(tmp_path).echo_passed == ()
    run(go())


async def during_a_call(server, c, ws):
    await start_call(server, ws)


async def while_enrolling(server, c, ws):
    await c.post("/enroll", params={"token": TOKEN}, json={})


async def with_nothing_in_the_way(server, c, ws):
    pass


async def under_server_capture(server, c, ws):
    server.capture = FakeCapture()


@pytest.mark.parametrize("arrange, pair, says", [
    pytest.param(under_server_capture, MIC_PAIR, "capture", id="under-server-capture"),
    pytest.param(during_a_call, MIC_PAIR, "call", id="during-a-call"),
    pytest.param(while_enrolling, MIC_PAIR, "enroll", id="while-enrolling"),
    pytest.param(with_nothing_in_the_way, Pair("", "Speakers"), "label", id="no-input-label"),
    pytest.param(with_nothing_in_the_way, Pair("Mic", ""), "label", id="no-output-label"),
])
def test_an_echo_test_that_cannot_prove_anything_is_refused_saying_why(tmp_path, arrange, pair, says):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await arrange(server, c, ws)
            rendered = list(server.tts.rendered)

            await ask_for_an_echo_test(ws, pair)
            seen = []
            result = await result_of(ws, seen)

            assert says in result.lower()
            assert not any_of(seen, echo("uncancelled")) and server.tts.rendered == rendered
            assert record_of(tmp_path).echo_passed == ()
    run(go())


async def the_settings_page_closes(server, ws, other):
    await ws.send_json({"type": "echo_test_end"})
    await gather(ws, [], message("speak_stop"))
    return ws


async def the_window_of_the_test_closes(server, ws, other):
    await ws.close()
    await gather(other, [], message("speak_stop"))
    return other


@pytest.mark.parametrize("leave", [the_settings_page_closes, the_window_of_the_test_closes],
                         ids=["settings-closed", "window-or-socket-lost"])
def test_an_echo_test_left_part_way_stops_and_saves_nothing_and_another_can_be_run(tmp_path, leave):
    configure(tmp_path, pairs=(OTHER_PAIR,))

    async def go():
        server = server_for(tmp_path)
        server.tts.seconds_per_word = 2.0
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await passage_heard_as(server, ws, "uncancelled", 10)
            await gather(ws, [], echo("cancelled"))
            await ws.send_json({"type": "echo_test_ready", "phase": "cancelled"})
            await gather(ws, [], message("speak_end"))

            ws = await leave(server, ws, other)

            await wait_for(lambda: server.state == "idle")
            await round_trip(server, ws)
            assert record_of(tmp_path).echo_passed == (OTHER_PAIR,)
            server.tts.seconds_per_word = 0.05
            result, _ = await echo_test_run(server, ws, 10, 0)
            assert result == "passed" and record_of(tmp_path).echo_passed == (OTHER_PAIR, MIC_PAIR)
    run(go())


class TtsFailingOnTheParser(FakeTts):
    def __init__(self):
        super().__init__()
        self.reached, self.fail = threading.Event(), threading.Event()
        self.error = SilentRender("the speech engine gave no audio")

    def render(self, text):
        if "parser" not in text:
            return super().render(text)
        self.reached.set()
        assert self.fail.wait(3 * ENGINE_WAIT_S)
        raise self.error


async def its_window_closes(server, ws):
    await ws.close()


async def the_devices_change_to_an_untested_pair(server, ws):
    await ws.send_json({"type": "call_devices", "input": "Mic", "output": "Headphones"})


async def the_voice_detector_fails(server, ws):
    server.call.vad.process.close()
    await ws.send_bytes(SILENCE)


async def the_orbs_voice_is_turned_off(server, ws):
    await ws.send_json({"type": "voice", "on": False})


async def the_speech_engine_fails(server, ws):
    server.tts.fail.set()


async def the_speech_engine_raises(server, ws):
    server.tts.error = engines.EngineError("the speech engine broke")
    server.tts.fail.set()


async def nothing_more(server, ws, other, clock):
    pass


async def the_clip_ends_with_the_failure_shown(server, ws, other, clock):
    await gather(other, [], lambda m: message("notice", level="error")(m) and "the speech engine broke" in m["text"])
    await quiet(server, ws, clock, 1.2)
    await wait_for(lambda: server.state == "idle")
    later = await round_trip(server, other)
    assert not any_of(later, RESUME) and not any_of(later, SPEAK_STOP)


@pytest.mark.parametrize("happens, outcome, afterwards", [
    pytest.param(its_window_closes, "speak_resume", nothing_more, id="window-closes"),
    pytest.param(the_devices_change_to_an_untested_pair, "speak_resume", nothing_more, id="untested-devices"),
    pytest.param(the_voice_detector_fails, "speak_resume", nothing_more, id="detector-fails"),
    pytest.param(the_orbs_voice_is_turned_off, "speak_stop", nothing_more, id="voice-off"),
    pytest.param(the_speech_engine_fails, "speak_stop", nothing_more, id="speech-engine-silent"),
    pytest.param(the_speech_engine_raises, "speak_stop", the_clip_ends_with_the_failure_shown, id="speech-engine-raises"),
])
def test_nothing_that_happens_while_a_reply_is_paused_leaves_it_paused(tmp_path, clock, happens, outcome, afterwards):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.tts = TtsFailingOnTheParser()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            await ws.send_json({"type": "ask", "active": True, "text": "hi"})
            await wait_for(lambda: server.link.sent)
            await c.post("/reply", params={"token": TOKEN},
                         json={"req": server.link.sent[-1][1], "text": "The build passed. Check the parser."})
            await wait_for(server.tts.reached.is_set)
            await talk_over(server, ws)
            await gather(other, [], PAUSE)

            await happens(server, ws)

            seen = await gather(other, [], message(outcome))
            assert not any_of(seen, RESUME if outcome == "speak_stop" else SPEAK_STOP)
            await afterwards(server, ws, other, clock)
            server.tts.fail.set()
    run(go())


class SlowFirstHearing(FakeStt):
    def __init__(self):
        super().__init__("run the tests instead")
        self.let_go = threading.Event()

    def transcribe(self, samples):
        text = super().transcribe(samples)
        if len(self.received) > 1:
            return text
        assert self.let_go.wait(ENGINE_WAIT_S)
        return ""


def test_a_second_clip_begun_while_the_first_is_still_being_judged_takes_over_the_pause(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.stt = SlowFirstHearing()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await talk_over(server, ws)
            seen = await quiet(server, ws, clock, 1.2)
            await wait_for(lambda: server.stt.received)
            seen += await speak_up(server, ws)

            server.stt.let_go.set()
            await wait_for(lambda: not server.hearing)
            seen += await round_trip(server, ws)

            assert not any_of(seen, RESUME) and not any_of(seen, PAUSE) and server.state == "listening"
            await quiet_until(server, ws, clock, seen, lambda s: len(server.link.sent) == 2)
            await gather(ws, seen, SPEAK_STOP)
            assert server.link.sent[1][0] == "run the tests instead"
    run(go())


def held_back(function):
    entered, release = threading.Event(), threading.Event()

    def held(*args):
        try:
            return function(*args)
        finally:
            entered.set()
            assert release.wait(ENGINE_WAIT_S)

    return held, entered, release


def call_load_held_back(monkeypatch):
    held, entered, release = held_back(calling.load)
    monkeypatch.setattr(calling, "load", held)
    return entered, release


def notices(seen):
    return " ".join(m["text"].lower() for m in seen if message("notice")(m))


async def enrolled_one_phrase(server, ws):
    await read_phrase(server, ws)
    await gather(ws, [], message("enroll", index=1))
    assert server.link.sent == []


@pytest.mark.parametrize("engine_loading", [False, True], ids=["enrollment-open", "enrollment-engine-loading"])
def test_no_call_starts_while_a_voice_is_being_enrolled_and_the_phrases_are_not_sent_to_the_agent(
        tmp_path, monkeypatch, engine_loading):
    configure(tmp_path)
    held, entered, release = held_back(server_module.Voiceprint)
    if engine_loading:
        monkeypatch.setattr(server_module, "Voiceprint", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            enrolling = asyncio.create_task(c.post("/enroll", params={"token": TOKEN}, json={}))
            await wait_for(entered.is_set if engine_loading else enrolling.done, ENGINE_WAIT_S)

            await ask_to_start(ws)
            seen = await round_trip(server, ws)
            release.set()
            assert (await enrolling).status == 200
            seen += await round_trip(server, ws)

            assert server.call is None and not any_of(seen, CALL_ON)
            assert "enroll" in notices(seen)
            await enrolled_one_phrase(server, ws)
    run(go())


def test_no_enrollment_opens_while_a_call_is_still_loading(tmp_path, monkeypatch):
    configure(tmp_path)
    entered, release = call_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            refused = await c.post("/enroll", params={"token": TOKEN}, json={})
            why = (await refused.text()).lower()
            release.set()
            await gather(ws, [], CALL_ON)

            assert refused.status >= 400 and "call" in why
            assert server.enrolling is None
    run(go())


@pytest.mark.parametrize("by_the_offer", [False, True], ids=["orb-voice-enroll", "first-call-offer"])
def test_closing_the_only_window_ends_only_an_enrollment_that_the_first_call_offer_started(tmp_path, by_the_offer):
    configure(tmp_path, record_auth=None if by_the_offer else False)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            if by_the_offer:
                await offered(server, ws)
                await answer(ws, True)
            else:
                await c.post("/enroll", params={"token": TOKEN}, json={})
            await gather(ws, [], message("enroll", index=0))

            await ws.close()
            await wait_for(lambda: not server.sockets)
            again, _ = await window(c)
            await round_trip(server, again)

            if by_the_offer:
                assert server.enrolling is None
                return
            assert server.enrolling is not None
            await enrolled_one_phrase(server, again)
    run(go())


ENROLL_LOADING, FIRST_PHRASE = message("enroll", loading=True), message("enroll", index=0)


def engine_load_held_back(monkeypatch):
    loaded = []
    load = server_module.Voiceprint

    def kept(*args):
        loaded.append(load(*args))
        return loaded[-1]

    held, entered, release = held_back(kept)
    monkeypatch.setattr(server_module, "Voiceprint", held)
    return loaded, entered, release


async def start_enrolling(server, c, ws, by_the_offer):
    if by_the_offer:
        await offered(server, ws)
        await answer(ws, True)
        return None
    return asyncio.create_task(c.post("/enroll", params={"token": TOKEN}, json={}))


async def cancel(ws):
    await ws.send_json({"type": "enroll_cancel"})


BOTH_WAYS_IN = pytest.mark.parametrize("by_the_offer", [False, True], ids=["orb-voice-enroll", "first-call-offer"])


@BOTH_WAYS_IN
def test_a_window_that_opens_during_an_enrollment_is_told_it_is_loading_and_then_which_phrase_to_read(
        tmp_path, monkeypatch, by_the_offer):
    configure(tmp_path, record_auth=None if by_the_offer else False)
    _, entered, release = engine_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer)
            await gather(ws, [], ENROLL_LOADING)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            _, during_the_load = await window(c)
            release.set()
            await gather(ws, [], FIRST_PHRASE)
            _, while_reading = await window(c)

            assert during_the_load["enrolling"] == {"loading": True}
            assert while_reading["enrolling"]["index"] == 0 and while_reading["enrolling"]["phrase"]
    run(go())


def test_the_talk_button_records_nothing_while_the_enrollment_is_still_loading(tmp_path, monkeypatch):
    configure(tmp_path)
    _, _, release = engine_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            enrolling = await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], ENROLL_LOADING)

            await ws.send_json({"type": "ptt_start"})
            await round_trip(server, ws)

            assert server.recording is None
            release.set()
            await enrolling
    run(go())


def test_a_recording_released_while_the_enrollment_is_still_loading_is_heard_as_usual(tmp_path, monkeypatch):
    configure(tmp_path)
    _, _, release = engine_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await a_push_to_talk_recording(server, ws)
            for _ in range(5):
                await ws.send_bytes(wake_frame(third=0.6))
            enrolling = await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], ENROLL_LOADING)

            await ws.send_json({"type": "ptt_stop"})

            await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
            assert server.link.sent[0][0] == "run the tests"
            release.set()
            await enrolling
    run(go())


@BOTH_WAYS_IN
def test_cancelling_an_enrollment_saves_nothing_says_so_and_starts_no_call(tmp_path, by_the_offer):
    unchanged = None if by_the_offer else False
    configure(tmp_path, record_auth=unchanged)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer)
            await gather(ws, [], FIRST_PHRASE)
            await enrolled_one_phrase(server, ws)

            await cancel(ws)
            seen = await gather(ws, [], ENROLL_DONE, about_enrollment)
            seen += await round_trip(server, ws)

            assert "cancelled" in notices(seen) and not any_of(seen, CALL_REQUESTED) and server.call is None
            assert server.enrolling is None and load_voiceprints(tmp_path / "home", "fake") == []
            assert record_of(tmp_path).voice_auth is unchanged
            if by_the_offer:
                await offered(server, ws)
    run(go())


@BOTH_WAYS_IN
def test_cancelling_while_the_engine_loads_closes_the_box_at_once_and_the_late_engine_is_closed(
        tmp_path, monkeypatch, by_the_offer):
    configure(tmp_path, record_auth=None if by_the_offer else False)
    loaded, entered, release = engine_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            enrolling = await start_enrolling(server, c, ws, by_the_offer)
            await gather(ws, [], ENROLL_LOADING)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await cancel(ws)
            seen = await gather(ws, [], ENROLL_DONE, about_enrollment)
            release.set()
            if enrolling:
                await enrolling
            await wait_for(lambda: not loaded[0].process.alive, ENGINE_WAIT_S)
            seen += await round_trip(server, ws)

            assert not any_of(seen, FIRST_PHRASE) and server.enrolling is None and server.enroll_engine is None
            assert server.tts.rendered == []
    run(go())


def test_a_clip_being_judged_when_cancel_is_pressed_is_neither_counted_nor_saved(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], FIRST_PHRASE)
            for read in range(1, 5):
                await read_phrase(server, ws)
                await gather(ws, [], message("enroll", index=read), message("state", state="idle"))
            engine = server.enroll_engine
            engine.embed, entered, release = held_back(engine.embed)
            await read_phrase(server, ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await cancel(ws)
            seen = await gather(ws, [], ENROLL_DONE, about_enrollment)
            release.set()
            await wait_for(lambda: not server.tasks, ENGINE_WAIT_S)
            seen += await round_trip(server, ws)

            assert "voiceprint enrolled" not in notices(seen)
            assert load_voiceprints(tmp_path / "home", "fake") == []
    run(go())


def test_cancel_pressed_once_the_voiceprint_is_being_saved_does_not_claim_nothing_was_saved(tmp_path, monkeypatch):
    configure(tmp_path)
    held, entered, release = held_back(server_module.waking.save_voiceprint)
    monkeypatch.setattr(server_module.waking, "save_voiceprint", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], FIRST_PHRASE)
            for read in range(1, 5):
                await read_phrase(server, ws)
                await gather(ws, [], message("enroll", index=read), message("state", state="idle"))
            await read_phrase(server, ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await cancel(ws)
            seen = await round_trip(server, ws)
            release.set()
            seen += await gather(ws, [], ENROLL_DONE, about_enrollment)

            assert "cancelled" not in notices(seen) and "voiceprint enrolled" in notices(seen)
    run(go())


async def all_but_the_last_phrase(server, c, ws, by_the_offer):
    await start_enrolling(server, c, ws, by_the_offer)
    await gather(ws, [], FIRST_PHRASE)
    for read in range(1, 5):
        await read_phrase(server, ws)
        await gather(ws, [], message("enroll", index=read), message("state", state="idle"))


def test_a_yes_from_a_window_that_closes_at_once_abandons_the_enrollment(tmp_path):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await offered(server, ws)

            await answer(ws, True)
            await ws.close()

            await gather(other, [], ENROLL_DONE, about_enrollment)
            assert server.enrolling is None
    run(go())


def test_an_enrollment_waits_for_a_prompt_being_held_to_be_released_before_it_asks_for_a_phrase(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], FIRST_PHRASE)
            await cancel(ws)
            await gather(ws, [], ENROLL_DONE, about_enrollment)
            await a_push_to_talk_recording(server, ws)
            for _ in range(5):
                await ws.send_bytes(wake_frame(third=0.6))
            enrolling = await start_enrolling(server, c, ws, by_the_offer=False)
            seen = await gather(ws, [], ENROLL_LOADING)
            seen += await round_trip(server, ws)

            assert not any_of(seen, FIRST_PHRASE)
            await ws.send_json({"type": "ptt_stop"})
            await gather(ws, [], FIRST_PHRASE)
            await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
            assert server.enrolling["embeddings"] == []
            await enrolling
    run(go())


def test_a_voiceprint_that_cannot_be_saved_ends_the_enrollment_and_says_why(tmp_path, monkeypatch):
    configure(tmp_path)

    def full_disk(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(server_module.waking, "save_voiceprint", full_disk)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await all_but_the_last_phrase(server, c, ws, by_the_offer=False)

            await read_phrase(server, ws)
            seen = await gather(ws, [], ENROLL_DONE, about_enrollment, message("state", state="idle"))

            assert "no space left" in notices(seen) and server.enrolling is None
            assert load_voiceprints(tmp_path / "home", "fake") == []
    run(go())


def test_a_second_enrollment_asked_for_while_the_voiceprint_is_being_saved_is_refused(tmp_path, monkeypatch):
    configure(tmp_path)
    held, entered, release = held_back(server_module.waking.save_voiceprint)
    monkeypatch.setattr(server_module.waking, "save_voiceprint", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await all_but_the_last_phrase(server, c, ws, by_the_offer=False)
            await read_phrase(server, ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            second = await c.post("/enroll", params={"token": TOKEN}, json={})
            release.set()

            assert second.status == 400
            await gather(ws, [], ENROLL_DONE)
    run(go())


def test_closing_the_offered_window_while_the_voiceprint_is_being_saved_does_not_claim_nothing_was_saved(
        tmp_path, monkeypatch):
    configure(tmp_path, record_auth=None)
    held, entered, release = held_back(server_module.waking.save_voiceprint)
    monkeypatch.setattr(server_module.waking, "save_voiceprint", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await all_but_the_last_phrase(server, c, ws, by_the_offer=True)
            await read_phrase(server, ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await ws.close()
            await wait_for(lambda: len(server.sockets) == 1)
            seen = await round_trip(server, other)
            release.set()
            seen += await gather(other, [], ENROLL_DONE, about_enrollment)

            assert "nothing was saved" not in notices(seen) and "voiceprint enrolled" in notices(seen)
    run(go())


@pytest.mark.parametrize("engine, status", [
    pytest.param("missing", 400, id="engine-does-not-load"),
    pytest.param("flaky", 200, id="engine-fails-part-way"),
])
def test_an_enrollment_that_fails_closes_the_box_and_says_why(tmp_path, engine, status):
    configure(tmp_path, voiceprint=engine)
    voiceprint_engine_that_fails_to_embed(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            r = await c.post("/enroll", params={"token": TOKEN}, json={})
            assert r.status == status
            if status == 200:
                await read_phrase(server, ws)

            seen = await gather(ws, [], ENROLL_DONE, about_enrollment)

            assert "enrollment" in notices(seen)
    run(go())


def test_closing_the_window_that_was_offered_closes_the_box_in_the_others(tmp_path):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=True)
            await gather(ws, [], FIRST_PHRASE)

            await ws.close()

            await gather(other, [], ENROLL_DONE)
    run(go())


@pytest.mark.parametrize("voice", [True, False], ids=["voice-on", "muted"])
def test_the_orb_says_how_to_enroll_once_at_the_start_and_only_with_its_voice_on(tmp_path, voice):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.voice = voice
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], FIRST_PHRASE)
            if voice:
                await wait_for(lambda: server.tts.rendered, ENGINE_WAIT_S)

            await enrolled_one_phrase(server, ws)

            assert server.tts.rendered == ([server_module.ENROLL_SPOKEN] if voice else [])
    run(go())


def test_holding_the_talk_button_while_the_orb_says_how_to_enroll_stops_it_and_records(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.tts.seconds_per_word = 2.0
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_enrolling(server, c, ws, by_the_offer=False)
            await gather(ws, [], message("speak_end"))

            await ws.send_json({"type": "ptt_start", "input": "Mic"})
            await gather(ws, [], message("speak_stop"), message("state", state="listening"))
            for _ in range(5):
                await ws.send_bytes(wake_frame(third=0.6))
            await ws.send_json({"type": "ptt_stop"})

            await gather(ws, [], message("enroll", index=1))
    run(go())


async def the_start_notice_waits(server, c, ws, clock):
    await reply_playing(server, c, ws)
    await join(server, ws)
    return "anyone"


async def a_side_answer_waits(server, c, ws, clock):
    await start_call(server, ws)
    await reply_playing(server, c, ws)
    server.session = {**server.session, "busy": True}
    await server.act_on_words("What did you say?")
    return None


async def by_stop(server, ws, clock):
    await ws.send_json({"type": "stop"})
    return await gather(ws, [], SPEAK_STOP)


async def by_talking_over(server, ws, clock):
    seen = await talk_over(server, ws)
    server.stt.text = "use the staging branch"
    await quiet_until(server, ws, clock, seen, lambda s: server.queue or len(server.link.sent) == 2)
    return await gather(ws, seen, SPEAK_STOP)


@pytest.mark.parametrize("interrupting", [by_stop, by_talking_over])
@pytest.mark.parametrize("waiting", [the_start_notice_waits, a_side_answer_waits])
def test_stop_or_talking_over_a_reply_also_drops_the_speech_waiting_behind_it(tmp_path, clock, waiting, interrupting):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            held_words = await waiting(server, c, ws, clock)
            rendered = len(server.tts.rendered)

            seen = await interrupting(server, ws, clock)
            await asyncio.sleep(0.1)
            seen += await round_trip(server, ws)

            stopped_at = next(at for at, m in enumerate(seen) if SPEAK_STOP(m))
            assert not any_of(seen[stopped_at:], message("speak_start"))
            assert server.speaking.done() and len(server.tts.rendered) == rendered
            assert held_words is None or held_words not in " ".join(server.tts.rendered).lower()
    run(go())


def capture_coming_back(tmp_path, monkeypatch) -> list:
    path = config_root(tmp_path / "home") / "config.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "capture": {"engine": "fake"}}),
                    encoding="utf-8")
    opened = []

    def open_capture(section, home):
        capture = FakeCapture()
        capture.frame(0.08)
        opened.append(capture)
        return capture

    monkeypatch.setattr(capture_module, "Capture", open_capture)
    monkeypatch.setattr(server_module, "RECAPTURE_FIRST_S", 0.01)
    monkeypatch.setattr(server_module, "RECAPTURE_MAX_S", 0.02)
    return opened


def test_server_capture_that_recovers_during_a_call_takes_the_microphone_only_once_the_call_has_ended(
        tmp_path, monkeypatch, clock):
    configure(tmp_path)
    opened = capture_coming_back(tmp_path, monkeypatch)

    async def go():
        engine = RecordingWakeEngine()
        waker = waker_for()
        waker.wake = engine
        server = server_for(tmp_path, waker=waker, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            heard = len(engine.frames)
            pump = asyncio.create_task(server.pump_capture())
            try:
                await wait_for(lambda: opened)
                for _ in range(10):
                    opened[-1].frame(0.08)
                    await asyncio.sleep(0.02)
                seen = await round_trip(server, ws)

                assert server.capture is None and not any_of(seen, message("capture"))
                assert len(engine.frames) == heard
                await utter(server, ws, clock)
                await wait_for(lambda: server.link.sent)

                await ws.send_json({"type": "call_end", "cause": "control"})
                await gather(ws, [], CALL_OFF)
                for _ in range(100):
                    if server.capture is not None:
                        break
                    opened[-1].frame(0.08)
                    await asyncio.sleep(0.02)
                assert server.capture in opened
            finally:
                pump.cancel()
    run(go())


async def another_window_has_the_offer(server, asking, other):
    await offered(server, other)
    return ("offer", "answer")


async def another_window_is_enrolling_from_the_offer(server, asking, other):
    await offered(server, other)
    await answer(other, True)
    await gather(other, [], message("enroll", index=0))
    await gather(asking, [], message("enroll", index=0))
    return ("enroll",)


async def this_window_is_enrolling_from_the_offer(server, asking, other):
    await offered(server, asking)
    await answer(asking, True)
    await gather(asking, [], message("enroll", index=0))
    return ("enroll",)


@pytest.mark.parametrize("unfinished", [
    another_window_has_the_offer, another_window_is_enrolling_from_the_offer, this_window_is_enrolling_from_the_offer,
])
def test_a_call_refused_while_the_first_call_offer_is_unfinished_says_what_to_finish(tmp_path, unfinished):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            words = await unfinished(server, ws, other)

            await ask_to_start(ws)
            seen = await round_trip(server, ws)

            assert server.call is None and not any_of(seen, CALL_ON)
            assert any(word in notices(seen) for word in words)
    run(go())


@pytest.mark.parametrize("turned_on", [True, False], ids=["turned-on", "turned-off"])
def test_answer_only_my_voice_changed_from_another_window_while_a_call_loads_applies_to_that_call(
        tmp_path, monkeypatch, turned_on):
    configure(tmp_path, record_auth=not turned_on)
    enroll(tmp_path)
    entered, release = call_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ask_to_start(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await other.send_json({"type": "call_setting", "name": "voice_auth", "value": turned_on})
            await gather(other, [], message("call"))
            release.set()
            await gather(ws, [], CALL_ON)
            await round_trip(server, ws)

            assert server.call.voice_auth is turned_on and server.snapshot()["call"]["voice_auth"] is turned_on
    run(go())


def test_stop_pressed_while_a_finished_clips_voice_is_being_checked_stops_its_prompt_as_the_mic_keeps_sending(
        tmp_path, clock):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="delete the release branch")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            held, entered, release = held_back(server.call.voiceprint.embed)
            server.call.voiceprint.embed = held
            await utter(server, ws, clock, mark=ENROLLED)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            for _ in range(5):
                await ws.send_bytes(SILENCE)
            await ws.send_json({"type": "stop"})
            try:
                await wait_for(lambda: server.state == "idle")
            finally:
                release.set()
            await wait_for(lambda: not server.call.clips_being_judged)
            await round_trip(server, ws)

            assert server.link.sent == [] and server.queue == []
    run(go())


@pytest.mark.parametrize("share, passes", [(0.0, False), (0.5, False), (0.7, False), (0.85, True)],
                         ids=["none", "half", "under-eight-tenths", "over-eight-tenths"])
def test_the_echo_test_passes_only_when_the_mic_was_heard_for_eight_tenths_of_the_second_reading(
        tmp_path, share, passes):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)

            result, _ = await echo_test_run(server, ws, 10, 0, share=share)

            assert (result == "passed") is passes
            assert record_of(tmp_path).echo_passed == ((MIC_PAIR,) if passes else ())
    run(go())


@pytest.mark.parametrize("held_at", ["transcription", "voice-check"])
def test_hanging_up_while_the_last_sentence_is_being_judged_sends_nothing_and_says_it_was_not_sent(
        tmp_path, clock, held_at):
    configure(tmp_path, record_auth=held_at == "voice-check")
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            target, method = (server.stt, "transcribe") if held_at == "transcription" else (server.call.voiceprint, "embed")
            held, entered, release = held_back(getattr(target, method))
            setattr(target, method, held)
            await utter(server, ws, clock, mark=ENROLLED)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await ws.send_json({"type": "call_end", "cause": "control"})
            seen = await gather(ws, [], CALL_OFF)
            release.set()
            await wait_for(lambda: not server.hearing)
            seen += await round_trip(server, ws)

            assert server.link.sent == []
            assert "not sent" in notices(seen)
    run(go())


def test_each_sentence_waiting_for_its_voice_check_when_the_call_ends_is_said_to_be_not_sent(tmp_path, clock):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            held, entered, release = held_back(server.call.voiceprint.embed)
            server.call.voiceprint.embed = held
            check, asked = server.call.check_voice, []

            async def counted(samples):
                asked.append(samples)
                return await check(samples)

            server.call.check_voice = counted
            await utter(server, ws, clock, mark=ENROLLED)
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            await utter(server, ws, clock, mark=ENROLLED)
            await wait_for(lambda: len(asked) == 2, ENGINE_WAIT_S)

            await ws.send_json({"type": "call_end", "cause": "control"})
            seen = await gather(ws, [], CALL_OFF)
            release.set()
            await wait_for(lambda: not server.hearing)
            seen += await round_trip(server, ws)

            assert server.link.sent == []
            assert notices(seen).count("not sent") == 2
    run(go())


async def connected(session, server):
    deadline = time.monotonic() + ENGINE_WAIT_S
    while True:
        try:
            return await session.ws_connect(f"http://127.0.0.1:{server.port}/ws", params={"token": TOKEN})
        except ClientConnectorError:
            assert time.monotonic() < deadline, "the server never listened"
            await asyncio.sleep(0.02)


async def read_until_closed(ws):
    return [json.loads(received.data) async for received in ws if received.type == WSMsgType.TEXT]


async def a_call_is_loading(server, ws, monkeypatch):
    loaded = []
    load = calling.load

    def keeping(*args):
        loaded.append(load(*args))
        return loaded[-1]

    held, entered, release = held_back(keeping)
    monkeypatch.setattr(calling, "load", held)
    await ask_to_start(ws)
    await wait_for(entered.is_set, ENGINE_WAIT_S)
    return loaded[0].vad, release


async def a_call_is_on(server, ws, monkeypatch):
    await start_call(server, ws)
    return server.call.vad, None


async def an_echo_test_is_running(server, ws, monkeypatch):
    await ask_for_an_echo_test(ws)
    await gather(ws, [], echo("uncancelled"))
    return server.echo_test.vad, None


async def an_echo_test_is_loading(server, ws, monkeypatch):
    loaded = []
    load = calling.load_echo_test

    def keeping(*args):
        loaded.append(load(*args))
        return loaded[-1]

    held, entered, release = held_back(keeping)
    monkeypatch.setattr(calling, "load_echo_test", held)
    await ask_for_an_echo_test(ws)
    await wait_for(entered.is_set, ENGINE_WAIT_S)
    return loaded[0].vad, release


@pytest.mark.parametrize("running", [a_call_is_on, a_call_is_loading, an_echo_test_is_running, an_echo_test_is_loading])
def test_the_servers_exit_closes_the_detector_of_a_call_or_of_an_echo_test(tmp_path, monkeypatch, running):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.tts.voices = lambda: None
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            server.port = free.getsockname()[1]
        serving = asyncio.create_task(server.run())
        async with ClientSession() as session:
            ws = await connected(session, server)
            await ws.receive_json()
            detector, release = await running(server, ws, monkeypatch)
            reading = asyncio.create_task(read_until_closed(ws))

            await session.post(f"http://127.0.0.1:{server.port}/stop", params={"token": TOKEN})
            if release is not None:
                asyncio.get_running_loop().call_later(2.0, release.set)
            await asyncio.wait_for(serving, ENGINE_WAIT_S)
            alive = detector.process.alive
            seen = await asyncio.wait_for(reading, ENGINE_WAIT_S)
            assert not alive
            if running is a_call_is_loading:
                assert not any_of(seen, CALL_ON) and "closing" in notices(seen)
    run(go())


def test_an_echo_test_asked_for_from_another_window_while_a_call_loads_is_refused(tmp_path, monkeypatch):
    configure(tmp_path)
    entered, release = call_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ask_to_start(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await ask_for_an_echo_test(other)
            seen = await gather(other, [], message("echo_test"))
            release.set()

            (first,) = [m for m in seen if message("echo_test")(m)]
            assert first["phase"] == "done" and "call" in first["result"].lower()
            await gather(ws, [], CALL_ON)
    run(go())


def a_voiceprint_that_fails_and_is_stood_in_for(tmp_path, monkeypatch):
    monkeypatch.setitem(engines.DEFAULT, "voiceprint", "fake")
    voiceprint_engine_that_fails_to_embed(tmp_path)
    return "flaky", lambda call: None


def a_default_voiceprint_that_fails(tmp_path, monkeypatch):
    monkeypatch.setitem(engines.DEFAULT, "voiceprint", "flaky")
    voiceprint_engine_that_fails_to_embed(tmp_path)
    return "flaky", lambda call: None


def a_voiceprint_that_restarts(tmp_path, monkeypatch):
    return "fake", lambda call: call.voiceprint.process.close()


@pytest.mark.parametrize("arrange", [
    a_voiceprint_that_fails_and_is_stood_in_for, a_default_voiceprint_that_fails, a_voiceprint_that_restarts,
])
def test_a_voiceprint_engine_that_fails_or_restarts_during_a_call_ends_it_and_sends_nothing(
        tmp_path, monkeypatch, clock, arrange):
    engine, break_it = arrange(tmp_path, monkeypatch)
    configure(tmp_path, record_auth=True, voiceprint=engine)
    enroll(tmp_path, engine)

    async def go():
        server = server_for(tmp_path, stt_text="delete the release branch")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            break_it(server.call)

            seen = await utter(server, ws, clock, mark=ENROLLED)
            await gather(ws, seen, CALL_OFF, message("notice", level="error"))
            await wait_for(lambda: not server.hearing, ENGINE_WAIT_S)

            assert server.call is None and server.link.sent == [] and server.transcript == []
    run(go())


class TtsHeldInTheSecondReading(FakeTts):
    def __init__(self):
        super().__init__()
        self.hold, self.release, self.error = False, threading.Event(), None

    def render(self, text):
        if self.hold and "harbour" in text:
            assert self.release.wait(3 * ENGINE_WAIT_S)
            if self.error is not None:
                raise self.error
        return super().render(text)


def breakable_detector(tmp_path, monkeypatch):
    monkeypatch.setitem(engines.DEFAULT, "vad", "breakable")
    user_engine(tmp_path, "vad", "breakable", (
        "import base64, json, os, struct, sys\nfor line in sys.stdin:\n    req = json.loads(line)\n"
        "    if req['op'] == 'load':\n        out = {'ok': True, 'pid': os.getpid()}\n    else:\n"
        "        _, speech, mark = struct.unpack('<3f', base64.b64decode(req['pcm'])[:12])\n"
        "        out = {'error': 'detect broke'} if mark > 0.85 else {'score': float(speech >= 0.5)}\n"
        "    print(json.dumps(out), flush=True)\n"))


async def the_render_gives_nothing(server, ws):
    server.tts.error = SilentRender("the speech engine gave no audio")
    return []


async def the_render_raises(server, ws):
    server.tts.error = engines.EngineError("the speech engine broke")
    return []


async def someone_presses_stop(server, ws):
    await ws.send_json({"type": "stop"})
    return await round_trip(server, ws)


async def the_detector_restarts(server, ws):
    server.echo_test.vad.process.close()
    return []


async def the_detector_cannot_answer(server, ws):
    await ws.send_bytes(chunk(mark=0.9))
    return await round_trip(server, ws)


@pytest.mark.parametrize("happens, says", [
    pytest.param(the_render_gives_nothing, "speech engine failed", id="render-silent"),
    pytest.param(the_render_raises, "the speech engine broke", id="render-raises"),
    pytest.param(someone_presses_stop, "interrupted", id="interrupted"),
    pytest.param(the_detector_restarts, "restarted", id="detector-restarts"),
    pytest.param(the_detector_cannot_answer, "detect broke", id="detector-cannot-answer"),
])
def test_a_second_echo_reading_that_proves_nothing_records_no_pass(tmp_path, monkeypatch, happens, says):
    breakable_detector(tmp_path, monkeypatch)
    configure(tmp_path, vad="breakable")

    async def go():
        server = server_for(tmp_path)
        server.tts = TtsHeldInTheSecondReading()
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await passage_heard_as(server, ws, "uncancelled", 10)
            server.tts.hold = True
            seen = await gather(ws, [], echo("cancelled"))
            await ws.send_json({"type": "echo_test_ready", "phase": "cancelled"})
            seen += await round_trip(server, ws)

            seen += await happens(server, ws)
            for _ in range(100):
                await ws.send_bytes(SILENCE)
            seen += await round_trip(server, ws)
            server.tts.release.set()
            await ws.send_json({"type": "played"})
            result = await result_of(ws, seen)

            assert says in result and "nothing was changed" in result
            assert record_of(tmp_path).echo_passed == ()
    run(go())


async def stopped_while_it_is_transcribed(server, ws, clock):
    held, entered, release = held_back(server.stt.transcribe)
    server.stt.transcribe = held
    await utter(server, ws, clock)
    await wait_for(entered.is_set, ENGINE_WAIT_S)
    await ws.send_json({"type": "stop"})
    await round_trip(server, ws)
    release.set()
    await wait_for(lambda: not server.hearing)


async def stopped_mid_sentence(server, ws, clock):
    await speak_up(server, ws)
    await ws.send_json({"type": "stop"})
    await round_trip(server, ws)
    await quiet(server, ws, clock, 1.0)


@pytest.mark.parametrize("stopped", [stopped_while_it_is_transcribed, stopped_mid_sentence])
def test_nothing_said_before_stop_is_sent_afterwards(tmp_path, clock, stopped):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="delete the release branch")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            await stopped(server, ws, clock)

            server.stt.text = "carry on please"
            await utter(server, ws, clock)
            await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
            await round_trip(server, ws)
            assert [text for text, _ in server.link.sent] == ["carry on please"]
    run(go())


def test_stop_with_a_request_pending_and_the_session_busy_interrupts_the_request(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.link = InterruptibleLink()
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
            await wait_for(lambda: server.link.sent)
            server.session = {**server.session, "busy": True}

            await ws.send_json({"type": "stop"})
            await gather(ws, [], message("interrupted", req=server.link.sent[0][1]))

            assert server.link.interrupts == 1 and server.pending == {}
            assert server.transcript[-1]["status"] == "interrupted"
    run(go())


def test_a_playback_report_already_on_its_way_when_the_user_talks_over_does_not_leave_the_reply_held(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await talk_over(server, ws)

            await ws.send_json({"type": "played"})

            await gather(ws, [], RESUME)
            await round_trip(server, ws)
            assert server.speaking.done() and server.paused_by is None
    run(go())


def test_end_call_said_over_a_reply_ends_the_call_without_resuming_the_reply(tmp_path, clock):
    passed_device(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="End call.")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            seen = await talk_over(server, ws)

            await quiet_until(server, ws, clock, seen, lambda s: server.call is None)
            await gather(ws, seen, SPEAK_STOP, CALL_OFF)

            assert not any_of(seen, RESUME) and server.speaking.done()
    run(go())


async def the_call_is_muted(server, other):
    await other.send_json({"type": "call_mute", "on": True})
    await gather(other, [], message("call", muted=True))


async def the_call_is_ended(server, other):
    await other.send_json({"type": "call_end", "cause": "control"})
    await gather(other, [], CALL_OFF)


def unhandled_errors():
    errors = []
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: errors.append(context["message"]))
    return errors


@pytest.mark.parametrize("gone", [the_call_is_muted, the_call_is_ended])
def test_a_probe_still_waiting_to_transcribe_when_its_clip_has_gone_is_dropped(tmp_path, clock, gone):
    passed_device(tmp_path)

    async def go():
        errors = unhandled_errors()
        server = server_for(tmp_path, stt_text="use the staging branch")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await server.stt_in_use.acquire()
            await talk_over(server, ws)
            await quiet(server, ws, clock, 0.3)

            await gone(server, other)
            server.stt_in_use.release()
            await asyncio.sleep(0.05)
            await round_trip(server, ws)
            gc.collect()

            assert server.stt.received == [] and server.link.sent[1:] == [] and errors == []
    run(go())


@pytest.mark.parametrize("transcription", ["answers", "fails"])
@pytest.mark.parametrize("gone", [the_call_is_muted, the_call_is_ended])
def test_a_probe_still_transcribing_when_its_clip_has_gone_changes_nothing_and_shows_no_error(
        tmp_path, clock, gone, transcription):
    passed_device(tmp_path)

    async def go():
        errors = unhandled_errors()
        server = server_for(tmp_path)
        server.stt = FailingStt() if transcription == "fails" else FakeStt("use the staging branch")
        held, entered, release = held_back(server.stt.transcribe)
        server.stt.transcribe = held
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            await reply_playing(server, c, ws)
            await talk_over(server, ws)
            await quiet(server, ws, clock, 0.3)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await gone(server, other)
            seen = await round_trip(server, ws)
            release.set()
            await wait_for(lambda: not server.stt_in_use.locked())
            await asyncio.sleep(0.05)
            later = await round_trip(server, ws)
            gc.collect()

            assert not any_of(seen + later, message("notice", level="error"))
            assert not any_of(later, message("state")) and len(server.link.sent) == 1 and errors == []
    run(go())


@pytest.mark.parametrize("gone", [the_call_is_muted, the_call_is_ended])
def test_speech_still_being_detected_when_the_call_is_muted_or_ends_starts_nothing(tmp_path, gone):
    passed_device(tmp_path)

    async def go():
        errors = unhandled_errors()
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            held, entered, release = held_back(server.call.vad.speech)
            server.call.vad.speech = held
            await ws.send_bytes(SPEECH * ONSET_WINDOWS)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await gone(server, other)
            release.set()
            seen = await round_trip(server, ws)
            gc.collect()

            assert not any_of(seen, message("state", state="listening"))
            assert server.state == "idle" and errors == []
    run(go())


def test_answer_only_my_voice_turned_off_during_a_call_lets_any_voice_prompt_and_closes_the_voice_check(tmp_path, clock):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            voiceprint = server.call.voiceprint

            await ws.send_json({"type": "call_setting", "name": "voice_auth", "value": False})
            await gather(ws, [], message("call", on=True, voice_auth=False))
            await wait_for(lambda: not voiceprint.process.alive, ENGINE_WAIT_S)
            await utter(server, ws, clock, mark=STRANGER)

            await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
            assert server.link.sent[0][0] == "run the tests"
    run(go())


def save_held_back(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    save = calling.save_answer

    def held(*args):
        entered.set()
        assert release.wait(ENGINE_WAIT_S)
        save(*args)

    monkeypatch.setattr(calling, "save_answer", held)
    return entered, release


@pytest.mark.parametrize("turned_on", [True, False], ids=["turned-on", "turned-off"])
def test_answer_only_my_voice_saved_just_as_a_call_comes_up_applies_to_it(tmp_path, monkeypatch, turned_on):
    configure(tmp_path, record_auth=not turned_on)
    enroll(tmp_path)
    entered, release = save_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await other.send_json({"type": "call_setting", "name": "voice_auth", "value": turned_on})
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            await ask_to_start(ws)
            await gather(ws, [], CALL_ON)

            release.set()
            await gather(other, [], message("call", on=True, voice_auth=turned_on))

            assert server.call.voice_auth is turned_on
    run(go())


def test_a_voice_check_that_cannot_load_during_a_call_leaves_answer_only_my_voice_off_and_unsaved(
        tmp_path, monkeypatch):
    monkeypatch.setitem(engines.DEFAULT, "voiceprint", "missing")
    configure(tmp_path, voiceprint="missing")
    enroll(tmp_path, "missing")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            await ws.send_json({"type": "call_setting", "name": "voice_auth", "value": True})
            await gather(ws, [], message("notice", level="error"), message("call", on=True, voice_auth=False))

            assert server.call.voice_auth is False and record_of(tmp_path).voice_auth is False
    run(go())


def test_a_second_windows_call_start_is_refused_and_leaves_the_calls_engines_alone(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            first, detector = server.call, server.call.vad.process

            await ask_to_start(other)
            seen = await gather(other, [], message("call", refused=True))

            assert "another window" in notices(seen)
            assert server.call is first and first.vad.process is detector and detector.alive

            await gather(ws, [], message("notice"))
            await ask_to_start(ws)
            again = await round_trip(server, ws)
            assert not any_of(again, message("call", refused=True)) and not any_of(again, message("notice"))
            assert server.call is first
    run(go())


def test_a_window_refused_a_call_because_another_window_has_one_is_told_that_call_is_on(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)

            await ask_to_start(other)
            seen = await gather(other, [], message("call", refused=True))

            (refusal,) = [m for m in seen if message("call", refused=True)(m)]
            assert refusal["on"] is True
    run(go())


@pytest.mark.parametrize("from_owner, sent, holds", [
    pytest.param(False, {"type": "call_end"}, lambda server, call: server.call is None,
                 id="another-windows-end-control-ends-it"),
    pytest.param(False, {"type": "call_mute", "on": True}, lambda server, call: call.muted,
                 id="another-window-mutes"),
    pytest.param(False, {"type": "call_devices", "input": "Headset", "output": "Headset"},
                 lambda server, call: call.pair == Pair("Mic", "Speakers"), id="another-windows-devices-are-ignored"),
    pytest.param(False, {"type": "speak_paused", "at_s": 9.0}, lambda server, call: server.paused_at_s is None,
                 id="another-windows-position-is-ignored"),
    pytest.param(True, {"type": "speak_paused", "at_s": "soon"}, lambda server, call: server.paused_at_s is None,
                 id="a-position-that-is-no-number-is-ignored"),
])
def test_what_each_window_may_do_to_a_call(tmp_path, from_owner, sent, holds):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            call, sender = server.call, ws if from_owner else other

            await sender.send_json(sent)
            await round_trip(server, sender)

            assert holds(server, call)
    run(go())


@pytest.mark.parametrize("sent", [
    {"type": "call_end", "cause": "control"}, {"type": "call_mute", "on": True},
    {"type": "call_devices", "input": "Mic", "output": "Speakers"},
], ids=["end", "mute", "devices"])
def test_a_message_about_a_call_when_none_is_on_is_ignored(tmp_path, sent):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)

            await ws.send_json(sent)
            seen = await round_trip(server, ws)

            assert server.call is None and not any_of(seen, message("notice"))
    run(go())


@pytest.mark.parametrize("accept", [True, False], ids=["accepting", "declining"])
def test_only_the_window_that_was_offered_voice_authentication_can_answer(tmp_path, accept):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await offered(server, ws)

            await answer(other, accept)
            await round_trip(server, other)

            assert server.enrolling is None and record_of(tmp_path).voice_auth is None
            await answer(ws, False)
            await gather(ws, [], CALL_REQUESTED)
    run(go())


def test_an_offer_already_accepted_cannot_be_answered_again(tmp_path):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await offered(server, ws)
            await answer(ws, True)
            await gather(ws, [], message("enroll", index=0))

            await answer(ws, False)
            seen = await round_trip(server, ws)

            assert not any_of(seen, CALL_REQUESTED) and record_of(tmp_path).voice_auth is None
            assert server.enrolling is not None
    run(go())


async def a_wake_recording(server, ws):
    for frame in (wake_frame(third=0.7), HOT, HOT):
        await ws.send_bytes(frame)
    await gather(ws, [], message("state", state="wake_word"))


async def a_follow_up_window(server, ws):
    server.waker.follow_up.open(time.monotonic())


async def a_push_to_talk_recording(server, ws):
    await ws.send_json({"type": "ptt_start"})
    await gather(ws, [], message("state", state="listening"))


@pytest.mark.parametrize("listening", [a_wake_recording, a_follow_up_window, a_push_to_talk_recording])
def test_a_call_that_starts_cancels_whatever_else_was_listening(tmp_path, listening):
    configure(tmp_path, record_auth=True, pairs=PASSED)
    enroll(tmp_path)

    async def go():
        server = server_for(tmp_path, waker=waker_for())
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await listening(server, ws)

            await ask_to_start(ws)
            await gather(ws, [], CALL_ON)
            await round_trip(server, ws)

            assert server.recording is None and server.waker.recording is None
            assert not server.waker.follow_up.is_open(time.monotonic())
            assert server.state == "idle"
    run(go())


def test_a_reply_during_a_call_opens_no_follow_up_window(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, waker=waker_for())
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await server.ask("hi", woken=True)
            await wait_for(lambda: server.link.sent)

            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": "Done."})
            await gather(ws, [], message("speak_end"))
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.speaking.done())

            assert not server.waker.follow_up.is_open(time.monotonic())
    run(go())


async def a_call_is_under_way(server, ws):
    await start_call(server, ws)


async def an_echo_test_waits_for_its_window(server, ws):
    await ask_for_an_echo_test(ws)
    await gather(ws, [], echo("uncancelled"))


@pytest.mark.parametrize("under_way", [a_call_is_under_way, an_echo_test_waits_for_its_window])
def test_push_to_talk_is_refused_during_a_call_or_an_echo_test(tmp_path, under_way):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await under_way(server, ws)

            await ws.send_json({"type": "ptt_start"})
            seen = await round_trip(server, ws)

            assert server.recording is None and not any_of(seen, message("state", state="listening"))
    run(go())


def engines_loaded(monkeypatch):
    loaded = []
    for name in ("Vad", "Voiceprint"):
        def load(*args, kind=getattr(calling, name)):
            loaded.append(kind(*args))
            return loaded[-1]

        monkeypatch.setattr(calling, name, load)
    return loaded


async def call_mode_is_turned_off(server, tmp_path):
    await server.set_call_setting("on", False)


async def the_record_comes_to_demand_a_voice(server, tmp_path):
    write_record(tmp_path / "home", Record(voice_auth=True, echo_passed=()))


async def nothing_changes(server, tmp_path):
    pass


@pytest.mark.parametrize("wake, record_auth, default, meanwhile, engines_opened", [
    pytest.param({}, True, {}, call_mode_is_turned_off, 2, id="call-mode-turned-off"),
    pytest.param({"voiceprint": "missing"}, False, {"voiceprint": "missing"}, the_record_comes_to_demand_a_voice, 1,
                 id="voiceprint-does-not-load"),
    pytest.param({"vad": "missing"}, True, {"vad": "missing"}, nothing_changes, 1, id="detector-does-not-load"),
    pytest.param({"voiceprint": "missing"}, True, {"voiceprint": "fake"}, nothing_changes, 1,
                 id="voiceprint-stood-in-for"),
])
def test_a_call_refused_after_loading_closes_every_engine_it_opened(
        tmp_path, monkeypatch, wake, record_auth, default, meanwhile, engines_opened):
    for kind, name in default.items():
        monkeypatch.setitem(engines.DEFAULT, kind, name)
    configure(tmp_path, record_auth=record_auth, **wake)
    enroll(tmp_path, wake.get("voiceprint", "fake"))
    loaded = engines_loaded(monkeypatch)
    entered, release = call_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await meanwhile(server, tmp_path)
            release.set()
            await gather(ws, [], message("call", refused=True))

            assert server.call is None and len(loaded) == engines_opened
            await wait_for(lambda: not any(engine.process.alive for engine in loaded), ENGINE_WAIT_S)
    run(go())


def test_a_voice_check_that_loads_after_its_call_has_ended_is_closed(tmp_path, monkeypatch):
    configure(tmp_path)
    enroll(tmp_path)
    loaded = engines_loaded(monkeypatch)
    held, entered, release = held_back(calling.load_voice_check)
    monkeypatch.setattr(calling, "load_voice_check", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await start_call(server, ws)
            await other.send_json({"type": "call_setting", "name": "voice_auth", "value": True})
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await ws.send_json({"type": "call_end", "cause": "control"})
            await gather(ws, [], CALL_OFF)
            release.set()

            await wait_for(lambda: not any(engine.process.alive for engine in loaded), ENGINE_WAIT_S)
            assert len(loaded) == 2
    run(go())


def test_an_echo_test_refused_after_its_detector_loaded_closes_it_and_not_the_calls(tmp_path, monkeypatch):
    configure(tmp_path)
    loaded = engines_loaded(monkeypatch)
    held, entered, release = held_back(calling.load_echo_test)
    monkeypatch.setattr(calling, "load_echo_test", held)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            await ask_to_start(other)
            await gather(other, [], CALL_ON)

            release.set()
            result = await result_of(ws, [])

            assert "call" in result
            await wait_for(lambda: not loaded[0].process.alive, ENGINE_WAIT_S)
            assert loaded[1].process.alive
    run(go())


SESSION_REPLY = [{"id": "r1", "kind": "reply", "text": "The terminal turn finished.", "final": True}]


async def nothing_asked(server, c, ws):
    async def arrives():
        return []

    return arrives


async def a_reply_with_speech_off(server, c, ws):
    await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
    await wait_for(lambda: server.link.sent)

    async def arrives():
        await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": "Done."})
        return await round_trip(server, ws)

    return arrives


@pytest.mark.parametrize("asked", [nothing_asked, a_reply_with_speech_off])
def test_a_reply_that_arrives_mid_sentence_leaves_the_sentence_listening_and_no_session_reply_talks_over_it(
        tmp_path, asked):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            arrives = await asked(server, c, ws)
            await speak_up(server, ws)
            rendered = list(server.tts.rendered)

            seen = await arrives()
            await server.speak_session_reply(SESSION_REPLY)
            seen += await round_trip(server, ws)

            assert server.state == "listening" and server.tts.rendered == rendered
            assert not any_of(seen, message("speak_start")) and not any_of(seen, message("state", state="idle"))
    run(go())


def test_a_reply_waiting_for_a_sentence_is_not_spoken_once_the_orbs_voice_is_turned_off(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "ask", "active": True, "text": "hi"})
            await wait_for(lambda: server.link.sent)
            await speak_up(server, ws)
            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": "Done."})
            await round_trip(server, ws)
            rendered = list(server.tts.rendered)

            await ws.send_json({"type": "voice", "on": False})
            seen = await round_trip(server, ws)
            seen += await quiet(server, ws, clock, 1.0)
            await wait_for(lambda: server.speaking.done(), ENGINE_WAIT_S)
            seen += await round_trip(server, ws)

            assert server.tts.rendered == rendered and not any_of(seen, message("speak_start"))
            assert server.state == "idle"
    run(go())


def test_server_capture_that_recovers_while_a_call_is_loading_does_not_take_the_microphone(tmp_path, monkeypatch):
    configure(tmp_path)
    opened = capture_coming_back(tmp_path, monkeypatch)
    entered, release = call_load_held_back(monkeypatch)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            pump = asyncio.create_task(server.pump_capture())
            try:
                await wait_for(lambda: len(opened) >= 3, ENGINE_WAIT_S)
                adopted = server.capture
                release.set()
                seen = await gather(ws, [], CALL_ON)

                assert adopted is None and not any_of(seen, message("capture"))
            finally:
                release.set()
                pump.cancel()
    run(go())


async def a_ready_for_the_first_reading_again(server, ws, other):
    await passage_heard_as(server, ws, "uncancelled", 10)
    await gather(ws, [], echo("cancelled"))
    await ws.send_json({"type": "echo_test_ready", "phase": "uncancelled"})
    return await round_trip(server, ws)


async def a_ready_from_another_window(server, ws, other):
    await gather(ws, [], echo("uncancelled"))
    await other.send_json({"type": "echo_test_ready", "phase": "uncancelled"})
    await round_trip(server, other)
    return []


@pytest.mark.parametrize("stale", [a_ready_for_the_first_reading_again, a_ready_from_another_window])
def test_a_ready_that_does_not_belong_to_the_reading_starts_no_passage(tmp_path, stale):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ask_for_an_echo_test(ws)

            seen = await stale(server, ws, other)
            await asyncio.sleep(0.1)
            seen += await round_trip(server, ws)

            assert not any_of(seen, message("speak_start"))
    run(go())


def test_a_ready_repeated_during_a_reading_does_not_forget_what_was_heard(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_for_an_echo_test(ws)
            await gather(ws, [], echo("uncancelled"))
            await ws.send_json({"type": "echo_test_ready", "phase": "uncancelled"})
            await gather(ws, [], message("speak_end"))
            for _ in range(10):
                await ws.send_bytes(SPEECH)

            await ws.send_json({"type": "echo_test_ready", "phase": "uncancelled"})
            await ws.send_bytes(SILENCE)
            await round_trip(server, ws)
            await ws.send_json({"type": "played"})

            seen = await gather(ws, [], message("echo_test"))
            assert [m["phase"] for m in seen if message("echo_test")(m)] == ["cancelled"]
    run(go())


@pytest.mark.parametrize("threshold, sent", [(0.5, True), (0.9, False)], ids=["below-the-match", "above-the-match"])
def test_the_configured_voice_match_threshold_decides_what_a_call_accepts(tmp_path, clock, threshold, sent):
    configure(tmp_path, record_auth=True, voice_auth_threshold=threshold)
    match = 0.6 if sent else 0.8
    save_voiceprint(tmp_path / "home", "fake", "Mic", [match, (1 - match ** 2) ** 0.5, 0.0, 0.0])

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            await utter(server, ws, clock, mark=ENROLLED)
            await wait_for(lambda: server.stt.received and not server.hearing, ENGINE_WAIT_S)
            if sent:
                await wait_for(lambda: server.link.sent, ENGINE_WAIT_S)
            await round_trip(server, ws)

            assert bool(server.link.sent) is sent
    run(go())


def test_a_finished_clip_with_no_words_is_not_checked_as_anyones_voice(tmp_path, clock, caplog):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)
    caplog.set_level(logging.INFO)

    async def go():
        server = server_for(tmp_path, stt_text="")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            await utter(server, ws, clock, mark=STRANGER)
            await wait_for(lambda: server.stt.received and not server.hearing, ENGINE_WAIT_S)
            await round_trip(server, ws)

            assert "similarity" not in caplog.text and server.link.sent == []
    run(go())


async def a_turn_ends_without_a_reply_mid_sentence(server, c, ws):
    await ws.send_json({"type": "ask", "active": True, "text": "hi"})
    await wait_for(lambda: server.link.sent)
    await speak_up(server, ws, mark=0.6)
    await c.post("/ended", params={"token": TOKEN}, json={"req": server.link.sent[0][1]})


async def a_request_fails_to_send_mid_sentence(server, c, ws):
    send, release = server.link.send, threading.Event()

    def unreachable(text, request_id):
        assert release.wait(ENGINE_WAIT_S)
        raise agents.LinkError("channel unreachable")

    server.link.send = unreachable
    await ws.send_json({"type": "ask", "active": True, "text": "hi"})
    await wait_for(lambda: server.state == "thinking")
    await speak_up(server, ws, mark=0.6)
    release.set()
    await gather(ws, [], message("notice", level="error"))
    server.link.send = send


async def stop_from_another_window_ends_the_turn_mid_sentence(server, c, ws):
    server.link = InterruptibleLink()
    held, entered, release = held_back(server.link.interrupt)
    server.link.interrupt = held
    other, _ = await window(c)
    await ws.send_json({"type": "ask", "active": True, "text": "hi"})
    await wait_for(lambda: server.link.sent)
    await other.send_json({"type": "stop"})
    await wait_for(entered.is_set, ENGINE_WAIT_S)
    await speak_up(server, ws, mark=0.6)
    release.set()
    await gather(ws, [], message("interrupted"))
    await round_trip(server, other)


async def a_session_reply_is_due(server, ws):
    await server.speak_session_reply(SESSION_REPLY)


async def a_transcript_speaker_is_clicked(server, ws):
    await ws.send_json({"type": "speak_text", "active": True, "text": SESSION_REPLY[0]["text"]})


@pytest.mark.parametrize("speech", [a_session_reply_is_due, a_transcript_speaker_is_clicked])
@pytest.mark.parametrize("turn_ends", [
    a_turn_ends_without_a_reply_mid_sentence, a_request_fails_to_send_mid_sentence,
    stop_from_another_window_ends_the_turn_mid_sentence,
])
def test_a_sentence_open_when_a_turn_ends_with_no_reply_is_heard_whole_and_sent_before_anything_is_spoken(
        tmp_path, clock, turn_ends, speech):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await turn_ends(server, c, ws)
            await round_trip(server, ws)
            rendered, sent = list(server.tts.rendered), len(server.link.sent)

            await speech(server, ws)
            await round_trip(server, ws)
            await speak_up(server, ws, mark=0.7)
            assert server.call.holding_clip and server.tts.rendered == rendered

            clock.advance(0.5)
            await ws.send_bytes(SILENCE)
            await wait_for(lambda: len(server.link.sent) == sent + 1, ENGINE_WAIT_S)
            assert {0.6, 0.7} <= marks(server.stt.clips[-1])

            if speech is a_session_reply_is_due:
                await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": ""})
                await wait_for(lambda: server.state == "idle")
                await server.speak_session_reply(SESSION_REPLY)
                await wait_for(lambda: SESSION_REPLY[0]["text"] in server.tts.rendered, ENGINE_WAIT_S)
    run(go())


def test_ticking_answer_only_to_my_voice_in_a_call_with_no_voiceprint_says_to_end_the_call_before_enrolling(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)

            await ws.send_json({"type": "call_setting", "name": "voice_auth", "value": True})
            said = notices(await gather(ws, [], message("notice", level="error")))

            assert "end the call" in said and "under calls" in said
    run(go())


async def told_once_enrolled(server, ws):
    for read in range(1, 5):
        await read_phrase(server, ws)
        await gather(ws, [], message("enroll", index=read), message("state", state="idle"))
    await read_phrase(server, ws)
    return notices(await gather(ws, [], lambda m: message("notice")(m) and "voiceprint enrolled" in m["text"]))


def test_enrolling_from_the_first_call_offer_says_the_call_will_answer_only_to_that_voice(tmp_path):
    configure(tmp_path, record_auth=None)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await offered(server, ws)
            await answer(ws, True)
            await gather(ws, [], message("enroll", index=0))

            assert "the call will answer only to this voice" in await told_once_enrolled(server, ws)
    run(go())


def test_enrolling_with_voice_auth_set_in_the_config_says_to_reopen_the_orb_for_the_wake_word(tmp_path):
    configure(tmp_path, voice_auth=True)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            assert (await c.post("/enroll", params={"token": TOKEN}, json={})).status == 200

            assert "reopen the orb for the wake word to use it" in await told_once_enrolled(server, ws)
    run(go())


@pytest.mark.parametrize("wake_section", [{"vad": "fake", "voiceprint": "fake", "voice_auth": False}, None],
                         ids=["voice-auth-off", "no-wake-section"])
def test_enrolling_with_voice_auth_not_set_says_the_voice_is_used_once_ticked_and_not_by_the_wake_word(
        tmp_path, wake_section):
    configure(tmp_path)
    (config_root(tmp_path / "home") / "config.json").write_text(
        json.dumps({"call": {"on": True}, **({"wake": wake_section} if wake_section else {})}), encoding="utf-8")

    async def go():
        server = server_for(tmp_path)
        server.voiceprint_engine_name = lambda: "fake"
        async with await client_for(server) as c:
            ws, _ = await window(c)
            assert (await c.post("/enroll", params={"token": TOKEN}, json={})).status == 200

            said = await told_once_enrolled(server, ws)

            assert "answer only to my voice" in said and "wake word does not use it" in said
            assert "reopen" not in said
    run(go())


def held_transcription(server):
    held, entered, release = held_back(server.stt.transcribe)
    server.stt.transcribe = held
    return entered, release


@pytest.mark.parametrize("queued", [False, True], ids=["nothing-waiting", "a-request-waiting"])
def test_after_a_spoken_end_call_the_page_is_told_the_servers_state_and_a_waiting_request_goes_out(
        tmp_path, clock, queued):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="End call.")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            seen = []
            if queued:
                for text in ("first", "second"):
                    await ws.send_json({"type": "ask", "active": True, "text": text})
                    await wait_for(lambda: server.link.sent)
                    seen += await round_trip(server, ws)
            entered, release = held_transcription(server)
            seen += await utter(server, ws, clock)
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            if queued:
                await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[0][1], "text": ""})

            release.set()
            await gather(ws, seen, CALL_OFF)
            if queued:
                await wait_for(lambda: len(server.link.sent) == 2, ENGINE_WAIT_S)
                assert server.link.sent[1][0].endswith("second")
            seen += await round_trip(server, ws)

            assert states(seen)[-1] == server.state == ("thinking" if queued else "idle")
    run(go())


def test_after_the_voice_check_fails_and_ends_the_call_the_page_is_told_the_orb_is_idle(tmp_path, clock):
    configure(tmp_path, record_auth=True)
    enroll(tmp_path)

    def broken(samples):
        raise engines.EngineError("the voiceprint engine broke")

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            server.call.voiceprint.embed = broken

            seen = await utter(server, ws, clock, mark=ENROLLED)
            await gather(ws, seen, CALL_OFF, message("notice", level="error"))
            seen += await round_trip(server, ws)

            assert states(seen)[-1] == server.state == "idle"
    run(go())


def test_what_did_i_miss_with_the_voice_off_leaves_the_next_sentence_listening(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="What did I miss?")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "voice", "on": False})
            entered, release = held_transcription(server)
            await utter(server, ws, clock)
            await wait_for(entered.is_set, ENGINE_WAIT_S)
            await speak_up(server, ws)

            release.set()
            await gather(ws, [], message("side"))
            await round_trip(server, ws)

            assert server.call.holding_clip and server.state == "listening"
    run(go())


FIRST_VOICE, SECOND_VOICE, THIRD_VOICE = 0.1, 0.6, 0.3
ON_THE_DESK = ("Desk mic", [1.0, 0.0, 0.0, 0.0])
ON_THE_GLASSES = ("Glasses", [0.0, 0.0, 1.0, 0.0])


def saved_voiceprints(tmp_path):
    return [(entry.mic, entry.vector) for entry in load_voiceprints(tmp_path / "home", "fake")]


async def judged(server, ws, clock, voice):
    heard = len(server.stt.received)
    await utter(server, ws, clock, mark=voice)
    await wait_for(lambda: len(server.stt.received) > heard and not server.hearing, ENGINE_WAIT_S)
    await round_trip(server, ws)


async def sent_and_answered(server, c, ws, clock, voice):
    before = len(server.link.sent)
    await utter(server, ws, clock, mark=voice)
    await wait_for(lambda: len(server.link.sent) == before + 1, ENGINE_WAIT_S)
    await c.post("/ended", params={"token": TOKEN}, json={"req": server.link.sent[-1][1]})
    await wait_for(lambda: server.state != "thinking")
    await round_trip(server, ws)


def refused(server, caplog, sent):
    last = [r.getMessage() for r in caplog.records if "similarity" in r.getMessage()][-1]
    return "refused" in last and len(server.link.sent) == sent and not server.queue and server.state != "thinking"


@pytest.mark.parametrize("in_use", ["Desk mic", "Glasses", "Webcam"])
def test_a_call_answers_to_a_voice_matching_any_microphones_voiceprint_and_no_other(tmp_path, clock, caplog, in_use):
    configure(tmp_path, record_auth=True)
    write_voiceprints(tmp_path / "home", ON_THE_DESK, ON_THE_GLASSES)
    caplog.set_level(logging.INFO)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws, in_use)

            await judged(server, ws, clock, THIRD_VOICE)
            assert refused(server, caplog, sent=0)

            for voice, matched in ((FIRST_VOICE, "Desk mic"), (SECOND_VOICE, "Glasses")):
                caplog.clear()
                await sent_and_answered(server, c, ws, clock, voice)
                (scored,) = [r.getMessage() for r in caplog.records if "similarity" in r.getMessage()]
                assert matched in scored
    run(go())


def test_a_voiceprint_added_or_deleted_by_another_orb_counts_from_the_next_clip_of_the_call(tmp_path, clock, caplog):
    configure(tmp_path, record_auth=True)
    write_voiceprints(tmp_path / "home", ON_THE_DESK)
    caplog.set_level(logging.INFO)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await judged(server, ws, clock, SECOND_VOICE)
            assert refused(server, caplog, sent=0)

            write_voiceprints(tmp_path / "home", ON_THE_DESK, ON_THE_GLASSES)
            await sent_and_answered(server, c, ws, clock, SECOND_VOICE)

            write_voiceprints(tmp_path / "home", ON_THE_GLASSES)
            await judged(server, ws, clock, FIRST_VOICE)
            assert refused(server, caplog, sent=1)
    run(go())


async def read_phrases(server, ws, mic, numbers):
    for number in numbers:
        await read_phrase(server, ws, mic)
        await gather(ws, [], message("enroll", index=number), message("state", state="idle"))
        await round_trip(server, ws)


async def enrolling_from_the_window(server, ws):
    await ws.send_json({"type": "enroll"})
    await gather(ws, [], ENROLL_LOADING, FIRST_PHRASE)


def test_a_window_enrolls_the_microphone_in_use_and_every_window_hears_of_it_without_the_vector(tmp_path):
    configure(tmp_path)
    write_voiceprints(tmp_path / "home", ("studio", [0.0, 1.0, 0.0, 0.0]), ON_THE_GLASSES)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, hello = await window(c)
            assert [entry["mic"] for entry in hello["call"]["voiceprints"]] == ["Glasses", "studio"]
            await enrolling_from_the_window(server, ws)
            await read_phrases(server, ws, "Desk mic", range(1, 5))
            await read_phrase(server, ws, "Desk mic")
            await gather(ws, [], ENROLL_DONE)

            def lists_the_new_one(m):
                return message("call")(m) and len(m["voiceprints"]) == 3

            listed = (await gather(other, [], lists_the_new_one))[-1]["voiceprints"]
            assert [entry["mic"] for entry in listed] == ["Desk mic", "Glasses", "studio"]
            assert all(set(entry) == {"mic", "made"} for entry in listed)
            assert listed[1]["made"] == "2026-03-04T05:07:00+00:00"
            assert saved_voiceprints(tmp_path) == [("Desk mic", [0.0, 0.0, 1.0, 0.0]), ON_THE_GLASSES,
                                                   ("studio", [0.0, 1.0, 0.0, 0.0])]
    run(go())


def test_a_window_asking_to_enroll_during_a_call_is_told_to_end_the_call(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "enroll"})
            said = notices(await gather(ws, [], message("notice")))

            assert "end the call" in said and server.enrolling is None and server.call is not None
    run(go())


@pytest.mark.parametrize("label", [{}, {"input": ""}], ids=["no-label", "an-empty-label"])
def test_a_phrase_read_with_no_microphone_label_is_not_counted_and_is_asked_again(tmp_path, label):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await enrolling_from_the_window(server, ws)

            await ws.send_json({"type": "ptt_start", **label})
            for _ in range(5):
                await ws.send_bytes(wake_frame(third=0.3))
            await ws.send_json({"type": "ptt_stop"})
            seen = await gather(ws, [], message("notice"), FIRST_PHRASE)
            seen += await round_trip(server, ws)

            assert "microphone" in notices(seen) and not any_of(seen, message("enroll", index=1))
            await wait_for(lambda: server.recording is None and server.state != "transcribing")
            await read_phrases(server, ws, "Desk mic", range(1, 5))
            assert server.enrolling is not None and saved_voiceprints(tmp_path) == []
            await read_phrase(server, ws, "Desk mic")
            await gather(ws, [], ENROLL_DONE)
            assert saved_voiceprints(tmp_path) == [("Desk mic", [0.0, 0.0, 1.0, 0.0])]
    run(go())


@pytest.mark.parametrize("counted, then_unlabelled", [(1, False), (4, False), (1, True)],
                         ids=["the-second-phrase", "the-fifth-phrase", "after-an-unlabelled-phrase"])
def test_a_phrase_from_another_microphone_ends_the_enrollment_with_nothing_saved_and_names_both(
        tmp_path, counted, then_unlabelled):
    configure(tmp_path)
    before = write_voiceprints(tmp_path / "home", ("Desk mic", [0.0, 1.0, 0.0, 0.0])).read_bytes()

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await enrolling_from_the_window(server, ws)
            await read_phrases(server, ws, "Desk mic", range(1, counted + 1))
            if then_unlabelled:
                await ws.send_json({"type": "ptt_start"})
                await gather(ws, [], message("notice"), message("enroll", index=counted))
                await round_trip(server, ws)

            await ws.send_json({"type": "ptt_start", "input": "Glasses"})
            for _ in range(5):
                await ws.send_bytes(wake_frame(third=0.6))
            await ws.send_json({"type": "ptt_stop"})
            seen = await gather(ws, [], ENROLL_DONE, about_enrollment)
            seen += await round_trip(server, ws)

            assert "desk mic" in notices(seen) and "glasses" in notices(seen)
            assert server.enrolling is None
            assert (tmp_path / "home" / ".config" / "orb" / "voiceprint" / "fake.json").read_bytes() == before
    run(go())


@pytest.mark.parametrize("setting, the_last_one_goes", [
    pytest.param({}, True, id="voice-authentication-off"),
    pytest.param({"record_auth": True}, False, id="answer-only-to-my-voice-on"),
    pytest.param({"voice_auth": True}, False, id="wake-voice-auth-on"),
])
def test_a_deleted_voiceprint_leaves_every_list_and_the_last_one_stays_while_voice_authentication_is_on(
        tmp_path, setting, the_last_one_goes):
    configure(tmp_path, **setting)
    write_voiceprints(tmp_path / "home", ON_THE_DESK, ON_THE_GLASSES, ("Webcam", [0.0, 1.0, 0.0, 0.0]))

    def listing(*mics):
        return lambda m: message("call")(m) and [entry["mic"] for entry in m["voiceprints"]] == list(mics)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)

            await ws.send_json({"type": "voiceprint_delete", "mic": "Glasses"})
            await gather(other, [], listing("Desk mic", "Webcam"))
            assert [mic for mic, _ in saved_voiceprints(tmp_path)] == ["Desk mic", "Webcam"]
            await ws.send_json({"type": "voiceprint_delete", "mic": "Webcam"})
            await gather(ws, [], listing("Desk mic"))

            await ws.send_json({"type": "voiceprint_delete", "mic": "Desk mic"})

            if the_last_one_goes:
                await gather(ws, [], listing())
                assert saved_voiceprints(tmp_path) == []
                return
            seen = await gather(ws, [], message("notice"))
            seen += await round_trip(server, ws)
            assert not any_of(seen, listing())
            assert saved_voiceprints(tmp_path) == [ON_THE_DESK]
    run(go())


NO_VOICEPRINT_HERE = ("This microphone has no voiceprint, so I may not recognize you. "
                      "Add one in the settings, under Calls.")


def says_there_is_no_voiceprint_here(seen):
    return any(NO_VOICEPRINT_HERE in m["text"] for m in seen if message("notice")(m))


@pytest.mark.parametrize("record_auth, wake, passed, mic, told", [
    pytest.param(True, {}, True, "Glasses", True, id="a-mic-with-none"),
    pytest.param(True, {}, False, "Glasses", True, id="beside-the-other-start-notice"),
    pytest.param(True, {}, True, "Desk mic", False, id="a-mic-with-one"),
    pytest.param(False, {}, True, "Glasses", False, id="voice-authentication-off"),
    pytest.param(True, {}, False, "", False, id="no-label"),
    pytest.param(False, {"voice_auth": True}, True, "Glasses", True, id="authentication-set-in-the-wake-config"),
])
def test_a_call_starting_on_a_microphone_with_no_voiceprint_says_so_on_screen_only(
        tmp_path, clock, record_auth, wake, passed, mic, told):
    configure(tmp_path, record_auth=record_auth, pairs=(Pair(mic, "Speakers"),) if passed else (), **wake)
    authenticating = record_auth or "voice_auth" in wake
    write_voiceprints(tmp_path / "home", ON_THE_DESK)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            seen = await join(server, ws, mic)
            await clock.checked(server)
            seen += await round_trip(server, ws)
            if not (passed and authenticating):
                await gather(ws, seen, message("speak_end"))
            else:
                assert server.speaking is None and not any_of(seen, message("speak_start"))

            assert server.call is not None
            assert says_there_is_no_voiceprint_here(seen) is told
            assert "voiceprint" not in " ".join(server.tts.rendered).lower()
    run(go())


@pytest.mark.parametrize("record_auth, moved_to, told", [
    pytest.param(True, "Glasses", True, id="to-a-mic-with-none"),
    pytest.param(True, "Webcam", False, id="to-a-mic-with-one"),
    pytest.param(False, "Glasses", False, id="voice-authentication-off"),
    pytest.param(True, "", False, id="no-label"),
])
def test_a_call_moved_to_a_microphone_with_no_voiceprint_says_so_on_screen_only(
        tmp_path, clock, record_auth, moved_to, told):
    mics = ("Desk mic", "Glasses", "Webcam")
    configure(tmp_path, record_auth=record_auth, pairs=tuple(Pair(mic, "Speakers") for mic in mics))
    write_voiceprints(tmp_path / "home", ON_THE_DESK, ("Webcam", [0.0, 1.0, 0.0, 0.0]))

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            started = await join(server, ws, "Desk mic")
            if not record_auth:
                await gather(ws, started, message("speak_end"))
                await ws.send_json({"type": "played"})
                await wait_for(lambda: server.state == "idle")
            spoken = list(server.tts.rendered)
            assert not says_there_is_no_voiceprint_here(started)

            await ws.send_json({"type": "call_devices", "input": moved_to, "output": "Speakers"})
            seen = await round_trip(server, ws)
            await clock.checked(server)
            seen += await round_trip(server, ws)

            assert server.call is not None and server.call.pair.input == moved_to
            assert says_there_is_no_voiceprint_here(seen) is told
            assert server.tts.rendered == spoken and not any_of(seen, message("speak_start"))
    run(go())


def test_with_server_capture_the_voiceprint_is_saved_for_the_server_capture_whatever_the_page_names(
        tmp_path, monkeypatch):
    configure(tmp_path)
    monkeypatch.setattr(server_module, "TAP_S", 0.0)

    async def go():
        capture = FakeCapture()
        capture.tail_s = 0
        server = server_for(tmp_path, capture=capture)
        pump = asyncio.create_task(server.pump_capture())
        async with await client_for(server) as c:
            ws, _ = await window(c)
            capture.frame(1.0)
            await wait_for(lambda: server.preroll)
            await enrolling_from_the_window(server, ws)
            for number in range(1, 6):
                await ws.send_json({"type": "ptt_start", "input": "Desk mic"})
                await gather(ws, [], message("state", state="listening"))
                await ws.send_json({"type": "ptt_stop"})
                told = ENROLL_DONE if number == 5 else message("enroll", index=number)
                await gather(ws, [], told, message("state", state="idle"))
                await round_trip(server, ws)

            assert saved_voiceprints(tmp_path) == [("server capture", [0.0, 1.0, 0.0, 0.0])]
        finish(capture, pump)
    run(go())


@pytest.mark.parametrize("named", [{"mic": "Webcam"}, {}], ids=["a-mic-not-listed", "no-mic-named"])
def test_deleting_a_microphone_with_no_voiceprint_says_so_and_changes_nothing(tmp_path, named):
    configure(tmp_path)
    before = write_voiceprints(tmp_path / "home", ("", [0.0, 1.0, 0.0, 0.0]), ON_THE_DESK).read_bytes()

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_json({"type": "voiceprint_delete", **named})
            seen = await gather(ws, [], message("notice", level="error"), message("call"))
            seen += await round_trip(server, ws)

            assert "no voiceprint was deleted" in notices(seen)
            assert (tmp_path / "home" / ".config" / "orb" / "voiceprint" / "fake.json").read_bytes() == before
    run(go())


def test_a_delete_that_cannot_be_written_says_why_and_the_voiceprint_stays_listed(tmp_path, monkeypatch):
    configure(tmp_path)
    write_voiceprints(tmp_path / "home", ON_THE_DESK, ON_THE_GLASSES)

    def full_disk(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(server_module.waking, "write_json", full_disk)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_json({"type": "voiceprint_delete", "mic": "Glasses"})
            seen = await gather(ws, [], message("notice", level="error"), message("call"))

            assert "no space left" in notices(seen)
            listed = [m for m in seen if message("call")(m)][-1]
            assert [entry["mic"] for entry in listed["voiceprints"]] == ["Desk mic", "Glasses"]
    run(go())


def test_of_two_deletes_at_once_while_voice_authentication_is_on_exactly_one_is_refused_as_the_last_voiceprint(
        tmp_path, monkeypatch):
    configure(tmp_path, record_auth=True)
    write_voiceprints(tmp_path / "home", ON_THE_DESK, ON_THE_GLASSES)
    write = server_module.waking.write_entries
    first_writing, another_writing = threading.Event(), threading.Event()

    def held_until_another_writes_or_a_second_passes(*args):
        if first_writing.is_set():
            another_writing.set()
        else:
            first_writing.set()
            another_writing.wait(1)
        write(*args)

    monkeypatch.setattr(server_module.waking, "write_entries", held_until_another_writes_or_a_second_passes)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            other, _ = await window(c)
            await ws.send_json({"type": "voiceprint_delete", "mic": "Desk mic"})
            await other.send_json({"type": "voiceprint_delete", "mic": "Glasses"})
            seen = await round_trip(server, ws)
            await round_trip(server, other)
            seen += await round_trip(server, ws)

            refused = [m for m in seen if message("notice")(m) and "last voiceprint was not deleted" in m["text"]]
            assert len(refused) == 1 and len(saved_voiceprints(tmp_path)) == 1
    run(go())


def test_the_older_unnamed_voiceprint_can_be_deleted(tmp_path):
    configure(tmp_path)
    path = tmp_path / "home" / ".config" / "orb" / "voiceprint" / "fake.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"engine": "fake", "vector": [1.0, 0.0, 0.0, 0.0]}), encoding="utf-8")

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ws.send_json({"type": "voiceprint_delete", "mic": ""})
            seen = await gather(ws, [], message("call"))

            assert [m for m in seen if message("call")(m)][-1]["voiceprints"] == []
            assert saved_voiceprints(tmp_path) == []
    run(go())


@pytest.mark.parametrize("only_the_users_voice, left", [(True, [ON_THE_DESK]), (False, [])],
                         ids=["answering-only-to-the-user", "answering-to-anyone"])
def test_during_a_call_the_last_voiceprint_stays_only_if_the_call_answers_only_to_the_users_voice(
        tmp_path, only_the_users_voice, left):
    configure(tmp_path, record_auth=only_the_users_voice)
    write_voiceprints(tmp_path / "home", ON_THE_DESK)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "voiceprint_delete", "mic": "Desk mic"})
            seen = await gather(ws, [], message("call"))

            assert saved_voiceprints(tmp_path) == left
            assert ("last voiceprint was not deleted" in notices(seen)) is only_the_users_voice
            assert server.call is not None and server.call.voice_auth is only_the_users_voice
    run(go())


def test_the_last_voiceprint_stays_while_the_running_call_needs_it_though_the_saved_setting_was_unticked_elsewhere(tmp_path):
    configure(tmp_path, record_auth=True)
    write_voiceprints(tmp_path / "home", ON_THE_DESK)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            write_record(tmp_path / "home", Record(voice_auth=False, echo_passed=()))
            await ws.send_json({"type": "voiceprint_delete", "mic": "Desk mic"})
            seen = await gather(ws, [], message("call"))

            assert saved_voiceprints(tmp_path) == [ON_THE_DESK]
            assert "last voiceprint was not deleted" in notices(seen)
    run(go())


def test_a_call_that_starts_while_a_reply_is_playing_says_the_microphone_has_no_voiceprint(tmp_path):
    configure(tmp_path, record_auth=True, pairs=(Pair("Glasses", "Speakers"),))
    write_voiceprints(tmp_path / "home", ON_THE_DESK)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await reply_playing(server, c, ws)
            assert server.state == "speaking"

            seen = await join(server, ws, "Glasses")

            assert server.call is not None and says_there_is_no_voiceprint_here(seen)
    run(go())


@pytest.mark.parametrize("wake_word, record_auth, said", [
    pytest.param(True, False, "the wake word and calls answer to it from now on", id="the-wake-word-running-with-voice-auth"),
    pytest.param(False, True, "calls answer to it from now on; the wake word does not use it",
                 id="only-my-voice-already-ticked"),
    pytest.param(False, False,
                 'it is used once "answer only to my voice" is ticked under Calls; the wake word does not use it',
                 id="not-ticked"),
])
def test_the_notice_after_enrolling_names_the_microphone_and_says_what_will_use_it(tmp_path, wake_word, record_auth, said):
    configure(tmp_path, record_auth=record_auth)

    async def go():
        waker = waker_for(voice_auth=True, home=tmp_path / "home", voiceprint="fake") if wake_word else None
        server = server_for(tmp_path, waker=waker)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await enrolling_from_the_window(server, ws)
            await read_phrases(server, ws, "Default - Desk mic", range(1, 5))
            await read_phrase(server, ws, "Default - Desk mic")

            (told,) = [m for m in await gather(ws, [], about_enrollment) if about_enrollment(m)]

            assert told["text"] == f"voiceprint enrolled for Desk mic; {said}"
    run(go())


async def moved_to(server, ws, mic):
    await ws.send_json({"type": "call_devices", "input": mic, "output": "Speakers"})
    return says_there_is_no_voiceprint_here(await round_trip(server, ws))


def test_the_no_voiceprint_notice_is_not_repeated_when_the_same_microphone_drops_and_comes_back(tmp_path):
    mics = ("Desk mic", "Glasses")
    configure(tmp_path, record_auth=True, pairs=tuple(Pair(mic, "Speakers") for mic in mics))
    write_voiceprints(tmp_path / "home", ON_THE_DESK)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await join(server, ws, "Desk mic")

            assert await moved_to(server, ws, "Glasses")
            assert not await moved_to(server, ws, "")
            assert not await moved_to(server, ws, "Glasses")
            assert not await moved_to(server, ws, "Desk mic")
            assert await moved_to(server, ws, "Glasses")
    run(go())


def test_a_turn_that_ends_while_a_finished_sentence_is_being_judged_leaves_the_orb_transcribing(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path, stt_text="run the tests")
        async with await client_for(server) as c:
            ws = await in_a_call(server, c)
            await ws.send_json({"type": "ask", "active": True, "text": "hi"})
            await wait_for(lambda: server.link.sent)
            entered, release = held_transcription(server)
            seen = await utter(server, ws, clock)
            await wait_for(entered.is_set, ENGINE_WAIT_S)

            await c.post("/ended", params={"token": TOKEN}, json={"req": server.link.sent[0][1]})
            seen += await round_trip(server, ws)
            try:
                assert states(seen)[-1] == server.state == "transcribing"
            finally:
                release.set()
            await wait_for(lambda: len(server.link.sent) == 2, ENGINE_WAIT_S)
    run(go())


def sounded(name):
    return message("sound", name=name)


async def working_on_a_request(server, ws):
    await ws.send_json({"type": "ask", "active": True, "text": "hi", "speak": False})
    await wait_for(lambda: server.link.sent)


def test_a_call_sounds_again_and_again_while_the_agent_works_and_stops_once_it_is_done(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await working_on_a_request(server, ws)

            seen = await mic_open_for(server, ws, clock, 18.0)
            assert len([m for m in seen if sounded("working")(m)]) == 2
            assert server.state == "thinking"

            await c.post("/reply", params={"token": TOKEN}, json={"req": server.link.sent[-1][1], "text": "Done."})
            await wait_for(lambda: server.state == "idle")
            seen = await mic_open_for(server, ws, clock, 18.0)
            assert not any(sounded("working")(m) for m in seen)
    run(go())


def a_turn_typed_in_the_terminal_is_running(server):
    server.session = {**server.session, "busy": True}


def a_typed_command_is_running(server):
    server.typed_command = "compact"


def the_orbs_voice_is_off(server):
    server.voice = False
    a_turn_typed_in_the_terminal_is_running(server)


@pytest.mark.parametrize("arrange, sounds", [
    (a_turn_typed_in_the_terminal_is_running, True), (a_typed_command_is_running, True), (the_orbs_voice_is_off, False),
    (lambda server: None, False),
])
def test_a_call_sounds_work_only_while_there_is_some_and_the_orb_is_not_silenced(tmp_path, clock, arrange, sounds):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            arrange(server)
            seen = await mic_open_for(server, ws, clock, 10.0)
            assert any(sounded("working")(m) for m in seen) is sounds
    run(go())


def test_no_work_is_sounded_over_the_user_speaking(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            a_turn_typed_in_the_terminal_is_running(server)
            await the_user_speaking(server, c, ws, clock)
            clock.advance(10.0)
            await clock.checked(server)
            seen = await round_trip(server, ws)
            assert not any(sounded("working")(m) for m in seen)
    run(go())


def test_a_permission_prompt_in_a_call_is_chimed_shown_and_spoken_once_each(tmp_path, clock):
    configure(tmp_path)
    notice = "Fake Agent asked for your permission to run a command. Check the screen."

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await clock.checked(server)
            await working_on_a_request(server, ws)

            for asked_at in (1, 2):
                server.link.asking_now = Ask("Bash", "digest", asked_at, False)
                seen = await gather(ws, [], sounded("asking"), message("notice", text=notice), message("speak_end"))
                await ws.send_json({"type": "played"})
                await wait_for(lambda: server.state == "thinking")
                await clock.checked(server)
                seen += await round_trip(server, ws)
                assert [sounded("asking")(m) for m in seen].count(True) == 1
                assert [message("speak_start")(m) for m in seen].count(True) == 1
                assert server.reply_sentences == ["Fake Agent asked for your permission to run a command.",
                                                  "Check the screen."]
    run(go())


def test_an_unanswered_prompt_is_chimed_shown_and_spoken_again_after_a_minute(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await clock.checked(server)
            await working_on_a_request(server, ws)
            server.link.asking_now = Ask("Bash", "digest", 1, False)
            await gather(ws, [], sounded("asking"), message("speak_end"))
            await ws.send_json({"type": "played"})
            await wait_for(lambda: server.state == "thinking")

            seen = await mic_open_for(server, ws, clock, 58.0)
            assert not any_of(seen, sounded("asking"))
            clock.advance(3.0)
            await gather(ws, [], sounded("asking"), message("speak_end"), message(
                "notice", text="Fake Agent may still need your permission to run a command. Check the screen."))
    run(go())


def test_a_prompt_put_while_the_user_speaks_waits_until_they_stop(tmp_path, clock):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            await the_user_speaking(server, c, ws, clock)
            server.link.asking_now = Ask("Bash", "digest", 1, False)
            await clock.checked(server)
            assert not any_of(await round_trip(server, ws), sounded("asking"))
            assert server.state == "listening"

            seen = await mic_open_for(server, ws, clock, 6.0)
            await gather(ws, seen, sounded("asking"))
    run(go())


def test_a_prompt_already_waiting_when_a_call_starts_is_told(tmp_path):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        server.link.asking_now = Ask("AskUserQuestion", "digest", 1, False)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await ask_to_start(ws)
            seen = await gather(ws, [], CALL_ON, message("speak_end"))
            await ws.send_json({"type": "played"})
            await gather(ws, seen, sounded("asking"), lambda m: message("notice")(m) and "question" in m["text"])
    run(go())


def a_reply_is_being_spoken(server, call):
    server.state = "speaking"


def a_reply_is_held_until_the_user_has_spoken(server, call):
    server.speech_held = True


def a_reply_has_not_finished_ending(server, call):
    server.speaking = server.spawn(asyncio.sleep(60))


def what_the_user_said_is_being_judged(server, call):
    call.no_clip_pending.clear()


@pytest.mark.parametrize("arrange", [
    a_reply_is_being_spoken, a_reply_is_held_until_the_user_has_spoken, a_reply_has_not_finished_ending,
    what_the_user_said_is_being_judged])
def test_neither_the_tone_nor_a_prompt_is_sounded_over_a_reply_or_a_clip_being_judged(tmp_path, clock, arrange):
    configure(tmp_path)

    async def go():
        server = server_for(tmp_path)
        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            a_turn_typed_in_the_terminal_is_running(server)
            arrange(server, server.call)
            server.link.asking_now = Ask("Bash", "digest", 1, False)
            clock.advance(10.0)
            await clock.checked(server)
            seen = await round_trip(server, ws)
            assert not any_of(seen, sounded("asking")) and not any_of(seen, sounded("working"))
            if server.speaking:
                server.speaking.cancel()
            server.speech_held = False
            server.call.no_clip_pending.set()
    run(go())


def test_a_call_that_ends_while_the_prompt_is_looked_up_sounds_nothing_more(tmp_path, clock):
    configure(tmp_path)
    looking, release = threading.Event(), threading.Event()

    async def go():
        server = server_for(tmp_path)

        def asking():
            looking.set()
            assert release.wait(ENGINE_WAIT_S)
            return Ask("Bash", "digest", 1, False)

        async with await client_for(server) as c:
            ws, _ = await window(c)
            await start_call(server, ws)
            a_turn_typed_in_the_terminal_is_running(server)
            server.link.asking = asking
            await wait_for(looking.is_set)
            watch = next(task for task in server.tasks if task.get_coro().__name__ == "watch_call")
            clock.advance(10.0)
            await server.end_call(server.call)
            release.set()
            await asyncio.wait_for(watch, ENGINE_WAIT_S)
            seen = await round_trip(server, ws)
            assert any_of(seen, END_SOUND)
            assert not any_of(seen, sounded("asking")) and not any_of(seen, sounded("working"))
    run(go())

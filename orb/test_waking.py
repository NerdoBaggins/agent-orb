import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from orb import waking
from orb.audio import SAMPLE_RATE
from orb.waking import (LastKept, WakeOff, build, delete_voiceprint, load_voiceprints, save_voiceprint,
                        voiceprint_path)


def frame(first=0.0, second=0.0, third=0.0):
    f = np.zeros(1280, dtype=np.float32)
    f[0], f[1], f[2] = first, second, third
    return f


HOT, SPEECH, QUIET = frame(first=1.0), frame(second=1.0), frame()
FIRST_VOICE, SECOND_VOICE, THIRD_VOICE = [1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 1.0, 0.0, 0.0]
SAID_BY_FIRST, SAID_BY_SECOND, SAID_BY_THIRD = frame(third=0.1), frame(third=0.6), frame(third=0.3)


def fake_section(**kw):
    return {"engine": "fake", "model": "hey_jarvis", "vad": "fake", "voiceprint": "fake", **kw}


def write_voiceprints(home, *entries, made="2026-03-04T05:07:00+00:00"):
    path = voiceprint_path(home, "fake")
    path.parent.mkdir(parents=True, exist_ok=True)
    listed = [{"mic": mic, "made": made, "vector": vector} for mic, vector in entries]
    path.write_text(json.dumps({"engine": "fake", "voiceprints": listed}), encoding="utf-8")
    return path


def kept(home):
    return [(entry.mic, entry.vector) for entry in load_voiceprints(home, "fake")]


def accepted(waker, *said):
    return [waker.authorized(clip)[0] for clip in said]


# ---- building the waker from config ----

def test_no_wake_section_means_no_waker(tmp_path):
    assert build(None, tmp_path) is None


def test_a_waker_is_built_from_the_fake_engines_and_describes_its_phrase(tmp_path):
    waker = build(fake_section(model="hey_jarvis"), tmp_path)
    try:
        assert waker.describe() == {"phrase": "hey jarvis", "model": "hey_jarvis", "voice_auth": False, "reason": None}
    finally:
        waker.close()


def test_building_the_waker_passes_what_each_of_its_engines_says_to_the_report(tmp_path):
    said = []
    save_voiceprint(tmp_path, "fake", "Desk mic", FIRST_VOICE)
    waker = build(fake_section(voice_auth=True), tmp_path, report=said.append)
    waker.close()
    assert sorted(said) == ["loading the fake vad engine", "loading the fake voiceprint engine", "loading the fake wake engine"]


def test_bad_settings_keep_the_wake_word_off_with_the_reason(tmp_path):
    with pytest.raises(WakeOff, match="wake.threshold must be a finite non-negative number"):
        build(fake_section(threshold="x"), tmp_path)


def test_a_missing_wake_engine_keeps_the_wake_word_off_naming_it(tmp_path):
    with pytest.raises(WakeOff, match="no wake engine named 'nope'"):
        build(fake_section(engine="nope"), tmp_path)


def test_a_refused_wake_engine_turns_the_wake_word_off_with_the_text(tmp_path):
    folder = tmp_path / ".config" / "voice-engines" / "wake" / "old"
    folder.mkdir(parents=True)
    (folder / "engine.json").write_text(json.dumps({"name": "old", "version": "1", "kind": "wake", "run": ["x"]}), encoding="utf-8")
    with pytest.raises(WakeOff) as off:
        build(fake_section(engine="old"), tmp_path)
    assert str(off.value) == (f'{folder / "engine.json"} has no "protocol": 2. This orb speaks engine protocol 2: update the engine to it '
                              '(README, Speech engines, Writing one), then add "protocol": 2 to engine.json.')


def test_a_wake_engine_that_fails_to_load_is_not_replaced_by_anything(tmp_path):
    with pytest.raises(WakeOff, match="fake wake was told to fail"):
        build(fake_section(fail=True), tmp_path)


def test_voice_auth_with_no_voiceprint_keeps_the_wake_word_off_and_says_where_to_enroll(tmp_path):
    with pytest.raises(WakeOff, match="no voiceprint is enrolled for fake.*Calls"):
        build(fake_section(voice_auth=True), tmp_path)


def test_voice_auth_with_a_voiceprint_builds_and_loads_the_voiceprint_engine(tmp_path):
    save_voiceprint(tmp_path, "fake", "Desk mic", SECOND_VOICE)
    waker = build(fake_section(voice_auth=True), tmp_path)
    try:
        assert waker.voiceprint is not None
        assert waker.describe()["voice_auth"] is True
    finally:
        waker.close()


def test_each_microphone_keeps_its_own_voiceprint_listed_by_name_without_case(tmp_path):
    for mic, vector in (("Studio", FIRST_VOICE), ("airpods", SECOND_VOICE), ("Desk", THIRD_VOICE)):
        path = save_voiceprint(tmp_path, "fake", mic, vector)
    assert path == voiceprint_path(tmp_path, "fake") and path.parent.parent.name == "orb"
    assert kept(tmp_path) == [("airpods", SECOND_VOICE), ("Desk", THIRD_VOICE), ("Studio", FIRST_VOICE)]

    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    save_voiceprint(tmp_path, "fake", "Desk", FIRST_VOICE)

    assert kept(tmp_path) == [("airpods", SECOND_VOICE), ("Desk", FIRST_VOICE), ("Studio", FIRST_VOICE)]
    made = datetime.fromisoformat(load_voiceprints(tmp_path, "fake")[1].made)
    assert before <= made <= datetime.now(timezone.utc) + timedelta(seconds=1)

    delete_voiceprint(tmp_path, "fake", "Desk")

    assert kept(tmp_path) == [("airpods", SECOND_VOICE), ("Studio", FIRST_VOICE)]


def test_voiceprints_are_listed_by_the_microphone_name_shown_without_case(tmp_path):
    write_voiceprints(tmp_path, *((mic, FIRST_VOICE) for mic in
                                  ("USB mic", "Default - Ray-Ban", "webcam", "", "MacBook mic", "Default - airpods")))

    assert [mic for mic, _ in kept(tmp_path)] == [
        "Default - airpods", "MacBook mic", "Default - Ray-Ban", "", "USB mic", "webcam"]


def test_enrolling_a_microphone_again_dates_its_voiceprint_to_now(tmp_path):
    write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE), made="2020-03-04T05:07:00+00:00")
    before = datetime.now(timezone.utc) - timedelta(seconds=1)

    save_voiceprint(tmp_path, "fake", "Desk mic", SECOND_VOICE)

    (saved,) = load_voiceprints(tmp_path, "fake")
    assert before <= datetime.fromisoformat(saved.made) <= datetime.now(timezone.utc) + timedelta(seconds=1)


def test_a_save_and_a_delete_at_the_same_moment_lose_neither_change(tmp_path, monkeypatch):
    write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE), ("Glasses", SECOND_VOICE))
    write = waking.write_entries
    saving, deleted = threading.Event(), threading.Event()

    def the_save_held_until_the_delete_is_done_or_a_second_passes(*args):
        if not saving.is_set():
            saving.set()
            deleted.wait(1)
        write(*args)

    def delete():
        delete_voiceprint(tmp_path, "fake", "Desk mic")
        deleted.set()

    monkeypatch.setattr(waking, "write_entries", the_save_held_until_the_delete_is_done_or_a_second_passes)
    with ThreadPoolExecutor(max_workers=2) as pool:
        save = pool.submit(save_voiceprint, tmp_path, "fake", "Webcam", THIRD_VOICE)
        assert saving.wait(5)
        removal = pool.submit(delete)
        save.result(5), removal.result(5)

    assert kept(tmp_path) == [("Glasses", SECOND_VOICE), ("Webcam", THIRD_VOICE)]


@pytest.mark.parametrize("content", [None, "{nope", "[1]", '{"engine": "fake", "voiceprints": 5}'],
                         ids=["missing", "not-json", "not-an-object", "not-a-list"])
def test_a_missing_or_damaged_voiceprint_file_holds_no_voiceprint(tmp_path, content):
    path = voiceprint_path(tmp_path, "fake")
    if content is not None:
        path.parent.mkdir(parents=True)
        path.write_text(content, encoding="utf-8")
    assert load_voiceprints(tmp_path, "fake") == []


def test_an_older_one_vector_file_is_an_unnamed_microphones_voiceprint_and_is_kept_when_another_is_added(tmp_path):
    path = voiceprint_path(tmp_path, "fake")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"engine": "fake", "vector": SECOND_VOICE}), encoding="utf-8")
    written = datetime(2020, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    os.utime(path, (written.timestamp(), written.timestamp()))

    (old,) = load_voiceprints(tmp_path, "fake")

    assert (old.mic, old.vector) == ("", SECOND_VOICE)
    assert datetime.fromisoformat(old.made).utcoffset() is not None and datetime.fromisoformat(old.made) == written
    waker = build(fake_section(voice_auth=True), tmp_path)
    try:
        assert accepted(waker, SAID_BY_SECOND, SAID_BY_FIRST) == [True, False]

        save_voiceprint(tmp_path, "fake", "Desk mic", FIRST_VOICE)

        added, first = load_voiceprints(tmp_path, "fake")
        assert first == old and (added.mic, added.vector) == ("Desk mic", FIRST_VOICE)
        assert accepted(waker, SAID_BY_SECOND, SAID_BY_FIRST) == [True, True]
    finally:
        waker.close()


@pytest.mark.parametrize("malformed", [
    "nonsense",
    {"made": "2026-03-04T05:07:00+00:00", "vector": [1.0]},
    {"mic": "Broken", "vector": [1.0]},
    {"mic": "Broken", "made": "2026-03-04T05:07:00+00:00", "vector": "x"},
    {"mic": "Broken", "made": "2026-03-04T05:07:00+00:00", "vector": []},
    {"mic": "Broken", "made": "2026-03-04T05:07:00+00:00", "vector": ["a"]},
], ids=["not-an-object", "no-mic", "no-time", "a-vector-that-is-no-list", "an-empty-vector", "a-vector-of-words"])
def test_a_malformed_entry_is_not_read_or_counted_as_the_one_to_keep_and_survives_a_save(tmp_path, malformed):
    path = write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["voiceprints"].insert(0, malformed)
    path.write_text(json.dumps(data), encoding="utf-8")

    assert kept(tmp_path) == [("Desk mic", FIRST_VOICE)]
    with pytest.raises(LastKept):
        delete_voiceprint(tmp_path, "fake", "Desk mic", fewest=1)

    save_voiceprint(tmp_path, "fake", "Glasses", SECOND_VOICE)

    assert malformed in json.loads(path.read_text(encoding="utf-8"))["voiceprints"]
    assert kept(tmp_path) == [("Desk mic", FIRST_VOICE), ("Glasses", SECOND_VOICE)]


@pytest.mark.parametrize("other_length", [[1.0, 0.0], [1.0, 0.0, 0.0, 0.0, 0.0, 0.0]], ids=["shorter", "longer"])
def test_a_voiceprint_of_another_length_than_the_clips_vector_is_left_out_of_the_match(tmp_path, other_length):
    write_voiceprints(tmp_path, ("Odd", other_length))
    waker = build(fake_section(voice_auth=True), tmp_path)
    try:
        assert accepted(waker, SAID_BY_FIRST) == [False]

        write_voiceprints(tmp_path, ("Odd", other_length), ("Desk mic", FIRST_VOICE))

        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [True, False]
    finally:
        waker.close()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no POSIX file modes")
def test_the_voiceprint_file_is_the_users_only(tmp_path):
    path = save_voiceprint(tmp_path, "fake", "Desk mic", FIRST_VOICE)
    assert (path.stat().st_mode & 0o077) == 0


# ---- the waker's decisions with the fake engines ----

@pytest.fixture
def waker(tmp_path):
    w = build(fake_section(model="hey_jarvis", silence_s=0.2, prespeech_s=1.0, follow_up_s=2.0), tmp_path)
    yield w
    w.close()


def test_two_hot_frames_fire_and_the_recording_starts_with_the_prebuffer(waker):
    assert waker.idle_frame(frame(third=0.7), 0.0) is None
    assert waker.idle_frame(HOT, 0.08) is None
    assert waker.idle_frame(HOT, 0.16) == "fired"
    assert waker.recording is not None and waker.recording.frames[0][2] == np.float32(0.7)


def test_the_recording_ends_on_silence_after_speech_and_take_resets(waker):
    waker.idle_frame(HOT, 0.0), waker.idle_frame(HOT, 0.08)
    assert waker.recording_frame(SPEECH, 0.2) is None
    assert waker.recording_frame(QUIET, 0.3) is None
    assert waker.recording_frame(QUIET, 0.45) == "ended"
    samples = waker.take()
    assert samples.size == 5 * 1280 and waker.recording is None


def test_a_recording_with_no_speech_is_nothing(waker):
    waker.idle_frame(HOT, 0.0), waker.idle_frame(HOT, 0.08)
    assert waker.recording_frame(QUIET, 0.5) is None
    assert waker.recording_frame(QUIET, 1.1) == "nothing"


def test_speech_in_the_follow_up_window_starts_a_recording_without_the_wake_word(waker):
    waker.follow_up.open(10.0)
    assert waker.idle_frame(QUIET, 10.5) is None
    assert waker.idle_frame(SPEECH, 11.0) == "follow_up"
    assert waker.recording.speech_started is True
    assert waker.follow_up.is_open(11.1) is False


def test_outside_the_follow_up_window_speech_alone_does_not_start_a_recording(waker):
    waker.follow_up.open(10.0)
    assert waker.idle_frame(SPEECH, 12.5) is None and waker.recording is None


def test_inside_the_follow_up_window_the_wake_phrase_is_speech_like_any_other(waker):
    waker.follow_up.open(10.0)
    assert waker.idle_frame(HOT, 10.0) is None and waker.recording is None
    assert waker.idle_frame(frame(first=1.0, second=1.0), 10.08) == "follow_up"


def test_cancel_drops_the_recording(waker):
    waker.idle_frame(HOT, 0.0), waker.idle_frame(HOT, 0.08)
    waker.cancel()
    assert waker.recording is None


def test_without_voice_auth_every_clip_is_authorized(waker):
    assert waker.authorized(np.zeros(SAMPLE_RATE, dtype=np.float32)) == (True, None)


def test_the_wake_word_accepts_a_voice_matching_any_microphones_voiceprint_and_no_other(tmp_path):
    write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE), ("Glasses", SECOND_VOICE))
    waker = build(fake_section(voice_auth=True), tmp_path)
    try:
        assert waker.authorized(SAID_BY_FIRST) == (True, pytest.approx(1.0))
        assert waker.authorized(SAID_BY_SECOND) == (True, pytest.approx(1.0))
        assert waker.authorized(SAID_BY_THIRD) == (False, pytest.approx(0.0))
    finally:
        waker.close()


def test_a_running_wake_word_follows_voiceprints_added_and_deleted_in_the_file(tmp_path):
    path = write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE))
    waker = build(fake_section(voice_auth=True), tmp_path)
    try:
        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [True, False]

        write_voiceprints(tmp_path, ("Desk mic", FIRST_VOICE), ("Glasses", SECOND_VOICE))
        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [True, True]

        write_voiceprints(tmp_path, ("Glasses", SECOND_VOICE))
        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [False, True]

        write_voiceprints(tmp_path)
        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [False, False]

        path.write_text("{nope", encoding="utf-8")
        assert accepted(waker, SAID_BY_FIRST, SAID_BY_SECOND) == [False, False]
    finally:
        waker.close()


def test_strip_takes_the_phrase_off_the_front_of_what_was_heard(waker):
    assert waker.strip("Hey Jarvis, open the board") == "open the board"


@pytest.mark.parametrize("engine", ["../evil", "{tmp}/abs/evil", "a/b"])
def test_a_voiceprint_file_is_named_only_after_a_plain_engine_name(tmp_path, engine):
    engine = engine.format(tmp=tmp_path)
    with pytest.raises(ValueError, match="not a plain folder name"):
        save_voiceprint(tmp_path, engine, "Desk mic", [1.0])
    assert not any(tmp_path.rglob("*.json"))

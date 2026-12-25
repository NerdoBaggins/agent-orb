import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from orb import call
from orb.call import Pair, PromptNews, PromptWatch, Record, WorkingPulse, prompt_notice
from orb.calling import read_record, write_record
from orb.config import ConfigError
from orb.state import Ask, config_root


def record_path(home):
    return config_root(home) / "call.json"


def holding(content: bytes):
    return lambda path: path.write_bytes(content)


def holding_json(data):
    return holding(json.dumps(data).encode("utf-8"))


def test_the_machine_record_starts_with_nothing_passed_or_answered_and_reads_back_what_is_written(tmp_path):
    assert read_record(tmp_path) == Record(voice_auth=None, echo_passed=())
    pairs = (Pair(input="Built-in Microphone", output="Built-in Speakers"), Pair(input="Headset", output="Headphones"))
    listed = [{"input": "Built-in Microphone", "output": "Built-in Speakers"}, {"input": "Headset", "output": "Headphones"}]

    write_record(tmp_path, Record(voice_auth=None, echo_passed=pairs))
    assert json.loads(record_path(tmp_path).read_text(encoding="utf-8")) == {"echo_passed": listed}
    assert read_record(tmp_path) == Record(voice_auth=None, echo_passed=pairs)

    write_record(tmp_path, Record(voice_auth=False, echo_passed=pairs))
    assert json.loads(record_path(tmp_path).read_text(encoding="utf-8")) == {"voice_auth": False, "echo_passed": listed}
    assert read_record(tmp_path) == Record(voice_auth=False, echo_passed=pairs)

    holding_json({"voice_auth": True})(record_path(tmp_path))
    assert read_record(tmp_path) == Record(voice_auth=True, echo_passed=())


@pytest.mark.parametrize("damage", [
    pytest.param(holding(b"{nope"), id="not-json"),
    pytest.param(holding(b""), id="empty-file"),
    pytest.param(holding(b"\xff\xfe\x00"), id="not-utf8"),
    pytest.param(Path.mkdir, id="cannot-be-read"),
    pytest.param(holding_json([]), id="not-an-object"),
    pytest.param(holding_json({"voice_auth": "false"}), id="voice-auth-a-string"),
    pytest.param(holding_json({"voice_auth": 0}), id="voice-auth-a-number"),
    pytest.param(holding_json({"voice_auth": None}), id="voice-auth-null"),
    pytest.param(holding_json({"echo_passed": {}}), id="passed-not-a-list"),
    pytest.param(holding_json({"echo_passed": ["Built-in"]}), id="pair-not-an-object"),
    pytest.param(holding_json({"echo_passed": [{"output": "Speakers"}]}), id="input-missing"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic"}]}), id="output-missing"),
    pytest.param(holding_json({"echo_passed": [{"input": 1, "output": "Speakers"}]}), id="input-a-number"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic", "output": None}]}), id="output-null"),
    pytest.param(holding_json({"echo_passed": [{"input": "", "output": "Speakers"}]}), id="input-empty"),
    pytest.param(holding_json({"echo_passed": [{"input": "Mic", "output": ""}]}), id="output-empty"),
])
def test_a_damaged_machine_record_is_an_error_naming_the_file(tmp_path, damage):
    path = record_path(tmp_path)
    path.parent.mkdir(parents=True)
    damage(path)
    with pytest.raises(ConfigError) as e:
        read_record(tmp_path)
    assert str(path) in str(e.value)


@pytest.mark.parametrize("size", [1, 100, 480, 1280, 4900])
def test_audio_arriving_in_chunks_of_any_size_comes_out_as_whole_30ms_windows_in_order(size):
    audio = np.arange(4900, dtype=np.float32)
    windows = call.Windows()
    cut = [window for start in range(0, audio.size, size) for window in windows.cut(audio[start:start + size])]
    assert [window.size for window in cut] == [480] * 10
    np.testing.assert_array_equal(np.concatenate(cut), audio[:4800])

    (completed,) = windows.cut(np.arange(4900, 5280, dtype=np.float32))
    np.testing.assert_array_equal(completed, np.arange(4800, 5280, dtype=np.float32))


def test_speech_is_taken_to_have_begun_after_150_ms_of_consecutive_speech_and_not_before():
    onset = call.Onset()
    broken_runs = [0.9] * 4 + [0.49] + [0.9] * 4 + [0.0]
    assert not any([onset.fed(speech_p) for speech_p in broken_runs])
    assert [onset.fed(0.5) for _ in range(5)] == [False] * 4 + [True]


@pytest.mark.parametrize("window, scored", [
    pytest.param(np.zeros(480, dtype=np.float32), 0.0, id="digital-silence"),
    pytest.param(np.full(480, 10 ** (-78 / 20), dtype=np.float32), 0.0, id="far-below"),
    pytest.param(np.full(480, 10 ** (-70.1 / 20), dtype=np.float32), 0.0, id="just-below"),
    pytest.param(np.full(480, 10 ** (-69.9 / 20), dtype=np.float32), 0.9, id="just-above"),
    pytest.param(np.full(480, -(10 ** (-39 / 20)), dtype=np.float32), 0.9, id="a-quiet-voice"),
])
def test_a_window_quieter_than_the_floor_is_never_speech_whatever_the_detector_scored(window, scored):
    assert call.speech_score(window, 0.9) == scored


REPLY = ("All done.",
         "The build finished without any errors.",
         "All forty tests passed on the first try.",
         "Do you want the red theme or the blue one?",
         "I can also update the changelog afterwards.")
ASKING = 3


@pytest.mark.parametrize("text, verdict", [
    ("", "NO_WORDS"), ("  ", "NO_WORDS"), ("...", "NO_WORDS"), ("Uh.", "NO_WORDS"), ("um", "NO_WORDS"),
    ("Hum.", "NO_WORDS"), ("Hmm...", "NO_WORDS"), ("Um, uh.", "NO_WORDS"),
    ("All forty tests passed on the first try.", "ECHO"), ("all done", "ECHO"), ("tests passed on the first", "ECHO"),
    ("Okay.", "ACKNOWLEDGEMENT"), ("OK", "ACKNOWLEDGEMENT"), ("O.K.", "ACKNOWLEDGEMENT"), ("Yeah.", "ACKNOWLEDGEMENT"),
    ("RIGHT!", "ACKNOWLEDGEMENT"),
    ("Mm-hm.", "ACKNOWLEDGEMENT"), ("Mm-hmm", "ACKNOWLEDGEMENT"), ("Mhm.", "ACKNOWLEDGEMENT"),
    ("mm hm", "ACKNOWLEDGEMENT"), ("M-M-H-M.", "ACKNOWLEDGEMENT"), ("Uh-huh.", "ACKNOWLEDGEMENT"),
    ("uh huh", "ACKNOWLEDGEMENT"), ("U-H-H-U-H", "ACKNOWLEDGEMENT"),
    ("Stop.", "STOP"), ("STOP!", "STOP"), ("Stop, stop.", "STOP"), ("Cancel.", "STOP"),
    ("Stop, stop, stop.", "STOP"), ("stop stop stop stop stop", "STOP"), ("Nonstop.", "SPEECH"), ("Stopping.", "SPEECH"),
    ("End call.", "END_CALL"), ("Endcall", "END_CALL"), ("End the call!", "END_CALL"), ("Hang up.", "END_CALL"),
    ("And call.", "END_CALL"), ("And the call.", "END_CALL"), ("End coal.", "END_CALL"), ("And coal.", "END_CALL"),
    ("And cool.", "END_CALL"), ("End cool.", "END_CALL"),
    ("Stop using the old config.", "SPEECH"), ("Please stop.", "SPEECH"), ("Cancel the second build.", "SPEECH"),
    ("End the call handler's retry loop.", "SPEECH"), ("Okay, now run the linter.", "SPEECH"), ("Blue.", "SPEECH"),
    ("Start a new branch.", "SPEECH"), ("Yes.", "SPEECH"),
])
def test_a_transcript_is_judged_as_noise_echo_acknowledgement_a_whole_utterance_command_or_speech(text, verdict):
    reply_that_says_stop = ("Stop.", *REPLY)
    assert call.verdict(text, reply_that_says_stop, ASKING + 1) == call.Verdict[verdict]


@pytest.mark.parametrize("text, asks_to_stop", [
    ("Please stop now.", True), ("STOP it!", True), ("Cancel that.", True), ("Okay, stop.", True),
    ("I am stopping there.", False), ("It rained nonstop.", False), ("The build was cancelled.", False),
    ("Delete the release branch.", False),
])
def test_a_refused_voice_over_a_reply_asks_to_stop_only_with_stop_or_cancel_as_a_whole_word(text, asks_to_stop):
    judged = call.refused_over_a_reply(text, ("All done.",), 0)
    assert judged is (call.Verdict.REFUSED_STOP if asks_to_stop else call.Verdict.REFUSED)


@pytest.mark.parametrize("text, playing, asks_to_stop", [
    pytest.param("to stop", 1, False, id="in-the-sentence-being-played"),
    pytest.param("to stop", 2, False, id="in-the-one-before"),
    pytest.param("to stop", 3, True, id="two-before"),
    pytest.param("to stop", 0, True, id="in-the-one-after"),
    pytest.param("Cancel that.", 1, True, id="the-other-word"),
    pytest.param("to stop", 4, False, id="anywhere-when-no-position-is-reported"),
])
def test_a_refused_voices_stop_does_not_count_when_the_reply_is_saying_that_word(text, playing, asks_to_stop):
    reply = ("Here is how.", "Press the button to stop the music.", "Then wait.", "It takes a moment.")
    judged = call.refused_over_a_reply(text, reply, playing)
    assert judged is (call.Verdict.REFUSED_STOP if asks_to_stop else call.Verdict.REFUSED)


def test_a_refused_voices_stop_does_not_count_when_the_first_sentence_being_played_holds_it():
    reply = ("Press stop.", "Then wait.", "It takes a moment.")
    assert call.refused_over_a_reply("to stop", reply, 0) is call.Verdict.REFUSED


@pytest.mark.parametrize("text, playing, echo", [
    pytest.param("all forty tests passed, on the first try", ASKING, True, id="whole-sentence"),
    pytest.param("All done!", ASKING, True, id="whole-sentence-of-two-words"),
    pytest.param("tests passed on the first", ASKING, True, id="part-of-a-sentence"),
    pytest.param("without any errors all forty tests", ASKING, True, id="run-across-two-sentences"),
    pytest.param("the blue one", ASKING, True, id="part-of-the-sentence-playing"),
    pytest.param("the first try", ASKING, True, id="three-words"),
    pytest.param("first try", ASKING, False, id="two-words"),
    pytest.param("blue", ASKING, False, id="one-word-answer"),
    pytest.param("I want the blue one please", ASKING, False, id="answer-repeating-the-question"),
    pytest.param("all forty tests passed on the first banana mango kiwi", ASKING, True, id="seven-words-in-ten"),
    pytest.param("all forty tests passed on the banana mango kiwi plum", ASKING, False, id="six-words-in-ten"),
    pytest.param("all forty tests passed on the banana", ASKING, False, id="seven-words-one-not-matching"),
    pytest.param("all forty tests passed on the banana mango", ASKING, True, id="eight-words-two-not-matching"),
    pytest.param("all forty chests passed on the first fry", ASKING, True, id="misheard-words"),
    pytest.param("one blue the or theme red", ASKING, False, id="out-of-order"),
    pytest.param("build forty try red one", ASKING, False, id="scattered-not-a-run"),
    pytest.param("update the changelog afterwards", ASKING, False, id="from-a-sentence-not-yet-played"),
    pytest.param("update the changelog afterwards", ASKING + 1, True, id="from-that-sentence-once-playing"),
])
def test_an_echo_is_a_sentence_of_the_reply_or_an_in_order_run_of_what_has_played_whole_if_short_mostly_if_long(
        text, playing, echo):
    assert call.is_echo(text, REPLY, playing) is echo


@pytest.mark.parametrize("playing", [1, 2], ids=["while-the-question-plays", "after-it-has-been-read"])
@pytest.mark.parametrize("text, verdict", [
    ("keep the old branch", "SPEECH"),
    ("don't delete the old branch", "SPEECH"),
    ("yes delete the old branch", "SPEECH"),
    ("delete the old branch please", "SPEECH"),
    ("delete old branch", "SPEECH"),
    ("delete the old branch", "ECHO"),
])
def test_a_short_answer_is_an_echo_only_as_a_run_of_the_questions_words_with_none_added_changed_or_skipped(
        text, verdict, playing):
    question = ("I found an old branch.", "Should I delete the old branch?")
    assert call.verdict(text, question, playing) == call.Verdict[verdict]


def test_a_paused_clip_is_probed_at_300ms_of_quiet_or_800ms_after_the_pause_then_at_each_later_quiet():
    quiet_first = call.Probe(paused_at=0.0)
    assert not quiet_first.due(quiet_s=0.29, now=0.5)
    assert quiet_first.due(quiet_s=0.3, now=0.51)
    assert not quiet_first.due(quiet_s=0.33, now=0.54)
    assert not quiet_first.due(quiet_s=0.0, now=0.9)
    assert not quiet_first.due(quiet_s=0.29, now=1.5)
    assert quiet_first.due(quiet_s=0.3, now=1.51)

    still_talking = call.Probe(paused_at=20.0)
    assert not still_talking.due(quiet_s=0.0, now=20.79)
    assert still_talking.due(quiet_s=0.0, now=20.81)
    assert not still_talking.due(quiet_s=0.0, now=20.84)
    assert not still_talking.due(quiet_s=0.0, now=22.0)
    assert still_talking.due(quiet_s=0.3, now=23.0)

    assert not call.quiet_enough_to_resume(0.14)
    assert call.quiet_enough_to_resume(0.15)


@pytest.mark.parametrize("idle_s", [300, 45])
def test_a_call_goes_idle_the_configured_time_after_the_last_thing_that_held_it(idle_s):
    clock = call.IdleClock(idle_s, now=100.0)
    assert not clock.expired(100.0 + idle_s - 0.1)
    assert clock.expired(100.0 + idle_s)

    clock.active(130.0)
    assert not clock.expired(130.0 + idle_s - 0.1)
    assert clock.expired(130.0 + idle_s)

    for tick in range(1, 4):
        clock.active(130.0 + tick * (idle_s - 1))
    last = 130.0 + 3 * (idle_s - 1)
    assert not clock.expired(last + idle_s - 0.1)
    assert clock.expired(last + idle_s)


@pytest.mark.parametrize("input, output, passed", [
    ("Built-in Microphone", "Built-in Speakers", True),
    ("Headset", "Headphones", True),
    ("Built-in Microphone", "Headphones", False),
    ("Headset", "Built-in Speakers", False),
    ("Built-in Microphone", "External Speakers", False),
    ("USB Microphone", "Built-in Speakers", False),
    ("built-in microphone", "built-in speakers", False),
    ("Built-in Microphone (2)", "Built-in Speakers", False),
])
def test_talk_over_is_allowed_only_for_exactly_a_pair_that_passed_the_echo_test(input, output, passed):
    record = Record(voice_auth=None, echo_passed=(Pair("Built-in Microphone", "Built-in Speakers"),
                                                  Pair("Headset", "Headphones")))
    assert call.talks_over(record, Pair(input, output)) is passed


def test_an_engine_that_restarted_or_failed_is_reported_with_why():
    started = object()

    def engine(kind, process=started, failure=None, fallback_reason=None):
        return SimpleNamespace(kind=kind, process=process, failure=failure, fallback_reason=fallback_reason)

    assert call.engine_trouble(engine("vad"), started) is None
    assert call.engine_trouble(engine("voiceprint"), started) is None
    assert call.engine_trouble(engine("vad", fallback_reason="mine is missing; using silero"), started) is None
    assert "vad" in call.engine_trouble(engine("vad", process=object()), started)
    assert "it timed out" in call.engine_trouble(engine("vad", failure="it timed out"), started)


def test_work_is_sounded_after_each_full_quiet_stretch_of_it():
    pulse = WorkingPulse(100.0)

    due = [pulse.due(True, 100.0 + after) for after in (7.9, 8.0, 8.1, 15.9, 16.0)]

    assert due == [False, True, False, False, True]


def test_anything_else_to_hear_starts_the_quiet_stretch_again():
    pulse = WorkingPulse(100.0)

    assert not pulse.due(False, 107.0)
    assert not pulse.due(True, 114.9)
    assert pulse.due(True, 115.0)


def put(at, by_subagent=False):
    return Ask("Bash", "digest", at, by_subagent)


def test_a_prompt_is_told_as_it_is_put_then_after_a_minute_then_after_twice_as_long_each_time():
    watch = PromptWatch()

    told = {at: watch.news(put("asked"), at) for at in (101.0, 160.9, 161.0, 280.9, 281.0, 520.9, 521.0)}

    assert {at: news for at, news in told.items() if news} == {
        101.0: PromptNews.ASKED, 161.0: PromptNews.MAYBE_WAITING, 281.0: PromptNews.MAYBE_WAITING,
        521.0: PromptNews.MAYBE_WAITING}


def test_a_new_prompt_is_told_at_once_and_its_reminders_start_over():
    watch = PromptWatch()
    for at in (101.0, 161.0):
        watch.news(put("first"), at)

    assert [watch.news(put("second"), at) for at in (170.0, 229.9, 230.0)] == [
        PromptNews.ASKED, None, PromptNews.MAYBE_WAITING]


def test_an_answered_prompt_is_not_reminded_of():
    watch = PromptWatch()
    watch.news(put("asked"), 101.0)

    assert watch.news(None, 200.0) is None


def test_a_subagents_prompt_is_told_once():
    watch = PromptWatch()

    assert [watch.news(put("asked", by_subagent=True), at) for at in (101.0, 161.0, 1000.0)] == [PromptNews.ASKED, None, None]


COMMAND = "asked for your permission to run a command", "need your permission to run a command"
FILE = "asked for your permission to change a file", "need your permission to change a file"


@pytest.mark.parametrize("tool, asked, maybe", [
    ("Bash", *COMMAND), ("PowerShell", *COMMAND), ("Edit", *FILE), ("Write", *FILE), ("NotebookEdit", *FILE),
    ("AskUserQuestion", "asked you a question", "have a question for you"),
    ("ExitPlanMode", "asked you to approve a plan", "have a plan for you to approve"),
    ("mcp__github__create_issue", "asked for your permission to use a tool", "need your permission to use a tool"),
])
def test_the_prompt_notice_names_the_agent_and_what_it_asked_for(tool, asked, maybe):
    assert prompt_notice(PromptNews.ASKED, "Claude Code", tool) == f"Claude Code {asked}. Check the screen."
    assert prompt_notice(PromptNews.MAYBE_WAITING, "Claude Code", tool) == f"Claude Code may still {maybe}. Check the screen."

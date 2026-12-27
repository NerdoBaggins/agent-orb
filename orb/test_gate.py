import json
import os
import sys

import pytest

from orb import gate as gate_module
from orb.gate import CHANNEL_SERVER, Walk, answers, delivered, read_transcript_after, read_transcript_from, walk

PENDING = {"r7"}


def answered(entries, pending, server=CHANNEL_SERVER, start=Walk()):
    return answers(walk(entries, start, server), pending)


def entries_of(path):
    read = read_transcript_after(path, 0, None)
    return read.entries if read else None


def channel_turn(req="r7", server=CHANNEL_SERVER, text="What time is it?"):
    return {"type": "user", "origin": {"kind": "channel", "server": server},
            "message": {"role": "user", "content": f'<channel source="{server}" req="{req}">\n{text}\n</channel>'}}


def typed_turn(text="hello"):
    return {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def assistant(text="done"):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}


def test_custom_title_is_the_last_rename():
    entries = [{"type": "custom-title", "customTitle": "first"}, {"type": "user"},
               {"type": "custom-title", "customTitle": "Kitchen-Laptop"}]
    assert gate_module.custom_title(entries) == "Kitchen-Laptop"


def test_custom_title_is_none_without_a_rename():
    assert gate_module.custom_title([{"type": "user"}, {"type": "custom-title", "customTitle": "  "}]) is None
    assert gate_module.custom_title(None) is None


def test_channel_turn_with_a_pending_request_id_speaks():
    assert answered([channel_turn(), assistant()], PENDING) == "r7"


def test_channel_turn_as_claude_code_writes_it_is_meta_and_still_speaks():
    live = {"parentUuid": None, "isSidechain": False, "type": "user", "isMeta": True, "promptSource": "system",
            "turnOrigin": "peer", "origin": {"kind": "channel", "server": CHANNEL_SERVER},
            "message": {"role": "user", "content": f'<channel source="{CHANNEL_SERVER}" req="r7">\nWhat is 17 times 23?\n</channel>'}}
    assert answered([live, assistant("391.")], PENDING) == "r7"


def test_other_meta_user_entries_are_skipped():
    meta = {"type": "user", "isMeta": True, "message": {"role": "user", "content": "injected context"}}
    assert answered([channel_turn(), assistant(), meta, assistant()], PENDING) == "r7"


def test_walk_goes_back_past_tool_results_skill_injections_and_attachments():
    skill = {"type": "user", "message": {"role": "user", "content": "Base directory for this skill: C:/x\n\nDo things."}}
    entries = [channel_turn(), assistant(), tool_result(), skill,
               {"type": "attachment", "attachment": {"type": "environment"}}, assistant("final")]
    assert answered(entries, PENDING) == "r7"


def test_queued_command_attachment_from_the_channel_speaks():
    attachment = {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "channel", "server": CHANNEL_SERVER},
                                                         "content": f'<channel source="{CHANNEL_SERVER}" req="r7">later</channel>'}}
    assert answered([typed_turn(), assistant(), attachment, assistant()], PENDING) == "r7"


def test_typed_turn_stays_silent():
    assert answered([channel_turn(), assistant(), typed_turn(), assistant()], PENDING) is None


def test_channel_turn_without_a_request_id_stays_silent():
    turn = channel_turn()
    turn["message"]["content"] = f'<channel source="{CHANNEL_SERVER}">no id</channel>'
    assert answered([turn, assistant()], PENDING) is None


def test_turn_from_another_channel_stays_silent():
    assert answered([channel_turn(server="plugin:other:chat"), assistant()], PENDING) is None


def test_request_that_is_not_pending_stays_silent():
    assert answered([channel_turn(req="r1"), assistant()], PENDING) is None
    assert answered([channel_turn(), assistant()], set()) is None


def test_local_command_echo_is_not_a_user_turn():
    echo = typed_turn("<local-command-caveat>…</local-command-caveat>")
    cmd = typed_turn("<command-name>/compact</command-name>")
    assert answered([channel_turn(), assistant(), echo, cmd], PENDING) == "r7"


def test_a_compaction_in_the_middle_of_an_orb_turn_leaves_the_reply_to_the_orb():
    summary = {"type": "user", "isCompactSummary": True, "message": {"role": "user", "content": "This session is being continued"}}
    step = assistant("looking")
    step["message"]["stop_reason"] = "tool_use"
    boundary = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}}
    assert answered([channel_turn(), step, tool_result(), boundary, summary, ended()], PENDING) == "r7"


def test_a_missing_transcript_stays_silent(tmp_path):
    assert answered(entries_of(str(tmp_path / "nope.jsonl")), PENDING) is None
    assert answered(entries_of(None), PENDING) is None



def ended(text="done"):
    entry = assistant(text)
    entry["message"]["stop_reason"] = "end_turn"
    return entry


def notification_turn():
    """How Claude Code writes a background task's notification once the session is idle."""
    return {"type": "user", "origin": {"kind": "task-notification", "producer": "session-task"},
            "message": {"role": "user", "content": "<task-notification>\n<task-id>a1</task-id>\n</task-notification>"}}


def notification_attachment():
    """How it writes one that lands while a turn runs."""
    return {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
                                                 "prompt": "<task-notification>\n<task-id>a1</task-id>"}}


def test_a_notification_after_the_orbs_turn_ended_opens_a_turn_that_is_not_the_orbs():
    assert answered([channel_turn(), ended("Started it."), notification_turn(), ended("It finished.")], PENDING) is None


def test_a_notification_that_lands_mid_turn_leaves_the_turn_to_whoever_opened_it():
    for notice in (notification_attachment(), notification_turn()):
        entries = [channel_turn(), assistant(), tool_result(), notice, ended("All done.")]
        assert answered(entries, PENDING) == "r7"


def test_reading_from_an_offset_returns_only_what_was_written_since(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"n": 1}\n{"n": 2}\n')
    entries, offset = read_transcript_from(str(path), 0)
    assert [e["n"] for e in entries] == [1, 2] and offset == path.stat().st_size
    path.write_text(path.read_text() + '{"n": 3}\n')
    entries, offset = read_transcript_from(str(path), offset)
    assert [e["n"] for e in entries] == [3] and offset == path.stat().st_size


def test_a_last_line_still_being_written_is_left_for_the_next_read(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(b'{"n": 1}\n{"n": 2')
    entries, offset = read_transcript_from(str(path), 0)
    assert [e["n"] for e in entries] == [1] and offset == len(b'{"n": 1}\n')
    path.write_bytes(b'{"n": 1}\n{"n": 2}\n')
    entries, _ = read_transcript_from(str(path), offset)
    assert [e["n"] for e in entries] == [2]


def test_unreadable_lines_are_skipped_and_a_missing_file_is_none(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('nope\n[1]\n{"n": 1}\n')
    assert [e["n"] for e in read_transcript_from(str(path), 0)[0]] == [1]
    assert read_transcript_from(str(tmp_path / "gone.jsonl"), 0) is None and read_transcript_from(None, 0) is None


def typed_mid_turn_queued_command():
    return {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": "human"},
                                                 "prompt": "typed while busy"}}


def test_a_message_typed_while_the_orbs_turn_runs_leaves_the_turn_to_the_orb():
    for typed in (typed_mid_turn_queued_command(), typed_between_steps()):
        assert answered([channel_turn(), assistant(), tool_result(), typed, ended("All done.")], PENDING) == "r7"


def typed_between_steps(text="typed while busy"):
    return {"type": "user", "promptSource": "queued", "origin": {"kind": "human"}, "message": {"role": "user", "content": text}}


def test_a_message_typed_while_the_agent_is_still_writing_leaves_the_turn_to_the_orb():
    writing = assistant("Building the deck now.")
    writing["message"]["stop_reason"] = None
    assert answered([channel_turn(), writing, typed_between_steps(), ended("All done.")], PENDING) == "r7"


def test_messages_typed_in_a_row_between_steps_leave_the_turn_to_the_orb():
    skill = {"type": "user", "isMeta": True, "sourceToolAssistantUUID": "a1", "message": {"role": "user", "content": "Base directory for this skill: x"}}
    snapshot = {"type": "file-history-snapshot"}
    calling = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1"}], "stop_reason": "tool_use"}}
    entries = [channel_turn(), calling, skill, snapshot, typed_between_steps("No"),
               typed_between_steps("Computer is under heavy load"), tool_result(), ended("All done.")]
    assert answered(entries, PENDING) == "r7"


def test_another_channels_message_mid_turn_leaves_the_turn_to_the_orb():
    voice = {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "channel", "server": "jarvis-channel"},
                                                  "content": '<channel source="jarvis-channel">turn the lights off</channel>'}}
    assert answered([channel_turn(), assistant(), tool_result(), voice, ended("All done.")], PENDING) == "r7"


def test_a_message_typed_after_the_orbs_turn_ended_opens_a_turn_that_is_not_the_orbs():
    assert answered([channel_turn(), ended("Started it."), typed_mid_turn_queued_command(), ended("Answered.")], PENDING) is None


def test_a_read_resumed_inside_a_character_of_a_replaced_transcript_still_reads_the_lines_after_it(tmp_path):
    replaced = json.dumps({"type": "user", "message": {"content": "caf\u00e9"}}, ensure_ascii=False).encode() + b"\n"
    inside = replaced.index("\u00e9".encode()) + 1
    path = tmp_path / "t.jsonl"
    path.write_bytes(b" " * (inside - 3) + b"{}\n")
    _, offset = read_transcript_from(str(path), 0)
    path.write_bytes(replaced + json.dumps(channel_turn()).encode() + b"\n")
    entries, _ = read_transcript_from(str(path), offset)
    assert (offset, entries) == (inside, [channel_turn()])


def test_a_walk_for_another_channel_answers_that_channels_request():
    other = "plugin:other:chat"
    ours_mid_turn = {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "channel", "server": CHANNEL_SERVER},
                                                          "content": f'<channel source="{CHANNEL_SERVER}" req="r8">later</channel>'}}
    entries = [channel_turn(server=other), assistant(), ours_mid_turn, ended("All done.")]
    assert answered(entries, {"r7", "r8"}, server=other) == "r7"


def test_another_channels_new_turn_after_an_unclosed_orb_turn_is_not_the_orbs():
    voice = {"type": "user", "promptSource": "system", "isMeta": True, "origin": {"kind": "channel", "server": "jarvis-channel"},
             "message": {"role": "user", "content": '<channel source="jarvis-channel">turn the lights off</channel>'}}
    assert answered([channel_turn(), assistant(), voice, ended("Lights are off.")], PENDING) is None


def test_a_queued_prompt_after_an_unclosed_orb_turn_is_not_the_orbs():
    refused = assistant("I can't help with that.")
    refused["message"]["stop_reason"] = "refusal"
    fresh = {"type": "user", "promptSource": "queued", "origin": {"kind": "human"}, "message": {"role": "user", "content": "a new question"}}
    assert answered([channel_turn(), refused, {"type": "file-history-snapshot"}, fresh, ended("An answer.")], PENDING) is None


PEER_TEXT = 'Another Claude session sent a message:\n<cross-session-message from="s2">\nThe build passed.\n</cross-session-message>'
PEER = {"kind": "peer", "from": "s2", "name": "builder"}


def peer_turn():
    return {"type": "user", "isMeta": True, "turnOrigin": "peer", "promptSource": "system", "origin": PEER,
            "message": {"role": "user", "content": PEER_TEXT}}


def test_another_sessions_message_after_the_orbs_turn_ended_opens_a_turn_that_is_not_the_orbs():
    assert answered([channel_turn(), ended("Started it."), peer_turn(), ended("Noted.")], PENDING) is None


def test_another_sessions_message_mid_turn_leaves_the_turn_to_the_orb():
    queued = {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "isMeta": True,
                                                   "origin": PEER, "prompt": PEER_TEXT}}
    calling = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1"}], "stop_reason": "tool_use"}}
    for running in ([channel_turn(), calling, peer_turn(), tool_result()],
                    [channel_turn(), peer_turn()],
                    [channel_turn(), assistant(), tool_result(), queued]):
        assert answered(running + [ended("All done.")], PENDING) == "r7", running


def test_delivered_names_the_channel_requests_the_session_was_handed_not_ones_only_enqueued():
    enqueued = {"type": "queue-operation", "operation": "enqueue", "content": f'<channel source="{CHANNEL_SERVER}" req="r9">soon</channel>'}
    mid_turn = {"type": "attachment", "attachment": {"type": "queued_command", "origin": {"kind": "channel", "server": CHANNEL_SERVER},
                                                     "prompt": f'<channel source="{CHANNEL_SERVER}" req="r8">later</channel>'}}
    assert delivered([channel_turn(), assistant(), mid_turn, enqueued, channel_turn(server="plugin:other:chat", req="r6")]) == {"r7", "r8"}


def writing(text="Building the deck now."):
    entry = assistant(text)
    entry["message"]["stop_reason"] = None
    return entry


SPLIT_TRANSCRIPTS = [
    ([channel_turn(), assistant(), tool_result(), ended("All done."), ended("And one more thing.")], "r7"),
    ([channel_turn(), writing(), typed_between_steps(), ended("All done.")], "r7"),
    ([channel_turn(), assistant(), tool_result(), typed_mid_turn_queued_command(), ended("All done.")], "r7"),
    ([channel_turn(), ended("Started it."), typed_mid_turn_queued_command(), ended("Answered.")], None),
    ([channel_turn(), ended("Started it."), typed_between_steps(), ended("Answered.")], None),
    ([channel_turn(), assistant(), typed_turn(), ended("Answered.")], None),
    ([typed_turn(), ended("Hi."), channel_turn(), assistant(), ended("Done.")], "r7"),
]


def test_a_walk_resumed_from_where_an_earlier_one_ended_answers_as_a_walk_over_the_whole_transcript():
    for entries, whole in SPLIT_TRANSCRIPTS:
        assert answered(entries, PENDING) == whole
        for k in range(len(entries) + 1):
            assert answered(entries[k:], PENDING, start=walk(entries[:k])) == whole, (entries, k)


def resumed(path, first, rewritten):
    path.write_bytes(first)
    read = gate_module.read_transcript_after(str(path), 0, None)
    path.write_bytes(rewritten)
    return read, gate_module.read_transcript_after(str(path), read.end, read.mark)


def numbered(n, start=0):
    return b"".join(json.dumps({"type": "user", "n": i}).encode() + b"\n" for i in range(start, start + n))


def test_a_transcript_only_appended_to_is_read_on_from_where_the_last_read_ended(tmp_path):
    first, second = resumed(tmp_path / "t.jsonl", numbered(50), numbered(50) + numbered(2, start=50))
    assert (first.restarted, second.restarted, [e["n"] for e in second.entries]) == (False, False, [50, 51])


def test_a_transcript_rewritten_just_before_the_old_offset_is_read_again_from_the_start(tmp_path):
    changed = numbered(48) + numbered(1, start=90) + numbered(1, start=49)
    first, second = resumed(tmp_path / "t.jsonl", numbered(50), changed + numbered(1, start=50))
    assert (second.restarted, len(second.entries)) == (True, 51)


def test_a_transcript_rewritten_at_its_head_with_the_old_tail_kept_is_read_again_from_the_start(tmp_path):
    tail = numbered(50, start=100)
    first, second = resumed(tmp_path / "t.jsonl", numbered(5) + tail, numbered(5, start=5) + tail + numbered(1, start=200))
    assert second.restarted


@pytest.mark.skipif(sys.platform == "win32", reason="Windows refuses to replace a file another handle holds open")
def test_a_transcript_replaced_after_its_mark_is_checked_is_read_as_the_file_that_was_checked(tmp_path, monkeypatch):
    path, other = tmp_path / "t.jsonl", tmp_path / "other.jsonl"
    path.write_bytes(numbered(50))
    first = gate_module.read_transcript_after(str(path), 0, None)
    path.write_bytes(numbered(52))
    other.write_bytes(numbered(902))
    real_open = open

    def open_then_replace(name, *args, **kwargs):
        handle = real_open(name, *args, **kwargs)
        os.replace(other, path) if other.exists() else None
        return handle
    monkeypatch.setattr(gate_module, "open", open_then_replace, raising=False)
    second = gate_module.read_transcript_after(str(path), first.end, first.mark)
    assert (second.restarted, [e["n"] for e in second.entries]) == (False, [50, 51])


def test_a_transcript_that_cannot_be_read_on_resume_is_none(tmp_path):
    assert gate_module.read_transcript_after(str(tmp_path / "gone.jsonl"), 10, "m") is None


def test_a_short_transcript_whose_last_line_was_still_being_written_is_read_on_from_that_line(tmp_path):
    whole = numbered(3)
    first, second = resumed(tmp_path / "t.jsonl", whole[:-8], whole)
    assert (second.restarted, [e["n"] for e in second.entries]) == (False, [2])

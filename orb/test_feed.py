import pytest
from datetime import datetime, timedelta, timezone

from orb.feed import (INTERRUPTED, NOTIFICATION_TURN_GRACE_S, ORB_TAG, RESULT_LIMIT, claude_busy, claude_doing, claude_feed, command_ran_since,
                      copilot_busy, copilot_compacted, copilot_feed, interrupted_since, transcript_turn_since, turn_ended_since, turn_since, unread)
from orb.gate import CHANNEL_SERVER


def user(text, origin=None, meta=False, uid="u"):
    return {"type": "user", "uuid": uid, "timestamp": "t", "isMeta": meta, "origin": origin, "message": {"content": text}}


def assistant(blocks, stop="end_turn", uid="a"):
    return {"type": "assistant", "uuid": uid, "timestamp": "t", "message": {"content": blocks, "stop_reason": stop}}


def result(tool_id):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}}


def call(tool_id="c1", name="Bash", **args):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": args}


TURN_DONE = {"type": "system", "subtype": "turn_duration"}
NOW = datetime(2026, 10, 21, 3, 0, tzinfo=timezone.utc)


def busy(entries):
    return claude_busy(entries, now=NOW)
HUMAN = {"kind": "human"}
ORB = {"kind": "channel", "server": CHANNEL_SERVER}


def test_a_typed_prompt_is_a_you_item_the_orb_did_not_send():
    feed = claude_feed([user("fix the build", HUMAN)])
    assert [(i["kind"], i["text"], i["orb"]) for i in feed] == [("you", "fix the build", False)]


def test_an_orb_request_is_a_you_item_without_its_channel_wrapper():
    wrapped = '<channel source="plugin:agent-orb:orb-channel" req="abc">\nwhat is the time\n</channel>'
    feed = claude_feed([user(wrapped, ORB, meta=True)])
    assert [(i["text"], i["orb"]) for i in feed] == [("what is the time", True)]


def test_an_orb_request_quoting_a_channel_close_tag_shows_in_full():
    wrapped = '<channel source="plugin:agent-orb:orb-channel" req="abc">\nsee </channel> here\nand the rest\n</channel>'
    feed = claude_feed([user(wrapped, ORB, meta=True)])
    assert [i["text"] for i in feed] == ["see </channel> here\nand the rest"]


def test_a_slash_command_shows_as_its_name_and_the_echo_of_its_output_is_dropped():
    entries = [user("<command-message>x</command-message>\n<command-name>/advisor</command-name>"),
               user("<local-command-stdout>Advisor set</local-command-stdout>")]
    assert [i["text"] for i in claude_feed(entries)] == ["/advisor"]


def test_tool_results_skill_bodies_and_foreign_channels_are_not_you_items():
    entries = [result("c1"), user("Base directory for this skill: /x", HUMAN), user("<task-notification>x", {"kind": "task-notification"}),
               user("<channel>hi</channel>", {"kind": "channel", "server": "plugin:other"}, meta=True)]
    assert claude_feed(entries) == []


def test_an_assistant_entry_gives_its_words_as_a_reply_and_each_tool_call_as_a_step():
    entry = assistant([{"type": "text", "text": "Looking."}, call("c1", description="Run the build")], stop="tool_use")
    feed = claude_feed([entry])
    assert [(i["kind"], i["text"], i.get("final")) for i in feed] == [("reply", "Looking.", False), ("step", "Bash: Run the build", None)]


def test_a_reply_that_ends_the_turn_is_final():
    assert claude_feed([assistant([{"type": "text", "text": "Done."}])])[0]["final"] is True


def test_the_feed_keeps_only_the_newest_items():
    entries = [user(f"m{n}", HUMAN, uid=str(n)) for n in range(200)]
    feed = claude_feed(entries)
    assert len(feed) == 80 and feed[-1]["text"] == "m199"


def test_a_session_is_busy_after_a_prompt_and_through_tool_calls_and_their_results():
    assert busy([user("go", HUMAN)])
    assert busy([user("go", HUMAN), assistant([call()], stop="tool_use")])
    assert busy([user("go", HUMAN), assistant([call()], stop="tool_use"), result("c1")])


def test_a_session_is_idle_once_the_agent_ends_its_turn_or_it_was_interrupted():
    assert not busy([user("go", HUMAN), assistant([{"type": "text", "text": "ok"}])])
    assert not busy([user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), TURN_DONE])
    assert not busy([user("go", HUMAN), assistant([call()], stop="tool_use"), user("[Request interrupted by user]", HUMAN)])
    assert not busy([])


def test_a_command_echo_after_the_reply_does_not_reopen_the_turn():
    entries = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), user("<local-command-stdout>x</local-command-stdout>", meta=True)]
    assert not busy(entries)


def test_a_compaction_closes_the_turn_that_asked_for_it_and_its_summary_is_not_a_prompt():
    boundary = {"type": "system", "subtype": "compact_boundary"}
    summary = {**user("This session is being continued", meta=False), "isCompactSummary": True}
    caveat = user("<local-command-caveat>x</local-command-caveat>", meta=True)
    echo = user("<command-name>/compact</command-name>\n<command-message>compact</command-message>")
    output = user("<local-command-stdout>Compacted</local-command-stdout>")
    done = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), TURN_DONE, user("/compact")]
    assert not busy(done + [boundary, summary, caveat, echo, output])
    assert not busy(done + [boundary, summary])
    assert busy(done + [boundary, summary, user("next", HUMAN)])


def test_an_automatic_compaction_does_not_end_the_turn_it_happens_in():
    boundary = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "auto"}}
    summary = {**user("This session is being continued"), "isCompactSummary": True}
    mid_turn = [user("go", HUMAN), assistant([call()], stop="tool_use"), result("c1")]
    assert busy(mid_turn + [boundary, summary])
    assert not busy(mid_turn + [boundary, summary, assistant([{"type": "text", "text": "ok"}]), TURN_DONE])
    closed = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}])]
    assert not busy(closed + [boundary, summary])


def test_a_manual_compaction_that_names_its_trigger_still_ends_the_turn():
    boundary = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"trigger": "manual"}}
    summary = {**user("This session is being continued"), "isCompactSummary": True}
    mid_turn = [user("go", HUMAN), assistant([call()], stop="tool_use"), result("c1")]
    assert not busy(mid_turn + [boundary, summary])


def test_a_command_the_cli_answered_itself_is_not_a_turn_but_a_skill_command_is():
    done = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), TURN_DONE]
    caveat = user("<local-command-caveat>x</local-command-caveat>", meta=True)
    command = user("<command-name>/advisor</command-name>\n<command-message>advisor</command-message>")
    output = user("<local-command-stdout>Advisor set</local-command-stdout>")
    assert not busy(done + [caveat, command, output])
    assert busy(done + [command])


def test_a_command_whose_output_is_logged_as_a_system_entry_is_not_a_turn():
    done = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), TURN_DONE]
    command = user("<command-name>/clear</command-name>\n<command-message>clear</command-message>")
    output = {"type": "system", "subtype": "local_command", "content": "<local-command-stdout></local-command-stdout>"}
    assert not busy(done + [command, output])


def notification(age_s):
    stamp = (NOW - timedelta(seconds=age_s)).isoformat().replace("+00:00", "Z")
    return {**user("<task-notification>\n<task-id>a1</task-id>", {"kind": "task-notification"}), "timestamp": stamp}


DONE = [user("go", HUMAN), assistant([{"type": "text", "text": "ok"}]), TURN_DONE]


def test_a_fresh_background_task_notification_opens_a_turn():
    assert busy(DONE + [notification(NOTIFICATION_TURN_GRACE_S / 2)])


def test_a_background_task_notification_with_no_turn_after_it_leaves_the_session_idle():
    assert not busy(DONE + [notification(NOTIFICATION_TURN_GRACE_S * 2)])


def peer_message():
    text = 'Another Claude session sent a message:\n<cross-session-message from="s2">\nThe build passed.\n</cross-session-message>'
    return user(text, {"kind": "peer", "from": "s2", "name": "builder"}, meta=True, uid="p")


def test_a_session_is_busy_from_another_sessions_message_until_its_turn_ends():
    assert busy(DONE + [peer_message()])
    assert not busy(DONE + [peer_message(), assistant([{"type": "text", "text": "Noted."}])])


def test_a_meta_entry_that_is_no_message_does_not_reopen_the_turn():
    assert not busy(DONE + [user("injected context", meta=True)])


def test_another_sessions_message_is_not_a_you_item():
    assert claude_feed([peer_message()]) == []


def returned(tool_id, content, is_error=False):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": content, "is_error": is_error}]}}


def test_a_step_carries_what_its_call_returned_and_whether_it_failed():
    entries = [assistant([call("c1", command="ls"), call("c2", command="false")], stop="tool_use"),
               returned("c1", [{"type": "text", "text": "a\nb"}]), returned("c2", "exit 1", is_error=True)]
    first, second = claude_feed(entries)
    assert (first["result"], first["error"]) == ("a\nb", False) and (second["result"], second["error"]) == ("exit 1", True)


def test_a_step_whose_call_has_not_returned_has_no_result_yet():
    (step,) = claude_feed([assistant([call("c1", command="sleep 9")], stop="tool_use")])
    assert "result" not in step and "error" not in step


def test_a_long_result_is_cut_to_the_limit():
    entries = [assistant([call("c1", command="cat big")], stop="tool_use"), returned("c1", "x" * (RESULT_LIMIT * 3))]
    (step,) = claude_feed(entries)
    assert step["result"] == "x" * RESULT_LIMIT + "…"


def test_a_turn_began_at_the_newest_thing_a_person_typed():
    feed = [{"id": 1, "kind": "you", "ts": "t1"}, {"id": 2, "kind": "reply", "ts": "t2"}, {"id": 3, "kind": "you", "ts": "t3"}, {"id": 4, "kind": "step", "ts": "t4"}]
    assert turn_since(feed) == "t3" and turn_since(feed[1:2]) is None


def test_a_compaction_summary_is_not_something_a_person_typed():
    summary = {**user("This session is being continued"), "isCompactSummary": True}
    assert claude_feed([summary]) == []


def test_a_turn_a_background_task_opened_began_when_its_notice_arrived():
    earlier = [{**user("go", HUMAN), "timestamp": "t1"}, assistant([{"type": "text", "text": "ok"}]), TURN_DONE]
    notice = {**user("<task-notification>done</task-notification>", {"kind": "task-notification"}), "timestamp": "t2"}
    assert transcript_turn_since(earlier + [notice, assistant([call()], stop="tool_use")]) == "t2"


def test_a_transcript_with_no_turn_has_no_turn_start():
    assert transcript_turn_since(None) is None
    assert transcript_turn_since([TURN_DONE]) is None


def test_doing_names_the_call_that_has_no_result_yet():
    entries = [user("go", HUMAN), assistant([call("c1", command="make build")], stop="tool_use")]
    assert claude_doing(entries) == "Bash: make build"
    assert claude_doing(entries + [result("c1")]) is None


def message(content, calls=None, mid="m1"):
    return {"type": "assistant.message", "timestamp": "t", "data": {"messageId": mid, "content": content, "toolRequests": calls or []}}


def typed(text, mid="u1"):
    return {"type": "user.message", "timestamp": "t", "data": {"content": text, "messageId": mid}}


LONG_TAG = ("[orb: the text of your last message is read aloud, or your task_complete summary when that message has "
            "no text, so put the whole answer to the user there, never a description of what you did]")


@pytest.mark.parametrize("tag", [ORB_TAG, LONG_TAG])
def test_the_orbs_tag_is_not_shown_in_front_of_what_was_said(tag):
    assert [i["text"] for i in copilot_feed([typed(f"{tag} what time is it")])] == ["what time is it"]


def test_copilot_feed_marks_which_user_message_the_orb_sent():
    feed = copilot_feed([typed("hello", "u1"), typed("there", "u2")], frozenset({"u2"}))
    assert [(i["text"], i["orb"]) for i in feed] == [("hello", False), ("there", True)]


def test_copilot_feed_gives_replies_and_a_step_per_tool_request():
    calls = [{"toolCallId": "t1", "name": "bash", "arguments": {"description": "Checkout master"}}]
    feed = copilot_feed([message("", calls), message("Done.", mid="m2")])
    assert [(i["kind"], i["text"]) for i in feed] == [("step", "Checkout master"), ("reply", "Done.")]
    assert feed[1]["final"] is True


def test_copilot_is_busy_from_a_user_message_until_a_turn_ends_on_a_message_asking_for_no_tools():
    calls = [{"toolCallId": "t1", "name": "bash"}]
    assert copilot_busy([typed("go")])
    assert copilot_busy([typed("go"), message("", calls), {"type": "assistant.turn_end"}])
    assert not copilot_busy([typed("go"), message("Done."), {"type": "assistant.turn_end"}])


def compaction(success=True, **trigger):
    return {"type": "session.compaction_complete", "data": {"success": success, **trigger}}


@pytest.mark.parametrize("events", [[compaction(trigger="manual")], [compaction()]])
def test_a_successful_manual_or_unattributed_compaction_counts_as_copilots_compact(events):
    assert copilot_compacted(events)


@pytest.mark.parametrize("events", [[compaction(trigger="threshold")], [compaction(success=False, trigger="manual")], []])
def test_a_background_or_failed_compaction_does_not_count_as_copilots_compact(events):
    assert not copilot_compacted(events)


def test_copilot_is_idle_after_an_abort_and_when_the_log_is_empty():
    assert not copilot_busy([typed("go"), {"type": "abort"}])
    assert not copilot_busy([])


def copilot_log(tmp_path, session, events):
    import json
    from orb import copilot
    log = copilot.events_path(tmp_path, session)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8", newline="")
    return log


def attached_link(tmp_path, session="s1"):
    from orb import copilot
    link = copilot.CopilotLink(tmp_path / "copilot-channel.json", home=tmp_path)
    link.session_id = session
    return link


def feed_texts(link):
    return [i["text"] for i in link.activity()["feed"]]


def appended(log, text):
    with log.open("a", encoding="utf-8", newline="") as f:
        f.write(text)


def test_copilot_activity_keeps_the_conversation_behind_turns_heavy_with_bookkeeping(tmp_path):
    bookkeeping = {"type": "session.usage_checkpoint", "data": {"blob": "x" * 200_000}}
    ping = [typed("(cache keep-alive)"), message(".", mid="p"), bookkeeping]
    copilot_log(tmp_path, "s1", [typed("hello"), message("Hi there.", mid="m9")] + ping * 4)
    assert feed_texts(attached_link(tmp_path))[:2] == ["hello", "Hi there."]


def test_copilot_activity_adds_what_the_log_gains_between_reads(tmp_path):
    import json
    log = copilot_log(tmp_path, "s1", [typed("hello")])
    link = attached_link(tmp_path)
    link.activity()
    appended(log, json.dumps(message("Hi there.", mid="m9")) + "\n")
    assert feed_texts(link) == ["hello", "Hi there."]


def offsets_read(monkeypatch):
    from orb import copilot
    offsets, read = [], copilot.read_complete
    monkeypatch.setattr(copilot, "read_complete", lambda path, offset: offsets.append(offset) or read(path, offset))
    return offsets


@pytest.mark.parametrize("poll", ["activity", "turn_open"])
def test_a_later_poll_reads_only_what_the_log_gained_since_the_last(tmp_path, monkeypatch, poll):
    import json
    log = copilot_log(tmp_path, "s1", [typed("hello")])
    link = attached_link(tmp_path)
    getattr(link, poll)()
    offsets = offsets_read(monkeypatch)
    appended(log, json.dumps(message("Hi there.", mid="m9")) + "\n")
    getattr(link, poll)()
    assert offsets == [len(json.dumps(typed("hello"))) + 1]


def test_copilot_activity_reads_a_half_written_event_once_its_line_is_finished(tmp_path):
    import json
    log = copilot_log(tmp_path, "s1", [typed("hello")])
    line = json.dumps(message("Hi there.", mid="m9")) + "\n"
    link = attached_link(tmp_path)
    appended(log, line[:20])
    link.activity()
    appended(log, line[20:])
    assert feed_texts(link) == ["hello", "Hi there."]


def test_copilot_activity_starts_over_when_the_log_is_rewritten_shorter(tmp_path):
    copilot_log(tmp_path, "s1", [typed("hello"), message("A long first answer.", mid="m1")])
    link = attached_link(tmp_path)
    link.activity()
    copilot_log(tmp_path, "s1", [typed("anew")])
    assert feed_texts(link) == ["anew"]


def test_copilot_activity_follows_the_session_the_link_is_attached_to(tmp_path):
    copilot_log(tmp_path, "s1", [typed("first session")])
    copilot_log(tmp_path, "s2", [typed("second session")])
    link = attached_link(tmp_path)
    link.activity()
    link.session_id = "s2"
    assert feed_texts(link) == ["second session"]


def test_copilot_activity_holds_only_the_newest_events(tmp_path, monkeypatch):
    from orb import copilot
    monkeypatch.setattr(copilot, "TAIL_EVENTS", 2)
    copilot_log(tmp_path, "s1", [typed("one"), typed("two"), typed("three")])
    assert feed_texts(attached_link(tmp_path)) == ["two", "three"]


def test_copilot_activity_reads_history_only_as_far_back_as_its_limit(tmp_path, monkeypatch):
    import json
    from orb import copilot
    monkeypatch.setattr(copilot, "HISTORY_BYTES", len(json.dumps(typed("recent"))) + 1)
    copilot_log(tmp_path, "s1", [typed("old"), typed("recent")])
    assert feed_texts(attached_link(tmp_path)) == ["recent"]


def test_copilot_activity_reads_the_events_after_a_history_limit_that_falls_inside_a_character(tmp_path, monkeypatch):
    import json
    from orb import copilot
    older, recent = (json.dumps(typed(text), ensure_ascii=False).encode() + b"\n" for text in ("café", "recent"))
    log = copilot.events_path(tmp_path, "s1")
    log.parent.mkdir(parents=True)
    log.write_bytes(older + recent)
    inside = older.index("é".encode()) + 1
    monkeypatch.setattr(copilot, "HISTORY_BYTES", len(older) + len(recent) - inside)
    assert feed_texts(attached_link(tmp_path)) == ["recent"]


ORB_TURN = user('<channel source="plugin:agent-orb:orb-channel" req="r1">\ngo ahead\n</channel>', ORB, meta=True, uid="o")
NOTIFIED = user("<task-notification>\n<task-id>a1</task-id>", {"kind": "task-notification"}, uid="n")


def test_the_reply_to_a_background_tasks_notification_is_not_the_orbs():
    entries = [ORB_TURN, assistant([{"type": "text", "text": "Started it."}], uid="r1"), TURN_DONE,
               NOTIFIED, assistant([{"type": "text", "text": "It finished."}], uid="r2")]
    replies = [(i["text"], i["orb"]) for i in claude_feed(entries) if i["kind"] == "reply"]
    assert replies == [("Started it.", True), ("It finished.", False)]


def test_the_reply_to_another_sessions_message_is_not_the_orbs():
    entries = [ORB_TURN, assistant([{"type": "text", "text": "Started it."}], uid="r1"), TURN_DONE,
               peer_message(), assistant([{"type": "text", "text": "Noted."}], uid="r2")]
    replies = [(i["text"], i["orb"]) for i in claude_feed(entries) if i["kind"] == "reply"]
    assert replies == [("Started it.", True), ("Noted.", False)]


def test_a_typed_turns_reply_is_not_the_orbs():
    entries = [user("fix it", HUMAN), assistant([{"type": "text", "text": "Fixed."}])]
    assert claude_feed(entries)[-1]["orb"] is False


def test_copilot_replies_are_the_orbs_only_under_an_id_the_orbs_messages_are_answered_under():
    said = lambda text, origin: {"type": "assistant.message", "timestamp": "t",
                                 "data": {"messageId": text, "content": text, "originatingMessageId": origin}}
    feed = copilot_feed([said("Answer.", "orb1"), said("Shell done.", "auto")], frozenset({"orb1"}), frozenset({"orb1"}))
    assert [(i["text"], i["orb"]) for i in feed] == [("Answer.", True), ("Shell done.", False)]


def test_unread_leaves_out_the_orbs_replies_and_counts_from_the_last_one_seen():
    feed = [{"id": "1", "kind": "reply", "text": "a", "final": True, "orb": False},
            {"id": "2", "kind": "reply", "text": "b", "final": True, "orb": True},
            {"id": "3", "kind": "reply", "text": "c", "final": True, "orb": False}]
    assert [i["id"] for i in unread(feed, "1")] == ["3"]


def test_a_copilot_sub_agents_own_messages_are_not_the_sessions_replies():
    sub = message("The review found one defect.", mid="s1")
    sub["data"]["parentToolCallId"] = "toolu_task"
    assert [i["text"] for i in copilot_feed([sub, message("Done.", mid="m2")])] == ["Done."]


def completes(summary, mid="m3", origin=None, content=""):
    call = {"toolCallId": "t9", "name": "task_complete", "arguments": {"summary": summary}, "toolTitle": "Task complete"}
    data = {"messageId": mid, "content": content, "toolRequests": [call]}
    return {"type": "assistant.message", "timestamp": "t", "data": data | ({"originatingMessageId": origin} if origin else {})}


def test_a_turn_ended_by_task_complete_is_over_and_its_summary_is_the_final_reply():
    events = [typed("open it"), completes("Opened the orb."), {"type": "assistant.turn_end"}]
    assert not copilot_busy(events)
    assert [(i["kind"], i["text"], i["final"]) for i in copilot_feed(events) if i["kind"] != "you"] == [("reply", "Opened the orb.", True)]


def test_a_turn_ended_by_task_complete_shows_the_messages_own_text_over_its_summary():
    events = [typed("show it"), completes("Findings panel shown.", content="The panel is up. It lists seven findings."),
              {"type": "assistant.turn_end"}]
    assert [(i["text"], i["final"]) for i in copilot_feed(events) if i["kind"] == "reply"] == [("The panel is up. It lists seven findings.", True)]


def test_task_complete_does_not_end_a_turn_before_the_turn_does():
    assert copilot_busy([typed("go"), completes("Done.")])


def written(entry, age_s):
    return {**entry, "timestamp": (NOW - timedelta(seconds=age_s)).isoformat().replace("+00:00", "Z")}


def test_an_interrupt_logged_after_the_turn_opened_closes_it():
    entries = [written(user("go", HUMAN), 30), written(user(INTERRUPTED + " by user]"), 10)]
    assert interrupted_since(entries, NOW - timedelta(seconds=20))


def test_an_interrupt_logged_before_the_turn_opened_does_not_close_it():
    entries = [written(user(INTERRUPTED + " by user]"), 30), written(user("go", HUMAN), 10)]
    assert not interrupted_since(entries, NOW - timedelta(seconds=20))


def test_a_sub_agents_interrupt_does_not_close_the_sessions_turn():
    entries = [written({**user(INTERRUPTED + " by user]"), "isSidechain": True}, 10)]
    assert not interrupted_since(entries, NOW - timedelta(seconds=20))


def test_an_interrupt_just_before_the_turn_opened_does_not_close_it():
    assert not interrupted_since([written(user(INTERRUPTED + " by user]"), 20.1)], NOW - timedelta(seconds=20))


def test_an_interrupt_still_closes_the_turn_after_a_command_run_in_the_terminal():
    entries = [written(user(INTERRUPTED + " by user]"), 10), written(user("<command-name>/model</command-name>"), 5),
               written(user("<local-command-stdout>Set model</local-command-stdout>"), 4)]
    assert interrupted_since(entries, NOW - timedelta(seconds=20))


ABORT = {"type": "abort", "data": {"reason": "user_abort"}}


FAILED_TURN = {"type": "session.error", "data": {"errorType": "query", "originatingMessageId": "u1",
                                                  "message": "Failed to get response from the AI model"}}
ERROR_CARRIED_ON = {"type": "session.error", "data": {"errorType": "notification", "message": "a hook failed"}}


def test_a_copilot_abort_logged_after_the_turn_opened_closes_it():
    assert turn_ended_since([written(ABORT, 10)], NOW - timedelta(seconds=20))


def test_a_copilot_abort_logged_before_the_turn_opened_does_not_close_it():
    assert not turn_ended_since([written(ABORT, 30)], NOW - timedelta(seconds=20))


def test_a_failed_copilot_turn_logged_after_the_turn_opened_closes_it():
    assert turn_ended_since([written(FAILED_TURN, 10)], NOW - timedelta(seconds=20))


def test_a_copilot_error_it_carried_on_after_does_not_close_the_turn():
    assert not turn_ended_since([written(ERROR_CARRIED_ON, 10)], NOW - timedelta(seconds=20))


def test_copilot_is_idle_once_the_turn_fails():
    assert not copilot_busy([typed("go"), {"type": "assistant.turn_start"}, {"type": "assistant.turn_end"}, FAILED_TURN])


def test_an_assistant_message_answering_a_request_does_not_end_the_turn():
    answer = {"type": "assistant.message", "data": {"originatingMessageId": "u1", "content": "", "toolRequests": [{}]}}
    assert not turn_ended_since([written(answer, 10)], NOW - timedelta(seconds=20))


def test_copilot_stays_busy_through_an_error_it_carried_on_after():
    assert copilot_busy([typed("go"), {"type": "assistant.turn_start"}, ERROR_CARRIED_ON])


SENT = datetime(2026, 11, 6, 9, 0, 0, tzinfo=timezone.utc)


def _echo(name, at):
    return {"type": "system", "subtype": "local_command", "timestamp": at, "level": "info",
            "content": f"<command-name>{name}</command-name>\n            <command-message>{name[1:]}</command-message>\n"
                       "            <command-args></command-args>"}


def _user_entry(text, at, origin=None, **extra):
    return {"type": "user", "timestamp": at, "origin": origin, "message": {"role": "user", "content": text}, **extra}


def _user_echo(name, at, origin=None, **extra):
    return _user_entry(f"<command-name>{name}</command-name>\n            <command-message>{name[1:]}</command-message>",
                       at, origin, **extra)


def test_a_command_echoed_after_it_was_sent_ran():
    assert command_ran_since([_echo("/context", "2026-11-06T09:00:01Z")], "context", SENT)


def test_an_echo_from_before_it_was_sent_is_an_earlier_run():
    assert not command_ran_since([_echo("/context", "2026-11-06T08:59:59Z")], "context", SENT)


def test_a_command_that_completed_to_a_longer_name_did_not_run():
    assert not command_ran_since([_echo("/compact-focus", "2026-11-06T09:00:01Z")], "compact", SENT)


def test_a_channel_message_quoting_an_echo_is_not_a_run():
    quoted = _user_echo("/context", "2026-11-06T09:00:01Z", {"kind": "channel", "server": CHANNEL_SERVER})
    assert not command_ran_since([quoted], "context", SENT)


@pytest.mark.parametrize("origin", [None, {"kind": "human"}])
def test_a_command_echoed_as_the_users_own_entry_ran(origin):
    assert command_ran_since([_user_echo("/compact", "2026-11-06T09:00:01Z", origin)], "compact", SENT)


def test_a_command_line_that_reached_the_agent_as_text_did_not_run_whatever_its_argument_says():
    typed = _user_entry("/compact <command-name>/compact</command-name>", "2026-11-06T09:00:01Z")
    assert not command_ran_since([typed], "compact", SENT)


def test_a_subagents_echo_is_not_a_run():
    assert not command_ran_since([_user_echo("/compact", "2026-11-06T09:00:01Z", isSidechain=True)], "compact", SENT)


def test_a_manual_compaction_is_not_a_run_of_another_command():
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-11-06T09:00:30Z",
                "compactMetadata": {"trigger": "manual"}}
    assert not command_ran_since([boundary], "context", SENT)


@pytest.mark.parametrize("trigger, ran", [("manual", True), ("auto", False)])
def test_only_a_manual_compaction_after_the_send_counts_as_compact(trigger, ran):
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": "2026-11-06T09:00:30Z",
                "compactMetadata": {"trigger": trigger}}
    assert command_ran_since([boundary], "compact", SENT) is ran

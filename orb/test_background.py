from datetime import datetime, timezone

import pytest

from orb.background import claude_running_tasks, copilot_running_tasks, of_this_process


def use(use_id, name, description, background=True, at="2026-10-09T21:00:00Z"):
    return {"type": "assistant", "timestamp": at, "message": {"content": [
        {"type": "tool_use", "id": use_id, "name": name,
         "input": {"command": "sleep 300", "description": description, "run_in_background": background}}]}}


def started(use_id, task_id, key="backgroundTaskId"):
    return {"type": "user", "toolUseResult": {key: task_id},
            "message": {"content": [{"type": "tool_result", "tool_use_id": use_id, "content": "started"}]}}


def notified(task_id):
    return {"type": "attachment", "attachment": {
        "type": "queued_command", "commandMode": "task-notification",
        "prompt": f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>"}}


def test_a_background_shell_runs_until_its_notification_arrives():
    entries = [use("u1", "Bash", "Poll checks until done"), started("u1", "b1")]
    assert claude_running_tasks(entries) == [
        {"kind": "shell", "description": "Poll checks until done", "startedAt": "2026-10-09T21:00:00Z"}]
    assert claude_running_tasks(entries + [notified("b1")]) == []


def test_a_background_agent_is_listed_as_an_agent():
    entries = [use("u2", "Agent", "Phase 1 review"), started("u2", "a1", key="agentId")]
    assert [t["kind"] for t in claude_running_tasks(entries)] == ["agent"]


def test_an_agent_claude_code_ran_in_the_background_by_itself_is_listed_until_it_reports():
    launch = {"type": "assistant", "timestamp": "2026-10-26T19:00:00Z", "message": {"content": [
        {"type": "tool_use", "id": "u4", "name": "Agent", "input": {"description": "PR 77 fix check", "prompt": "..."}}]}}
    async_result = {"type": "user", "toolUseResult": {"isAsync": True, "status": "async_launched", "agentId": "a4"},
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "u4", "content": "launched"}]}}
    assert claude_running_tasks([launch, async_result]) == [
        {"kind": "agent", "description": "PR 77 fix check", "startedAt": "2026-10-26T19:00:00Z"}]
    assert claude_running_tasks([launch, async_result, notified("a4")]) == []


def test_an_agent_that_ran_in_the_foreground_is_not_running():
    launch = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "u5", "name": "Agent", "input": {"description": "Quick lookup", "prompt": "..."}}]}}
    assert claude_running_tasks([launch, started("u5", "a5", key="agentId")]) == []


def test_a_stopped_task_and_a_foreground_command_are_not_running():
    stop = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u9", "name": "TaskStop",
                                                          "input": {"task_id": "b1"}}]}}
    entries = [use("u1", "Bash", "Long build"), started("u1", "b1"), stop,
               use("u3", "Bash", "Quick check", background=False), started("u3", "b3")]
    assert claude_running_tasks(entries) == []


def test_a_notification_typed_as_a_user_turn_also_ends_the_task():
    entries = [use("u1", "Bash", "Tests"), started("u1", "b1"),
               {"type": "user", "message": {"content": "<task-notification>\n<task-id>b1</task-id>"}}]
    assert claude_running_tasks(entries) == []


def test_copilot_lists_only_running_tasks():
    listed = [{"type": "agent", "description": "Phase 1 review", "status": "idle", "startedAt": "t0"},
              {"type": "shell", "description": "Poll checks until done", "status": "running", "startedAt": "t1"},
              {"type": "shell", "description": "Old build", "status": "completed", "startedAt": "t2"}]
    assert copilot_running_tasks(listed) == [{"kind": "shell", "description": "Poll checks until done", "startedAt": "t1"}]


def test_stopping_the_background_agents_ends_every_agent_running_but_not_shells():
    entries = [use("u2", "Agent", "Phase 1 review"), started("u2", "a1", key="agentId"),
               use("u1", "Bash", "Poll checks"), started("u1", "b1"),
               {"type": "system", "subtype": "agents_killed"},
               use("u3", "Agent", "Started after"), started("u3", "a3", key="agentId")]
    assert [t["description"] for t in claude_running_tasks(entries)] == ["Poll checks", "Started after"]


def agent_launch(use_id="u2", agent_id="a1", description="Phase 1 review", at="2026-10-09T21:00:00Z"):
    return [use(use_id, "Agent", description, at=at), started(use_id, agent_id, key="agentId")]


def notification(task_id, note="", summary="finished", result="done"):
    return (f"<task-notification>\n<task-id>{task_id}</task-id>\n<status>completed</status>\n"
            f'<summary>Agent "x" {summary}</summary>\n<note>{note}</note>\n<result>{result}</result>\n'
            "</task-notification>")


def delivered(text):
    return {"type": "user", "message": {"content": text}}


def enqueued(text):
    return {"type": "queue-operation", "operation": "enqueue", "content": text}


def resumed(agent_id, at="2026-10-09T22:00:00Z"):
    return {"type": "user", "timestamp": at,
            "toolUseResult": {"success": True, "resumedAgentId": agent_id},
            "message": {"content": [{"type": "tool_result", "tool_use_id": "send", "content": "Resuming agent"}]}}


FINAL = "A task-notification fires each time this agent stops with no live background children of its own."
INTERIM = "This agent stopped with background work of its own still running. It may resume on its own."
RESUMING = FINAL + " The agent is being resumed with them and will notify again."
RESUMED_TASK = {"kind": "agent", "description": "Phase 1 review", "startedAt": "2026-10-09T22:00:00Z"}


@pytest.mark.parametrize("note", [INTERIM, RESUMING], ids=["own-background-work", "unread-messages"])
def test_an_agent_whose_notification_says_it_will_notify_again_is_still_running(note):
    entries = agent_launch() + [delivered(notification("a1", note))]
    assert [t["description"] for t in claude_running_tasks(entries)] == ["Phase 1 review"]


def test_the_final_notification_after_an_interim_one_ends_the_agent():
    entries = agent_launch() + [delivered(notification("a1", INTERIM)), delivered(notification("a1", FINAL))]
    assert claude_running_tasks(entries) == []


def test_a_final_report_that_quotes_the_interim_note_still_ends_the_agent():
    entries = agent_launch() + [delivered(notification("a1", FINAL, result=f"<note>{INTERIM}</note>"))]
    assert claude_running_tasks(entries) == []


def test_a_report_that_names_another_task_does_not_end_it():
    entries = (agent_launch() + agent_launch("u3", "a3", "Other")
               + [delivered(notification("a1", FINAL, result="<task-id>a3</task-id>"))])
    assert [t["description"] for t in claude_running_tasks(entries)] == ["Other"]


def test_a_finished_agent_that_is_resumed_is_running_from_the_resume():
    entries = agent_launch() + [delivered(notification("a1", FINAL)), resumed("a1")]
    assert claude_running_tasks(entries) == [RESUMED_TASK]


def test_a_resumed_agent_that_then_finishes_is_not_running():
    entries = agent_launch() + [delivered(notification("a1", FINAL, result="first")), resumed("a1"),
                                delivered(notification("a1", FINAL, result="second"))]
    assert claude_running_tasks(entries) == []


def test_a_finish_delivered_after_the_resume_that_followed_it_does_not_end_the_resumed_run():
    first = notification("a1", FINAL)
    late = {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
                                                 "prompt": first}}
    assert claude_running_tasks(agent_launch() + [enqueued(first), resumed("a1"), late]) == [RESUMED_TASK]


def test_a_notification_only_enqueued_ends_the_agent():
    assert claude_running_tasks(agent_launch() + [enqueued(notification("a1", FINAL))]) == []


def test_an_agent_first_run_in_the_foreground_keeps_its_description_when_resumed():
    launch = [use("u2", "Agent", "Phase 1 review", background=False), started("u2", "a1", key="agentId")]
    assert claude_running_tasks(launch + [resumed("a1")]) == [RESUMED_TASK]


def test_a_resumed_agent_with_no_launch_in_the_transcript_is_still_listed():
    assert claude_running_tasks([resumed("a9")]) == [
        {"kind": "agent", "description": "Agent", "startedAt": "2026-10-09T22:00:00Z"}]


@pytest.mark.parametrize("end", [
    {"type": "system", "subtype": "agents_killed"},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "u9", "name": "TaskStop", "input": {"task_id": "a1"}}]}},
], ids=["agents_killed", "TaskStop"])
def test_stopping_ends_a_resumed_agent_and_a_later_resume_restarts_it(end):
    entries = agent_launch() + [resumed("a1"), end]
    assert claude_running_tasks(entries) == []
    assert claude_running_tasks(entries + [resumed("a1")]) == [RESUMED_TASK]


def replayed(*entries):
    """Claude Code also records an untimed copy of what an assistant turn held."""
    return [{"type": "api-request-blob", "message": e["message"]} for e in entries]


def test_a_replayed_launch_does_not_lose_the_start_time():
    launch = use("u2", "Agent", "Phase 1 review")
    entries = [launch, *replayed(launch), started("u2", "a1", key="agentId")]
    assert [t["startedAt"] for t in claude_running_tasks(entries)] == ["2026-10-09T21:00:00Z"]


def test_a_replayed_stop_does_not_end_an_agent_resumed_since():
    stop = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "u9", "name": "TaskStop", "input": {"task_id": "a1"}}]}}
    entries = agent_launch() + [stop, resumed("a1"), *replayed(stop)]
    assert claude_running_tasks(entries) == [RESUMED_TASK]


@pytest.mark.parametrize("start", [
    {**started("u2", "a1", key="agentId"), "timestamp": "2026-10-09T22:00:00Z"},
    resumed("a1"),
], ids=["launch", "resume"])
def test_a_finish_written_ahead_of_an_earlier_timed_start_still_ends_that_run(start):
    finish = {**enqueued(notification("a1", FINAL)), "timestamp": "2026-10-09T22:00:05Z"}
    assert claude_running_tasks([use("u2", "Agent", "Phase 1 review"), finish, start]) == []


@pytest.mark.parametrize("quoting", [
    delivered("Its report read: " + notification("a1", FINAL)),
    {"type": "user", "message": {"content": [{"type": "text", "text": "See " + notification("a1", FINAL)}]}},
], ids=["typed", "text-block"])
def test_a_notification_quoted_inside_other_text_does_not_end_the_task(quoting):
    assert [t["description"] for t in claude_running_tasks(agent_launch() + [quoting])] == ["Phase 1 review"]


def listed(kind, started_at):
    return {"kind": kind, "description": "x", "startedAt": started_at}


PROCESS_STARTED = datetime(2026, 10, 9, 21, 30, tzinfo=timezone.utc)


def test_an_agent_started_before_the_process_began_is_dropped():
    old, new = listed("agent", "2026-10-09T21:29:59.999Z"), listed("agent", "2026-10-09T21:30:00.001Z")
    assert of_this_process([old, new], PROCESS_STARTED) == [new]


def test_a_shell_started_before_the_process_began_is_kept():
    shell = listed("shell", "2026-10-09T21:00:00Z")
    assert of_this_process([shell], PROCESS_STARTED) == [shell]


@pytest.mark.parametrize(("started_at", "process_started"), [
    ("2026-10-09T21:00:00Z", None), (None, PROCESS_STARTED),
], ids=["process-unknown", "agent-untimed"])
def test_an_agent_is_kept_when_either_time_is_unknown(started_at, process_started):
    agent = listed("agent", started_at)
    assert of_this_process([agent], process_started) == [agent]

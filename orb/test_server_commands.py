import asyncio
import itertools
import json
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from orb import agents, commands, server as server_module, terminal
from orb.state import COMPACTION_HOOKS_VERSION, record_turn, session_file, state_dir, write_json
from orb.test_server import TOKEN, FakeLink, client_for, make, run, wait_for
from orb.test_feed import _echo
from orb.test_server_side import next_json, of_type


class CommandLink(FakeLink):
    def __init__(self, open_turns=0, runs=True, fails=None, failure=terminal.NoAdapter):
        super().__init__()
        self.open_turns, self.runs, self.fails, self.failure = open_turns, runs, fails, failure
        self.typed, self.turn_checks = [], 0

    def turn_open(self):
        self.turn_checks += 1
        if self.open_turns:
            self.open_turns -= 1
            return True
        return False

    def send_command(self, command):
        if self.fails:
            raise self.failure(self.fails)
        self.typed.append((command.line, self.open_turns))
        return len(self.typed)

    def command_ran(self, name, sent):
        return self.runs and sent == len(self.typed)

    def unconfirmed(self, name):
        return f"/{name} went in, but the fake shows no run"


def quick(monkeypatch):
    monkeypatch.setattr(server_module, "COMMAND_POLL_S", 0.01)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_DEFAULT_S", 0.1)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_S", {})


def page_command(**extra):
    return {"type": "command", "kind": "widget", "page": "context", "name": "compact", "argument": "",
            "active": True, "ref": "r1", **extra}


async def command_result(ws):
    while True:
        message = await ws.receive_json()
        if message["type"] == "command_result":
            return message


def test_a_command_waits_for_the_turn_to_end_then_is_typed_and_confirmed(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(open_turns=3)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert await command_result(ws) == {"type": "command_result", "ref": "r1", "ok": True, "result": {"ran": True}}
            assert server.link.typed == [("/compact", 0)]
    run(go())


def test_a_page_command_without_a_click_is_refused_and_nothing_typed(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command(active=False))
            result = await command_result(ws)
            assert not result["ok"] and "click" in result["error"] and server.link.typed == []
    run(go())


def test_a_page_command_with_an_argument_is_refused_and_nothing_typed(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command(argument="keep only what this page says"))
            result = await command_result(ws)
            assert not result["ok"] and "no argument" in result["error"] and server.link.typed == []
    run(go())


def test_a_command_off_the_users_allowlist_is_refused_and_nothing_typed(tmp_path, monkeypatch):
    quick(monkeypatch)
    config = tmp_path / "home" / ".config" / "orb" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"commands": ["context"]}), encoding="utf-8")

    async def go():
        server = make(tmp_path)
        server.link = CommandLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            result = await command_result(ws)
            assert not result["ok"] and "allowlist" in result["error"] and server.link.typed == []
    run(go())


def test_a_command_the_transcript_never_shows_is_reported_as_not_run(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(runs=False)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            result = await command_result(ws)
            assert not result["ok"] and result["error"] == "/compact went in, but the fake shows no run"
    run(go())


@pytest.mark.parametrize("failure, why", [(terminal.NoAdapter, "pid 7 has no terminal; cannot type into it"),
                                          (agents.LinkError, "Copilot's door on port 9 did not answer /command")])
def test_a_session_the_command_cannot_reach_is_the_answer(tmp_path, monkeypatch, failure, why):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(fails=why, failure=failure)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["error"] == why
    run(go())


def test_the_agents_own_command_is_queued_at_once_and_runs_after_its_turn(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(open_turns=5)
        async with await client_for(server) as c:
            r = await c.post("/command", json={"name": "compact", "argument": "keep the plan"}, headers={"X-Orb-Token": TOKEN})
            assert r.status == 202 and (await r.json()) == {"queued": "/compact keep the plan"}
            assert server.link.typed == []
            await wait_for(lambda: server.link.typed)
            assert server.link.typed == [("/compact keep the plan", 0)]
    run(go())


def test_the_agents_command_with_a_line_break_is_refused_before_anything_is_queued(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink()
        async with await client_for(server) as c:
            r = await c.post("/command", json={"name": "compact", "argument": "keep\r/clear"}, headers={"X-Orb-Token": TOKEN})
            assert r.status == 400 and "one line of text" in (await r.json())["error"]
    run(go())


def test_a_second_command_while_one_waits_is_refused(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(open_turns=10 ** 6)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command(ref="first"))
            await wait_for(lambda: server.command_lock.locked())
            await ws.send_json(page_command(ref="second"))
            result = await command_result(ws)
            assert result["ref"] == "second" and "already waiting" in result["error"]
    run(go())


def test_a_command_reaches_the_link_under_copilot_too(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.agent = "copilot"
        server.link = CommandLink()
        async with await client_for(server) as c:
            r = await c.post("/command", json={"name": "compact", "argument": "keep the plan"},
                             headers={"X-Orb-Token": TOKEN})
            assert r.status == 202
            await wait_for(lambda: server.link.typed)
        assert server.link.typed == [("/compact keep the plan", 0)]
    run(go())


@pytest.mark.parametrize("runs, level, text", [(True, "info", "/compact ran"), (False, "error", "the fake shows no run")])
def test_the_agents_own_command_reports_how_it_went_as_a_notice(tmp_path, monkeypatch, runs, level, text):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(runs=runs)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await c.post("/command", json={"name": "compact"}, headers={"X-Orb-Token": TOKEN})
            said = await next_json(ws, of_type("notice"))
            assert said["level"] == level and text in said["text"]
    run(go())


class SlowLink(CommandLink):
    def __init__(self):
        super().__init__()
        self.looks = 0

    def command_ran(self, name, sent):
        self.looks += 1
        return self.looks >= 5


def test_a_command_with_its_own_confirm_window_is_waited_for_that_long(tmp_path, monkeypatch):
    quick(monkeypatch)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_DEFAULT_S", 0.02)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_S", {"compact": 5})

    async def go():
        server = make(tmp_path)
        server.link = SlowLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["ok"]
    run(go())


def test_a_command_whose_turn_never_ends_is_dropped_untyped(tmp_path, monkeypatch):
    quick(monkeypatch)
    monkeypatch.setattr(server_module, "COMMAND_HOLD_S", 0.05)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink(open_turns=10 ** 6)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            result = await command_result(ws)
            assert "stayed busy" in result["error"] and server.link.typed == []
    run(go())


def test_the_session_link_types_the_commands_parts_into_the_sessions_terminal(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(terminal, "target_for", lambda pid: terminal.Target(pid, "claude") if pid else None)
    monkeypatch.setattr(terminal, "send_line", lambda target, parts: sent.append((target.pid, parts)))
    link = server_module.ClaudeLink(tmp_path)
    link.info = types.SimpleNamespace(session_pid=4242)
    link.send_command(commands.Command("compact", "keep the plan"))
    assert sent == [(4242, ("/compact ", "keep the plan"))]


class TickingClock:
    """A datetime whose every now() is one second after the last."""

    def __init__(self):
        self.ticks = itertools.count()

    def now(self, tz):
        return datetime(2026, 1, 1, tzinfo=tz) + timedelta(seconds=next(self.ticks))


def test_the_session_links_mark_for_a_command_is_taken_before_the_command_is_typed(tmp_path, monkeypatch):
    clock, typed_at = TickingClock(), []
    monkeypatch.setattr(server_module, "datetime", clock)
    monkeypatch.setattr(terminal, "target_for", lambda pid: terminal.Target(pid, "claude"))
    monkeypatch.setattr(terminal, "send_line", lambda target, parts: typed_at.append(clock.now(timezone.utc)))
    link = server_module.ClaudeLink(tmp_path)
    link.info = types.SimpleNamespace(session_pid=4242)
    assert link.send_command(commands.Command("context", "")) < typed_at[0]


def test_the_session_link_counts_only_a_run_echoed_after_its_mark(tmp_path, monkeypatch):
    link = server_module.ClaudeLink(tmp_path)
    monkeypatch.setattr(link, "refresh", lambda: None)
    link.transcript = [_echo("/context", "2026-11-06T09:00:00Z")]
    mark = datetime(2026, 11, 6, 9, 0, 1, tzinfo=timezone.utc)
    assert not link.command_ran("context", mark)
    link.transcript.append(_echo("/context", "2026-11-06T09:00:02Z"))
    assert link.command_ran("context", mark)


def test_the_session_link_without_a_session_process_types_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(terminal, "send_line", lambda target, parts: pytest.fail("typed"))
    with pytest.raises(terminal.NoAdapter, match="no session process"):
        server_module.ClaudeLink(tmp_path).send_command(commands.Command("context", ""))


def wait_until(condition, within=5.0):
    deadline = time.monotonic() + within
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_two_threads_reading_the_transcript_at_once_take_its_new_entries_once(tmp_path, monkeypatch):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "user", "n": 0}) + "\n", encoding="utf-8")
    write_json(session_file(tmp_path), {"transcriptPath": str(transcript), "sessionId": "s"})
    link = server_module.ClaudeLink(tmp_path)
    link.refresh()
    with transcript.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "n": 1}) + "\n")
    read, inside, second_arrived, go = server_module.read_transcript_from, [], threading.Event(), threading.Event()

    class CountingLock:
        def __init__(self):
            self.lock, self.tries = threading.Lock(), 0

        def __enter__(self):
            self.tries += 1
            if self.tries == 2:
                second_arrived.set()
            self.lock.acquire()

        def __exit__(self, *exc):
            self.lock.release()

    def held_read(path, offset=0):
        found = read(path, offset)
        inside.append(path)
        if len(inside) == 2:
            second_arrived.set()
        go.wait(5)
        return found

    monkeypatch.setattr(server_module, "read_transcript_from", held_read)
    link.reading = CountingLock()
    readers = [threading.Thread(target=link.refresh) for _ in range(2)]
    readers[0].start()
    assert wait_until(lambda: inside), "the first reader never read"
    readers[1].start()
    assert second_arrived.wait(5), "the second reader never reached the transcript"
    go.set()
    for reader in readers:
        reader.join()
    assert [entry["n"] for entry in link.transcript] == [0, 1]



def test_a_line_written_while_the_transcript_is_being_read_is_taken_on_the_next_look(tmp_path, monkeypatch):
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "user", "n": 0}) + "\n", encoding="utf-8")
    write_json(session_file(tmp_path), {"transcriptPath": str(transcript), "sessionId": "s"})
    read = server_module.read_transcript_from

    def read_then_written_to(path, offset=0):
        found = read(path, offset)
        with transcript.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "user", "n": 1}) + "\n")
        monkeypatch.setattr(server_module, "read_transcript_from", read)
        return found

    monkeypatch.setattr(server_module, "read_transcript_from", read_then_written_to)
    link = server_module.ClaudeLink(tmp_path)
    link.refresh()
    link.refresh()
    assert [entry["n"] for entry in link.transcript] == [0, 1]


class HeldLink(CommandLink):
    def __init__(self):
        super().__init__()
        self.done = False

    def command_ran(self, name, sent):
        return self.done


def test_a_request_made_while_a_command_is_typed_waits_until_the_command_ran(tmp_path, monkeypatch):
    quick(monkeypatch)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_DEFAULT_S", 5)

    async def go():
        server = make(tmp_path)
        server.link = HeldLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            await wait_for(lambda: server.link.typed)
            await ws.send_json({"type": "ask", "active": True, "text": "What time is it?"})
            await wait_for(lambda: server.queue or server.link.sent)
            assert server.link.sent == []
            server.link.done = True
            assert (await command_result(ws))["ok"]
            await wait_for(lambda: server.link.sent)
    run(go())


def test_a_command_waits_while_the_orb_is_busy(tmp_path, monkeypatch):
    quick(monkeypatch)

    async def go():
        server = make(tmp_path)
        server.link = CommandLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            server.state = "thinking"
            await ws.send_json(page_command())
            await wait_for(lambda: server.link.turn_checks >= 2 or server.link.typed)
            assert server.link.typed == []
            server.state = "idle"
            assert (await command_result(ws))["ok"]
    run(go())


def test_claudes_unconfirmed_notice_says_a_half_typed_prompt_takes_the_command_with_it(tmp_path):
    notice = server_module.ClaudeLink(tmp_path).unconfirmed("compact")
    assert "typed into the session's terminal" in notice and "prompt already held text" in notice


class AnnouncingLink(CommandLink):
    def __init__(self, started_after=None, runs_after=None, hooked=True):
        super().__init__()
        self.started_after, self.runs_after, self.looks, self.hooked = started_after, runs_after, 0, hooked

    def announces_start(self, name):
        return self.hooked and name == "compact"

    def command_started(self, name, sent):
        return self.started_after is not None and self.looks >= self.started_after

    def command_ran(self, name, sent):
        self.looks += 1
        return self.runs_after is not None and self.looks >= self.runs_after

    def not_started(self, name):
        return f"/{name} never started"


def slow_confirm(monkeypatch, start_s):
    quick(monkeypatch)
    monkeypatch.setattr(server_module, "COMMAND_START_S", start_s)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_S", {"compact": 30})


def test_a_command_that_never_announces_its_start_is_given_up_at_the_start_window_not_the_confirm_window(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 0.1)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            began = time.monotonic()
            result = await command_result(ws)
            assert result["error"] == "/compact never started" and time.monotonic() - began < 5
    run(go())


def test_a_command_that_announced_its_start_is_waited_for_past_the_start_window(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 0.05)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink(started_after=1, runs_after=40)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["ok"]
    run(go())


def test_a_command_the_link_does_not_announce_is_not_given_up_at_the_start_window(tmp_path, monkeypatch):
    quick(monkeypatch)
    monkeypatch.setattr(server_module, "COMMAND_START_S", 0.0)
    monkeypatch.setattr(server_module, "COMMAND_CONFIRM_S", {"compact": 30})

    async def go():
        server = make(tmp_path)
        server.link = SlowLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["ok"]
    run(go())


def test_a_command_given_up_unstarted_lets_the_queued_request_through(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 0.05)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            await command_result(ws)
            assert server.typed_command is None and not server.blocked()
    run(go())


def test_a_request_made_while_a_command_is_unconfirmed_says_the_orb_is_waiting_on_it_and_the_user_can_type_it(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 5)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink()
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            await wait_for(lambda: server.typed_command)
            await server.ask("what is wrong")
            said = (await next_json(ws, of_type("notice")))["text"]
            assert "waiting on /compact" in said and "type /compact yourself" in said and server.link.sent == []
            server.link.started_after, server.link.runs_after = 0, 1
            await command_result(ws)
    run(go())


def test_the_session_link_sees_a_compaction_the_hook_recorded_after_the_send_for_its_own_session(tmp_path):
    from orb.state import record_compaction
    link = server_module.ClaudeLink(tmp_path / "state")
    link.refresh = lambda: None
    link.session_id = "s1"
    sent = datetime.now(timezone.utc)
    assert not link.command_started("compact", sent)
    record_compaction({"hook_event_name": "PreCompact", "trigger": "manual", "session_id": "s1"}, tmp_path / "repo", tmp_path / "home", sent)
    link.state = server_module.state_dir(tmp_path / "home", tmp_path / "repo")
    assert link.command_started("compact", sent)
    link.session_id = "s2"
    assert not link.command_started("compact", sent)


def link_with_turn_record(tmp_path, stamped, session="s1"):
    link = server_module.ClaudeLink(state_dir(tmp_path / "home", tmp_path / "repo"))
    link.refresh = lambda: None
    link.session_id = session
    record = {"hook_event_name": "UserPromptSubmit", "session_id": "s1"}
    version = COMPACTION_HOOKS_VERSION if stamped else 0
    record_turn(record, tmp_path / "repo", tmp_path / "home", datetime.now(timezone.utc), "claude", version)
    return link


def test_the_session_link_announces_a_compactions_start_when_its_hooks_wrote_the_stamped_turn_record(tmp_path):
    assert link_with_turn_record(tmp_path, stamped=True).announces_start("compact")


def test_the_session_link_does_not_announce_a_start_when_its_hooks_predate_the_compaction_hook(tmp_path):
    assert not link_with_turn_record(tmp_path, stamped=False).announces_start("compact")


def test_the_session_link_does_not_announce_a_start_from_another_sessions_stamped_record(tmp_path):
    assert not link_with_turn_record(tmp_path, stamped=True, session="s2").announces_start("compact")


def test_the_session_link_announces_the_start_of_no_other_command(tmp_path):
    assert not link_with_turn_record(tmp_path, stamped=True).announces_start("context")


def test_a_compaction_whose_session_runs_no_compaction_hook_is_waited_for_in_the_transcript_not_given_up_at_the_start_window(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 0.05)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink(hooked=False, runs_after=40)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["ok"]
    run(go())


def test_a_request_made_while_the_agent_is_busy_and_a_command_is_unconfirmed_says_the_agent_is_busy(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 5)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink()
        server.session["busy"] = True
        server.typed_command = "compact"
        assert server.wait_notice() == "Fake Agent is busy; I'll send that when it finishes"
    run(go())


def test_the_session_link_reads_the_session_before_deciding_whether_it_announces_a_start(tmp_path):
    link = link_with_turn_record(tmp_path, stamped=True)
    link.session_id = None

    def refresh():
        link.session_id = "s1"
    link.refresh = refresh
    assert link.announces_start("compact")


def test_a_compaction_the_transcript_shows_ran_is_not_reported_unstarted_when_no_start_was_recorded(tmp_path, monkeypatch):
    slow_confirm(monkeypatch, 0.0)

    async def go():
        server = make(tmp_path)
        server.link = AnnouncingLink(started_after=None, runs_after=1)
        async with await client_for(server) as c:
            ws = await c.ws_connect("/ws", params={"token": TOKEN})
            await ws.send_json(page_command())
            assert (await command_result(ws))["ok"]
    run(go())


def test_the_session_link_reads_the_session_before_deciding_whether_a_compaction_began(tmp_path):
    from orb.state import record_compaction
    sent = datetime.now(timezone.utc)
    state = state_dir(tmp_path / "home", tmp_path / "repo")
    record_compaction({"hook_event_name": "PreCompact", "trigger": "manual", "session_id": "s1"}, tmp_path / "repo", tmp_path / "home", sent)
    link = server_module.ClaudeLink(state)
    link.refresh = lambda: setattr(link, "session_id", "s1")
    assert link.command_started("compact", sent)

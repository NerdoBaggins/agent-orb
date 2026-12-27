import os
import subprocess
import sys

import pytest

from orb import terminal
from orb.terminal import NoAdapter, Target, send_escape, send_line, target_for


def test_target_recognises_claude_images():
    assert Target(1, r"C:\Users\x\.local\bin\claude.exe").looks_like_claude()
    assert Target(1, "/usr/local/bin/node").looks_like_claude()
    assert not Target(1, r"C:\Windows\explorer.exe").looks_like_claude()


@pytest.mark.parametrize("image", [r"C:\Users\x\.local\bin\claude.exe.old.1794278772170.10880",
                                   r"C:\Users\x\.local\bin\CLAUDE.EXE.OLD.1794278772170.10880"])
def test_target_recognises_claude_renamed_by_its_windows_self_update(image):
    assert Target(1, image).looks_like_claude()


@pytest.mark.parametrize("image", ["claude.exe.old", "claude.exe.old.1", "claude.exe.old.1.2.evil.exe",
                                   "notclaude.exe.old.1.2", "claude.exe.bak.1.2", "node.exe.old.1.2",
                                   "claude.exe.old.a.2", "claude.exe.old.1.a", "claude.exe.old.١.٢", "claudeXexe.old.1.2",
                                   "claude.exeXold.1.2", "claude.exe.oldX1.2", "claude.exe.old.1X2", "claude.exe.old1.2", "claude.exe.old.12",
                                   "claude.exe.old..1", "claude.exe.old.1.",
                                   "claude.foo.old.1.2", "claude.old.1.2",
                                   "claude.exe.old.١.2", "claude.exe.old.1.٢", "claude.exe.old.1.2."])
def test_target_refuses_names_only_resembling_the_self_update_rename(image):
    assert not Target(1, image).looks_like_claude()


def test_escape_is_refused_for_a_process_that_is_not_claude():
    with pytest.raises(NoAdapter, match="not a Claude Code process; nothing sent"):
        send_escape(Target(1, "explorer.exe"))


def test_target_for_resolves_this_process_and_not_a_dead_pid():
    me = target_for(os.getpid())
    assert me and me.pid == os.getpid() and "python" in me.image.lower()
    assert target_for(None) is None
    assert target_for(2 ** 22 + 12345) is None


def test_windows_adapter_runs_the_console_helper_as_a_child(monkeypatch):
    calls = []

    class Result:
        returncode, stderr, stdout = 0, "", ""

    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(terminal.subprocess, "run", lambda args, **kw: calls.append(args) or Result())
    assert send_escape(Target(4242, "claude.exe")) is True
    assert calls[0][-2:] == ["4242", "escape"] and calls[0][-3].endswith("win_console.py")


def test_helper_failure_becomes_no_adapter(monkeypatch):
    class Result:
        returncode, stderr, stdout = 1, "AttachConsole(9) failed: error 87", ""

    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(terminal.subprocess, "run", lambda args, **kw: Result())
    with pytest.raises(NoAdapter, match="AttachConsole"):
        send_escape(Target(9, "claude.exe"))


@pytest.mark.parametrize("failure, says", [(subprocess.TimeoutExpired("python", 10), "part of the input may have been typed"),
                                            (FileNotFoundError(2, "No such file"), "cannot run")])
def test_an_adapter_that_hangs_or_cannot_start_becomes_no_adapter(monkeypatch, failure, says):
    def run(args, **kw):
        raise failure

    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(terminal.subprocess, "run", run)
    with pytest.raises(NoAdapter, match=says):
        send_line(Target(9, "claude.exe"), ("/compact ", "keep the plan"))


def _ps_tree(tree):
    """A `subprocess.run` for `ps -o ppid=,comm= -p <pid>` over a {pid: (ppid, comm)} table."""
    class Result:
        def __init__(self, stdout):
            self.stdout, self.stderr, self.returncode = stdout, "", 0

    def run(args, **kw):
        pid = int(args[-1])
        if pid not in tree:
            return Result("")
        ppid, comm = tree[pid]
        return Result(f"{ppid:>6} {comm}\n")
    return run


@pytest.mark.parametrize("terminal_comm, app", [
    ("/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal", "Terminal"),
    ("/Users/x/Library/Application Support/iTerm2/iTermServer-3.7.3", "iTerm"),
])
def test_terminal_app_is_read_off_the_session_ancestors(monkeypatch, terminal_comm, app):
    tree = {41019: (39933, "claude"), 39933: (39928, "-zsh"), 39928: (39864, "login"), 39864: (1, terminal_comm)}
    monkeypatch.setattr(terminal.subprocess, "run", _ps_tree(tree))
    assert terminal._terminal_app_of(41019) == app


def test_a_session_under_no_known_terminal_has_no_app(monkeypatch):
    tree = {7: (6, "claude"), 6: (1, "-zsh"), 1: (0, "/sbin/launchd")}
    monkeypatch.setattr(terminal.subprocess, "run", _ps_tree(tree))
    assert terminal._terminal_app_of(7) is None


def test_macos_adapter_reports_the_apps_outcome_instead_of_sent(monkeypatch):
    tree = {41019: (39933, "claude"), 39933: (1, "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal")}
    ps = _ps_tree(tree)

    class Script:
        stdout, stderr, returncode = "tab not selected\n", "", 0

    def run(args, **kw):
        if args[0] == "osascript":
            return Script()
        if args[1:3] == ["-o", "tty="]:
            return type("R", (), {"stdout": "ttys006\n", "stderr": "", "returncode": 0})()
        return ps(args, **kw)

    monkeypatch.setattr(terminal.sys, "platform", "darwin")
    monkeypatch.setattr(terminal.subprocess, "run", run)
    with pytest.raises(NoAdapter, match="Terminal: tab not selected"):
        send_escape(Target(41019, "claude"))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console helper")
def test_console_helper_refuses_a_pid_without_a_console():
    import subprocess
    r = subprocess.run([sys.executable, str(terminal.PLUGIN_ROOT / "orb" / "win_console.py"), str(2 ** 22 + 12345), "escape"],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "AttachConsole" in r.stderr


def test_a_line_is_refused_for_a_process_that_is_not_claude():
    with pytest.raises(NoAdapter, match="not a Claude Code process; nothing sent"):
        send_line(Target(1, "explorer.exe"), ("/context",))


def test_windows_types_a_line_through_the_console_helper(monkeypatch):
    calls = []

    class Result:
        returncode, stderr, stdout = 0, "", ""

    monkeypatch.setattr(terminal.sys, "platform", "win32")
    monkeypatch.setattr(terminal.subprocess, "run", lambda args, **kw: calls.append(args) or Result())
    assert send_line(Target(4242, "claude.exe"), ("/compact ", 'keep "x"')) is True
    assert calls[0][-4:] == ["4242", "line", "/compact ", 'keep "x"']


@pytest.mark.parametrize("app_comm, app", [
    ("/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal", "Terminal"),
    ("/Users/x/Library/Application Support/iTerm2/iTermServer-3.7.3", "iTerm"),
])
def test_macos_passes_each_part_to_the_script_as_an_argument_not_as_source(monkeypatch, app_comm, app):
    ps = _ps_tree({41019: (39933, "claude"), 39933: (1, app_comm)})
    scripts = []

    def run(args, **kw):
        if args[0] == "osascript":
            scripts.append(args)
            return type("R", (), {"stdout": "sent\n", "stderr": "", "returncode": 0})()
        if args[1:3] == ["-o", "tty="]:
            return type("R", (), {"stdout": "ttys006\n", "stderr": "", "returncode": 0})()
        return ps(args, **kw)

    parts = ("/compact ", 'keep "it" end tell')
    monkeypatch.setattr(terminal.sys, "platform", "darwin")
    monkeypatch.setattr(terminal.subprocess, "run", run)
    assert send_line(Target(41019, "claude"), parts) is True
    (args,) = scripts
    assert args[-3:] == ["/dev/ttys006", *parts] and parts[1] not in args[2]
    writes, types_keys = "write text" in args[2], "keystroke" in args[2]
    assert (writes, types_keys) == {"iTerm": (True, False), "Terminal": (False, True)}[app]


@pytest.mark.parametrize("hangs, says", [("osascript", "osascript did not finish within 15 s; part of the input may"),
                                         ("tty=", "ps did not finish within 5 s$"),
                                         ("ppid=,comm=", "ps did not finish within 5 s$")])
def test_a_macos_step_that_hangs_becomes_no_adapter_saying_whether_anything_was_typed(monkeypatch, hangs, says):
    ps = _ps_tree({41019: (39933, "claude"), 39933: (1, "Terminal")})

    def run(args, **kw):
        if hangs in args[:3]:
            raise subprocess.TimeoutExpired(args[0], kw["timeout"])
        if args[0] == "osascript":
            return type("R", (), {"stdout": "sent\n", "stderr": "", "returncode": 0})()
        if args[1:3] == ["-o", "tty="]:
            return type("R", (), {"stdout": "ttys006\n", "stderr": "", "returncode": 0})()
        return ps(args, **kw)

    monkeypatch.setattr(terminal.sys, "platform", "darwin")
    monkeypatch.setattr(terminal.subprocess, "run", run)
    with pytest.raises(NoAdapter, match=says):
        send_line(Target(41019, "claude"), ("/context",))


def test_windows_types_each_part_as_its_own_write_one_character_at_a_time_then_return():
    from orb.win_console import VK_RETURN, line_writes

    def keys(records):
        return [(r.Event.KeyEvent.bKeyDown, r.Event.KeyEvent.wVirtualKeyCode, r.Event.KeyEvent.uChar) for r in records]
    assert [keys(w) for w in line_writes(["/c ", "😀"])] == [
        [(1, 0, "/"), (0, 0, "/"), (1, 0, "c"), (0, 0, "c"), (1, 0, " "), (0, 0, " ")],
        [(1, 0, "\ud83d"), (0, 0, "\ud83d"), (1, 0, "\ude00"), (0, 0, "\ude00")],
        [(1, VK_RETURN, "\r"), (0, VK_RETURN, "\r")]]


def test_both_adapters_pause_the_same_time_between_writes():
    from orb import win_console
    assert win_console.SETTLE_S == terminal.SETTLE_S

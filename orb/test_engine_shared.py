"""The engine host as real processes: a host daemon, the fake engines under engines/*/fake/, and servers attaching
through engine_client. HOME and every config folder sit under tmp_path."""
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from orb import PLUGIN_ROOT, cli, engine_client, engine_wire, engines
from orb.engines import EngineError, Stt, Tts, decode_pcm, encode_pcm
from orb.state import pid_alive, state_root
from orb.test_engine_wire import make_copy

FAST = ["--grace=1", "--host-idle=1", "--tick=0.1"]
CLIP = np.zeros(1600, dtype=np.float32)
OWNER = {"pid": 1, "repo": "/repo-a", "agent": "claude"}


@pytest.fixture(scope="session")
def uv_dirs():
    return {name: subprocess.run(["uv", *args], capture_output=True, text=True, check=True).stdout.strip()
            for name, args in (("UV_CACHE_DIR", ["cache", "dir"]), ("UV_PYTHON_INSTALL_DIR", ["python", "dir"]))}


@pytest.fixture
def home(request, tmp_path, monkeypatch, uv_dirs):
    home = tmp_path / "home"
    home.mkdir()
    for name, value in {"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(home / ".cache"), **uv_dirs}.items():
        monkeypatch.setenv(name, value)
    request.addfinalizer(lambda: stop_hosts(home))
    return home


def host_gone(pid):
    """The tests' own children stay zombies until waited for, which pid_alive counts as running."""
    if sys.platform == "win32":
        return not pid_alive(pid)
    try:
        return os.waitpid(pid, os.WNOHANG)[0] == pid
    except ChildProcessError:
        return not pid_alive(pid)


def process_name(pid):
    """The command line of the process, or its image name on Windows."""
    if sys.platform == "win32":
        return subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=False).stdout.strip()
    return subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False).stdout.strip()


def hard_kill(pid):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False)
    else:
        os.kill(pid, signal.SIGKILL)


def recorded_hosts(home):
    return [engine_wire.read_record(home, file.name.split(".")[1]) for file in state_root(home).glob("engine-host.*.json")]


def stop_hosts(home):
    outlived = []
    for record in filter(None, recorded_hosts(home)):
        if pid_alive(record.pid):
            os.kill(record.pid, signal.SIGTERM)
            if not eventually(lambda: host_gone(record.pid), engine_client.HOST_STOP_WAIT_S):
                hard_kill(record.pid)
                eventually(lambda: host_gone(record.pid))
                outlived.append(record.pid)
    assert not outlived, f"engine hosts {outlived} were still running {engine_client.HOST_STOP_WAIT_S:g} s after SIGTERM and were killed"


def spawner(flags=FAST):
    def spawn(home, host_identity, version):
        detached = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
        named = [f"--identity={host_identity}"] + ([f"--version={version}"] if version is not None else [])
        subprocess.Popen([sys.executable, "-m", "orb.engine_host", f"--home={home}", *named, *flags], cwd=PLUGIN_ROOT,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
    return spawn


def eventually(condition, seconds=30.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return False


def launcher(owner=OWNER, spawn=None, plugin_root=PLUGIN_ROOT):
    return engine_client.launcher(owner, spawn or spawner(), plugin_root)


def stt(home, launch, **settings):
    return Stt(lambda name: {"engine": name or "fake", **settings}, home, launch=launch)


def tts(home, launch, **settings):
    return Tts(lambda name: {"engine": name or "fake", **settings},
               lambda name: {"speed": 1.0, **{k: settings[k] for k in ("voice",) if k in settings}}, home, launch=launch)


def running(home, plugin_root=PLUGIN_ROOT):
    return engine_client.running_engines(home, plugin_root) or []


def host_of(home, plugin_root=PLUGIN_ROOT):
    return engine_wire.read_record(home, engine_wire.identity(plugin_root))


def owners_of(engine):
    return sorted(o["pid"] for o in engine["owners"])


def test_two_servers_with_the_same_settings_share_one_engine_process_and_both_are_answered(home):
    first = stt(home, launcher({**OWNER, "pid": 1}), text="shared")
    second = stt(home, launcher({**OWNER, "pid": 2}), text="shared")
    assert (first.transcribe(CLIP), second.transcribe(CLIP)) == ("shared", "shared")
    [engine] = running(home)
    assert (engine["kind"], engine["name"], owners_of(engine)) == ("stt", "fake", [1, 2])
    first.close()
    second.close()


def test_changing_a_load_setting_starts_a_second_process(home):
    quick = launcher({**OWNER, "pid": 1})("tts", {"engine": "fake", "seconds_per_word": 0.05}, home)
    slow = launcher({**OWNER, "pid": 2})("tts", {"engine": "fake", "seconds_per_word": 0.1}, home)
    request = {"op": "render", "text": "hi"}
    assert (len(decode_pcm(quick.call(request)["pcm"])), len(decode_pcm(slow.call(request)["pcm"]))) == (400, 800)
    assert len(running(home)) == 2 and len({e["pid"] for e in running(home)}) == 2
    quick.close()
    slow.close()


def test_two_orbs_on_the_fake_tts_with_different_voices_run_one_process_and_each_reply_echoes_its_own(home):
    first = tts(home, launcher({**OWNER, "pid": 1}), voice="ann")
    second = tts(home, launcher({**OWNER, "pid": 2}), voice="bob")
    sent = [first.call(lambda name: {"op": "render", "text": "hi", **first.call_for(name)})["voice"],
            second.call(lambda name: {"op": "render", "text": "hi", **second.call_for(name)})["voice"]]
    [engine] = running(home)
    assert sent == ["ann", "bob"] and owners_of(engine) == [1, 2] and pid_alive(engine["pid"])
    first.close()
    second.close()


def test_closing_one_server_leaves_the_other_answered_and_closing_both_stops_the_engine_after_the_grace(home):
    first = stt(home, launcher({**OWNER, "pid": 1}), text="still")
    second = stt(home, launcher({**OWNER, "pid": 2}), text="still")
    first.transcribe(CLIP)
    engine_pid = running(home)[0]["pid"]
    first.close()
    assert second.transcribe(CLIP) == "still"
    assert owners_of(running(home)[0]) == [2]
    second.close()
    assert eventually(lambda: running(home) == [])
    assert eventually(lambda: not pid_alive(engine_pid))


def test_an_engine_closed_and_asked_for_again_within_the_grace_is_the_same_process(home):
    first = stt(home, launcher(), text="warm")
    first.transcribe(CLIP)
    before = running(home)[0]["pid"]
    first.close()
    again = stt(home, launcher(), text="warm")
    assert running(home)[0]["pid"] == before
    again.close()


KILLED_SERVER = """
import sys
import time
from pathlib import Path
from orb import engine_client
from orb.engines import Stt
launch = engine_client.launcher({"pid": 99, "repo": "/killed", "agent": "claude"})
server = Stt(lambda name: {"engine": name or "fake", "text": "held"}, Path(sys.argv[1]), launch=launch)
print("attached", flush=True)
time.sleep(600)
"""


def test_a_server_killed_hard_is_detached_and_the_engine_stops_when_it_was_the_last_user(home):
    engine_client.open_link(home, PLUGIN_ROOT, spawner(["--grace=1", "--host-idle=60", "--tick=0.1"])).close()
    doomed = subprocess.Popen([sys.executable, "-c", KILLED_SERVER, str(home)], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    try:
        assert doomed.stdout.readline().strip() == "attached"
        [engine] = running(home)
        assert owners_of(engine) == [99]
        doomed.kill()
        doomed.wait()
        assert eventually(lambda: running(home) == [])
        assert eventually(lambda: not pid_alive(engine["pid"]))
    finally:
        doomed.kill()
        doomed.wait()


def test_kill_9_of_an_orb_removes_its_owner_within_2_s(home):
    engine_client.open_link(home, PLUGIN_ROOT, spawner(["--grace=60", "--host-idle=60", "--tick=0.1"])).close()
    doomed = subprocess.Popen([sys.executable, "-c", KILLED_SERVER, str(home)], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    try:
        assert doomed.stdout.readline().strip() == "attached"
        assert owners_of(running(home)[0]) == [99]
        hard_kill(doomed.pid)
        doomed.wait()
        assert eventually(lambda: running(home)[0]["owners"] == [], seconds=2.0)
    finally:
        doomed.kill()
        doomed.wait()


def test_an_engine_that_dies_during_a_call_is_replaced_and_the_call_answered_by_the_replacement(home):
    launch = launcher()
    dying = launch("stt", {"engine": "fake", "die_after": 1}, home)
    pcm = {"op": "transcribe", "pcm": encode_pcm(CLIP)}
    dying.call(pcm)
    first_pid = dying.loaded["pid"]
    assert dying.call(pcm)["text"] == "fake transcript"
    assert dying.alive and dying.loaded["pid"] != first_pid and eventually(lambda: not pid_alive(first_pid))
    dying.close()


def test_an_engine_that_fails_to_load_is_an_error_to_the_server_and_leaves_no_engine_running(home):
    with pytest.raises(EngineError, match="fake stt was told to fail"):
        launcher()("stt", {"engine": "fake", "fail": True}, home)
    assert running(home) == []


def test_a_missing_credential_is_refused_before_the_host_is_asked(home, tmp_path):
    folder = home / ".config" / "voice-engines" / "stt" / "needs-key"
    shutil.copytree(PLUGIN_ROOT / "engines" / "stt" / "fake", folder, ignore=shutil.ignore_patterns("__pycache__"))
    (folder / "engine.json").write_text('{"name": "needs-key", "version": "1", "kind": "stt", "protocol": 2, "run": ["uv", "run", "--script", "engine.py"], "env": ["ORB_TEST_KEY"]}', encoding="utf-8")
    with pytest.raises(EngineError, match="needs ORB_TEST_KEY"):
        launcher()("stt", {"engine": "needs-key"}, home, {})
    assert host_of(home) is None


PROBE_ENGINE = """
import json
import os
import sys

for line in sys.stdin:
    request = json.loads(line)
    if request["op"] == "load":
        reply = {"ok": True, "pid": os.getpid()}
    else:
        reply = {"text": os.environ.get("ORB_TEST_KEY", ""), "pid": os.getpid()}
    print(json.dumps(reply), flush=True)
"""


def write_probe(home, name, **manifest):
    """An engine that answers every request after the load with the ORB_TEST_KEY it sees and its own pid."""
    folder = home / ".config" / "voice-engines" / "stt" / name
    folder.mkdir(parents=True)
    (folder / "engine.py").write_text(PROBE_ENGINE, encoding="utf-8")
    (folder / "engine.json").write_text(json.dumps({"name": name, "version": "1", "kind": "stt", "protocol": 2,
                                                    "run": [sys.executable, "engine.py"], **manifest}), encoding="utf-8")


PCM = {"op": "transcribe", "pcm": encode_pcm(CLIP)}


def test_orbs_with_different_values_of_a_declared_variable_run_two_processes_each_seeing_its_own_and_the_same_value_one(home):
    write_probe(home, "keyed", env=["ORB_TEST_KEY"])

    def attach_with(value, pid):
        return launcher({**OWNER, "pid": pid})("stt", {"engine": "keyed"}, home, {**os.environ, "ORB_TEST_KEY": value})

    one, two = attach_with("one", 1), attach_with("two", 2)
    answers = {"one": one.call(PCM), "two": two.call(PCM)}
    again = attach_with("one", 3)
    assert (answers["one"]["text"], answers["two"]["text"]) == ("one", "two") and answers["one"]["pid"] != answers["two"]["pid"]
    assert len(running(home)) == 2 and again.call(PCM)["pid"] == answers["one"]["pid"]
    for engine in (one, two, again):
        engine.close()


def test_a_share_false_engine_runs_one_process_per_orb_and_closes_at_once_when_its_orb_lets_go(home):
    write_probe(home, "solo", share=False)
    launch = launcher(spawn=spawner(["--grace=60", "--host-idle=60", "--tick=0.1"]))
    first, second = launch("stt", {"engine": "solo"}, home), launch("stt", {"engine": "solo"}, home)
    pids = [first.call(PCM)["pid"], second.call(PCM)["pid"]]
    assert pids[0] != pids[1] and sorted(e["pid"] for e in running(home)) == sorted(pids)
    assert [len(e["owners"]) for e in running(home)] == [1, 1]
    first.close()
    assert eventually(lambda: not pid_alive(pids[0]), seconds=3.0)
    assert [e["pid"] for e in running(home)] == [pids[1]] and running(home)[0]["grace_left"] is None
    assert second.call(PCM)["pid"] == pids[1]
    second.close()


def test_the_orb_is_attached_within_5_s_of_the_host_answering_while_the_engine_is_still_loading(home, monkeypatch):
    assert engine_client.ATTACH_TIMEOUT_S == 5.0
    monkeypatch.setattr(engine_client, "ATTACH_TIMEOUT_S", 1.0)
    started = time.monotonic()
    engine = launcher()("stt", {"engine": "fake", "load_delay_s": 3.0}, home)
    assert time.monotonic() - started >= 3.0 and engine.call(PCM)["text"] == "fake transcript"
    engine.close()


def test_a_host_that_refuses_the_token_is_not_reached(home):
    stt(home, launcher(), text="x").close()
    record = host_of(home)
    forged = engine_wire.HostRecord(record.port, "not-the-token", record.pid, record.version)
    with pytest.raises(engine_wire.WireError):
        engine_wire.connect(forged)


def test_the_host_exits_when_no_engine_remains(home):
    server = stt(home, launcher(), text="x")
    pid = host_of(home).pid
    server.close()
    assert eventually(lambda: host_gone(pid))
    assert host_of(home) is None


def test_the_engine_closes_a_grace_after_its_last_owner_and_the_host_a_host_idle_after_its_last_engine(home):
    server = stt(home, launcher(spawn=spawner(["--grace=2", "--host-idle=1", "--tick=0.1"])), text="x")
    engine_pid, host_pid = running(home)[0]["pid"], host_of(home).pid
    server.close()
    closed = time.monotonic()
    assert eventually(lambda: not pid_alive(engine_pid))
    engine_closed = time.monotonic() - closed
    assert eventually(lambda: host_gone(host_pid))
    host_closed = time.monotonic() - closed - engine_closed
    assert 1.0 <= engine_closed <= 3.0
    assert 0.5 <= host_closed <= 2.0


def test_a_second_host_started_while_one_runs_exits_and_leaves_the_first_serving(home):
    stt(home, launcher(spawn=spawner(["--grace=60", "--host-idle=60", "--tick=0.1"])), text="x")
    first = host_of(home).pid
    second = subprocess.run([sys.executable, "-m", "orb.engine_host", f"--home={home}"], cwd=PLUGIN_ROOT, timeout=30, capture_output=True)
    assert second.returncode == 0 and host_of(home).pid == first


STARTING_SERVER = """
import sys
import time
from pathlib import Path
from orb import engine_client
from orb.engines import Stt
from orb.test_engine_shared import spawner

home, spawns, loads, owner = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
spawn = spawner(["--grace=60", "--host-idle=60", "--tick=0.1"])


def counted_spawn(*args):
    with open(spawns, "a") as log:
        log.write("spawned\\n")
    spawn(*args)


launch = engine_client.launcher({"pid": owner, "repo": "/starting", "agent": "claude"}, counted_spawn)
print("ready", flush=True)
sys.stdin.readline()
server = Stt(lambda name: {"engine": name or "fake", "text": "held", "log_loads": loads}, home, launch=launch)
print("attached", flush=True)
time.sleep(600)
"""


def test_two_orbs_opened_together_start_one_host_and_one_engine(home, tmp_path):
    spawns, loads = tmp_path / "spawns.txt", tmp_path / "loads.txt"
    orbs = [subprocess.Popen([sys.executable, "-c", STARTING_SERVER, str(home), str(spawns), str(loads), str(pid)], cwd=PLUGIN_ROOT,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for pid in (101, 102)]
    try:
        assert [orb.stdout.readline().strip() for orb in orbs] == ["ready", "ready"]
        for orb in orbs:
            orb.stdin.write("\n")
            orb.stdin.flush()
        assert [orb.stdout.readline().strip() for orb in orbs] == ["attached", "attached"]
        [engine] = running(home)
        assert owners_of(engine) == [101, 102]
        assert len(spawns.read_text().split()) == 1 and len(loads.read_text().split()) == 1
        assert len([record for record in recorded_hosts(home) if record]) == 1
    finally:
        for orb in orbs:
            orb.kill()
            orb.wait()


UNANSWERING_HOST = """
import os
import socket
import sys
import time
from pathlib import Path
from orb import engine_wire

home, host_identity = Path(sys.argv[1]), sys.argv[2]
lock = engine_wire.hold_lock(engine_wire.lock_file(home, host_identity))
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.bind(("127.0.0.1", 0))
listener.listen()
engine_wire.write_record(home, host_identity, engine_wire.HostRecord(listener.getsockname()[1], "token", os.getpid(), None))
print("listening", flush=True)
time.sleep(600)
"""


def test_a_recorded_host_that_does_not_answer_a_ping_is_killed_and_replaced(home):
    host_identity = engine_wire.identity(PLUGIN_ROOT)
    hung = subprocess.Popen([sys.executable, "-c", UNANSWERING_HOST, str(home), host_identity], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    try:
        assert hung.stdout.readline().strip() == "listening"
        link = engine_client.open_link(home, PLUGIN_ROOT, spawner())
        assert hung.wait(timeout=10) is not None
        assert link.request({"op": "ping"}, 5.0)["pid"] == host_of(home).pid != hung.pid
        link.close()
    finally:
        hung.kill()
        hung.wait()


DEAF_HOST = UNANSWERING_HOST.replace("import os\n", "import os\nimport signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n", 1)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be ignored on Windows, where it ends the process outright")
def test_a_host_that_outlives_its_sigterm_fails_the_test_that_left_it_and_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_client, "HOST_STOP_WAIT_S", 0.5)
    deaf = subprocess.Popen([sys.executable, "-c", DEAF_HOST, str(tmp_path), "deaf"], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    try:
        assert deaf.stdout.readline().strip() == "listening"
        with pytest.raises(AssertionError, match=f"engine hosts \\[{deaf.pid}\\] were still running"):
            stop_hosts(tmp_path)
        assert deaf.poll() is not None
    finally:
        deaf.kill()
        deaf.wait()


def test_a_stale_record_whose_lock_is_free_is_replaced_without_killing_anything(home):
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        unused = socket.socket()
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
        unused.close()
        engine_wire.write_record(home, engine_wire.identity(PLUGIN_ROOT), engine_wire.HostRecord(port, "token", bystander.pid, None))
        link = engine_client.open_link(home, PLUGIN_ROOT, spawner())
        assert link.request({"op": "ping"}, 5.0)["pid"] == host_of(home).pid != bystander.pid
        assert bystander.poll() is None
        link.close()
    finally:
        bystander.kill()
        bystander.wait()


@pytest.mark.skipif(sys.platform == "win32", reason="sends SIGTERM, which Windows does not have")
def test_a_host_started_while_its_predecessor_is_exiting_waits_for_the_lock(home):
    slow_to_close = [stt(home, launcher(spawn=spawner(["--grace=60", "--host-idle=60", "--tick=0.1"])), text=text, hold=True) for text in ("a", "b")]
    predecessor = host_of(home)
    os.kill(predecessor.pid, signal.SIGTERM)
    assert eventually(lambda: host_of(home) is None, seconds=5.0)
    successor = engine_client.open_link(home, PLUGIN_ROOT, spawner(["--grace=60", "--host-idle=60", "--tick=0.1"]))
    assert host_of(home).pid != predecessor.pid and not host_gone(predecessor.pid)
    successor.close()
    for server in slow_to_close:
        server.close()


def test_orb_engines_lists_each_engine_with_the_servers_attached(home, capsys):
    from orb import cli
    server = stt(home, launcher({**OWNER, "pid": 4242, "repo": "/some/repo"}), text="x")
    assert cli.main(["engines", f"--home={home}"]) == 0
    out = capsys.readouterr().out
    assert 'stt fake {"text": "x"}  engine pid ' in out and "claude in /some/repo (orb pid 4242)" in out
    server.close()


def attach(home, plugin_root, text, pid):
    return stt(home, launcher({**OWNER, "pid": pid}, plugin_root=plugin_root), text=text)


def test_two_claude_code_copies_of_one_version_share_a_host_and_an_engine_process(home, tmp_path):
    first_copy = make_copy(tmp_path / "one" / "agent-orb" / "1.2.0", "1.2.0")
    second_copy = make_copy(tmp_path / "two" / "agent-orb" / "1.2.0", "1.2.0")
    first, second = attach(home, first_copy, "shared", 1), attach(home, second_copy, "shared", 2)
    assert (first.transcribe(CLIP), second.transcribe(CLIP)) == ("shared", "shared")
    [engine] = running(home, first_copy)
    assert host_of(home, first_copy).pid == host_of(home, second_copy).pid and owners_of(engine) == [1, 2]
    first.close()
    second.close()


def test_a_copilot_copy_and_a_claude_code_copy_of_one_version_run_two_hosts(home, tmp_path):
    copilot = make_copy(tmp_path / "installed" / "agent-orb", "1.2.0")
    claude = make_copy(tmp_path / "cache" / "agent-orb" / "1.2.0", "1.2.0")
    on_copilot, on_claude = attach(home, copilot, "same", 1), attach(home, claude, "same", 2)
    assert host_of(home, copilot).pid != host_of(home, claude).pid
    assert (owners_of(running(home, copilot)[0]), owners_of(running(home, claude)[0])) == ([1], [2])
    assert running(home, copilot)[0]["pid"] != running(home, claude)[0]["pid"]
    on_copilot.close()
    on_claude.close()


def test_two_versions_run_two_hosts_and_neither_lists_the_others_engines(home, tmp_path):
    old = make_copy(tmp_path / "agent-orb" / "1.2.0", "1.2.0")
    new = make_copy(tmp_path / "agent-orb" / "1.3.0", "1.3.0")
    on_old, on_new = attach(home, old, "old", 1), attach(home, new, "new", 2)
    assert host_of(home, old).pid != host_of(home, new).pid
    assert ([owners_of(e) for e in running(home, old)], [owners_of(e) for e in running(home, new)]) == ([[1]], [[2]])
    on_old.close()
    on_new.close()


def test_two_checkouts_run_two_hosts_and_a_windows_path_is_case_folded(home, tmp_path):
    first = make_copy(tmp_path / "Work" / "Orb", "1.2.0", git="file")
    second = make_copy(tmp_path / "work" / "orb-two", "1.2.0", git="folder")
    on_first, on_second = attach(home, first, "a", 1), attach(home, second, "b", 2)
    assert host_of(home, first).pid != host_of(home, second).pid
    assert engine_wire.identity(tmp_path / "Unmade" / "Orb", "win32") == engine_wire.identity(tmp_path / "unmade" / "orb", "win32")
    on_first.close()
    on_second.close()


def update_copilot_copy(root, version):
    (root / ".claude-plugin" / "plugin.json").write_text(f'{{"version": "{version}"}}', encoding="utf-8")


def test_an_orb_started_after_a_copilot_copy_changes_version_replaces_its_host(home, tmp_path):
    copy = make_copy(tmp_path / "installed" / "agent-orb", "1.0.0")
    before = attach(home, copy, "x", 1)
    old = host_of(home, copy)
    update_copilot_copy(copy, "1.1.0")
    after = attach(home, copy, "x", 2)
    new = host_of(home, copy)
    assert (old.version, new.version, new.pid != old.pid) == ("1.0.0", "1.1.0", True)
    assert eventually(lambda: host_gone(old.pid)) and after.transcribe(CLIP) == "x"
    assert owners_of(running(home, copy)[0]) == [2]
    after.close()
    before.close()


def test_an_orb_left_on_a_host_stopped_for_a_new_copilot_version_speaks_its_next_sentence_on_the_new_host(home, tmp_path):
    copy = make_copy(tmp_path / "installed" / "agent-orb", "1.0.0")
    before = attach(home, copy, "x", 1)
    old = host_of(home, copy)
    update_copilot_copy(copy, "1.1.0")
    after = attach(home, copy, "x", 2)
    assert eventually(lambda: host_gone(old.pid))
    assert before.transcribe(CLIP) == "x"
    assert (before.failures_in_a_row, before.failure, before.fallback_reason) == (0, None, None)
    new = host_of(home, copy)
    assert new.pid != old.pid and owners_of(running(home, copy)[0]) == [1, 2]
    before.close()
    after.close()


def test_an_orb_opened_before_a_copilot_update_attaching_again_leaves_the_new_host_alone(home, tmp_path):
    copy = make_copy(tmp_path / "installed" / "agent-orb", "1.0.0")
    opened_before = launcher({**OWNER, "pid": 1}, plugin_root=copy)
    first = stt(home, opened_before, text="x")
    update_copilot_copy(copy, "1.1.0")
    updated = attach(home, copy, "x", 2)
    replacement = host_of(home, copy)
    again = stt(home, opened_before, text="x")
    assert host_of(home, copy) == replacement and pid_alive(replacement.pid)
    assert owners_of(running(home, copy)[0]) == [1, 2]
    for engine in (first, updated, again):
        engine.close()


SLOW_FLAGS = ["--grace=60", "--host-idle=60", "--tick=0.1"]


def copy_fake(home, kind, name):
    """The built-in fake of `kind` under another name, so a test can select it and still have the default answer apart."""
    folder = home / ".config" / "voice-engines" / kind / name
    shutil.copytree(PLUGIN_ROOT / "engines" / kind / "fake", folder, ignore=shutil.ignore_patterns("__pycache__", "test_*.py"))
    manifest = json.loads((folder / "engine.json").read_text(encoding="utf-8"))
    (folder / "engine.json").write_text(json.dumps({**manifest, "name": name}), encoding="utf-8")


def twin_tts(home, launch, name, **load):
    """A tts on the engine `name`, which falls back to the plain fake, loaded without `load`."""
    return Tts(lambda chosen: {"engine": name, **load} if chosen in (None, name) else {"engine": chosen},
               lambda chosen: {"speed": 1.0}, home, launch=launch)


def say(tts_engine, timeout):
    return tts_engine.call(lambda chosen: {"op": "render", "text": "hi", **tts_engine.call_for(chosen)}, timeout)


def lines_of(path):
    return path.read_text(encoding="utf-8").split()


def engine_read(path, *ops):
    """The fake engine logging requests to `path` has read exactly these, in order."""
    return eventually(lambda: path.exists() and lines_of(path) == list(ops))


def test_a_call_queued_behind_a_stuck_one_fails_one_limit_after_the_orb_sent_it_not_after_the_engine_took_it(home, tmp_path):
    requests = tmp_path / "requests.txt"
    load = {"engine": "fake", "delay_s": 3.0, "log_requests": str(requests)}
    busy, queued = launcher({**OWNER, "pid": 1}, spawner(SLOW_FLAGS))("tts", load, home), launcher({**OWNER, "pid": 2})("tts", load, home)
    request = {"op": "render", "text": "hi"}
    answers = []
    working = threading.Thread(target=lambda: answers.append(busy.call(request, 30)))
    working.start()
    assert engine_read(requests, "render")
    engine_pid = busy.loaded["pid"]
    sent = time.monotonic()
    with pytest.raises(EngineError, match=r"^tts engine 'fake' did not answer within 2 s$"):
        queued.call(request, 2)
    waited = time.monotonic() - sent
    working.join(30)
    assert 1.9 <= waited < 3.0
    assert len(answers) == 1 and pid_alive(engine_pid)
    assert owners_of(running(home)[0]) == [1, 2]
    busy.close()
    queued.close()


def test_a_timed_out_call_gets_its_caller_an_error_counts_one_failure_in_that_orb_and_leaves_the_queued_orb_answered_by_exactly_one_replacement_with_no_stand_in_and_no_failure(home, tmp_path, monkeypatch):
    copy_fake(home, "tts", "stuck")
    monkeypatch.setitem(engines.DEFAULT, "tts", "fake")
    loads = tmp_path / "loads.txt"
    requests = tmp_path / "requests.txt"
    load = {"hang_once": str(tmp_path / "marker"), "log_loads": str(loads), "log_requests": str(requests)}
    caller = twin_tts(home, launcher({**OWNER, "pid": 1}, spawner(SLOW_FLAGS)), "stuck", **load)
    queued = twin_tts(home, launcher({**OWNER, "pid": 2}, spawner(SLOW_FLAGS)), "stuck", **load)
    stuck_pid = int(lines_of(loads)[0])
    replies = {}
    threads = [threading.Thread(target=lambda: replies.update(caller=say(caller, 2)))]
    threads[0].start()
    assert engine_read(requests, "render")
    threads.append(threading.Thread(target=lambda: replies.update(queued=say(queued, 4))))
    threads[1].start()
    for thread in threads:
        thread.join(60)
    assert set(replies) == {"caller", "queued"} and replies["queued"]["rate"] == 8000
    assert (caller.failures_in_a_row, caller.failure) == (1, "tts engine 'stuck' did not answer within 2 s; fake answered this one")
    assert (queued.failures_in_a_row, queued.failure, queued.fallback_reason) == (0, None, None)
    assert len(lines_of(loads)) == 2 and int(lines_of(loads)[1]) != stuck_pid and eventually(lambda: not pid_alive(stuck_pid), seconds=10)
    caller.close()
    queued.close()


def test_kill_9_of_the_host_leaves_no_engine_six_seconds_later_and_the_next_call_succeeds_without_a_notice(home, monkeypatch):
    copy_fake(home, "tts", "twin")
    monkeypatch.setitem(engines.DEFAULT, "tts", "fake")
    orb = twin_tts(home, launcher(spawn=spawner(SLOW_FLAGS)), "twin")
    say(orb, 30)
    engine_pid, host = orb.process.loaded["pid"], host_of(home).pid
    hard_kill(host)
    assert eventually(lambda: not pid_alive(engine_pid), seconds=6.0)
    assert say(orb, 30)["rate"] == 8000
    assert (orb.failures_in_a_row, orb.failure, orb.fallback_reason) == (0, None, None) and host_of(home).pid != host
    orb.close()


def test_an_engine_that_dies_between_calls_is_replaced_once_for_every_orb_on_it(home, tmp_path, monkeypatch):
    copy_fake(home, "tts", "twin")
    monkeypatch.setitem(engines.DEFAULT, "tts", "fake")
    loads = tmp_path / "loads.txt"
    orbs = [twin_tts(home, launcher({**OWNER, "pid": pid}, spawner(SLOW_FLAGS)), "twin", log_loads=str(loads)) for pid in (1, 2)]
    for orb in orbs:
        say(orb, 30)
    hard_kill(orbs[0].process.loaded["pid"])
    assert eventually(lambda: running(home) == [])
    for orb in orbs:
        say(orb, 30)
    assert len(lines_of(loads)) == 2 and len(set(lines_of(loads))) == 2
    assert [(orb.failures_in_a_row, orb.failure, orb.fallback_reason) for orb in orbs] == [(0, None, None)] * 2
    assert owners_of(running(home)[0]) == [1, 2]
    for orb in orbs:
        orb.close()


def test_two_orbs_whose_engines_fail_share_one_default_process(home, tmp_path, monkeypatch):
    copy_fake(home, "tts", "twin")
    monkeypatch.setitem(engines.DEFAULT, "tts", "fake")
    loads = tmp_path / "loads.txt"
    orbs = [Tts(lambda chosen: {"engine": "fake", "log_loads": str(loads)} if chosen == "fake" else {"engine": "twin", "fail": True},
                lambda chosen: {"speed": 1.0}, home, launch=launcher({**OWNER, "pid": pid}, spawner(SLOW_FLAGS))) for pid in (1, 2)]
    assert [orb.name for orb in orbs] == ["fake", "fake"]
    assert len(lines_of(loads)) == 1
    assert [engine["name"] for engine in running(home)] == ["fake"] and owners_of(running(home)[0]) == [1, 2]
    for orb in orbs:
        orb.close()


def test_three_failures_in_a_row_make_the_default_sticky_and_leave_another_orb_alone(home, monkeypatch):
    copy_fake(home, "tts", "twin")
    monkeypatch.setitem(engines.DEFAULT, "tts", "fake")
    in_a_row = engines.STICKY_AFTER_FAILURES
    broken_run, run = list(range(1, in_a_row)), list(range(in_a_row + 1, 2 * in_a_row + 1))
    load = {"seconds_per_word": 0.1, "fail_renders": broken_run + run}
    failing, other = (twin_tts(home, launcher({**OWNER, "pid": pid}, spawner(SLOW_FLAGS)), "twin", **load) for pid in (1, 2))
    default_word, twin_word = 400, 800
    sizes = [decode_pcm(say(failing, 30)["pcm"]).size for _ in range(2 * in_a_row - 1)]
    assert failing.name == "twin"
    sizes.append(decode_pcm(say(failing, 30)["pcm"]).size)
    assert sizes == [default_word] * (in_a_row - 1) + [twin_word] + [default_word] * in_a_row and failing.name == "fake"
    assert decode_pcm(say(other, 30)["pcm"]).size == twin_word
    assert (other.name, other.failures_in_a_row, other.failure, other.fallback_reason) == ("twin", 0, None, None)
    failing.close()
    other.close()


MID_CALL_SERVER = """
import sys
from pathlib import Path

import numpy as np

from orb import engine_client
from orb.engines import Stt

launch = engine_client.launcher({"pid": 98, "repo": "/killed", "agent": "claude"})
server = Stt(lambda name: {"engine": name or "fake", "delay_s": 20, "log_requests": sys.argv[2]}, Path(sys.argv[1]), launch=launch)
print("attached", flush=True)
server.transcribe(np.zeros(1600, dtype=np.float32))
"""


def test_an_orb_killed_during_its_own_call_is_removed_within_2_s(home, tmp_path):
    engine_client.open_link(home, PLUGIN_ROOT, spawner(SLOW_FLAGS)).close()
    requests = tmp_path / "requests.txt"
    doomed = subprocess.Popen([sys.executable, "-c", MID_CALL_SERVER, str(home), str(requests)], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    try:
        assert doomed.stdout.readline().strip() == "attached"
        assert eventually(lambda: owners_of(running(home)[0]) == [98])
        assert engine_read(requests, "transcribe")
        hard_kill(doomed.pid)
        doomed.wait()
        assert eventually(lambda: running(home)[0]["owners"] == [], seconds=2.0)
    finally:
        doomed.kill()
        doomed.wait()


SPINNING_HOSTS = 16


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM ends a Windows process without running its handler")
@pytest.mark.timeout(90)
def test_a_host_sent_sigterm_while_its_main_loop_is_between_waits_still_exits(home):
    hosts = [subprocess.Popen([sys.executable, "-m", "orb.engine_host", f"--home={home}", f"--identity=spin{n}", "--grace=60", "--host-idle=60", "--tick=0"],
                              cwd=PLUGIN_ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for n in range(SPINNING_HOSTS)]
    try:
        assert eventually(lambda: all(engine_wire.read_record(home, f"spin{n}") for n in range(SPINNING_HOSTS)))
        for host in hosts:
            host.send_signal(signal.SIGTERM)
        assert eventually(lambda: all(host.poll() is not None for host in hosts), seconds=10.0)
    finally:
        for host in hosts:
            host.kill()
            host.wait()


def stop_through_the_command_line(home):
    began = time.monotonic()
    assert cli.main(["engines", "stop", f"--home={home}"]) == 0
    return time.monotonic() - began


def hold_engines(home, texts, owners=OWNER):
    return [stt(home, launcher({**owners, "pid": pid}, spawner(SLOW_FLAGS)), text=text, hold=True) for pid, text in enumerate(texts, 1)]


def test_orb_engines_stop_returns_only_after_every_engine_pid_is_gone(home):
    orbs = hold_engines(home, ("a", "b"))
    pids = [engine["pid"] for engine in running(home)]
    assert len(pids) == 2 and all(pid_alive(pid) for pid in pids)
    took = stop_through_the_command_line(home)
    assert [pid_alive(pid) for pid in pids] == [False, False]
    assert took < engines.EXIT_WAIT_S + 3.0
    for orb in orbs:
        orb.close()


def test_stop_closes_an_engine_still_loading(home, tmp_path):
    started = tmp_path / "started.txt"
    outcome = []

    def attach_and_hold():
        try:
            launcher(spawn=spawner(SLOW_FLAGS))("stt", {"engine": "fake", "hold": True, "download_s": 60, "log_start": str(started)}, home)
        except EngineError as e:
            outcome.append(e)

    attaching = threading.Thread(target=attach_and_hold, daemon=True)
    attaching.start()
    assert eventually(lambda: started.exists() and lines_of(started))
    loading_pid = int(lines_of(started)[0])
    assert pid_alive(loading_pid)
    stop_through_the_command_line(home)
    assert not pid_alive(loading_pid)
    attaching.join(10)
    assert not attaching.is_alive() and len(outcome) == 1


def test_stop_closes_three_engines_in_one_wait(home):
    orbs = hold_engines(home, ("a", "b", "c"))
    pids = [engine["pid"] for engine in running(home)]
    assert len(pids) == 3
    assert stop_through_the_command_line(home) < 2 * engines.EXIT_WAIT_S
    assert [pid_alive(pid) for pid in pids] == [False] * 3
    for orb in orbs:
        orb.close()


def test_after_stop_the_next_sentence_succeeds_on_a_new_host_and_the_old_pids_are_gone(home):
    orb = stt(home, launcher(spawn=spawner(SLOW_FLAGS)), text="again")
    assert orb.transcribe(CLIP) == "again"
    old_host, old_engine = host_of(home).pid, running(home)[0]["pid"]
    stop_through_the_command_line(home)
    assert orb.transcribe(CLIP) == "again"
    assert (orb.failures_in_a_row, orb.failure, orb.fallback_reason) == (0, None, None)
    assert host_of(home).pid != old_host and running(home)[0]["pid"] != old_engine
    assert host_gone(old_host) and not pid_alive(old_engine)
    orb.close()


def test_an_engines_listed_pid_is_python_not_uv(home):
    orb = stt(home, launcher(), text="x")
    name = process_name(running(home)[0]["pid"])
    assert "python" in name.lower() and not name.lower().lstrip('"').startswith("uv")
    orb.close()


def test_the_host_logs_a_warning_when_it_had_to_kill_an_engine(home):
    orbs = hold_engines(home, ("a",))
    stop_through_the_command_line(home)
    log = engine_wire.log_file(home, engine_wire.identity(PLUGIN_ROOT)).read_text(encoding="utf-8")
    assert "stt engine 'fake' did not exit within 5 s of its input closing and was killed" in log
    orbs[0].close()


def test_a_share_false_engine_has_one_listing_per_process(home):
    copy_fake(home, "stt", "solo")
    manifest = home / ".config" / "voice-engines" / "stt" / "solo" / "engine.json"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text(encoding="utf-8")), "share": False}), encoding="utf-8")
    launch = launcher(spawn=spawner(SLOW_FLAGS))
    orbs = [launch("stt", {"engine": "solo"}, home) for _ in range(2)]
    listed = running(home)
    assert [(e["name"], len(e["owners"])) for e in listed] == [("solo", 1), ("solo", 1)] and len({e["pid"] for e in listed}) == 2
    for orb in orbs:
        orb.close()


SLOW_SPAWN_S = 11.0


@pytest.mark.timeout(120)
def test_a_second_orb_waits_out_a_hung_host_being_replaced_and_connects(home):
    host_identity = engine_wire.identity(PLUGIN_ROOT)
    hung = subprocess.Popen([sys.executable, "-c", UNANSWERING_HOST, str(home), host_identity], cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, text=True)
    spawn = spawner()

    def slow_spawn(*args):
        time.sleep(SLOW_SPAWN_S)
        spawn(*args)

    links, failures = [], []

    def open_one():
        try:
            links.append(engine_client.open_link(home, PLUGIN_ROOT, slow_spawn))
        except EngineError as e:
            failures.append(e)

    try:
        assert hung.stdout.readline().strip() == "listening"
        orbs = [threading.Thread(target=open_one) for _ in range(2)]
        for orb in orbs:
            orb.start()
        for orb in orbs:
            orb.join(90)
        assert failures == [] and len(links) == 2
        assert {link.request({"op": "ping"}, 5.0)["pid"] for link in links} == {host_of(home).pid}
        assert host_of(home).pid != hung.pid
    finally:
        for link in links:
            link.close()
        hung.kill()
        hung.wait()


def counting_attaches(monkeypatch):
    attaches = []
    attach = engine_client.attach
    monkeypatch.setattr(engine_client, "attach", lambda attachment, *rest: (attaches.append(attachment), attach(attachment, *rest))[1])
    return attaches


def remote(home, **settings):
    return launcher()("tts", {"engine": "fake", **settings}, home)


STREAMED = {"op": "render", "text": "one two three four", "stream": True}


def test_a_streamed_render_comes_through_the_host_piece_by_piece(home):
    engine = remote(home, pieces=3)
    lines = list(engine.stream(STREAMED))
    assert [bool(line.get("more")) for line in lines] == [True, True, True, False]
    assert sum(decode_pcm(line["pcm"]).size for line in lines) == 1600
    engine.close()


def test_one_orb_streams_through_the_host_while_another_orbs_plain_render_waits_behind_it_and_both_complete(home, tmp_path):
    release = tmp_path / "release"
    settings = {"pieces": 2, "hold_final_until": str(release)}
    streaming = launcher({**OWNER, "pid": 1})("tts", {"engine": "fake", **settings}, home)
    waiting = launcher({**OWNER, "pid": 2})("tts", {"engine": "fake", **settings}, home)
    [shared] = running(home)
    assert owners_of(shared) == [1, 2]
    heard, answered = [], []
    pieces = streaming.stream(STREAMED)
    heard.append(next(pieces))
    streamer = threading.Thread(target=lambda: heard.extend(pieces), daemon=True)
    streamer.start()
    queued = threading.Thread(target=lambda: answered.append(waiting.call({"op": "render", "text": "plain"})), daemon=True)
    queued.start()
    assert eventually(lambda: len(heard) == 2)
    assert answered == [] and queued.is_alive()
    release.write_text("go")
    streamer.join(30)
    queued.join(30)
    assert [bool(line.get("more")) for line in heard] == [True, True, False] and answered[0]["text"] == "plain"
    streaming.close()
    waiting.close()


def test_a_connection_that_breaks_after_the_first_piece_fails_the_render_and_attaches_no_second_time(home, monkeypatch):
    engine = remote(home, pieces=3, piece_delay_s=0.2)
    attaches = counting_attaches(monkeypatch)
    pieces = engine.stream(STREAMED)
    next(pieces)
    engine.link.sock.shutdown(socket.SHUT_RDWR)
    with pytest.raises(EngineError):
        list(pieces)
    assert attaches == []
    engine.close()


def test_a_connection_that_broke_before_a_streamed_render_is_attached_again_and_the_render_made_once_more(home, monkeypatch):
    engine = remote(home, pieces=2)
    attaches = counting_attaches(monkeypatch)
    engine.link.sock.shutdown(socket.SHUT_RDWR)
    assert [bool(line.get("more")) for line in engine.stream(STREAMED)] == [True, True, False]
    assert len(attaches) == 1
    engine.close()


def test_a_streamed_render_given_up_on_that_keeps_going_past_the_drain_limit_lets_go_of_the_connection(home, monkeypatch):
    monkeypatch.setattr(engines, "ABANDONED_STREAM_DRAIN_S", 0.3)
    engine = remote(home, pieces=200, piece_delay_s=0.1)
    pieces = engine.stream(STREAMED)
    next(pieces)
    given_up = time.monotonic()
    pieces.close()
    assert time.monotonic() - given_up < 2 and not engine.alive
    engine.close()


def test_a_streamed_render_given_up_on_that_falls_silent_after_a_piece_lets_go_of_the_connection_within_the_drain_limit(home, monkeypatch):
    monkeypatch.setattr(engines, "ABANDONED_STREAM_DRAIN_S", 0.3)
    engine = remote(home, pieces=3, quiet_after=1)
    pieces = engine.stream(STREAMED)
    next(pieces)
    given_up = time.monotonic()
    pieces.close()
    assert time.monotonic() - given_up < 2 and not engine.alive
    engine.close()


def test_a_streamed_render_abandoned_before_its_first_piece_ends_at_once_without_attaching_again(home, tmp_path, monkeypatch):
    requests = tmp_path / "requests.txt"
    engine = remote(home, pieces=2, hang_once=str(tmp_path / "hung"), log_requests=str(requests))
    attaches = counting_attaches(monkeypatch)
    ended = []

    def render():
        try:
            list(engine.stream(STREAMED))
        except EngineError as e:
            ended.append(e)

    rendering = threading.Thread(target=render)
    rendering.start()
    assert engine_read(requests, "render")
    engine.abandon()
    rendering.join(3)
    assert not rendering.is_alive() and len(ended) == 1 and attaches == [] and not engine.alive
    engine.close()


def test_an_engine_stuck_on_an_abandoned_render_is_replaced_so_another_attachment_renders_without_waiting(home, tmp_path):
    marker, requests = str(tmp_path / "hung"), tmp_path / "requests.txt"
    stuck = remote(home, pieces=2, hang_once=marker, log_requests=str(requests))
    def render():
        with contextlib.suppress(EngineError):
            list(stuck.stream(STREAMED))

    threading.Thread(target=render, daemon=True).start()
    assert engine_read(requests, "render")
    stuck.abandon()
    other = remote(home, pieces=2, hang_once=marker, log_requests=str(requests))
    asked = time.monotonic()
    lines = list(other.stream(STREAMED, timeout=10))
    assert not lines[-1].get("more") and time.monotonic() - asked < 8
    other.close()
    stuck.close()


def test_a_render_queued_behind_another_orbs_that_is_given_up_on_leaves_that_orbs_render_running(home, tmp_path):
    requests = tmp_path / "requests.txt"
    settings = {"pieces": 3, "piece_delay_s": 0.1, "delay_s": 2.0, "log_requests": str(requests)}
    healthy = launcher({**OWNER, "pid": 1})("tts", {"engine": "fake", **settings}, home)
    queued = launcher({**OWNER, "pid": 2})("tts", {"engine": "fake", **settings}, home)
    [engine] = running(home)
    got, failures = [], []

    def render():
        try:
            got.extend(healthy.stream(STREAMED, timeout=30))
        except EngineError as e:
            failures.append(e)

    rendering = threading.Thread(target=render, daemon=True)
    rendering.start()
    assert engine_read(requests, "render")

    def wait_behind():
        with contextlib.suppress(EngineError):
            list(queued.stream(STREAMED, timeout=30))

    threading.Thread(target=wait_behind, daemon=True).start()
    time.sleep(0.5)
    queued.abandon()
    rendering.join(15)
    assert failures == [] and len(got) == 4 and [e["pid"] for e in running(home)] == [engine["pid"]]
    healthy.close()


def test_a_render_given_up_on_after_its_first_piece_leaves_the_shared_engine_running_for_another_orb(home):
    settings = {"pieces": 6, "piece_delay_s": 0.3}
    speaking = launcher({**OWNER, "pid": 1})("tts", {"engine": "fake", **settings}, home)
    other = launcher({**OWNER, "pid": 2})("tts", {"engine": "fake", **settings}, home)
    [engine] = running(home)
    pieces = speaking.stream(STREAMED, timeout=30)
    next(pieces)
    speaking.abandon()
    lines = list(other.stream(STREAMED, timeout=30))
    assert not lines[-1].get("more") and [e["pid"] for e in running(home)] == [engine["pid"]]
    other.close()
    speaking.close()


def test_a_connection_that_goes_after_its_stream_failed_without_a_piece_leaves_the_shared_engine_running(home):
    settings = {"pieces": 3, "fail_renders": [1]}
    failing = launcher({**OWNER, "pid": 1})("tts", {"engine": "fake", **settings}, home)
    other = launcher({**OWNER, "pid": 2})("tts", {"engine": "fake", **settings}, home)
    [engine] = running(home)
    with pytest.raises(EngineError):
        list(failing.stream(STREAMED, timeout=30))
    failing.abandon()
    assert eventually(lambda: [owners_of(e) for e in running(home)] != [[1, 2]])
    lines = list(other.stream(STREAMED, timeout=30))
    assert not lines[-1].get("more") and [e["pid"] for e in running(home)] == [engine["pid"]]
    other.close()
    failing.close()


def test_a_streamed_render_given_up_on_leaves_the_connection_answering_the_next_request(home, monkeypatch):
    engine = remote(home, pieces=3, piece_delay_s=0.05)
    attaches = counting_attaches(monkeypatch)
    pieces = engine.stream(STREAMED)
    next(pieces)
    pieces.close()
    assert engine.call({"op": "render", "text": "next"})["text"] == "next" and attaches == []
    engine.close()

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

DOOR = Path(__file__).with_name("door.mjs")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

DRIVER = """
import fs from "node:fs";
import readline from "node:readline";
const [failCode, failTimes] = (process.env.RENAME_FAILS ?? ":0").split(":");
let failsLeft = Number(failTimes);
const rename = fs.renameSync;
fs.renameSync = (...args) => {
  if (failsLeft-- > 0) throw Object.assign(new Error(`${failCode}: the record is held`), { code: failCode });
  return rename(...args);
};
const { openDoor } = await import(process.env.DOOR_URL);
const session = process.env.SESSION;
let shown = process.env.SHOWN;
const listeners = [];
const answers = JSON.parse(process.env.ANSWERS ?? "[]");
const foreground = process.env.FOREGROUND_FAILS
  ? { ours: async () => { throw new Error("this Copilot has no foreground session API"); }, onChange() {} }
  : {
      ours: async () => {
        const step = answers.shift() ?? {};
        const answer = step.shown ?? shown === session;
        const delay = step.ms ?? Number(process.env.FIRST_ANSWER_MS ?? 0);
        process.env.FIRST_ANSWER_MS = "0";
        if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
        if (step.fails) throw new Error("the foreground request failed");
        return answer;
      },
      onChange: (listener) => listeners.push(listener),
    };
readline.createInterface({ input: process.stdin }).on("line", (line) => {
  shown = line.trim();
  listeners.forEach((listener) => listener());
});
process.stdin.on("end", () => process.exit(0));
openDoor({
  recordFile: process.env.RECORD,
  record: { sessionId: session },
  routes: { "GET /health": async () => [200, { ok: true, sessionId: session }] },
  log: (message) => process.stderr.write(message + "\\n"),
  foreground,
});
"""


class Extension:
    def __init__(self, record: Path, session: str, shown: str, fails=False, first_answer_ms=0, answers=(), rename_fails=""):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COPILOT"))}
        env.update({"DOOR_URL": DOOR.as_uri(), "RECORD": str(record), "SESSION": session, "SHOWN": shown})
        if fails:
            env["FOREGROUND_FAILS"] = "1"
        if first_answer_ms:
            env["FIRST_ANSWER_MS"] = str(first_answer_ms)
        if answers:
            env["ANSWERS"] = json.dumps(list(answers))
        if rename_fails:
            env["RENAME_FAILS"] = rename_fails
        self.session = session
        self.proc = subprocess.Popen(["node", "--input-type=module", "-e", DRIVER], env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def show(self, session: str):
        self.proc.stdin.write(session + "\n")
        self.proc.stdin.flush()

    def close(self) -> str:
        if self.proc.poll() is None:
            self.proc.stdin.close()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        return self.proc.stderr.read()


def door_answers(record: Path, seconds=10.0) -> str | None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            door = json.loads(record.read_text(encoding="utf-8"))
            request = urllib.request.Request(f"http://127.0.0.1:{door['port']}/health", headers={"x-orb-secret": door["secret"]})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=1) as reply:
                return json.loads(reply.read())["sessionId"]
        except (OSError, ValueError, KeyError):
            time.sleep(0.1)
    return None


def door_answers_as(record: Path, session: str, seconds=10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if door_answers(record, deadline - time.monotonic()) == session:
            return True
        time.sleep(0.1)
    return False


def test_a_session_resumed_in_a_running_copilot_takes_the_orb(tmp_path):
    record = tmp_path / "copilot-channel.json"
    started = Extension(record, "started", shown="started")
    resumed = None
    try:
        assert door_answers_as(record, "started")
        started.show("resumed")
        resumed = Extension(record, "resumed", shown="resumed")
        assert door_answers_as(record, "resumed")
    finally:
        started.close()
        if resumed:
            resumed.close()


def test_a_session_moved_to_the_background_lets_go_of_the_port(tmp_path):
    record = tmp_path / "copilot-channel.json"
    holder = Extension(record, "holder", shown="holder")
    try:
        assert door_answers_as(record, "holder")
        holder.show("elsewhere")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and door_answers(record, 0.2) is not None:
            time.sleep(0.1)
        assert door_answers(record, 0.2) is None and holder.proc.poll() is None
    finally:
        holder.close()


def test_only_the_session_switched_to_takes_the_door_when_three_wait(tmp_path):
    record = tmp_path / "copilot-channel.json"
    sessions = [Extension(record, name, shown="first") for name in ("first", "second", "third")]
    try:
        assert door_answers_as(record, "first")
        for extension in sessions:
            extension.show("second")
        assert door_answers_as(record, "second")
        logs = [extension.close() for extension in sessions]
        assert "listening" not in logs[2]
    finally:
        for extension in sessions:
            extension.close()


def test_a_session_switched_back_to_takes_the_door_back(tmp_path):
    record = tmp_path / "copilot-channel.json"
    sessions = [Extension(record, name, shown="first") for name in ("first", "second")]
    try:
        assert door_answers_as(record, "first")
        for target in ("second", "first"):
            for extension in sessions:
                extension.show(target)
            assert door_answers_as(record, target)
    finally:
        for extension in sessions:
            extension.close()



def test_a_session_switched_away_from_while_waiting_does_not_take_the_freed_port(tmp_path):
    record = tmp_path / "copilot-channel.json"
    holder = Extension(record, "holder", shown="holder")
    waiting = None
    try:
        assert door_answers_as(record, "holder")
        waiting = Extension(record, "waiting", shown="waiting")
        time.sleep(0.5)
        waiting.show("holder")
        holder.close()
        deadline = time.monotonic() + 4.5
        while time.monotonic() < deadline:
            assert door_answers(record, 0.2) is None
            time.sleep(0.2)
    finally:
        holder.close()
        if waiting:
            waiting.close()


def test_a_late_answer_from_before_a_switch_does_not_take_the_door(tmp_path):
    record = tmp_path / "copilot-channel.json"
    stale = Extension(record, "stale", shown="stale", first_answer_ms=800)
    try:
        stale.show("other")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            assert door_answers(record, 0.2) is None
            time.sleep(0.2)
    finally:
        stale.close()


def test_a_session_waiting_on_a_held_port_takes_it_after_repeated_switches_to_it(tmp_path):
    record = tmp_path / "copilot-channel.json"
    holder = Extension(record, "holder", shown="holder")
    waiting = None
    try:
        assert door_answers_as(record, "holder")
        waiting = Extension(record, "waiting", shown="waiting")
        time.sleep(0.5)
        for _ in range(3):
            waiting.show("waiting")
            time.sleep(0.2)
        holder.close()
        assert door_answers_as(record, "waiting")
        time.sleep(3.5)
        assert waiting.proc.poll() is None and door_answers(record, 1) == "waiting"
    finally:
        holder.close()
        if waiting:
            waiting.close()

def test_a_copilot_without_the_foreground_api_still_gets_a_door(tmp_path):
    record = tmp_path / "copilot-channel.json"
    alone = Extension(record, "alone", shown="nobody", fails=True)
    try:
        assert door_answers_as(record, "alone")
    finally:
        alone.close()


def never_answers(record: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if door_answers(record, 0.2) is not None:
            return False
        time.sleep(0.2)
    return True


def test_a_failed_check_in_a_background_session_does_not_take_the_door(tmp_path):
    record = tmp_path / "copilot-channel.json"
    background = Extension(record, "background", shown="other", answers=[{"shown": False}, {"fails": True}])
    try:
        time.sleep(0.5)
        background.show("still-other")
        assert never_answers(record, 2.0)
    finally:
        background.close()


def test_a_failed_check_after_an_overtaken_answer_keeps_the_newest_answer(tmp_path):
    record = tmp_path / "copilot-channel.json"
    background = Extension(record, "background", shown="other",
                           answers=[{"shown": True, "ms": 800}, {"shown": False}, {"fails": True}])
    try:
        time.sleep(0.3)
        background.show("still-other")
        time.sleep(1.0)
        background.show("still-other")
        assert never_answers(record, 2.0)
    finally:
        background.close()



@pytest.mark.parametrize("code", ["EPERM", "EBUSY", "EACCES"])
def test_a_record_held_open_for_a_moment_is_written_once_it_is_free(tmp_path, code):
    record = tmp_path / "copilot-channel.json"
    door = Extension(record, "held", shown="held", rename_fails=f"{code}:5")
    try:
        assert door_answers_as(record, "held")
    finally:
        door.close()


def temporary_files(folder: Path) -> list[Path]:
    return sorted(folder.glob("copilot-channel.json.*.tmp"))


class LogLines:
    """The door's stderr, read as it comes, so a test can wait for a line without closing the door."""

    def __init__(self, door: Extension):
        self.lines, self.seen = [], threading.Condition()
        self.reader = threading.Thread(target=self.read, args=(door.proc.stderr,), daemon=True)
        self.reader.start()

    def read(self, stream):
        for line in stream:
            with self.seen:
                self.lines.append(line)
                self.seen.notify_all()

    def wait_for(self, text: str, count=1, seconds=15.0) -> bool:
        with self.seen:
            return self.seen.wait_for(lambda: sum(text in line for line in self.lines) >= count, seconds)


def test_a_record_that_cannot_be_written_is_named_and_its_temporary_file_removed(tmp_path):
    record = tmp_path / "copilot-channel.json"
    door = Extension(record, "stuck", shown="stuck", rename_fails="EPERM:1000")
    log = LogLines(door)
    try:
        assert log.wait_for(f"could not write the door record {record}: EPERM"), "".join(log.lines)
        assert (door.proc.poll(), record.exists(), temporary_files(tmp_path)) == (None, False, [])
    finally:
        door.close()


def test_a_record_held_past_the_retries_is_written_on_the_next_try(tmp_path):
    record = tmp_path / "copilot-channel.json"
    door = Extension(record, "late", shown="late", rename_fails="EPERM:41")
    log = LogLines(door)
    try:
        assert log.wait_for(f"could not write the door record {record}: EPERM"), "".join(log.lines)
        assert door_answers_as(record, "late")
    finally:
        door.close()


def test_an_error_that_is_not_a_hold_is_named_without_retrying_at_once(tmp_path):
    record = tmp_path / "copilot-channel.json"
    door = Extension(record, "odd", shown="odd", rename_fails="EINVAL:1")
    log = LogLines(door)
    try:
        assert log.wait_for(f"could not write the door record {record}: EINVAL"), "".join(log.lines)
        assert not record.exists()
        assert door_answers_as(record, "odd")
    finally:
        door.close()


def test_a_write_still_retrying_when_the_session_is_hidden_and_shown_again_leaves_the_new_door_answering(tmp_path):
    record = tmp_path / "copilot-channel.json"
    door = Extension(record, "back", shown="back", rename_fails="EPERM:20")
    log = LogLines(door)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not temporary_files(tmp_path):
            time.sleep(0.01)
        door.show("elsewhere")
        assert log.wait_for("let go of the door"), "".join(log.lines)
        door.show("back")
        assert log.wait_for("listening on", count=1), "".join(log.lines)
        assert door_answers_as(record, "back") and "could not write" not in "".join(log.lines)
    finally:
        door.close()


def test_a_write_still_retrying_when_the_session_is_hidden_writes_no_record_and_removes_only_its_own_temporary_file(tmp_path):
    record, anothers = tmp_path / "copilot-channel.json", tmp_path / "copilot-channel.json.99999.tmp"
    anothers.write_text("{}", encoding="utf-8")
    door = Extension(record, "gone", shown="gone", rename_fails="EPERM:20")
    log = LogLines(door)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and temporary_files(tmp_path) == [anothers]:
            time.sleep(0.01)
        door.show("elsewhere")
        assert log.wait_for("let go of the door"), "".join(log.lines)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and temporary_files(tmp_path) != [anothers]:
            time.sleep(0.05)
        assert (record.exists(), temporary_files(tmp_path), "listening on" in "".join(log.lines)) == (False, [anothers], False)
    finally:
        door.close()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to replace a file another process has open")
def test_a_record_the_orb_is_reading_is_written_once_the_orb_lets_go(tmp_path):
    record = tmp_path / "copilot-channel.json"
    record.write_text("{}", encoding="utf-8")
    with open(record, encoding="utf-8"):
        door = Extension(record, "read", shown="read")
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not temporary_files(tmp_path):
                time.sleep(0.05)
            assert temporary_files(tmp_path) and door.proc.poll() is None
        except BaseException:
            door.close()
            raise
    try:
        assert door_answers_as(record, "read")
    finally:
        door.close()

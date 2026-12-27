"""The agent link: how a request reaches Claude Code (the channel) or Copilot (the extension's door), and how the orb
decides which one it is attached to."""
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from orb import PLUGIN_ROOT, loopback
from orb.state import channel_file, pid_alive, read_json

PROBE_TIMEOUT_S = 2
COPILOT_START = "copilot --experimental"
COPILOT_LOADING = ("Not attached: Copilot is running here but the session on screen has not loaded the orb; answer Copilot "
                   "if it asks to allow the agent-orb extension, or restart it as " + COPILOT_START + " with the plugin")


class LinkError(RuntimeError):
    pass


class RequestEnded(Exception):
    """The request ended without a reply, such as one cancelled in the agent's own window."""


class Stopped(Enum):
    """What Stop did to a request the orb was waiting on."""
    ABORTED = "aborted"  # the agent's turn was cancelled
    RELEASED = "released"  # nothing was cancelled; the orb stops waiting and the agent carries on
    STILL_WAITING = "still waiting"  # nothing could be done from here; the reply will still come


@dataclass
class ChannelInfo:
    port: int
    secret: str
    pid: int
    repo_root: str
    session_pid: int | None = None


def live_record(path: Path, keys: tuple[str, ...]) -> dict | None:
    record = read_json(path)
    if not record or not all(k in record for k in keys):
        return None
    pid, port = record.get("pid"), record.get("port")
    if type(pid) is not int or not pid_alive(pid):
        return None
    if type(port) is not int or not 0 < port < 65536:
        return None
    return record


def read_channel(state: Path) -> ChannelInfo | None:
    record = live_record(channel_file(state), ("port", "secret", "pid", "repoRoot"))
    if not record:
        return None
    session_pid = record.get("sessionPid")
    return ChannelInfo(int(record["port"]), str(record["secret"]), int(record["pid"]), str(record["repoRoot"]),
                       int(session_pid) if isinstance(session_pid, int) else None)


def channel_bound(info: ChannelInfo | None) -> bool:
    """True only when the channel answers /health with ok, i.e. a session finished the MCP handshake."""
    if not info:
        return False
    try:
        request = urllib.request.Request(f"{loopback.origin(info.port)}/health", headers={"X-Orb-Secret": info.secret})
        with loopback.urlopen(request, timeout=PROBE_TIMEOUT_S) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("ok"))
    except (urllib.error.URLError, OSError, ValueError):
        return False


def claude_process_started(transcript: Path, session_id: str | None, pid: int | None) -> datetime | None:
    """When the process `pid` running `session_id` began, from the record Claude Code keeps of each running process
    beside its `projects` folder. None when it keeps none that says so for this session."""
    record = read_json(transcript.parents[2] / "sessions" / f"{pid}.json") or {}
    started = record.get("startedAt")
    if record.get("sessionId") != session_id or not isinstance(started, (int, float)):
        return None
    return datetime.fromtimestamp(started / 1000, timezone.utc)


def post_prompt(info: ChannelInfo, text: str, request_id: str) -> None:
    body = json.dumps({"text": text, "req": request_id}).encode("utf-8")
    request = urllib.request.Request(f"{loopback.origin(info.port)}/prompt", body, method="POST",
                                     headers={"X-Orb-Secret": info.secret, "Content-Type": "application/json"})
    try:
        with loopback.urlopen(request, timeout=PROBE_TIMEOUT_S) as r:
            r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise LinkError(f"channel refused the request ({e.code}): {detail}")
    except (urllib.error.URLError, OSError) as e:
        raise LinkError(f"channel unreachable on port {info.port}: {e}")


def restart_command() -> str:
    marketplace = json.loads((PLUGIN_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))["name"]
    return f"claude --dangerously-load-development-channels plugin:agent-orb@{marketplace}"


def select_agent(requested: str | None, claude_ok: bool, copilot_ok: bool) -> str:
    """The one agent to attach to. Never guesses: with no flag, exactly one must answer."""
    if requested in ("claude", "copilot"):
        return requested
    if claude_ok and copilot_ok:
        raise LinkError("both Claude Code's channel and Copilot's door answer; pass --agent claude or --agent copilot")
    if claude_ok:
        return "claude"
    if copilot_ok:
        return "copilot"
    raise LinkError("no agent answers: start Claude Code with the channel flag (" + restart_command() +
                    ") or Copilot with the agent-orb plugin (" + COPILOT_START + "), then run orb open again")


def claude_home() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def git_common_dir(path: Path) -> Path | None:
    for folder in (path, *path.parents):
        marker = folder / ".git"
        if marker.is_dir():
            return marker.resolve()
        if marker.is_file():
            try:
                link = marker.read_text(encoding="utf-8").strip()
            except OSError:
                return None
            if not link.startswith("gitdir:"):
                return None
            gitdir = (folder / link.removeprefix("gitdir:").strip()).resolve()
            try:
                return (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
            except OSError:
                return gitdir
    return None


def in_checkout_of(cwd: Path, repo: Path) -> bool:
    common = git_common_dir(repo)
    if common is None:
        return cwd == repo or repo in cwd.parents
    return git_common_dir(cwd) == common


def live_claude_sessions(home: Path, repo: Path) -> list[dict]:
    live = []
    for path in sorted((home / "sessions").glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cwd = record.get("cwd")
        if not (isinstance(cwd, str) and Path(cwd).is_absolute()):
            continue
        if isinstance(record.get("pid"), int) and pid_alive(record["pid"]) and in_checkout_of(Path(cwd), repo):
            live.append(record)
    return live

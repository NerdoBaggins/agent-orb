"""Per-user runtime state: ~/.config/orb/state/<repo id>/, holding server.<agent>.json and channel.json.
Nothing here is ever written into the repo."""
import errno
import hashlib
import json
import os
import re
import signal
import stat
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from orb.gate import Walk

AGENTS = ("claude", "copilot")


def normalized_root(repo_root: Path, platform: str = sys.platform) -> str:
    text = str(Path(repo_root).resolve())
    return text.casefold() if platform == "win32" else text


def repo_id(repo_root: Path) -> str:
    """A readable prefix plus a hash of the absolute path, so two checkouts of one repo never share state."""
    digest = hashlib.sha256(normalized_root(repo_root).encode("utf-8")).hexdigest()[:12]
    name = re.sub(r"[^A-Za-z0-9]+", "-", Path(repo_root).resolve().name).strip("-").lower() or "repo"
    return f"{name}-{digest}"


def config_root(home: Path) -> Path:
    return Path(home) / ".config" / "orb"


def repo_orb_folder(repo_root: Path) -> Path:
    return Path(repo_root) / ".orb"


def state_root(home: Path) -> Path:
    return config_root(home) / "state"


def private_root(home: Path, repo_root: Path) -> Path:
    """The user's own folder for one repo, outside it."""
    return config_root(home) / "repos" / repo_id(repo_root)


def state_dir(home: Path, repo_root: Path) -> Path:
    path = state_root(home) / repo_id(repo_root)
    path.mkdir(parents=True, exist_ok=True)
    user_only(path)
    return path


def server_file(state: Path, agent: str) -> Path:
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r}; expected one of {AGENTS}")
    return state / f"server.{agent}.json"


def port_file(state: Path, agent: str) -> Path:
    """The port this repo's server for `agent` last listened on. Unlike server.<agent>.json it outlives the server, so
    the next one can take the same port: Chrome ties the mic permission to the origin, port included."""
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r}; expected one of {AGENTS}")
    return state / f"port.{agent}.json"


def channel_file(state: Path) -> Path:
    return state / "channel.json"


def copilot_channel_file(state: Path) -> Path:
    return state / "copilot-channel.json"


def session_file(state: Path) -> Path:
    """Where the Claude Code session's transcript is, written by the plugin's hooks; the server reads the session's
    name from it. Two sessions in one repo overwrite each other here, and the last hook to fire wins."""
    return state / "session.claude.json"


def project_root(payload: dict, env) -> Path | None:
    """The repo a hook ran for. Claude Code sets CLAUDE_PROJECT_DIR to the folder the session started in, and Copilot
    sets it too; the payload's `cwd` follows the session into any folder it changes to, so it is used only when the
    variable is missing."""
    root = env.get("CLAUDE_PROJECT_DIR") or payload.get("cwd")
    return Path(root) if isinstance(root, str) and root else None


def record_session(payload: dict, project: Path, home: Path) -> bool:
    """False when the payload names no transcript."""
    transcript = payload.get("transcript_path")
    if not transcript:
        return False
    session = payload.get("session_id")
    write_json(session_file(state_dir(home, project)), {"transcriptPath": str(transcript), "sessionId": session})
    return True


def stop_file(state: Path) -> Path:
    return state / "stop.claude.json"


class StopProgress(NamedTuple):
    offset: int = 0
    delivered: frozenset[str] = frozenset()
    walk: Walk = Walk()
    mark: str | None = None


def read_stop_progress(state: Path, session_id: str | None, transcript: str | None) -> StopProgress:
    """What the Stop hook recorded for this session's transcript; a fresh start when it recorded none for it."""
    record = read_json(stop_file(state)) or {}
    offset, ids, turn, mark = record.get("offset"), record.get("delivered"), record.get("walk"), record.get("mark")
    if (not session_id or not transcript or record.get("sessionId") != session_id
            or record.get("transcriptPath") != transcript or type(offset) is not int or offset < 0
            or not isinstance(ids, list) or not isinstance(mark, str)):
        return StopProgress()
    stored = _stored_walk(turn)
    return StopProgress() if stored is None else StopProgress(offset, frozenset(ids), stored, mark)


def _camel(field: str) -> str:
    first, *rest = field.split("_")
    return first + "".join(word.capitalize() for word in rest)


WALK_KEYS = tuple(_camel(field) for field in Walk._fields)


def _stored_walk(turn) -> Walk | None:
    if not isinstance(turn, dict):
        return None
    stored = Walk(*(turn.get(key) for key in WALK_KEYS))
    well_formed = ((stored.request_id is None or isinstance(stored.request_id, str))
                   and type(stored.running) is bool and type(stored.reply_continues) is bool)
    return stored if well_formed else None


def record_stop_progress(state: Path, session_id: str | None, transcript: str | None, progress: StopProgress) -> None:
    if session_id and transcript:
        write_json(stop_file(state), {
            "sessionId": session_id, "transcriptPath": transcript, "offset": progress.offset,
            "delivered": sorted(progress.delivered), "walk": dict(zip(WALK_KEYS, progress.walk)), "mark": progress.mark})


SESSION_ID = re.compile(r"[A-Za-z0-9-]+")


def record_project(payload: dict, project: Path, home: Path) -> bool:
    session = payload.get("session_id")
    if not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        return False
    record = project_file(home, session)
    record.parent.mkdir(parents=True, exist_ok=True)
    user_only(record.parent)
    write_json(record, {"project": str(project)})
    return True


def project_file(home: Path, session_id: str) -> Path:
    return config_root(home) / "sessions" / f"{session_id}.json"


def session_project(home: Path, session_id: str | None) -> Path | None:
    if not session_id or not SESSION_ID.fullmatch(session_id):
        return None
    project = (read_json(project_file(home, session_id)) or {}).get("project")
    return Path(project) if isinstance(project, str) and project else None


TURN_OPENS = frozenset({"UserPromptSubmit"})
TURN_CLOSES = frozenset({"Stop", "StopFailure", "SessionStart", "SessionEnd"})
COMPACTION = ("SessionStart", "compact")
COMPACTION_BEGINS = "PreCompact"
PERMISSION_ASKED = "PermissionRequest"
HOOKS_VERSION_KEY = "hooksVersion"  # in the turn record: what the hooks.json that started the writing hook passed it
COMPACTION_HOOKS_VERSION = 1  # the first hooks.json that registers PreCompact


class Turn(NamedTuple):
    busy: bool
    at: datetime


def hook_agent(env) -> str:
    """Which agent ran a plugin hook. Copilot runs the plugin's hooks too, under Claude Code's event names and
    payload shape, and sets COPILOT_PLUGIN_ROOT for them."""
    return "copilot" if "COPILOT_PLUGIN_ROOT" in env else "claude"


def turn_file(state: Path, agent: str) -> Path:
    """Whether the agent's turn is open, written by the plugin's hooks as they fire."""
    if agent not in AGENTS:
        raise ValueError(f"unknown agent {agent!r}; expected one of {AGENTS}")
    return state / f"turn.{agent}.json"


def record_turn(payload: dict, project: Path, home: Path, at: datetime, agent: str, hooks_version: int = 0) -> bool:
    """Writes whether the hook that sent `payload` opened or closed `agent`'s turn. False for any other hook, for a
    compaction, and for a payload with no session. `hooks_version` is what the hooks.json Claude Code loaded passed the
    hook, never what the script on disk knows: only the loaded file says which events fire."""
    event, session = payload.get("hook_event_name"), payload.get("session_id")
    if event not in TURN_OPENS | TURN_CLOSES or (event, payload.get("source")) == COMPACTION or not session:
        return False
    record = {"busy": event in TURN_OPENS, "at": at.isoformat(), "sessionId": session, HOOKS_VERSION_KEY: hooks_version}
    write_json(turn_file(state_dir(home, project), agent), record)
    return True


def compaction_file(state: Path) -> Path:
    """When the session's last manual compaction began, written by the plugin's PreCompact hook."""
    return state / "compaction.claude.json"


def record_compaction(payload: dict, project: Path, home: Path, at: datetime) -> bool:
    """Writes that the session's manual compaction began; False for any other hook, for an automatic compaction,
    and for a payload with no session."""
    session = payload.get("session_id")
    if payload.get("hook_event_name") != COMPACTION_BEGINS or payload.get("trigger") != "manual" or not session:
        return False
    write_json(compaction_file(state_dir(home, project)), {"at": at.isoformat(), "sessionId": session})
    return True


def compaction_began_since(state: Path, session_id: str | None, since: datetime) -> bool:
    """True when the hook recorded a manual compaction of `session_id` at or after `since`."""
    record = read_json(compaction_file(state)) or {}
    try:
        return bool(session_id) and record.get("sessionId") == session_id and datetime.fromisoformat(record["at"]) >= since
    except (KeyError, TypeError, ValueError):
        return False


def session_records_compaction(state: Path, agent: str, session_id: str | None) -> bool:
    """True when the hooks.json `session_id` loaded registers PreCompact, which its last turn record says by the
    version its hook was passed."""
    record = read_json(turn_file(state, agent)) or {}
    version = record.get(HOOKS_VERSION_KEY)
    return record.get("sessionId") == session_id and isinstance(version, int) and version >= COMPACTION_HOOKS_VERSION


def read_turn(state: Path, agent: str, session_id: str | None) -> Turn | None:
    """The turn the hooks last recorded for `agent`'s session `session_id`; None when they recorded none for it."""
    record = read_json(turn_file(state, agent)) or {}
    if not session_id or record.get("sessionId") != session_id or not isinstance(record.get("busy"), bool):
        return None
    try:
        return Turn(record["busy"], datetime.fromisoformat(record["at"]))
    except (KeyError, TypeError, ValueError):
        return None


class Ask(NamedTuple):
    """A permission prompt Claude Code put to the user: the tool, a digest of its input, and when."""
    tool: str
    digest: str
    at: datetime


def input_digest(tool_input) -> str:
    """Names a tool call's input without keeping the command or file text it holds."""
    return hashlib.sha256(json.dumps(tool_input, sort_keys=True).encode("utf-8")).hexdigest()


def permission_file(state: Path) -> Path:
    return state / "permission.claude.json"


def record_permission(payload: dict, project: Path, home: Path, at: datetime, agent: str) -> bool:
    """Writes that Claude Code is asking the user for permission; False for any other hook or agent, and for a payload
    with no session."""
    session = payload.get("session_id")
    if agent != "claude" or payload.get("hook_event_name") != PERMISSION_ASKED or not session:
        return False
    write_json(permission_file(state_dir(home, project)),
               {"tool": str(payload.get("tool_name") or ""), "digest": input_digest(payload.get("tool_input")),
                "at": at.isoformat(), "sessionId": session})
    return True


def read_permission(state: Path, session_id: str | None) -> Ask | None:
    """The last permission prompt recorded for `session_id`, answered or not."""
    record = read_json(permission_file(state)) or {}
    if not session_id or record.get("sessionId") != session_id:
        return None
    try:
        return Ask(str(record["tool"]), str(record["digest"]), datetime.fromisoformat(record["at"]))
    except (KeyError, TypeError, ValueError):
        return None


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    user_only(tmp)
    os.replace(tmp, path)


def user_only(path: Path) -> None:
    # On POSIX the mode is the guard. On Windows the profile folder's ACL already limits it to the user, and
    # chmod can only toggle read-only, so nothing is changed there.
    if sys.platform != "win32":
        os.chmod(path, stat.S_IRWXU if path.is_dir() else stat.S_IRUSR | stat.S_IWUSR)


PID_LIMIT = 2**31


def pid_alive(pid: int) -> bool:
    if not 0 < pid < PID_LIMIT:
        return False
    if sys.platform == "win32":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION, STILL_ACTIVE = 0x1000, 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return bool(ok) and code.value == STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return not zombie(pid)


def zombie(pid: int) -> bool:
    if sys.platform == "darwin":
        import ctypes
        PROC_PIDTBSDINFO, BSDINFO_SIZE = 3, 136
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        info = ctypes.create_string_buffer(BSDINFO_SIZE)
        if libproc.proc_pidinfo(pid, PROC_PIDTBSDINFO, ctypes.c_uint64(0), info, BSDINFO_SIZE) > 0:
            return False
        return ctypes.get_errno() == errno.ESRCH
    try:
        return stat_says_dead(Path(f"/proc/{pid}/stat").read_bytes())
    except (FileNotFoundError, ProcessLookupError):
        return True
    except OSError:
        return False


def launched_by(launcher: int) -> list[int]:
    if sys.platform == "win32":
        return descendants(windows_children(), launcher)
    return [pid for pid in process_group(launcher) if pid != launcher]


def descendants(children: dict[int, list[int]], root: int) -> list[int]:
    found, pending = [], list(children.get(root, ()))
    while pending:
        pid = pending.pop()
        if pid not in found and pid != root:
            found.append(pid)
            pending.extend(children.get(pid, ()))
    return found


def windows_children() -> dict[int, list[int]]:
    import ctypes
    from ctypes import wintypes
    TH32CS_SNAPPROCESS, MAX_PATH = 0x2, 260

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * MAX_PATH)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "could not list Windows processes")
    children: dict[int, list[int]] = {}
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
            more = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    return children


def process_group(pgid: int) -> list[int]:
    if sys.platform == "darwin":
        import ctypes
        PROC_PGRP_ONLY, CAPACITY = 2, 4096
        libproc = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        pids = (ctypes.c_int * CAPACITY)()
        filled = libproc.proc_listpids(PROC_PGRP_ONLY, ctypes.c_uint32(pgid), pids, ctypes.sizeof(pids))
        return [pid for pid in pids[:max(filled, 0) // ctypes.sizeof(ctypes.c_int)] if pid > 0]
    members = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                proc_stat = (entry / "stat").read_bytes()
            except OSError:
                continue
            if int(proc_stat[proc_stat.rindex(b")") + 2:].split()[2]) == pgid:
                members.append(int(entry.name))
    return members


def stat_says_dead(proc_stat: bytes) -> bool:
    return proc_stat[proc_stat.rindex(b")") + 2] in b"ZX"


def kill_pid(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        if sys.platform != "win32" or pid_alive(pid):
            raise


def running_server(record: dict | None, alive=pid_alive) -> dict | None:
    """The server record if the process it names is still alive; a stale record counts as no server."""
    if not record or not isinstance(record.get("pid"), int) or not isinstance(record.get("port"), int):
        return None
    return record if alive(record["pid"]) else None

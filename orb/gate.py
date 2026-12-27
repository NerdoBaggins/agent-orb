"""The Stop hook's gate: which transcript turns are the orb's. Pure functions over parsed transcript entries, so the
silent cases in the spec are unit-tested without a session."""
import hashlib
import json
import re
from typing import Iterator, NamedTuple

CHANNEL_SERVER = "plugin:agent-orb:orb-channel"
# Tolerates the escaped quotes of an attachment entry serialized as JSON, whose exact shape is not pinned down.
REQ_ATTR = re.compile(r'<channel\b[^>]*\breq=\\?"([^"\\]+)\\?"')


def read_transcript_from(path: str | None, offset: int = 0) -> tuple[list[dict], int] | None:
    """The entries written after byte `offset`, and the offset to resume from. A last line without its newline is
    still being written, so it is left for the next read. None when the file cannot be read."""
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return None
    entries, read = _complete_lines(data)
    return entries, offset + read


def _complete_lines(data: bytes) -> tuple[list[dict], int]:
    end = data.rfind(b"\n") + 1
    entries = []
    for line in data[:end].decode("utf-8", "replace").splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries, end


MARK_BYTES = 256


class MarkedRead(NamedTuple):
    entries: list[dict]
    end: int
    mark: str
    restarted: bool


def _mark(head: bytes, before: bytes) -> str:
    """A digest of the file's first bytes and the bytes just before an offset: what a later read checks to tell the
    file still holds what was read up to there."""
    return hashlib.sha256(head + b"\0" + before).hexdigest()


def read_transcript_after(path: str | None, offset: int, mark: str | None) -> MarkedRead | None:
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(MARK_BYTES)
            start = max(0, offset - MARK_BYTES)
            f.seek(start)
            data = f.read()
            restarted = bool(offset) and _mark(head[:offset], data[:offset - start]) != mark
            if restarted:
                offset, start = 0, 0
                f.seek(0)
                data = f.read()
    except OSError:
        return None
    entries, read = _complete_lines(data[offset - start:])
    end = offset + read
    window = data[max(0, end - MARK_BYTES) - start:end - start]
    return MarkedRead(entries, end, _mark(head[:end], window), restarted)


def _text_of(entry: dict) -> str:
    attachment = entry.get("attachment") or {}
    if isinstance(attachment.get("content"), str):
        return attachment["content"]
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text")
    return ""


def _is_tool_result(entry: dict) -> bool:
    content = (entry.get("message") or {}).get("content")
    return isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "tool_result" for p in content)


def _is_notification(entry: dict) -> bool:
    return ((entry.get("origin") or {}).get("kind") == "task-notification"
            or (entry.get("attachment") or {}).get("commandMode") == "task-notification")


def _origin(entry: dict) -> dict:
    return entry.get("origin") or (entry.get("attachment") or {}).get("origin") or {}


def _from_channel(entry: dict, server: str) -> bool:
    origin = _origin(entry)
    return origin.get("kind") == "channel" and origin.get("server") == server


def _is_queued(entry: dict) -> bool:
    return (entry.get("attachment") or {}).get("type") == "queued_command"


def _continues(reply: dict) -> bool:
    return (reply.get("message") or {}).get("stop_reason") in (None, "tool_use")


def _joins_running_turn(entry: dict, reply_continues: bool, server: str) -> bool:
    typed_between_steps = entry.get("promptSource") == "queued" and reply_continues
    from_peer = _origin(entry).get("kind") == "peer"
    return _is_notification(entry) or from_peer or typed_between_steps or (_is_queued(entry) and not _from_channel(entry, server))


META_MESSAGE_ORIGINS = frozenset({"channel", "peer"})


def is_meta_noise(entry: dict) -> bool:
    return bool(entry.get("isMeta")) and (entry.get("origin") or {}).get("kind") not in META_MESSAGE_ORIGINS


def _opens_turn(entry: dict) -> bool:
    """A `user` entry that is not a tool result, skill injection, compaction summary or local command echo, or a `queued_command`
    attachment (a message that arrived mid-turn)."""
    if entry.get("type") == "attachment":
        return (entry.get("attachment") or {}).get("type") == "queued_command"
    if entry.get("type") != "user" or _is_tool_result(entry) or entry.get("isCompactSummary"):
        return False
    if is_meta_noise(entry) or entry.get("sourceToolAssistantUUID"):
        return False
    text = _text_of(entry)
    return not text.startswith(("<local-command", "<command-name>", "Base directory for this skill:"))


def _closes_turn(entry: dict) -> bool:
    if entry.get("type") == "system":
        return entry.get("subtype") == "turn_duration"
    if entry.get("type") == "assistant":
        return (entry.get("message") or {}).get("stop_reason") == "end_turn"
    return entry.get("type") == "user" and _text_of(entry).startswith("[Request interrupted")


class Walk(NamedTuple):
    request_id: str | None = None
    running: bool = False
    reply_continues: bool = False


def _opened(entries: list[dict], server: str, walk: Walk) -> Iterator[tuple[dict, bool, Walk]]:
    request_id, running, reply_continues = walk
    for entry in entries:
        opens = False
        if not entry.get("isSidechain"):
            if _closes_turn(entry):
                running = False
            elif _opens_turn(entry) and not (running and _joins_running_turn(entry, reply_continues, server)):
                opens, running, request_id = True, True, orb_request_id(entry, server)
            if entry.get("type") == "assistant":
                reply_continues = _continues(entry)
        yield entry, opens, Walk(request_id, running, reply_continues)


def openers(entries: list[dict], server: str = CHANNEL_SERVER) -> list[dict | None]:
    """For each entry, the entry that opened the turn it belongs to."""
    opener, out = None, []
    for entry, opens, _ in _opened(entries, server, Walk()):
        opener = entry if opens else opener
        out.append(opener)
    return out


def walk(entries: list[dict] | None, start: Walk = Walk(), server: str = CHANNEL_SERVER) -> Walk:
    end = start
    for _, _, end in _opened(entries or [], server, start):
        pass
    return end


def orb_request_id(turn: dict | None, server: str = CHANNEL_SERVER) -> str | None:
    """The request id when the turn came through this plugin's channel, else None."""
    if not turn:
        return None
    if not _from_channel(turn, server):
        return None
    text = _text_of(turn) or json.dumps(turn.get("attachment") or {})
    match = REQ_ATTR.search(text)
    return match.group(1) if match else None


def delivered(entries: list[dict] | None, server: str = CHANNEL_SERVER) -> set[str]:
    """The request ids of the channel messages Claude Code has delivered into the session."""
    return {request_id for entry in entries or () if (request_id := orb_request_id(entry, server))}


def first_prompt(entries: list[dict] | None) -> str | None:
    return next((text for e in entries or () if e.get("type") == "user" and not e.get("isSidechain") and not e.get("isMeta")
                 and (text := _text_of(e).strip())), None)


def custom_title(entries: list[dict] | None) -> str | None:
    """The name `/rename` gave the session; the last rename wins."""
    titles = [e.get("customTitle") for e in entries or () if e.get("type") == "custom-title"]
    return next((t for t in reversed(titles) if isinstance(t, str) and t.strip()), None)


def answers(turn: Walk, pending: set[str]) -> str | None:
    return turn.request_id if turn.request_id in pending else None

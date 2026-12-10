"""What the attached agent is running in the background, as the menu's task list shows it: kind, description, start.
Pure functions over what each agent records; the links do the reading."""
import json
import mmap
import re
from datetime import datetime
from pathlib import Path

TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")
NOTE = re.compile(r"<note>(.*?)</note>", re.DOTALL)
WILL_NOTIFY_AGAIN = ("stopped with background work of its own still running",
                     "is being resumed with them and will notify again")
BACKGROUND_TOOLS = {"Bash": "shell", "Agent": "agent", "Task": "agent"}


NOTICE_TAG = "<task-notification>"


def markers_missing_from(claude_code: Path) -> list[str]:
    with claude_code.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as code:
        return [marker for marker in (NOTICE_TAG, *WILL_NOTIFY_AGAIN) if code.find(marker.encode()) < 0]


def task(kind: str, description: str, started_at: str | None) -> dict:
    return {"kind": kind, "description": description, "startedAt": started_at}


def _blocks(entry: dict) -> list:
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return content if isinstance(content, list) else []


def _notifications(entry: dict) -> list[str]:
    attachment = entry.get("attachment") if isinstance(entry.get("attachment"), dict) else {}
    message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
    texts = []
    if attachment.get("type") == "queued_command" and attachment.get("commandMode") == "task-notification":
        texts.append(attachment.get("prompt"))
    if entry.get("type") == "queue-operation" and entry.get("operation") == "enqueue":
        texts.append(entry.get("content"))
    if entry.get("type") == "user":
        texts.append(message.get("content"))
    texts += [b.get("text") for b in _blocks(entry) if isinstance(b, dict) and b.get("type") == "text"]
    return [t for t in texts if isinstance(t, str) and t.startswith("<task-notification>")]


def _ended_ids(notification: str) -> list[str]:
    header = notification.split("<result>", 1)[0]
    note = NOTE.search(header)
    if note and any(marker in note.group(1) for marker in WILL_NOTIFY_AGAIN):
        return []
    return TASK_ID.findall(header)


def claude_running_tasks(entries: list[dict] | None) -> list[dict]:
    """Background shells and agents a Claude Code transcript started or resumed and has not since reported finished:
    those asked to run in the background, agents Claude Code ran in the background by itself, which it records as
    async in the tool's result rather than in its input, and agents resumed by a message, from the time of the
    resume. The user stopping the background agents is recorded with no ids, and ends every agent running then."""
    started, asked, descriptions, running, seen, ended_at = {}, set(), {}, {}, set(), {}
    for entry in entries or ():
        if entry.get("type") == "system" and entry.get("subtype") == "agents_killed":
            running = {task_id: t for task_id, t in running.items() if t["kind"] != "agent"}
        for block in _blocks(entry) if entry.get("type") == "assistant" else ():
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            given = block.get("input") or {}
            if block.get("name") == "TaskStop":
                running.pop(str(given.get("task_id", "")), None)
            elif block.get("name") in BACKGROUND_TOOLS:
                started[block.get("id")] = task(BACKGROUND_TOOLS[block["name"]],
                                                str(given.get("description") or block["name"]),
                                                entry.get("timestamp"))
                if given.get("run_in_background"):
                    asked.add(block.get("id"))
        for text in _notifications(entry):
            if text not in seen:
                seen.add(text)
                for task_id in _ended_ids(text):
                    running.pop(task_id, None)
                    ended_at[task_id] = entry.get("timestamp") or ""
        result = entry.get("toolUseResult")
        if not isinstance(result, dict):
            continue
        at = entry.get("timestamp") or ""
        resumed = str(result.get("resumedAgentId") or "")
        if resumed and ended_at.get(resumed, "") <= at:
            running[resumed] = task("agent", descriptions.get(resumed, "Agent"), entry.get("timestamp"))
        task_id = result.get("backgroundTaskId") or result.get("agentId")
        use_id = next((b.get("tool_use_id") for b in _blocks(entry) if isinstance(b, dict) and b.get("tool_use_id")), None)
        if task_id and use_id in started:
            descriptions[str(task_id)] = started[use_id]["description"]
            if (use_id in asked or result.get("isAsync") is True) and ended_at.get(str(task_id), "") <= at:
                running[str(task_id)] = started[use_id]
    return list(running.values())


def of_this_process(tasks: list[dict], process_started: datetime | None) -> list[dict]:
    """Without the agents last started before the Claude Code process now running the session: an agent ends with the
    process that ran it, and a transcript can be left saying it will report again."""
    if process_started is None:
        return tasks
    return [t for t in tasks if t["kind"] != "agent" or t["startedAt"] is None
            or datetime.fromisoformat(t["startedAt"]) >= process_started]


def copilot_running_tasks(listed: list[dict]) -> list[dict]:
    """Copilot's own task list (`session.rpc.tasks.list`), running ones only: idle sub-agents and finished shells
    stay in that list for the life of the session."""
    return [task(str(t.get("type", "task")), str(t.get("description") or t.get("command") or t.get("type")),
                 t.get("startedAt")) for t in listed if isinstance(t, dict) and t.get("status") == "running"]


def same(a: list[dict], b: list[dict]) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)

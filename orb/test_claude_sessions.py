import json
import os
from pathlib import Path

from orb import agents
from orb.gate import first_prompt
from orb.server import ClaudeLink
from orb.state import record_session, state_dir

GONE_PID = 2**31 - 1


def claude_session(home: Path, pid: int, cwd: Path, session_id: str, name: str | None = None):
    (home / "sessions").mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "sessionId": session_id, "cwd": str(cwd)} | ({"name": name} if name else {})
    (home / "sessions" / f"{pid}.json").write_text(json.dumps(record), encoding="utf-8")


def worktree(repo: Path, at: Path) -> Path:
    (repo / ".git" / "worktrees" / at.name).mkdir(parents=True, exist_ok=True)
    at.mkdir(parents=True)
    (at / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / at.name}\n", encoding="utf-8")
    return at


def test_live_claude_sessions_are_those_of_the_repo_and_its_worktrees_whose_process_runs(tmp_path):
    home, repo = tmp_path / "claude", tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    claude_session(home, os.getpid(), repo, "main")
    claude_session(home, GONE_PID, repo, "ended")
    claude_session(home, os.getppid(), worktree(repo, tmp_path / "repo-2"), "worktree")
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    claude_session(home, 1, other, "elsewhere")
    assert sorted(r["sessionId"] for r in agents.live_claude_sessions(home, repo)) == ["main", "worktree"]


def test_the_first_prompt_is_the_first_thing_the_person_typed():
    entries = [{"type": "summary"}, {"type": "user", "isSidechain": True, "message": {"content": "agent work"}},
               {"type": "user", "message": {"content": "Fix the login screen"}}, {"type": "user", "message": {"content": "later"}}]
    assert first_prompt(entries) == "Fix the login screen"


def attached_claude(tmp_path, monkeypatch, entries: list[dict], session_id: str) -> tuple[ClaudeLink, Path, Path]:
    home, repo = tmp_path / "claude", tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    transcript = tmp_path / f"{session_id}.jsonl"
    transcript.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
    monkeypatch.setattr(agents, "read_channel", lambda state: None)
    monkeypatch.setattr(agents, "channel_bound", lambda info: True)
    record_session({"transcript_path": str(transcript), "session_id": session_id}, repo, tmp_path / "home")
    link = ClaudeLink(state_dir(tmp_path / "home", repo), repo=repo, home=home)
    return link, home, repo


def test_the_orb_names_its_claude_session_when_two_of_the_repo_are_live(tmp_path, monkeypatch):
    link, home, repo = attached_claude(tmp_path, monkeypatch, [{"type": "custom-title", "customTitle": "Login Fix"}], "s1")
    claude_session(home, os.getpid(), repo, "s1")
    claude_session(home, os.getppid(), worktree(repo, tmp_path / "repo-2"), "s2")
    assert link.probe() and link.note(True) == "Claude Code · Login Fix"


def test_the_orb_names_no_claude_session_when_only_one_of_the_repo_is_live(tmp_path, monkeypatch):
    link, home, repo = attached_claude(tmp_path, monkeypatch, [{"type": "custom-title", "customTitle": "Login Fix"}], "s1")
    claude_session(home, os.getpid(), repo, "s1")
    assert link.probe() and link.note(True) == ""


def test_an_unnamed_claude_session_is_called_by_its_record_name_then_its_first_prompt(tmp_path, monkeypatch):
    link, home, repo = attached_claude(tmp_path, monkeypatch, [{"type": "user", "message": {"content": "Fix the login screen"}}], "s1")
    claude_session(home, os.getppid(), worktree(repo, tmp_path / "repo-2"), "s2")
    claude_session(home, os.getpid(), repo, "s1")
    assert link.probe() and link.note(True) == "Claude Code · Fix the login screen"
    claude_session(home, os.getpid(), repo, "s1", name="Jarvis-MacStudio")
    assert link.note(True) == "Claude Code · Jarvis-MacStudio"

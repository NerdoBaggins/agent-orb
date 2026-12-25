"""Hook for the events that open or close a turn, in Claude Code and in Copilot: records which, so the orb server knows
whether the session is busy without reading its log. Also records when a manual compaction begins, which the transcript
shows only once it has finished, and when Claude Code asks for permission, which the transcript never shows. It prints
nothing, so it never answers for the user. Stdlib only; run with `uv run --no-project`.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orb.hook_deadline import deadline  # noqa: E402
from orb.state import (  # noqa: E402
    hook_agent, project_root, record_compaction, record_permission, record_project, record_turn)


def hooks_version(argv: list[str]) -> int:
    """The `--hooks-version N` the loaded hooks.json passes; 0 when absent or not a number, as an older hooks.json
    leaves it."""
    for flag, value in zip(argv, argv[1:]):
        if flag == "--hooks-version":
            return int(value) if value.isascii() and value.isdecimal() else 0
    return 0


def main() -> int:
    with deadline():
        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except json.JSONDecodeError:
            return 0
        project = project_root(payload, os.environ) if isinstance(payload, dict) else None
        if project:
            now = datetime.now(timezone.utc)
            for write in (lambda: record_turn(payload, project, Path.home(), now, hook_agent(os.environ), hooks_version(sys.argv[1:])),
                          lambda: record_compaction(payload, project, Path.home(), now),
                          lambda: record_permission(payload, project, Path.home(), now, hook_agent(os.environ)),
                          lambda: record_project(payload, project, Path.home())):
                try:
                    write()
                except Exception:
                    # A hook that fails loudly blocks nothing useful and could stall the session's prompt or turn end.
                    pass
        return 0


if __name__ == "__main__":
    sys.exit(main())

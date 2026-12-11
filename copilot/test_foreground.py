import json
import shutil
import subprocess
from pathlib import Path

import pytest

FOREGROUND = (Path(__file__).with_name("foreground.mjs")).as_uri()
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run(body: str) -> dict:
    script = f"""
const {{ copilotForeground }} = await import({json.dumps(FOREGROUND)});
let notify = null, shown = "mine", failing = false;
const session = {{
  sessionId: "mine",
  connection: {{
    onNotification: (method, handler) => {{ if (method === "session.lifecycle") notify = handler; }},
    sendRequest: async (method) => {{
      if (method !== "session.getForeground") throw new Error("unexpected " + method);
      if (failing) throw new Error("Unhandled method session.getForeground");
      return {{ sessionId: shown }};
    }},
  }},
}};
const foreground = copilotForeground(session);
let changes = 0;
foreground.onChange(() => changes += 1);
const result = {{}};
{body}
process.stdout.write(JSON.stringify(result));
"""
    return json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True).stdout)


def test_a_session_is_ours_while_copilot_shows_it():
    assert run("result.ours = await foreground.ours();") == {"ours": True}


def test_a_session_is_not_ours_once_copilot_shows_another():
    assert run('shown = "other"; result.ours = await foreground.ours();') == {"ours": False}


def test_copilot_bringing_a_session_forward_is_a_change():
    assert run('notify({ type: "session.foreground", sessionId: "other" }); result.changes = changes;') == {"changes": 1}


def test_other_lifecycle_events_are_not_a_change():
    assert run('notify({ type: "session.updated", sessionId: "mine" }); result.changes = changes;') == {"changes": 0}


def test_a_copilot_without_the_foreground_request_makes_ours_fail():
    assert run("failing = true; try { await foreground.ours(); result.failed = false; } catch { result.failed = true; }") == {"failed": True}

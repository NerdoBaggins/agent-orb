import json
import shutil
import subprocess
from pathlib import Path

import pytest

from orb.feed import ORB_TAG

HERE = Path(__file__).parent
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def join_options() -> dict:
    script = f'import {{ joinOptions }} from {json.dumps((HERE / "instructions.mjs").as_uri())}; console.log(JSON.stringify(joinOptions()));'
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(out.stdout)


def test_the_session_is_joined_with_the_read_aloud_rule_appended_to_its_system_message():
    system = join_options()["systemMessage"]
    assert system["mode"] == "append"
    assert "read aloud" in system["content"]


def test_the_rule_says_a_turn_ending_with_only_a_task_complete_summary_is_spoken_from_that_summary():
    assert "task_complete summary when that message has no text" in join_options()["systemMessage"]["content"]


def test_the_rule_names_the_mark_the_orb_puts_on_a_request():
    assert f"starts with {ORB_TAG} " in join_options()["systemMessage"]["content"]


SDK_STUB = ("export async function joinSession(config) {"
            " process.stdout.write(JSON.stringify(config)); process.exit(0); }")
HOOKS = ("export async function resolve(specifier, context, next) {"
         " if (specifier === '@github/copilot-sdk/extension')"
         f" return {{ url: 'data:text/javascript,' + encodeURIComponent({json.dumps(SDK_STUB)}), shortCircuit: true }};"
         " return next(specifier, context); }")
REGISTER = ("import { register } from 'node:module';"
            f" register('data:text/javascript,' + encodeURIComponent({json.dumps(HOOKS)}));")


def test_the_extension_joins_with_those_options():
    extension = HERE.parent / "extensions" / "orb" / "extension.mjs"
    out = subprocess.run(["node", "--import", "data:text/javascript," + REGISTER.replace("%", "%25").replace("#", "%23"), str(extension)],
                         capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    assert json.loads(out.stdout) == join_options()


def test_the_rule_says_a_page_can_send_an_orb_request():
    assert "or sent by an orb page as marked" in join_options()["systemMessage"]["content"]

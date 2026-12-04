import json
import subprocess
from pathlib import Path

from orb.feed import ORB_TAG

HERE = Path(__file__).parent


def join_options() -> dict:
    script = f'import {{ joinOptions }} from {json.dumps((HERE / "instructions.mjs").as_uri())}; console.log(JSON.stringify(joinOptions()));'
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(out.stdout)


def test_the_session_is_joined_with_the_read_aloud_rule_appended_to_its_system_message():
    system = join_options()["systemMessage"]
    assert system["mode"] == "append"
    assert "read aloud" in system["content"]


def test_the_rule_names_the_mark_the_orb_puts_on_a_request():
    assert f"starts with {ORB_TAG} " in join_options()["systemMessage"]["content"]


def test_the_extension_joins_with_those_options():
    source = (HERE.parent / "extensions" / "orb" / "extension.mjs").read_text(encoding="utf-8")
    assert "joinSession(joinOptions())" in source

import shutil
import subprocess

import pytest

from orb import PLUGIN_ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_skin_options_choice_and_key_logic_holds_under_node():
    r = subprocess.run(["node", str(PLUGIN_ROOT / "web" / "test_skinoptions.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr

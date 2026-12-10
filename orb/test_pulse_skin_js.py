import shutil
import subprocess

import pytest

from orb import PLUGIN_ROOT


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_pulse_skin_reacts_to_level_only_while_listening_and_speaking_under_node():
    r = subprocess.run(["node", "--test", str(PLUGIN_ROOT / "skins" / "pulse" / "test_skin.mjs")], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr

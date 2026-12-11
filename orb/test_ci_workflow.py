import re
from pathlib import Path

from orb.headless import INSTALL_BROWSER

ROOT = Path(__file__).parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")


def test_ci_installs_the_browser_the_orb_launches():
    [install] = re.findall(r"run: (uv run playwright install .*)", WORKFLOW)
    assert install.replace(" --with-deps", "") == INSTALL_BROWSER


def test_ci_runs_the_node_the_readme_requires():
    [required] = re.findall(r"`node` (\d+) or later", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert re.search(r"node-version: (\d+)", WORKFLOW).group(1) == required


def test_ci_token_only_reads_the_repository():
    [block] = re.findall(r"^( *)permissions:\n((?:\1  .*\n)*)", WORKFLOW, re.MULTILINE)
    assert block[1].split() == ["contents:", "read"]

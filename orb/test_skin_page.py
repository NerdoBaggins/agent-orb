import asyncio

import pytest

from orb.test_panel_bridge import run_page
from orb.test_server import make, skinned

pytestmark = pytest.mark.browser

READS_ITS_OWN_FILE = """window.orbSkin = {
  async init(canvas, ctx, env) { window.vendorText = await (await fetch(env.url("vendor/three.js"))).text(); },
  draw() {},
};"""


@pytest.mark.timeout(60)
def test_a_skin_loads_and_reads_a_file_of_its_own_through_env_url(tmp_path):
    folder = skinned(tmp_path, {})
    (folder / "skin.js").write_text(READS_ITS_OWN_FILE, encoding="utf-8")
    server = make(tmp_path, voice=True)
    seen = {}

    async def loaded(page):
        await page.wait_for_function("() => window.vendorText !== undefined", timeout=10000)
        seen["text"] = await page.evaluate("() => window.vendorText")

    asyncio.run(run_page(tmp_path, [], loaded, server))
    assert seen["text"] == "export const three = 1;"

import asyncio
import json

import pytest

from orb.config import private_config_path
from orb.test_panel_bridge import run_page
from orb.test_server import BACKGROUND, make, skinned, wait_for

pytestmark = pytest.mark.browser


@pytest.mark.timeout(60)
def test_pressing_an_options_key_saves_its_next_choice(tmp_path):
    skinned(tmp_path, BACKGROUND)
    server = make(tmp_path, voice=True)

    async def press(page):
        await page.click("body")
        await page.keyboard.press("KeyB")
        await wait_for(lambda: server.snapshot()["skin"]["values"] == {"background": "hud"}, timeout=5)

    asyncio.run(run_page(tmp_path, [], press, server))
    assert server.snapshot()["skin"]["values"] == {"background": "hud"}


@pytest.mark.timeout(60)
def test_picking_a_choice_in_an_options_select_saves_it(tmp_path):
    skinned(tmp_path, BACKGROUND)
    server = make(tmp_path, voice=True)

    async def pick(page):
        await page.evaluate("""() => {
          const s = document.querySelector('#skin-options select[data-option="background"]');
          s.value = "eye";
          s.dispatchEvent(new Event("change"));
        }""")
        await wait_for(lambda: server.snapshot()["skin"]["values"] == {"background": "eye"}, timeout=5)

    asyncio.run(run_page(tmp_path, [], pick, server))
    assert server.snapshot()["skin"]["values"] == {"background": "eye"}


@pytest.mark.timeout(60)
def test_an_options_saved_choice_is_selected_when_the_page_opens(tmp_path):
    skinned(tmp_path, BACKGROUND)
    path = private_config_path(tmp_path / "home", tmp_path / "repo")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"skin_options": {"neb": {"background": "eye"}}}), encoding="utf-8")
    server = make(tmp_path, voice=True)
    seen = {}

    async def opened(page):
        seen["choice"] = await page.input_value('#skin-options select[data-option="background"]')

    asyncio.run(run_page(tmp_path, [], opened, server))
    assert seen["choice"] == "eye"

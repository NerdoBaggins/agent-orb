import asyncio
import json
import shutil

import pytest

from orb.test_menu_page import open_settings
from orb.test_panel_bridge import SNAPSHOT_APPLIED, run_page
from orb.test_server import make, skinned, wait_for
from orb.test_server_themes import hud

pytestmark = pytest.mark.browser


SETTLE_MS = 5000
MARKS_SEEN = """() => {
  if (window.marks) return;
  window.marks = [];
  window.orbPage.orb.ws.addEventListener("message", (e) => {
    if (typeof e.data !== "string") return;
    const m = JSON.parse(e.data);
    if (m.type === "test-mark") window.marks.push(m.n);
  });
}"""


async def page_caught_up(server, page):
    await page.evaluate(MARKS_SEEN)
    mark = await page.evaluate("window.marks.length")
    await server.broadcast({"type": "test-mark", "n": mark})
    await page.wait_for_function("(n) => (window.marks || []).includes(n)", arg=mark, timeout=SETTLE_MS)


async def picked(page, select):
    return await page.evaluate("""(select) => {
      const s = document.getElementById(select);
      return [[...s.options].map(o => o.value), s.value];
    }""", select)


@pytest.mark.timeout(60)
def test_a_pickers_message_refills_the_selects_and_keeps_the_skin_and_theme_in_use_selected_when_it_omits_them(tmp_path):
    skinned(tmp_path, {})
    hud(tmp_path)
    (tmp_path / "home" / ".config" / "orb" / "config.json").write_text(json.dumps({"skin": "neb", "theme": "hud"}), encoding="utf-8")
    server = make(tmp_path, voice=True)
    seen = {}

    async def installed_change(page):
        await server.broadcast({"type": "pickers", "skins": ["pulse", "aurora"], "themes": ["default", "glass"]})
        await page_caught_up(server, page)
        seen["skin"] = await picked(page, "skin-select")
        seen["theme"] = await picked(page, "theme-select")

    asyncio.run(run_page(tmp_path, [], installed_change, server))
    assert seen == {"skin": [["pulse", "aurora", "neb"], "neb"], "theme": [["default", "glass", "hud"], "hud"]}


async def shown(page, select):
    return await page.evaluate("(select) => !document.getElementById(select).closest('[hidden]')", select)


@pytest.mark.timeout(60)
def test_the_pickers_stay_shown_when_only_one_other_skin_and_theme_remain_beside_the_ones_in_use(tmp_path):
    skinned(tmp_path, {})
    hud(tmp_path)
    (tmp_path / "home" / ".config" / "orb" / "config.json").write_text(json.dumps({"skin": "neb", "theme": "hud"}), encoding="utf-8")
    server = make(tmp_path, voice=True)
    seen = {}

    async def removed(page):
        await open_settings(page)
        await server.broadcast({"type": "pickers", "skins": ["pulse"], "themes": ["default"]})
        await page_caught_up(server, page)
        seen["skin"] = await shown(page, "skin-select")
        seen["theme"] = await shown(page, "theme-select")

    asyncio.run(run_page(tmp_path, [], removed, server))
    assert seen == {"skin": True, "theme": True}


@pytest.mark.timeout(60)
def test_the_skin_key_moves_off_a_skin_whose_folder_was_removed_to_the_one_left(tmp_path):
    skinned(tmp_path, {})
    (tmp_path / "home" / ".config" / "orb" / "config.json").write_text(json.dumps({"skin": "neb"}), encoding="utf-8")
    server = make(tmp_path, voice=True)

    async def removed(page):
        shutil.rmtree(tmp_path / "home" / ".config" / "orb" / "skins" / "neb")
        await server.refresh_pickers()
        await page_caught_up(server, page)
        await page.click("body")
        async with page.expect_event("load", timeout=SETTLE_MS):
            await page.keyboard.press("KeyB")
        await wait_for(lambda: server.skin.name != "neb", timeout=SETTLE_MS / 1000)
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)

    asyncio.run(run_page(tmp_path, [], removed, server))
    assert server.skin.name == "pulse"


@pytest.mark.timeout(60)
def test_a_configured_theme_that_cannot_be_used_is_named_in_the_notice_when_the_page_opens(tmp_path):
    (tmp_path / "home" / ".config" / "orb").mkdir(parents=True)
    (tmp_path / "home" / ".config" / "orb" / "config.json").write_text(json.dumps({"theme": "nope"}), encoding="utf-8")
    server = make(tmp_path)
    seen = {}

    async def act(page):
        seen["notice"] = await page.text_content("#notice")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["notice"].startswith("theme: ") and seen["notice"].endswith("; using default")


@pytest.mark.timeout(60)
def test_the_skin_pickers_title_names_the_key_that_cycles_the_skins(tmp_path):
    skinned(tmp_path, {})
    (tmp_path / "home" / ".config" / "orb" / "config.json").write_text(json.dumps({"skin_key": "KeyJ"}), encoding="utf-8")
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        seen["title"] = await page.get_attribute("#skin-pick", "title")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["title"] == "Skin (J cycles)"


@pytest.mark.timeout(60)
def test_the_note_on_a_theme_just_chosen_is_shown_in_the_notice(tmp_path):
    skinned(tmp_path, {})
    hud(tmp_path, skin="jarvis-hud")
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await server.set_theme("hud")
        await page.wait_for_function("() => document.getElementById('notice').textContent.includes('jarvis-hud skin')", timeout=SETTLE_MS)
        seen["notice"] = await page.text_content("#notice")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert "jarvis-hud skin, which is not installed" in server.theme_note
    assert seen["notice"] == server.theme_note

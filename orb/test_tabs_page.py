import asyncio
import base64
import json

import pytest
from aiohttp import ClientSession

from orb.config import private_config_path
from orb.test_panel_bridge import run_page
from orb.test_server import TOKEN, make

pytestmark = pytest.mark.browser

PAGE = "<!doctype html><p>{name}</p>"
MANY = [(f"a-rather-long-panel-name-{i:02d}", PAGE.format(name=i)) for i in range(14)]
FIRST, LAST = MANY[0][0], MANY[-1][0]
ACTIVE = "() => document.querySelector('#tab-strip .tab.active')?.dataset.name"
SHOWN = "() => [...document.querySelectorAll('#tab-strip .tab')].map(t => t.dataset.name)"
OFF_EDGE = """() => { const s = document.getElementById('tab-strip').getBoundingClientRect();
  return [...document.querySelectorAll('#tab-strip .tab')].filter(t => { const r = t.getBoundingClientRect(); return r.left < s.left - 1 || r.right > s.right + 1; }).length; }"""
IN_VIEW = """(name) => { const s = document.getElementById('tab-strip').getBoundingClientRect();
  const r = document.querySelector(`#tab-strip .tab[data-name="${name}"]`).getBoundingClientRect(); return r.left >= s.left - 1 && r.right <= s.right + 1; }"""


@pytest.mark.timeout(60)
def test_tabs_that_do_not_fit_are_counted_on_the_more_button_and_every_tab_is_in_its_list(tmp_path):
    seen = {}

    async def act(page):
        seen["off_edge"] = await page.evaluate(OFF_EDGE)
        seen["more"] = await page.inner_text("#tab-more")
        await page.click("#tab-more")
        seen["rows"] = await page.locator("#tab-rows .tab-row").count()
        seen["narrowest"] = await page.evaluate("() => Math.min(...[...document.querySelectorAll('#tab-strip .tab')].map(t => t.getBoundingClientRect().width))")
        seen["cut_short"] = await page.evaluate("() => [...document.querySelectorAll('#tab-strip .tab-title')].some(t => t.scrollWidth > t.clientWidth)")

    asyncio.run(run_page(tmp_path, MANY, act))
    assert seen["off_edge"] > 0 and seen["more"] == f"⌄ {seen['off_edge']} more"
    assert seen["rows"] == len(MANY) and seen["narrowest"] >= 72 and seen["cut_short"]


@pytest.mark.timeout(60)
def test_a_tab_picked_from_the_filtered_list_is_shown_and_scrolled_into_view(tmp_path):
    seen = {}

    async def act(page):
        await page.click(f"#tab-strip .tab[data-name='{FIRST}']")
        await page.click("#tab-more")
        await page.fill("#tab-filter", "13")
        seen["rows"] = await page.locator("#tab-rows .tab-row").all_inner_texts()
        await page.keyboard.press("Enter")
        seen["active"] = await page.evaluate("() => document.querySelector('#tab-strip .tab.active').dataset.name")
        seen["in_view"] = await page.evaluate(IN_VIEW, LAST)
        seen["list_open"] = await page.is_visible("#tab-list")

    asyncio.run(run_page(tmp_path, MANY, act))
    assert seen == {"rows": [LAST], "active": LAST, "in_view": True, "list_open": False}


@pytest.mark.timeout(60)
def test_the_mouse_wheel_scrolls_the_tabs_sideways(tmp_path):
    seen = {}

    async def act(page):
        await page.click(f"#tab-strip .tab[data-name='{FIRST}']")
        await page.hover(f"#tab-strip .tab[data-name='{FIRST}']")
        await page.mouse.wheel(0, 400)
        await page.wait_for_timeout(300)
        seen["scrolled"] = await page.evaluate("() => document.getElementById('tab-strip').scrollLeft")

    asyncio.run(run_page(tmp_path, MANY, act))
    assert seen["scrolled"] > 0


@pytest.mark.timeout(60)
def test_a_panel_shown_while_its_tab_would_be_off_the_edge_is_scrolled_into_view(tmp_path):
    seen = {}

    async def act(page):
        await page.click(f"#tab-strip .tab[data-name='{FIRST}']")
        seen["first_in_view"] = await page.evaluate(IN_VIEW, FIRST)
        await page.click("#tab-more")
        await page.click("#tab-rows .tab-row:last-child")
        seen["last_in_view"] = await page.evaluate(IN_VIEW, LAST)

    asyncio.run(run_page(tmp_path, MANY, act))
    assert seen == {"first_in_view": True, "last_in_view": True}


@pytest.mark.timeout(60)
def test_a_tab_dragged_before_another_moves_there_and_its_order_is_kept_for_the_repo(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.drag_and_drop("#tab-strip .tab[data-name='gamma']", "#tab-strip .tab[data-name='alpha']", target_position={"x": 5, "y": 10})
        await page.wait_for_timeout(500)
        seen["shown"] = await page.evaluate(SHOWN)

    three = [(n, PAGE.format(name=n)) for n in ("alpha", "beta", "gamma")]
    asyncio.run(run_page(tmp_path, three, act, server))
    saved = json.loads(private_config_path(tmp_path / "home", server.repo_root).read_text(encoding="utf-8"))
    assert seen["shown"] == ["gamma", "alpha", "beta"] and saved["tab_order"] == ["gamma", "alpha", "beta"]


@pytest.mark.timeout(60)
def test_a_saved_tab_order_places_the_tabs_when_the_page_opens(tmp_path):
    path = private_config_path(tmp_path / "home", tmp_path / "repo")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"tab_order": ["gamma", "alpha"]}), encoding="utf-8")
    seen = {}

    async def act(page):
        seen["shown"] = await page.evaluate(SHOWN)

    three = [(n, PAGE.format(name=n)) for n in ("alpha", "beta", "gamma")]
    asyncio.run(run_page(tmp_path, three, act))
    assert seen["shown"] == ["gamma", "alpha", "beta"]


@pytest.mark.timeout(60)
def test_a_tab_dropped_on_the_right_half_of_the_tab_before_it_stays_where_it_was(tmp_path):
    seen = {}

    async def act(page):
        box = await page.locator("#tab-strip .tab[data-name='alpha']").bounding_box()
        await page.drag_and_drop("#tab-strip .tab[data-name='beta']", "#tab-strip .tab[data-name='alpha']",
                                 target_position={"x": box["width"] - 5, "y": 10})
        await page.wait_for_timeout(500)
        seen["shown"] = await page.evaluate(SHOWN)

    four = [(n, PAGE.format(name=n)) for n in ("alpha", "beta", "gamma", "delta")]
    asyncio.run(run_page(tmp_path, four, act))
    assert seen["shown"] == ["alpha", "beta", "gamma", "delta"]


@pytest.mark.timeout(60)
def test_a_reload_keeps_the_panel_tab_that_was_active(tmp_path):
    seen = {}

    async def act(page):
        await page.click("#tab-strip .tab[data-name='alpha']")
        seen["before"] = await page.evaluate(ACTIVE)
        await page.reload()
        await page.wait_for_function("() => document.querySelectorAll('#tab-strip .tab').length === 3", timeout=10000)
        seen["after"] = await page.evaluate(ACTIVE)

    three = [(n, PAGE.format(name=n)) for n in ("alpha", "beta", "gamma")]
    asyncio.run(run_page(tmp_path, three, act))
    assert seen == {"before": "alpha", "after": "alpha"}


@pytest.mark.timeout(60)
def test_a_reload_falls_back_to_the_last_panel_when_the_remembered_one_is_gone(tmp_path):
    seen = {}

    async def act(page):
        await page.evaluate("() => sessionStorage.setItem('orb-active-panel', 'closed-long-ago')")
        await page.reload()
        await page.wait_for_function("() => document.querySelectorAll('#tab-strip .tab').length === 3", timeout=10000)
        seen["after"] = await page.evaluate(ACTIVE)

    three = [(n, PAGE.format(name=n)) for n in ("alpha", "beta", "gamma")]
    asyncio.run(run_page(tmp_path, three, act))
    assert seen == {"after": "gamma"}


@pytest.mark.timeout(60)
def test_a_panel_shown_after_a_reload_becomes_active_over_the_remembered_one(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await page.click("#tab-strip .tab[data-name='alpha']")
        await page.reload()
        await page.wait_for_function("() => document.querySelectorAll('#tab-strip .tab').length === 2", timeout=10000)
        async with ClientSession() as s:
            await s.post(f"http://127.0.0.1:{server.port}/panel", params={"token": TOKEN},
                         json={"name": "delta", "title": "delta", "files": {"index.html": base64.b64encode(PAGE.format(name="delta").encode()).decode()}})
        await page.wait_for_function("() => document.querySelectorAll('#tab-strip .tab').length === 3", timeout=10000)
        seen["active"] = await page.evaluate(ACTIVE)

    two = [(n, PAGE.format(name=n)) for n in ("alpha", "beta")]
    asyncio.run(run_page(tmp_path, two, act, server))
    assert seen == {"active": "delta"}

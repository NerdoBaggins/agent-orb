import asyncio
import json

import playwright.async_api
import pytest

from orb.test_panel_bridge import PANE_SETTLED, SNAPSHOT_APPLIED, arrived_frame, run_page
from orb.test_server import make
from orb.test_server_widgets import installed_widget, saved

pytestmark = pytest.mark.browser

BOX = "(sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height}; }"
MENU_CORNER_WIDTH = 50
SETTLE_MS = 5000
MODE_IS = "(mode) => window.orbPage.panelsUi.mode === mode"
ARRANGING = "() => window.orbPage.widgetsUi.arranging"
PANEL = "<!doctype html><body style='margin:0;height:100vh'><p>a panel</p></body>"
TASKS = [{"description": "Review the branch", "kind": "agent", "startedAt": "2026-12-07T10:00:00Z"},
         {"description": "Full suite", "kind": "shell", "startedAt": None}]


BUTTON_STOPPED_SLIDING = """() => new Promise((rest) => {
  let last, same = 0;
  const look = () => {
    const x = document.getElementById("menu-button").getBoundingClientRect().x;
    same = x === last ? same + 1 : 0;
    last = x;
    if (same >= 3) rest(true); else setTimeout(look, 100);
  };
  look();
})"""


async def open_menu(page):
    await page.evaluate(BUTTON_STOPPED_SLIDING)
    if await page.is_hidden("#menu"):
        await page.click("#menu-button")


async def open_settings(page):
    await open_menu(page)
    await page.click("#settings-toggle")
    await page.wait_for_selector("#builtin-settings #prefs")


async def menu_open(page):
    return await page.is_visible("#menu")


async def box(page, selector):
    return await page.evaluate(BOX, selector)


def overlap(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def inside(inner, outer):
    return (inner["x"] >= outer["x"] - 1 and inner["y"] >= outer["y"] - 1
            and inner["x"] + inner["w"] <= outer["x"] + outer["w"] + 1 and inner["y"] + inner["h"] <= outer["y"] + outer["h"] + 1)


async def frames_drawn(page):
    await page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


async def drag(page, x, y, dx, dy):
    await page.mouse.move(x, y)
    await page.mouse.down()
    await page.mouse.move(x + dx, y + dy, steps=4)
    await page.mouse.up()
    await frames_drawn(page)


def attached(tmp_path, voice=False):
    server = make(tmp_path, voice=voice)
    server.attached = True
    return server


def with_widget(tmp_path, name="clock", **manifest):
    server = make(tmp_path)
    installed_widget(server, name, **{"size": {"width": 160, "height": 80}, "corner": "top-left", **manifest})
    return server


async def show_widget(server, page, name="clock"):
    await server.widget_on(name)
    await page.wait_for_selector(".widget iframe")
    await arrived_frame(page, f"/{name}/")


@pytest.mark.timeout(60)
def test_hovering_the_button_opens_nothing_and_clicking_it_opens_and_closes_the_menu(tmp_path):
    seen = {}

    async def act(page):
        await page.hover("#menu-button")
        await frames_drawn(page)
        seen["hovered"] = await menu_open(page)
        await page.clock.install()
        await page.click("#menu-button")
        await page.mouse.move(300, 700)
        await page.clock.run_for(2000)
        seen["clicked"] = await menu_open(page)
        await page.click("#menu-button")
        seen["again"] = await menu_open(page)

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"hovered": False, "clicked": True, "again": False}


@pytest.mark.timeout(60)
def test_a_click_on_the_orb_or_inside_a_panel_closes_the_menu(tmp_path):
    seen = {}

    async def act(page):
        await open_menu(page)
        await page.mouse.click(100, 600)
        seen["after_orb"] = await menu_open(page)
        await open_menu(page)
        await page.mouse.click(900, 600)
        seen["after_panel"] = await menu_open(page)

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"after_orb": False, "after_panel": False}


@pytest.mark.timeout(60)
def test_escape_closes_the_menu_and_leaves_the_view_as_it_was_until_pressed_again(tmp_path):
    seen = {}

    async def act(page):
        await page.dblclick("#orb", position={"x": 100, "y": 600})
        await open_menu(page)
        await page.keyboard.press("Escape")
        seen["first"] = (await menu_open(page), await page.evaluate("window.orbPage.panelsUi.mode"))
        await page.keyboard.press("Escape")
        seen["second"] = await page.evaluate("window.orbPage.panelsUi.mode")

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"first": (False, "orb"), "second": "split"}


@pytest.mark.timeout(60)
def test_escape_closes_the_menu_while_the_speed_slider_has_the_focus(tmp_path):
    seen = {}

    async def act(page):
        await open_menu(page)
        await page.focus("#speed")
        await page.keyboard.press("Escape")
        seen["open"] = await menu_open(page)
        await page.keyboard.press("KeyM")
        try:
            await page.wait_for_selector("#badge-muted", state="visible", timeout=5000)
            seen["mute_key_works"] = True
        except playwright.async_api.TimeoutError:
            seen["mute_key_works"] = False

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"open": False, "mute_key_works": True}


@pytest.mark.timeout(60)
def test_the_open_menu_holds_the_header_the_open_rows_with_their_keys_and_the_voice_controls(tmp_path):
    seen = {}

    async def act(page):
        await open_menu(page)
        seen["shown"] = [s for s in (".bar-title", "#repo", "#attach", "#bar-panels", "#releases-toggle", "#settings-toggle",
                                     "#transcript-toggle", "#type-toggle", "#voice-toggle", "#speed", "#volume") if await page.is_visible(f"#menu {s}")]
        seen["keys"] = await page.locator("#menu kbd:visible").all_text_contents()
        seen["empty"] = [s for s in ("#menu-running", "#menu-widgets", "#panels-view", "#bar-unread", "#bar-wake") if await page.is_visible(s)]

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"shown": [".bar-title", "#repo", "#attach", "#bar-panels", "#releases-toggle", "#settings-toggle",
                              "#transcript-toggle", "#type-toggle", "#voice-toggle", "#speed", "#volume"],
                    "keys": ["R", "T", "↵", "M"], "empty": []}


@pytest.mark.timeout(60)
def test_the_menu_shows_the_mute_and_panels_keys_the_config_names(tmp_path):
    config = tmp_path / "home" / ".config" / "orb" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mute_key": "KeyQ", "panels_key": "KeyG"}), encoding="utf-8")
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await open_menu(page)
        seen["keys"] = [await page.text_content("#key-mute"), await page.text_content("#key-panels")]

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, server))
    assert seen == {"keys": ["Q", "G"]}


@pytest.mark.timeout(60)
def test_running_tasks_are_listed_in_the_menu_and_counted_nowhere_on_the_closed_button(tmp_path):
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await server.broadcast({"type": "background", "tasks": TASKS})
        await page.wait_for_function("() => document.querySelectorAll('#tasks-list .task-desc').length === 2", timeout=SETTLE_MS)
        seen["button"] = (await page.text_content("#menu-button")).strip()
        await open_menu(page)
        seen["heading"] = await page.text_content("#running-title")
        seen["rows"] = await page.locator("#tasks-list .task-desc").all_text_contents()
        first = await page.text_content("#tasks-list .task-age")
        await page.wait_for_function("(first) => document.querySelector('#tasks-list .task-age').textContent !== first", arg=first, timeout=SETTLE_MS)
        seen["ticks"] = await page.text_content("#tasks-list .task-age") != first

    async def recent(page):
        await page.evaluate("() => { Date.now = (() => { const t = performance.now(); return () => Date.parse('2026-12-07T10:00:00Z') + performance.now() - t; })(); }")
        await act(page)

    asyncio.run(run_page(tmp_path, [], recent, server))
    assert seen == {"button": "", "heading": "running · 2", "rows": ["Review the branch", "Full suite"], "ticks": True}


@pytest.mark.timeout(60)
def test_the_running_section_shows_in_the_open_menu_only_while_tasks_are_running(tmp_path):
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await open_menu(page)
        for step, tasks in (("none", []), ("some", TASKS), ("none again", [])):
            await server.broadcast({"type": "background", "tasks": tasks})
            await page.locator("#menu-running").wait_for(state="visible" if tasks else "hidden", timeout=SETTLE_MS)
            seen[step] = await page.is_visible("#menu-running")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"none": False, "some": True, "none again": False}


REDRAWS = "() => window.redraws"
COUNT_REDRAWS = """() => {
  window.redraws = 0;
  new MutationObserver(() => window.redraws++).observe(document.getElementById("tasks-list"), {childList: true});
}"""


@pytest.mark.timeout(60)
def test_the_running_list_is_redrawn_each_second_only_while_the_menu_is_open(tmp_path):
    server = make(tmp_path)
    server.background = TASKS
    seen = {}

    async def act(page):
        await page.clock.install()
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
        await page.evaluate(COUNT_REDRAWS)
        await page.clock.run_for(2100)
        seen["closed"] = await page.evaluate(REDRAWS)
        await page.click("#menu-button")
        await page.clock.run_for(2100)
        seen["open"] = await page.evaluate(REDRAWS) >= 2

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"closed": 0, "open": True}


@pytest.mark.timeout(60)
def test_tasks_already_running_when_the_page_opens_are_listed_in_the_menu(tmp_path):
    server = make(tmp_path)
    server.background = TASKS
    seen = {}

    async def act(page):
        await open_menu(page)
        seen["heading"] = await page.text_content("#running-title")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["heading"] == "running · 2"


@pytest.mark.timeout(60)
def test_the_closed_button_badges_unread_replies_and_mute(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def badges(page):
        return [await page.is_visible("#badge-unread"), await page.is_visible("#badge-muted")]

    async def act(page):
        await page.evaluate("() => { document.hasFocus = () => false; }")
        seen["before"] = await badges(page)
        await server.broadcast({"type": "session", "busy": False, "doing": None, "feed": [], "order": [], "unread": 3, "since": None})
        await server.broadcast({"type": "voice", "on": False})
        await page.locator("#badge-unread").wait_for(state="visible", timeout=SETTLE_MS)
        await page.locator("#badge-muted").wait_for(state="visible", timeout=SETTLE_MS)
        seen["after"] = await badges(page)
        seen["count"] = await page.text_content("#badge-unread")
        seen["title"] = await page.get_attribute("#menu-button", "title")
        await open_menu(page)
        seen["row"] = await page.text_content("#bar-unread")
        seen["voice"] = await page.text_content("#voice-label")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"before": [False, False], "after": [True, True], "count": "3", "title": "Menu · idle · 3 new · muted",
                    "row": "3 new · mark seen", "voice": "Unmute"}


@pytest.mark.timeout(60)
def test_the_wake_word_rings_the_button_and_is_named_in_its_title_and_the_menu(tmp_path):
    server = attached(tmp_path, voice=True)
    seen = {}

    async def act(page):
        await server.broadcast({"type": "wake", "wake": {"phrase": "hey orb", "voice_auth": True}})
        await page.wait_for_function("() => document.getElementById('menu-button').classList.contains('wake')", timeout=SETTLE_MS)
        seen["ring"] = "wake" in (await page.get_attribute("#menu-button", "class") or "")
        seen["title"] = await page.get_attribute("#menu-button", "title")
        await open_menu(page)
        seen["header"] = await page.text_content("#menu #bar-wake")

    asyncio.run(run_page(tmp_path, [], act, server))
    words = "listening for “hey orb” · your voice only"
    assert seen == {"ring": True, "title": f"Menu · idle · {words}", "header": words}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("linked, shown", [(False, "Not attached: fix it"), (True, None)])
def test_a_notice_over_the_orb_says_why_it_is_not_attached_only_while_it_is_not(tmp_path, linked, shown):
    seen = {}

    async def act(page):
        seen["notice"] = await page.text_content("#link-trouble") if await page.is_visible("#link-trouble") else None
        seen["marked"] = "unlinked" in (await page.get_attribute("#menu-button", "class") or "")

    asyncio.run(run_page(tmp_path, [], act, attached(tmp_path) if linked else make(tmp_path)))
    assert seen == {"notice": shown, "marked": not linked}


@pytest.mark.timeout(60)
def test_the_link_notice_still_shows_when_a_panel_fills_the_window(tmp_path):
    seen = {}

    async def act(page):
        await page.dblclick(".tab")
        await page.wait_for_function(MODE_IS, arg="panel", timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SETTLE_MS)
        seen["notice"] = await page.is_visible("#link-trouble")
        seen["button"] = await page.is_visible("#menu-button")
        await open_menu(page)
        seen["menu"] = await menu_open(page)

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"notice": True, "button": True, "menu": True}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("width", [700, 1400], ids=["narrow", "wide"])
def test_in_split_view_the_button_menu_and_link_notice_sit_inside_the_orbs_side(tmp_path, width):
    seen = {}

    async def act(page):
        await page.set_viewport_size({"width": width, "height": 900})
        await page.wait_for_function("(width) => window.innerWidth === width", arg=width, timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SETTLE_MS)
        await frames_drawn(page)
        pane = await box(page, "#orb-pane")
        seen["notice"] = inside(await box(page, "#link-trouble"), pane)
        await open_menu(page)
        seen["pane_is_part_of_the_window"] = pane["w"] < width * 0.6
        seen["button"] = inside(await box(page, "#menu-button"), pane)
        seen["menu"] = inside(await box(page, "#menu"), pane)

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"notice": True, "pane_is_part_of_the_window": True, "button": True, "menu": True}


@pytest.mark.timeout(60)
def test_a_menu_longer_than_the_window_stays_inside_it_and_scrolls_to_its_last_control(tmp_path):
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await server.broadcast({"type": "background", "tasks": TASKS * 4})
        await page.set_viewport_size({"width": 1000, "height": 300})
        await page.wait_for_function("() => window.innerHeight === 300 && document.querySelectorAll('#tasks-list .task-desc').length === 8", timeout=SETTLE_MS)
        await frames_drawn(page)
        await open_menu(page)
        menu = await box(page, "#menu")
        seen["inside"] = menu["y"] + menu["h"] <= 300
        await page.locator("#speed").scroll_into_view_if_needed()
        seen["reached"] = inside(await box(page, "#speed"), menu)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"inside": True, "reached": True}


@pytest.mark.timeout(60)
def test_a_row_that_opens_something_closes_the_menu_and_mute_leaves_it_open(tmp_path):
    seen = {}

    async def act(page):
        await open_menu(page)
        await page.click("#voice-toggle")
        seen["after_mute"] = await menu_open(page)
        await page.click("#transcript-toggle")
        await page.wait_for_selector(".tab")
        seen["after_open"] = await menu_open(page)

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"after_mute": True, "after_open": False}


@pytest.mark.timeout(60)
def test_the_panels_on_screen_row_hides_the_open_panels_and_brings_them_back(tmp_path):
    seen = {}

    async def act(page):
        for step, state in (("hidden", "hidden"), ("back", "visible")):
            await open_menu(page)
            await page.click("#panels-view")
            await page.locator("#panels").wait_for(state=state, timeout=SETTLE_MS)
            seen[step] = await page.is_visible("#panels")

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"hidden": False, "back": True}


@pytest.mark.timeout(60)
def test_the_set_once_controls_are_in_the_settings_panel_and_survive_it_closing(tmp_path):
    server = make(tmp_path, voice=True)
    seen = {}
    controls = ("#size", "#engines", "#stream-toggle")

    async def shown(page):
        return [await page.is_visible(f"#builtin-settings {c}") for c in controls]

    async def act(page):
        await open_menu(page)
        seen["in_menu"] = await page.locator("#menu :is(#size, #engines, #theme-select, #skin-select, #stt-select, #tts-select, #voice-select, #stream-toggle)").count()
        await open_settings(page)
        seen["first"] = await shown(page)
        await open_menu(page)
        await page.click("#settings-toggle")
        await page.wait_for_function("() => !window.orbPage.orb.panels.has('settings')")
        await server.broadcast({"type": "skin_size", "value": 1.5})
        await page.wait_for_function("() => window.orbPage.orb.size === 1.5", timeout=SETTLE_MS)
        await open_settings(page)
        seen["again"] = await shown(page)
        seen["size"] = await page.text_content("#builtin-settings #size-value")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"in_menu": 0, "first": [True] * 3, "again": [True] * 3, "size": "1.50×"}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("panels", [[], [("demo", PANEL)]], ids=["full-orb", "split"])
def test_a_widget_dragged_to_the_menu_corner_never_covers_the_button(tmp_path, panels):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        edge = await box(page, ".widget-edge")
        pane = await box(page, "#orb-pane")
        await drag(page, edge["x"] + edge["w"] / 2, edge["y"] + 3, pane["w"], -200)
        widget, button = await box(page, ".widget"), await box(page, "#menu-button")
        seen["against_the_right"] = abs(widget["x"] + widget["w"] - pane["w"]) < 2
        seen["covers"] = overlap(widget, button)

    asyncio.run(run_page(tmp_path, panels, act, server))
    assert seen == {"against_the_right": True, "covers": False}


@pytest.mark.timeout(60)
def test_a_widget_saved_where_the_button_is_is_shown_clear_of_it(tmp_path):
    server = with_widget(tmp_path)
    server.remember_widget("clock", {"x": 0.9, "y": 0.0, "width": 160, "height": 80})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        seen["covers"] = overlap(await box(page, ".widget"), await box(page, "#menu-button"))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"covers": False}


@pytest.mark.timeout(60)
def test_resizing_a_widget_stops_at_the_menu_buttons_corner(tmp_path):
    server = with_widget(tmp_path)
    server.remember_widget("clock", {"x": 1000 / 1400, "y": 0.0, "width": 200, "height": 80})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        side = await box(page, ".widget-right")
        await drag(page, side["x"] + 3, side["y"] + 40, 400, 0)
        widget = await box(page, ".widget")
        seen["box"] = tuple(round(widget[k]) for k in ("x", "y", "w"))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"box": (1000, 0, 1400 - MENU_CORNER_WIDTH - 1000)}


async def button_reads(page):
    return (await page.inner_text("#menu-button")).strip()


async def arrange(page):
    await open_menu(page)
    await page.click("#arrange-widgets")


@pytest.mark.timeout(60)
def test_arranging_moves_a_widget_by_a_drag_in_its_middle_and_saves_the_place(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        before = await box(page, ".widget")
        await drag(page, before["x"] + 60, before["y"] + 45, 200, 100)
        after = await box(page, ".widget")
        seen["moved"] = (round(after["x"] - before["x"]), round(after["y"] - before["y"]))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"moved": (200, 100)}
    assert saved(server)["widgets"]["clock"]["x"] == pytest.approx((12 + 200) / 1400, abs=0.001)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("edge, move, change", [
    ("top", (0, -30), (0, -30, 0, 30)),
    ("bottom", (0, 30), (0, 0, 0, 30)),
    ("left", (-30, 0), (-30, 0, 30, 0)),
    ("right", (30, 0), (0, 0, 30, 0)),
    ("corner", (30, 20), (0, 0, 30, 20)),
])
def test_arranging_resizes_a_widget_from_each_edge_and_the_corner(tmp_path, edge, move, change):
    server = with_widget(tmp_path)
    server.remember_widget("clock", {"x": 400 / 1400, "y": 300 / 900, "width": 160, "height": 80})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        before = await box(page, ".widget")
        handle = await box(page, f".widget-cover-{edge}")
        await drag(page, handle["x"] + handle["w"] / 2, handle["y"] + handle["h"] / 2, *move)
        after = await box(page, ".widget")
        seen["change"] = tuple(round(after[k] - before[k]) for k in ("x", "y", "w", "h"))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"change": change}


@pytest.mark.timeout(60)
def test_arranging_takes_a_widget_lying_under_the_mic(tmp_path):
    server = with_widget(tmp_path, size={"width": 200, "height": 120})
    server.remember_widget("clock", {"x": 600 / 1400, "y": 780 / 900, "width": 200, "height": 120})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        mic = await box(page, "#mic")
        before = await box(page, ".widget")
        await drag(page, mic["x"] + mic["w"] / 2, mic["y"] + mic["h"] / 2, -200, 0)
        seen["moved"] = round((await box(page, ".widget"))["x"] - before["x"])

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"moved": -200}


@pytest.mark.timeout(60)
def test_the_cross_on_a_covered_widget_hides_it_and_hiding_the_last_ends_arranging(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        await page.click(".widget-cover-hide")
        await page.wait_for_function("() => !document.querySelector('.widget')")
        seen["reads"] = await button_reads(page)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"reads": ""}
    assert saved(server)["widgets"]["clock"]["on"] is False


@pytest.mark.timeout(60)
@pytest.mark.parametrize("end", ["done", "escape"])
def test_done_and_escape_end_arranging_and_the_covers_go(tmp_path, end):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        seen["before"] = await page.is_visible(".widget-cover")
        await arrange(page)
        seen["during"] = await page.is_visible(".widget-cover")
        if end == "done":
            await page.click("#menu-button")
        else:
            await page.keyboard.press("Escape")
        seen["after"] = [await page.is_visible(".widget-cover"), await button_reads(page), await menu_open(page)]

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"before": False, "during": True, "after": [False, "", False]}


@pytest.mark.timeout(60)
def test_a_covered_widget_that_failed_says_why_on_its_cover(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        seen["fine"] = await page.get_attribute(".widget-cover-move", "title")
        await server.broadcast({"type": "page_status", "kind": "widget", "name": "clock", "error": "page gone"})
        await page.wait_for_function("() => document.querySelector('.widget-cover-move').title.includes('page gone')", timeout=SETTLE_MS)
        seen["failed"] = await page.get_attribute(".widget-cover-move", "title")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"fine": "clock: drag to move", "failed": "clock: page gone"}


@pytest.mark.timeout(60)
def test_a_panel_taking_the_whole_window_ends_arranging(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        await page.dblclick(".tab")
        seen["arranging"] = await page.evaluate("window.orbPage.widgetsUi.arranging")
        await arrange(page)
        await page.wait_for_function(f"() => ({ARRANGING})() && window.orbPage.panelsUi.mode === 'split'", timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SETTLE_MS)
        seen["from_full_panel"] = (await page.evaluate("window.orbPage.panelsUi.mode"), await page.is_visible(".widget-cover"))

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, server))
    assert seen == {"arranging": False, "from_full_panel": ("split", True)}


@pytest.mark.timeout(60)
def test_the_widgets_section_lists_installed_widgets_and_offers_arranging_only_with_one_shown(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await open_menu(page)
        seen["before"] = [await page.locator(".widget-row .widget-name").all_text_contents(), await page.is_visible("#arrange-widgets")]
        await page.click(".widget-row")
        await page.wait_for_selector(".widget")
        seen["after"] = [await menu_open(page), await page.text_content(".widget-row .widget-tick"), await page.is_visible("#arrange-widgets")]

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"before": [["clock"], False], "after": [True, "✓", True]}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("offered, disabled, title", [
    (False, True, "the fake engine does not stream speech"),
    (True, False, "Play each sentence while it is still being spoken, so speech starts sooner"),
])
def test_the_streaming_switch_is_greyed_with_its_reason_only_when_the_engine_does_not_stream(tmp_path, offered, disabled, title):
    seen = {}
    server = make(tmp_path, voice=True)
    server.tts.streams = offered

    async def act(page):
        seen.update(await page.evaluate("""() => ({disabled: document.getElementById('stream-toggle').disabled,
            title: document.getElementById('stream-pick').title, hidden: document.getElementById('stream-pick').hidden,
            grey: document.getElementById('stream-pick').classList.contains('unavailable')})"""))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"disabled": disabled, "title": title, "hidden": False, "grey": disabled}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("saved_choice", [False, True])
def test_the_streaming_box_shows_the_saved_choice_when_the_page_loads(tmp_path, saved_choice):
    seen = {}
    server = make(tmp_path, voice=True)
    server.tts.streams = True
    server.config["tts"]["stream"] = saved_choice

    async def act(page):
        seen["checked"] = await page.evaluate("document.getElementById('stream-toggle').checked")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["checked"] is saved_choice


@pytest.mark.timeout(60)
@pytest.mark.parametrize("saved_choice", [False, True])
def test_clicking_the_streaming_box_saves_the_state_the_box_was_left_in(tmp_path, saved_choice):
    server = make(tmp_path, voice=True)
    server.tts.streams = True
    server.config["tts"]["stream"] = saved_choice

    async def act(page):
        await open_settings(page)
        await page.click("#stream-toggle")

    asyncio.run(run_page(tmp_path, [], act, server))
    assert server.config["tts"]["stream"] is not saved_choice


LONG_NOTICE = "the microphone is not available, so nothing you say is being heard until it is plugged back in. " * 2


async def say_notice(server, page):
    await server.broadcast({"type": "notice", "level": "info", "text": LONG_NOTICE})
    await page.wait_for_function("() => document.getElementById('notice').textContent")


@pytest.mark.timeout(60)
@pytest.mark.parametrize("arranging", [False, True], ids=["plain", "arranging"])
@pytest.mark.parametrize("width", [700, 1400], ids=["narrow", "wide"])
def test_a_notice_and_the_link_notice_never_overlap_each_other_or_the_button(tmp_path, width, arranging):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await page.set_viewport_size({"width": width, "height": 900})
        await show_widget(server, page)
        if arranging:
            await arrange(page)
        await say_notice(server, page)
        notice, trouble = await box(page, "#notice"), await box(page, "#link-trouble")
        seen["each_other"] = overlap(notice, trouble)
        button = await box(page, "#menu-button")
        seen["button"] = [overlap(line, button) for line in (notice, trouble)]

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"each_other": False, "button": [False, False]}


@pytest.mark.timeout(60)
def test_a_notice_stays_off_a_panel_that_fills_the_window(tmp_path):
    server = make(tmp_path)
    seen = {}

    async def act(page):
        await page.dblclick(".tab")
        await page.wait_for_function(MODE_IS, arg="panel", timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SETTLE_MS)
        await say_notice(server, page)
        seen["notice"] = await page.is_visible("#notice")

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, server))
    assert seen == {"notice": False}


@pytest.mark.timeout(60)
def test_escape_in_the_typed_box_closes_the_box_and_leaves_arranging_on(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        await page.keyboard.press("Enter")
        seen["opened"] = await page.is_visible("#typed")
        await page.keyboard.press("Escape")
        seen["after"] = [await page.is_visible("#typed"), await button_reads(page)]

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"opened": True, "after": [False, "Done"]}


@pytest.mark.timeout(60)
def test_the_resize_corner_of_the_smallest_covered_widget_resizes_it_rather_than_hiding_it(tmp_path):
    server = with_widget(tmp_path, size={"width": 48, "height": 24})
    server.remember_widget("clock", {"x": 400 / 1400, "y": 300 / 900, "width": 48, "height": 24})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        corner = await box(page, ".widget-cover-corner")
        await drag(page, corner["x"] + corner["w"] / 2, corner["y"] + corner["h"] / 2, 30, 20)
        widget = await box(page, ".widget")
        seen["size"] = (round(widget["w"]), round(widget["h"]))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"size": (78, 44)}


THEME_ROWS = """.bar-btn { color: rgb(1, 2, 3); background: rgb(4, 5, 6); padding: 9px; }
.bar-btn:hover { background: rgb(7, 8, 9); }"""


@pytest.mark.timeout(60)
def test_a_themes_bar_btn_rules_style_the_menu_rows(tmp_path):
    seen = {}
    style = "() => { const s = getComputedStyle(document.getElementById('bar-panels')); return [s.color, s.backgroundColor, s.paddingTop]; }"

    async def act(page):
        await page.add_style_tag(content=THEME_ROWS)
        await open_menu(page)
        seen["rest"] = await page.evaluate(style)
        await page.hover("#bar-panels")
        seen["hovered"] = (await page.evaluate(style))[1]

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"rest": ["rgb(1, 2, 3)", "rgb(4, 5, 6)", "9px"], "hovered": "rgb(7, 8, 9)"}


@pytest.mark.timeout(60)
def test_the_unread_row_in_the_menu_is_written_in_a_colour_other_than_its_background(tmp_path):
    server = attached(tmp_path)
    seen = {}

    async def act(page):
        await page.evaluate("() => { document.hasFocus = () => false; }")
        await server.broadcast({"type": "session", "busy": False, "doing": None, "feed": [], "order": [], "unread": 3, "since": None})
        await page.wait_for_function("() => document.getElementById('bar-unread').textContent.includes('3 new')", timeout=SETTLE_MS)
        await open_menu(page)
        seen.update(await page.evaluate("""() => { const s = getComputedStyle(document.getElementById('bar-unread'));
            return {text: s.color, background: s.backgroundColor}; }"""))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen["text"] != seen["background"]


@pytest.mark.timeout(60)
def test_a_themes_bar_options_rules_style_the_pickers_in_settings(tmp_path):
    seen = {}

    async def act(page):
        await page.add_style_tag(content=".bar-options select { border-radius: 0; font-size: 21px; }")
        await open_settings(page)
        seen["picker"] = await page.evaluate("""() => { const s = getComputedStyle(document.getElementById('theme-select'));
            return [s.borderTopLeftRadius, s.fontSize]; }""")

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"picker": ["0px", "21px"]}


@pytest.mark.timeout(60)
def test_arranging_moves_a_small_widget_lying_at_top_centre(tmp_path):
    server = with_widget(tmp_path, size={"width": 48, "height": 24})
    server.remember_widget("clock", {"x": 676 / 1400, "y": 10 / 900, "width": 48, "height": 24})
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        before = await box(page, ".widget")
        await drag(page, before["x"] + 12, before["y"] + 12, 200, 100)
        after = await box(page, ".widget")
        seen["moved"] = (round(after["x"] - before["x"]), round(after["y"] - before["y"]))

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"moved": (200, 100)}


BUTTON_FIT = """() => {
  const button = document.getElementById("menu-button"), r = button.getBoundingClientRect();
  const points = [0.2, 0.5, 0.8].flatMap((x) => [0.2, 0.5, 0.8].map((y) => [r.x + r.width * x, r.y + r.height * y]));
  const pane = document.getElementById("orb-pane").getBoundingClientRect();
  return {
    pane: Math.round(pane.width),
    clickable: points.every(([x, y]) => button.contains(document.elementFromPoint(x, y))),
    whole: button.scrollWidth <= button.clientWidth && button.scrollHeight <= button.clientHeight,
    kept_clear: r.left >= pane.right - MENU_CORNER.width && r.right <= pane.right && r.bottom <= pane.top + MENU_CORNER.height,
  };
}"""


@pytest.mark.timeout(60)
@pytest.mark.parametrize("panels, pane", [([("demo", PANEL)], 340), ([], 1000)], ids=["split", "full-orb"])
def test_while_arranging_the_menu_button_reads_done_in_the_kept_clear_corner_and_ends_it(tmp_path, panels, pane):
    server = with_widget(tmp_path, name="context", size={"width": 210, "height": 62})
    seen = {}

    async def act(page):
        await page.set_viewport_size({"width": 1000, "height": 700})
        await show_widget(server, page, "context")
        await arrange(page)
        await page.wait_for_function(ARRANGING, timeout=SETTLE_MS)
        await page.evaluate(BUTTON_STOPPED_SLIDING)
        seen["reads"] = await button_reads(page)
        seen["named"] = await page.get_attribute("#menu-button", "aria-label")
        seen.update(await page.evaluate(BUTTON_FIT))
        await page.click("#menu-button")
        seen["after"] = [await page.evaluate("window.orbPage.widgetsUi.arranging"), await menu_open(page), await button_reads(page)]

    asyncio.run(run_page(tmp_path, panels, act, server))
    assert seen == {"reads": "Done", "named": "Done arranging (Escape)", "pane": pane, "clickable": True, "whole": True,
                    "kept_clear": True, "after": [False, False, ""]}


@pytest.mark.timeout(60)
def test_a_themes_bar_options_rules_space_and_tint_the_rows_in_settings(tmp_path):
    seen = {}

    async def act(page):
        await page.add_style_tag(content=".bar-options { padding: 9px; gap: 23px; } .bar-options input { accent-color: rgb(1, 2, 3); }")
        await open_settings(page)
        seen["row"] = await page.evaluate("""() => { const row = getComputedStyle(document.getElementById('stream-pick'));
            return [row.paddingTop, row.columnGap, getComputedStyle(document.getElementById('stream-toggle')).accentColor]; }""")

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path, voice=True)))
    assert seen == {"row": ["9px", "23px", "rgb(1, 2, 3)"]}


@pytest.mark.timeout(60)
def test_a_labelled_row_in_settings_lays_its_name_and_control_side_by_side(tmp_path):
    seen = {}

    async def act(page):
        await open_settings(page)
        seen["display"] = await page.evaluate("getComputedStyle(document.getElementById('stream-pick')).display")

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path, voice=True)))
    assert seen == {"display": "flex"}


@pytest.mark.timeout(60)
def test_a_themes_bar_rule_styles_the_menu(tmp_path):
    seen = {}

    async def act(page):
        await page.add_style_tag(content=".bar { padding-top: 9px; border-radius: 3px; }")
        await open_menu(page)
        seen["menu"] = await page.evaluate("() => { const s = getComputedStyle(document.getElementById('menu')); return [s.paddingTop, s.borderTopLeftRadius]; }")

    asyncio.run(run_page(tmp_path, [], act, make(tmp_path)))
    assert seen == {"menu": ["9px", "3px"]}


@pytest.mark.timeout(60)
@pytest.mark.parametrize("mode", ["split", "panel"])
def test_the_tabs_row_does_not_run_under_the_menu_button(tmp_path, mode):
    seen = {}

    async def act(page):
        await page.evaluate(f"window.orbPage.panelsUi.setMode({mode!r})")
        await page.evaluate(BUTTON_STOPPED_SLIDING)
        seen["overlap"] = await page.evaluate("""() => {
            const tabs = document.getElementById("tabs"), r = tabs.getBoundingClientRect(), b = document.getElementById("menu-button").getBoundingClientRect();
            const right = r.right - parseFloat(getComputedStyle(tabs).paddingRight);
            return r.left < b.right && b.left < right && r.top < b.bottom && b.top < r.bottom;
        }""")

    asyncio.run(run_page(tmp_path, [("demo", PANEL)], act, make(tmp_path)))
    assert seen == {"overlap": False}


@pytest.mark.timeout(60)
def test_arranging_lets_a_widget_lying_over_the_mic_be_taken_there(tmp_path):
    server = with_widget(tmp_path)
    seen = {}

    async def act(page):
        await show_widget(server, page)
        await arrange(page)
        widget, mic = await box(page, ".widget"), await box(page, "#mic")
        centre = [mic["x"] + mic["w"] / 2, mic["y"] + mic["h"] / 2]
        await drag(page, widget["x"] + widget["w"] / 2, widget["y"] + widget["h"] / 2,
                   centre[0] - widget["x"] - widget["w"] / 2, centre[1] - widget["y"] - widget["h"] / 2)
        seen["top"] = await page.evaluate("(p) => document.elementFromPoint(p[0], p[1]).closest('.widget') !== null", centre)

    asyncio.run(run_page(tmp_path, [], act, server))
    assert seen == {"top": True}

import asyncio
import base64

import pytest
from aiohttp import ClientSession

from orb.config import DEFAULTS
from orb.test_panel_bridge import PANE_SETTLED, SNAPSHOT_APPLIED, run_page
from orb.test_server import TOKEN, make

pytestmark = pytest.mark.browser

SLIDE_MS = 1200
SLOW_SLIDE = f"#orb-pane {{ transition-duration: {SLIDE_MS}ms !important; }}"
SIZES = """() => { const c = document.getElementById('orb'); const r = c.parentElement.getBoundingClientRect();
  return {canvas: c.width, pane: Math.floor(r.width * devicePixelRatio)}; }"""
CLEARED_THROUGH_THE_SLIDE = """(most) => new Promise((done) => {
  const pane = document.getElementById('orb-pane');
  let cleared = 0, samples = 0, slid = false;
  const sample = () => {
    const c = document.getElementById('orb');
    const alpha = c.getContext('2d').getImageData(c.width >> 1, c.height >> 1, 1, 1).data[3];
    samples += 1; cleared += alpha === 0;
    const sliding = pane.getAnimations().length > 0;
    slid = slid || sliding;
    if ((!slid || sliding) && samples < most) requestAnimationFrame(() => setTimeout(sample)); else done({ cleared, samples, slid });
  };
  requestAnimationFrame(() => setTimeout(sample));
})"""
CANVAS_MATCHES_PANE = """(scale) => { const c = document.getElementById('orb'); const r = c.parentElement.getBoundingClientRect();
  return c.width === Math.floor(Math.floor(r.width * devicePixelRatio) * scale); }"""
SETTLE_MS = 5000
MOST_SAMPLES = 600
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
    await page.wait_for_function("(n) => window.marks.includes(n)", arg=mark, timeout=SETTLE_MS)


async def open_a_panel(page):
    base = page.url.split("/?")[0]
    async with ClientSession() as s:
        await s.post(f"{base}/panel", params={"token": TOKEN},
                     json={"name": "p", "title": "p", "files": {"index.html": base64.b64encode(b"<p>x</p>").decode()}})


@pytest.mark.timeout(60)
def test_the_orb_canvas_matches_its_pane_once_a_slow_slide_of_the_panels_ends(tmp_path):
    seen = {}

    async def act(page):
        await page.add_style_tag(content=SLOW_SLIDE)
        seen["before"] = await page.evaluate(SIZES)
        await open_a_panel(page)
        await page.wait_for_function("() => document.getElementById('orb-pane').getAnimations().length > 0", timeout=SETTLE_MS)
        await page.wait_for_function(PANE_SETTLED, timeout=SLIDE_MS * 3)
        await page.wait_for_function(CANVAS_MATCHES_PANE, arg=1, timeout=SETTLE_MS)
        seen["after"] = await page.evaluate(SIZES)

    asyncio.run(run_page(tmp_path, [], act))
    assert seen["after"]["pane"] < seen["before"]["pane"]
    assert seen["after"]["canvas"] == seen["after"]["pane"]


@pytest.mark.timeout(60)
def test_the_orb_stays_drawn_while_the_panels_slide_in(tmp_path):
    seen = {}

    async def act(page):
        await page.add_style_tag(content=SLOW_SLIDE)
        await open_a_panel(page)
        seen.update(await page.evaluate(CLEARED_THROUGH_THE_SLIDE, MOST_SAMPLES))

    asyncio.run(run_page(tmp_path, [], act))
    assert seen["slid"] and seen["samples"] > 20
    assert seen["cleared"] == 0


PAINTED_WITHIN_THE_BUDGET = "() => { const c = document.getElementById('orb'); return c.width * c.height <= orbPage.orb.render?.max_megapixels * 1e6; }"


@pytest.mark.timeout(60)
def test_a_retina_window_draws_the_orb_canvas_within_the_pixel_budget_rather_than_at_the_displays_ratio(tmp_path):
    seen = {}

    async def act(page):
        await page.wait_for_function(PAINTED_WITHIN_THE_BUDGET, timeout=5000)
        seen.update(await page.evaluate("""() => { const c = document.getElementById('orb'); const r = c.parentElement.getBoundingClientRect();
          return {pixels: c.width * c.height, full: Math.floor(r.width * devicePixelRatio) * Math.floor(r.height * devicePixelRatio), budget: orbPage.orb.render.max_megapixels * 1e6}; }"""))

    asyncio.run(run_page(tmp_path, [], act, device_scale=2))
    assert seen["full"] > seen["budget"] >= seen["pixels"]


@pytest.mark.timeout(60)
def test_a_skin_on_a_retina_window_is_given_the_capped_pixel_ratio_in_its_frame_and_the_panes_css_size(tmp_path):
    seen = {}

    async def act(page):
        seen.update(await page.evaluate("""() => new Promise((done) => {
          const paint = window.paintFrame;
          window.paintFrame = (ctx, args) => {
            window.paintFrame = paint;
            const c = document.getElementById('orb');
            done({ dpr: args.dpr, frameDpr: args.frame.dpr, width: args.frame.width, canvas: c.width, css: c.parentElement.getBoundingClientRect().width });
            return paint(ctx, args);
          };
        })"""))

    asyncio.run(run_page(tmp_path, [], act, device_scale=2))
    assert seen["dpr"] < 2 and seen["frameDpr"] == seen["dpr"]
    assert abs(seen["width"] - seen["css"]) < 1 and abs(seen["width"] * seen["dpr"] - seen["canvas"]) < 1


@pytest.mark.timeout(60)
def test_new_render_settings_on_a_reconnect_resize_the_canvas_to_them(tmp_path):
    seen = {}
    server = make(tmp_path, voice=True)

    async def act(page):
        server.config.values["render"] = {**DEFAULTS["render"], "max_dpr": 1}
        await server.broadcast(server.snapshot())
        await page.wait_for_function(CANVAS_MATCHES_PANE, arg=0.5, timeout=SETTLE_MS)
        seen.update(await page.evaluate(SIZES))

    asyncio.run(run_page(tmp_path, [], act, server=server, device_scale=2))
    assert seen["canvas"] == seen["pane"] // 2


@pytest.mark.timeout(60)
def test_a_raised_megapixel_setting_draws_a_retina_window_at_the_displays_full_ratio(tmp_path):
    seen = {}
    server = make(tmp_path, voice=True)

    async def act(page):
        await page.wait_for_function(PAINTED_WITHIN_THE_BUDGET, timeout=5000)
        server.config.values["render"] = {**DEFAULTS["render"], "max_dpr": 2, "max_megapixels": 50}
        await server.broadcast(server.snapshot())
        await page.wait_for_function(CANVAS_MATCHES_PANE, arg=1, timeout=SETTLE_MS)
        seen.update(await page.evaluate(SIZES))

    asyncio.run(run_page(tmp_path, [], act, server=server, device_scale=2))
    assert seen["canvas"] == seen["pane"]


COUNT_SECONDS = 2
START_COUNTING = """() => {
  const paint = window.paintFrame;
  window.counted = { paints: 0, frames: 0 };
  window.paintFrame = (...a) => { window.counted.paints += 1; return paint(...a); };
  const count = () => { window.counted.frames += 1; requestAnimationFrame(count); };
  requestAnimationFrame(count);
}"""
COUNTED = "() => ({ ...window.counted, state: window.orbPage.orb.state })"
IDLE_PAINTS_AT_MOST = COUNT_SECONDS * DEFAULTS["render"]["idle_fps"] + 2
ACTIVE_PAINTS_AT_LEAST = COUNT_SECONDS * DEFAULTS["render"]["fps"] // 2


def paints_counted(tmp_path, state="idle", before="() => {}", message=None, server=None):
    seen = {}
    server = server or make(tmp_path, voice=True)

    async def act(page):
        await server.set_state(state)
        await page.clock.install()
        await page.reload()
        await page.wait_for_function(SNAPSHOT_APPLIED, timeout=SETTLE_MS)
        await page.evaluate(before)
        if message:
            await server.broadcast(message() if callable(message) else message)
        await page_caught_up(server, page)
        await page.evaluate(START_COUNTING)
        await page.clock.run_for(COUNT_SECONDS * 1000)
        seen.update(await page.evaluate(COUNTED))

    asyncio.run(run_page(tmp_path, [], act, server=server))
    assert seen["state"] == state and seen["frames"] > IDLE_PAINTS_AT_MOST
    return seen["paints"]


@pytest.mark.timeout(60)
def test_an_idle_orb_paints_at_its_idle_rate_rather_than_every_animation_frame(tmp_path):
    assert 0 < paints_counted(tmp_path) <= IDLE_PAINTS_AT_MOST


@pytest.mark.timeout(60)
def test_a_thinking_orb_in_the_focused_window_paints_at_the_full_frame_rate(tmp_path):
    assert paints_counted(tmp_path, "thinking") >= ACTIVE_PAINTS_AT_LEAST


@pytest.mark.timeout(60)
def test_a_thinking_orb_in_an_unfocused_window_paints_at_the_idle_rate(tmp_path):
    assert 0 < paints_counted(tmp_path, "thinking", before="() => { document.hasFocus = () => false; }") <= IDLE_PAINTS_AT_MOST


@pytest.mark.timeout(60)
def test_a_thinking_orb_paints_at_the_idle_rate_while_a_streamed_render_is_in_flight(tmp_path):
    assert 0 < paints_counted(tmp_path, "thinking", message={"type": "rendering", "on": True}) <= IDLE_PAINTS_AT_MOST


@pytest.mark.timeout(60)
def test_a_window_that_connects_during_a_streamed_render_paints_at_the_idle_rate(tmp_path):
    server = make(tmp_path, voice=True)
    server.rendering = True
    assert 0 < paints_counted(tmp_path, "thinking", message=server.snapshot, server=server) <= IDLE_PAINTS_AT_MOST


@pytest.mark.timeout(60)
def test_a_hidden_window_does_not_paint_the_orb(tmp_path):
    hide = "() => { Object.defineProperty(document, 'visibilityState', { get: () => 'hidden' }); }"
    assert paints_counted(tmp_path, "thinking", before=hide) == 0


@pytest.mark.timeout(60)
def test_a_quiet_reply_reaches_the_skin_scaled_to_its_own_peak(tmp_path):
    seen = {}

    async def act(page):
        await page.evaluate("() => { orbPage.player.level = () => 0.3; orbPage.orb.state = 'speaking'; }")
        await page.wait_for_function("() => Math.abs(orbPage.orb.level - 0.9) < 1e-9", timeout=SETTLE_MS)
        seen["level"] = await page.evaluate("() => orbPage.orb.level")

    asyncio.run(run_page(tmp_path, [], act))
    assert abs(seen["level"] - 0.9) < 1e-9

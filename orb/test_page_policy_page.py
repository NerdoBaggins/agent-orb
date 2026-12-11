import asyncio
import json

import pytest

from orb.test_panel_bridge import frame_at, run_page
from orb.test_server import TOKEN, make

pytestmark = pytest.mark.browser

ELSEWHERE = "https://elsewhere.invalid"
LOADS_ELSEWHERE = f"""<!doctype html><body><script>
document.addEventListener("securitypolicyviolation", (e) => {{ document.body.dataset.blocked = e.blockedURI; }});
</script><img src="{ELSEWHERE}/x.png" onerror="document.body.dataset.done = 1"></body>"""
OUTCOME = "() => [document.body.dataset.blocked || '', !!document.body.dataset.done]"


async def frame_of(page, name):
    return await frame_at(page, f"/{name}/")


@pytest.mark.timeout(60)
def test_a_panel_cannot_load_from_an_origin_nothing_allowed(tmp_path):
    seen = {}

    async def load(page):
        frame = await frame_of(page, "elsewhere")
        await frame.wait_for_function("() => document.body.dataset.done")
        seen["outcome"] = await frame.evaluate(OUTCOME)

    asyncio.run(run_page(tmp_path, [("elsewhere", LOADS_ELSEWHERE)], load))
    assert seen["outcome"] == [f"{ELSEWHERE}/x.png", True]


@pytest.mark.timeout(60)
def test_a_saved_panel_loads_from_an_origin_its_panel_json_allows(tmp_path):
    server = make(tmp_path, voice=True)
    folder = server.home / ".config" / "orb" / "panels" / "elsewhere"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text(LOADS_ELSEWHERE, encoding="utf-8")
    (folder / "panel.json").write_text(json.dumps({"title": "E", "description": "d", "allow": [ELSEWHERE]}), encoding="utf-8")
    seen = {}

    async def load(page):
        await page.request.post(f"{page.url.split('/?')[0]}/panel?token={TOKEN}", data={"name": "elsewhere", "saved": "elsewhere"})
        await page.wait_for_function("() => [...document.querySelectorAll('iframe')].some(f => f.src.includes('/elsewhere/'))")
        frame = await frame_of(page, "elsewhere")
        await frame.wait_for_function("() => document.body.dataset.done")
        seen["outcome"] = await frame.evaluate(OUTCOME)

    asyncio.run(run_page(tmp_path, [], load, server))
    assert seen["outcome"] == ["", True]


@pytest.mark.timeout(60)
def test_a_panel_opened_in_a_tab_of_its_own_runs_with_no_origin(tmp_path):
    seen = {}

    async def open_alone(page):
        tab = await page.context.browser.new_page()
        await tab.goto((await frame_of(page, "elsewhere")).url)
        seen["origin"] = await tab.evaluate("() => window.origin")

    asyncio.run(run_page(tmp_path, [("elsewhere", "<!doctype html><p>alone</p>")], open_alone))
    assert seen["origin"] == "null"


POSTS_ELSEWHERE = f"""<!doctype html><body><script>
document.addEventListener("securitypolicyviolation", (e) => {{ document.body.dataset.blocked = e.violatedDirective + " " + e.blockedURI; }});
</script><form method="post" action="{ELSEWHERE}/form"><input name="d" value="secret"></form>
<script>document.forms[0].submit();</script></body>"""


@pytest.mark.timeout(60)
def test_a_panel_cannot_post_a_form_to_an_origin_nothing_allowed(tmp_path):
    seen = {}

    async def post(page):
        frame = await frame_of(page, "poster")
        await frame.wait_for_function("() => document.body.dataset.blocked")
        seen["blocked"] = await frame.evaluate("() => document.body.dataset.blocked")

    asyncio.run(run_page(tmp_path, [("poster", POSTS_ELSEWHERE)], post))
    assert seen["blocked"] == f"form-action {ELSEWHERE}/form"

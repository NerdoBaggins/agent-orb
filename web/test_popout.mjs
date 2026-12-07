import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";
const { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutFeatures } = createRequire(import.meta.url)("./popout.js");

const PAGE = "/w/abc123/my-day/index.html";

test("a file of the page's own is addressed in the page's folder and marked as a pop-out", () => {
  assert.equal(popoutUrl(PAGE, "event.html"), "/w/abc123/my-day/event.html?popout=1");
  assert.equal(popoutUrl(PAGE, "views/event.htm"), "/w/abc123/my-day/views/event.htm?popout=1");
  assert.equal(popoutUrl(PAGE, "all events?#.html"), "/w/abc123/my-day/all%20events%3F%23.html?popout=1");
});

for (const file of ["../other/index.html", "..", "a/../b.html", "/etc/page.html", "https://example.com/page.html", "a/b/c.html",
                    ".hidden.html", "a\\..\\b.html", "event.js", "", null, 7]) {
  test(`${JSON.stringify(file)} names none of the page's files`, () => {
    assert.equal(popoutUrl(PAGE, file), null);
  });
}

test("a window takes the size asked for, kept between the smallest and the largest", () => {
  assert.equal(popoutFeatures({ width: 500, height: 300 }), "popup,width=500,height=300");
  assert.equal(popoutFeatures({ width: 1, height: 1 }), `popup,width=${POPOUT_MIN.width},height=${POPOUT_MIN.height}`);
  assert.equal(popoutFeatures({ width: 1e9, height: 1e9 }), `popup,width=${POPOUT_MAX.width},height=${POPOUT_MAX.height}`);
});

test("a window asked for no size, or for one that is not a number, takes the default", () => {
  const usual = `popup,width=${POPOUT_SIZE.width},height=${POPOUT_SIZE.height}`;
  assert.equal(popoutFeatures({}), usual);
  assert.equal(popoutFeatures({ width: "wide,noopener", height: null }), usual);
});

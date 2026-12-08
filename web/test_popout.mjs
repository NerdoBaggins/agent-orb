import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";
const { POPOUT_SIZE, POPOUT_MIN, POPOUT_MAX, popoutUrl, popoutWidth } = createRequire(import.meta.url)("./popout.js");

const PAGE = "/w/abc123/my-day/index.html";
const FILES = ["event.html", "views/event.htm", "all events?#.html", "event.js", "index.html", "bad\ud800.html"];

test("a file of the page's own is addressed in the page's folder and marked as a pop-out", () => {
  assert.equal(popoutUrl(PAGE, FILES, "event.html"), "/w/abc123/my-day/event.html?popout=1");
  assert.equal(popoutUrl(PAGE, FILES, "views/event.htm"), "/w/abc123/my-day/views/event.htm?popout=1");
  assert.equal(popoutUrl(PAGE, FILES, "all events?#.html"), "/w/abc123/my-day/all%20events%3F%23.html?popout=1");
});

for (const file of ["nope.html", "../other/index.html", "event.js", "bad\ud800.html", "\ud800.html", "", null, 7, { toString: 1 }]) {
  test(`${JSON.stringify(file)} names no page the modal can show`, () => {
    assert.equal(popoutUrl(PAGE, FILES, file), null);
  });
}

test("a modal takes the width asked for, kept between the smallest and the largest", () => {
  assert.equal(popoutWidth(500), 500);
  assert.equal(popoutWidth(1), POPOUT_MIN.width);
  assert.equal(popoutWidth(1e9), POPOUT_MAX.width);
});

test("a modal asked for no width, or for one that is not a number, takes the default", () => {
  for (const asked of [undefined, null, "wide"]) assert.equal(popoutWidth(asked), POPOUT_SIZE.width);
});

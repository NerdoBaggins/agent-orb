import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { arrangedTabs, movedTab, keptOrder, matchingTabs } = createRequire(import.meta.url)("./tabs.js");

test("open tabs take their saved places and the rest follow in the order they opened", () =>
  assert.deepEqual(arrangedTabs(["new", "b", "a"], ["a", "gone", "b"]), ["a", "b", "new"]));
test("with nothing saved the tabs keep the order they opened", () => assert.deepEqual(arrangedTabs(["x", "y"], []), ["x", "y"]));
test("a tab dropped before another lands just ahead of it", () => assert.deepEqual(movedTab(["a", "b", "c"], "c", "a"), ["c", "a", "b"]));
test("a tab dropped just after the tab before it stays where it was", () =>
  assert.deepEqual(movedTab(["a", "b", "c", "d"], "b", "b"), ["a", "b", "c", "d"]));
test("a tab dropped at the end goes last", () => assert.deepEqual(movedTab(["a", "b", "c"], "a", null), ["b", "c", "a"]));
test("the saved order keeps closed panels after the shown ones", () =>
  assert.deepEqual(keptOrder(["b", "a"], ["a", "closed", "b"]), ["b", "a", "closed"]));
test("the filter matches any part of a title, ignoring case", () =>
  assert.deepEqual(matchingTabs([{ title: "My PRs" }, { title: "Status" }], " prs").map((e) => e.title), ["My PRs"]));
test("an empty filter lists every tab", () => assert.equal(matchingTabs([{ title: "a" }, { title: "b" }], "  ").length, 2));

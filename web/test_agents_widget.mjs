import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import vm from "node:vm";
const { age, summary } = createRequire(import.meta.url)("../widgets/agents/agents.js");

const NOW = Date.parse("2026-12-04T12:00:00Z");
const ago = (seconds) => new Date(NOW - seconds * 1000).toISOString();

test("a widget that loads before the first data has arrived counts no agents and says none are running", () => {
  assert.deepEqual(summary(null, NOW), { count: "0", label: "agents running", busy: false, hover: "No agents running in the background" });
});

test("data with no agents list counts none", () => {
  assert.equal(summary({}, NOW).count, "0");
});

test("one agent reads as singular and busy, with its description and how long it has run", () => {
  const view = summary({ agents: [{ description: "Review the diff", startedAt: ago(125) }] }, NOW);
  assert.deepEqual(view, { count: "1", label: "agent running", busy: true, hover: "Review the diff · 2m" });
});

test("an agent with no start time, or one that is not a date, is described without an age", () => {
  assert.equal(summary({ agents: [{ description: "Copilot task" }, { description: "Odd task", startedAt: "t0" }] }, NOW).hover, "Copilot task\nOdd task");
});

test("each agent is one line of the hover", () => {
  const view = summary({ agents: [{ description: "A", startedAt: ago(5) }, { description: "B" }] }, NOW);
  assert.equal(view.hover, "A · 5s\nB");
  assert.equal(view.label, "agents running");
});

test("a start time ahead of the clock reads as zero seconds, not a negative age", () => {
  assert.equal(age(ago(-90), NOW), "0s");
});

test("an age steps from seconds to minutes to hours and minutes", () => {
  assert.deepEqual([age(ago(59), NOW), age(ago(60), NOW), age(ago(3599), NOW), age(ago(3660), NOW)], ["59s", "1m", "59m", "1h 1m"]);
});

function openPage(orbData) {
  const folder = new URL("../widgets/agents/", import.meta.url);
  const html = readFileSync(new URL("index.html", folder), "utf8");
  const nodes = { count: { textContent: "" }, label: { textContent: "" } };
  const busy = new Set();
  const body = { title: "", classList: { toggle: (name, on) => (on ? busy.add(name) : busy.delete(name)) } };
  let listener = null;
  let tick = null;
  let period = null;
  let now = NOW;
  const orb = { data: orbData, on: (kind, fn) => { if (kind === "data") { listener = fn; if (orbData !== null) fn(orbData); } } };
  const clock = { now: () => now, parse: Date.parse };
  const context = vm.createContext({ orb, Date: clock, setInterval: (fn, ms) => { tick = fn; period = ms; }, document: { body, getElementById: (id) => nodes[id] } });
  for (const [, src, inline] of html.matchAll(/<script(?: src="([^"]+)")?>([\s\S]*?)<\/script>/g)) {
    vm.runInContext(src ? readFileSync(new URL(src, folder), "utf8") : inline, context);
  }
  return { nodes, body, busy, push: (next) => listener(next), period: () => period, wait: (seconds) => { now += seconds * 1000; tick(); } };
}

test("the page shows the agents already running when it opens and follows the data the orb pushes", () => {
  const page = openPage({ agents: [{ description: "Review the diff", startedAt: ago(5) }] });
  assert.deepEqual([page.nodes.count.textContent, page.body.title, page.busy.has("busy")], ["1", "Review the diff · 5s", true]);
  assert.equal(page.period(), 1000);
  page.wait(60);
  assert.equal(page.body.title, "Review the diff · 1m");
  page.push({ agents: [] });
  assert.deepEqual([page.nodes.count.textContent, page.nodes.label.textContent, page.busy.has("busy")], ["0", "agents running", false]);
});

test("a page that opens before any data has arrived shows that no agents are running", () => {
  const page = openPage(null);
  assert.deepEqual([page.nodes.count.textContent, page.body.title], ["0", "No agents running in the background"]);
});

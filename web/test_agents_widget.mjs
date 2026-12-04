import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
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

test("an agent with no start time is described without an age", () => {
  assert.equal(summary({ agents: [{ description: "Copilot task" }] }, NOW).hover, "Copilot task");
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

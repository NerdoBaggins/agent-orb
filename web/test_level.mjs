import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { LEVEL_PEAK_DECAY_SECONDS, LEVEL_PEAK_FLOOR, decayedPeak, levelAgainstPeak } = createRequire(import.meta.url)("./level.js");

test("a quiet voice at its own peak reaches the full level", () => {
  assert.equal(levelAgainstPeak(0.2, decayedPeak(0, 0.2, 0)), 1);
});

test("a level at half the recent peak is handed on as half", () => {
  assert.equal(levelAgainstPeak(0.2, 0.4), 0.5);
});

test("noise below the floor is not raised to full scale", () => {
  assert.equal(levelAgainstPeak(0.03, decayedPeak(0, 0.03, 0)), 0.03 / LEVEL_PEAK_FLOOR);
});

test("the peak falls to a third of itself after one decay time", () => {
  assert.ok(Math.abs(decayedPeak(0.9, 0, LEVEL_PEAK_DECAY_SECONDS) - 0.9 / Math.E) < 1e-12);
});

test("a louder level raises the peak at once", () => {
  assert.equal(decayedPeak(0.2, 0.6, 0.1), 0.6);
});

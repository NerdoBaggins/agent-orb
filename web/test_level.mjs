import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { LEVEL_PEAK_DECAY_SECONDS, LEVEL_PEAK_FLOOR, LEVEL_NOISE_FLOOR, decayedPeak, levelAgainstPeak } = createRequire(import.meta.url)("./level.js");

test("a quiet voice at its own peak is handed on at full scale, less the noise floor", () => {
  assert.equal(levelAgainstPeak(0.2, decayedPeak(0, 0.2, 0)), (0.2 - LEVEL_NOISE_FLOOR) / 0.2);
});

test("a level at half the recent peak is handed on at about half", () => {
  assert.equal(levelAgainstPeak(0.2, 0.4), (0.2 - LEVEL_NOISE_FLOOR) / 0.4);
});

test("noise at the noise floor is handed on as silence", () => {
  assert.equal(levelAgainstPeak(LEVEL_NOISE_FLOOR, decayedPeak(0, LEVEL_NOISE_FLOOR, 0)), 0);
});

test("a level below the peak floor is not stretched to full scale", () => {
  assert.equal(levelAgainstPeak(0.1, decayedPeak(0, 0.1, 0)), (0.1 - LEVEL_NOISE_FLOOR) / LEVEL_PEAK_FLOOR);
});

test("the peak falls to 1/e of itself after one decay time", () => {
  assert.ok(Math.abs(decayedPeak(0.9, 0, LEVEL_PEAK_DECAY_SECONDS) - 0.9 / Math.E) < 1e-12);
});

test("a louder level raises the peak at once", () => {
  assert.equal(decayedPeak(0.2, 0.6, 0.1), 0.6);
});

test("silence is handed on as silence, never below it", () => {
  assert.equal(levelAgainstPeak(0, 0.5), 0);
});

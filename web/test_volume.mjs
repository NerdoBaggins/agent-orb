import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { VOLUME_MAX, LIMITER_KNEE, limited, limiterCurve } = createRequire(import.meta.url)("./volume.js");

test("a sample under the knee is left as it is", () => {
  for (const sample of [0, 0.25, -0.5, LIMITER_KNEE]) assert.equal(limited(sample), sample);
});

test("a sample turned up past full scale stays within it, on its own side of zero", () => {
  for (const sample of [1, 1.5, VOLUME_MAX]) {
    assert.ok(limited(sample) > LIMITER_KNEE && limited(sample) <= 1);
    assert.equal(limited(-sample), -limited(sample));
  }
});

test("the curve gives back a sample the player scaled down by the largest volume", () => {
  const curve = limiterCurve();
  const read = (x) => curve[Math.round(((x + 1) / 2) * (curve.length - 1))];
  assert.equal(read(0), 0);
  assert.ok(Math.abs(read(0.5 / VOLUME_MAX) - 0.5) < 0.002);
  assert.ok(read(1) <= 1);
});

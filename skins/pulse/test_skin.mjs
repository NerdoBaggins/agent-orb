import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const window = {};
vm.runInNewContext(readFileSync(new URL("./skin.js", import.meta.url), "utf8"), { window, Math });

function recorder() {
  const calls = [];
  const note = (name) => (...args) => calls.push([name, ...args]);
  const gradient = { addColorStop() {} };
  const ctx = new Proxy({}, {
    get: (_, name) => (name === "createRadialGradient" ? (...a) => { calls.push([name, ...a]); return gradient; } : note(name)),
    set: (_, name, value) => { calls.push(["set " + name, value]); return true; },
  });
  return { ctx, calls };
}

function drawn(state, level, time = 1000) {
  const { ctx, calls } = recorder();
  window.orbSkin.draw(ctx, { state, level, time, width: 400, height: 400, scale: 1 });
  return JSON.stringify(calls);
}

for (const state of ["listening", "speaking"]) {
  test(`the ${state} orb draws differently as the audio level changes`, () => {
    assert.notEqual(drawn(state, 0), drawn(state, 1));
  });
}

for (const state of ["idle", "thinking", "transcribing"]) {
  test(`the ${state} orb ignores the audio level`, () => {
    assert.equal(drawn(state, 0), drawn(state, 1));
  });
}

test("the pulse skin declares the call state it draws", () => {
  const { states } = JSON.parse(readFileSync(new URL("./skin.json", import.meta.url), "utf8"));
  assert.ok(states.includes("call"));
});

test("the call orb looks unlike the idle one even where the idle breathing is at rest", () => {
  assert.notEqual(drawn("call", 0, 0), drawn("idle", 0, 0));
});

import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const { micView, stopSettled, speechPending } = createRequire(import.meta.url)("./mic.js");

const IDLE = {
  state: "idle", voice: true, loading: {}, speechOff: null, wake: null, enrolling: null, attached: true,
  waiting: null, stopping: false, pttKey: "Space", session: { busy: false, doing: null },
};
const at = (over) => ({ ...IDLE, ...over });

test("an attached idle mic with voice can be held to talk", () => {
  const view = micView(IDLE);
  assert.equal(view.disabled, false);
  assert.equal(view.label, "hold to talk");
  assert.equal(view.stopHidden, true);
});

test("a detached idle mic cannot be pressed", () => {
  assert.equal(micView(at({ attached: false })).disabled, true);
});

test("speaking shows the stop icon and the stop label", () => {
  const view = micView(at({ state: "speaking" }));
  assert.equal(view.stopIcon, true);
  assert.equal(view.label, "stop");
});

test("a turn started outside the orb reads as working and offers stop", () => {
  const view = micView(at({ session: { busy: true, doing: "running tests" } }));
  assert.equal(view.caption, "working…");
  assert.equal(view.stopHidden, false);
  assert.equal(view.hint, "working: running tests");
});

test("while thinking, a waiting tool is named in the hint", () => {
  assert.equal(micView(at({ state: "thinking", waiting: "Bash" })).hint, "waiting for Bash to finish");
});

test("a pending stop overrides the state caption", () => {
  assert.equal(micView(at({ state: "thinking", stopping: true })).caption, "stopping…");
});

test("a stop settles once no turn is running, inside or outside the orb", () => {
  assert.equal(stopSettled(IDLE), true);
  assert.equal(stopSettled(at({ state: "thinking" })), false);
  assert.equal(stopSettled(at({ session: { busy: true } })), false);
});

test("speech is pending while the wake word loads with voice on", () => {
  assert.equal(speechPending(at({ loading: { wake: "downloading" } })), true);
  assert.equal(speechPending(at({ loading: { wake: "downloading" }, wake: { phrase: "hey orb" } })), false);
});

test("listening keeps the mic icon and asks for release", () => {
  const view = micView(at({ state: "listening" }));
  assert.equal(view.stopIcon, false);
  assert.equal(view.label, "release to send");
});

test("an outside turn that names nothing says it is working", () => {
  assert.equal(micView(at({ session: { busy: true, doing: null } })).hint, "working…");
});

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
  assert.equal(view.active, false);
  assert.equal(view.stopHidden, true);
});

test("an idle mic without voice cannot be pressed", () => {
  assert.equal(micView(at({ voice: false })).disabled, true);
});

test("while thinking, the mic asks to be held only with voice on", () => {
  assert.equal(micView(at({ state: "thinking" })).disabled, false);
  assert.equal(micView(at({ state: "thinking", voice: false })).disabled, true);
  assert.equal(micView(at({ state: "thinking" })).label, "hold to ask");
});

test("each orb state has its caption and marks the mic active", () => {
  for (const [state, caption] of [["listening", "listening"], ["transcribing", "transcribing…"], ["thinking", "thinking…"], ["speaking", "speaking"]]) {
    const view = micView(at({ state }));
    assert.equal(view.caption, caption, state);
    assert.equal(view.active, true, state);
  }
  assert.equal(micView(IDLE).caption, "");
});

test("while the orb speaks during an enrollment the mic can still be held", () => {
  const view = micView(at({ state: "speaking", attached: false, enrolling: { index: 0, total: 5, phrase: "hello there" } }));
  assert.equal(view.disabled, false);
  assert.equal(view.label, "hold to talk");
  assert.equal(view.stopIcon, false);
});

test("with voice on, the hint names the key and the wake phrase or its loading", () => {
  assert.equal(micView(IDLE).hint, "or hold Space while this window has focus");
  assert.equal(micView(at({ wake: { phrase: "hey orb" } })).hint, "or hold Space while this window has focus, or say “hey orb”");
  assert.equal(micView(at({ loading: { wake: "downloading" } })).hint, "or hold Space while this window has focus; loading the wake word (downloading)");
});

test("with voice off, the hint says why speech is unavailable", () => {
  assert.equal(micView(at({ voice: false })).hint, "speech engines not loaded");
  assert.equal(micView(at({ voice: false, speechOff: "no model" })).hint, "speech off: no model");
  assert.equal(micView(at({ voice: false, loading: { stt: "warming", wake: "x" } })).hint, "loading speech engines (stt: warming)");
});

test("a pending speech engine shows the hint as loading, and a running turn does not", () => {
  const loading = micView(at({ voice: false, loading: { tts: "warming" } }));
  assert.equal(loading.hintShown, true);
  assert.equal(loading.hintLoading, true);
  const ready = micView(IDLE);
  assert.equal(ready.hintShown, false);
  assert.equal(ready.hintLoading, false);
  assert.equal(micView(at({ voice: false, loading: { tts: "warming" }, session: { busy: true, doing: null } })).hintLoading, false);
  assert.equal(micView(at({ state: "thinking", voice: false, loading: { tts: "warming" }, session: { busy: true, doing: "Bash" } })).hintLoading, false);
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

test("with voice off, speech is pending while an engine loads or speech is off", () => {
  assert.equal(speechPending(at({ voice: false })), false);
  assert.equal(speechPending(at({ voice: false, loading: { stt: "warming" } })), true);
  assert.equal(speechPending(at({ voice: false, loading: { wake: "downloading" } })), false);
  assert.equal(speechPending(at({ voice: false, speechOff: "no model" })), true);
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

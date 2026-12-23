import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { callMic, callTones, callView, callSkinState, muteKeyMessage, echoMic } = require("./call.js");
const { micView } = require("./mic.js");

const OFF = { enabled: true, on: false, muted: false, talk_over: false, idle_s: 300, voice_auth: false, key: null };
const ON = { ...OFF, on: true };
const DISABLED = { ...OFF, enabled: false };
const TODAYS_MIC = { deviceId: { exact: "default" }, channelCount: 1, echoCancellation: true, noiseSuppression: true };

test("a call opens the mic without gain control and in 30 ms chunks, and outside one it opens as before", () => {
  assert.deepEqual(callMic(ON), { audio: { ...TODAYS_MIC, autoGainControl: false }, chunkSize: 480 });
  for (const call of [OFF, DISABLED, null]) assert.deepEqual(callMic(call), { audio: TODAYS_MIC, chunkSize: 1280 });
});

test("the echo test opens the call's mic, with echo cancellation off only for its first pass", () => {
  assert.deepEqual(echoMic("cancelled"), callMic(ON));
  assert.deepEqual(echoMic("uncancelled"), { ...callMic(ON), audio: { ...callMic(ON).audio, echoCancellation: false } });
});

test("the call button shows only with call mode on, and the indicators only during a call and a mute", () => {
  const nothing = { buttonHidden: true, buttonActive: false, starting: false, indicatorHidden: true, mutedHidden: true };
  assert.deepEqual(callView(null), nothing);
  assert.deepEqual(callView(DISABLED), nothing);
  assert.deepEqual(callView(OFF), { ...nothing, buttonHidden: false });
  const calling = { buttonHidden: false, buttonActive: true, starting: false, indicatorHidden: false, mutedHidden: true };
  assert.deepEqual(callView(ON), calling);
  assert.deepEqual(callView({ ...ON, muted: true }), { ...calling, mutedHidden: false });
});

test("a call that has been asked for and not answered shows as starting, and no longer once it is on", () => {
  const asked = callView(OFF, true);
  assert.deepEqual([asked.starting, asked.indicatorHidden, asked.buttonActive], [true, false, false]);
  assert.equal(callView(ON, true).starting, false);
});

test("the skin is in its call state only for an idle orb during a call", () => {
  assert.equal(callSkinState("idle", ON), "call");
  assert.equal(callSkinState("idle", OFF), "idle");
  assert.equal(callSkinState("idle", null), "idle");
  for (const state of ["wake_word", "listening", "transcribing", "thinking", "speaking"]) {
    assert.equal(callSkinState(state, ON), state, state);
  }
});

test("the mute key mutes the mic during a call and the orb's voice at any other time", () => {
  assert.deepEqual(muteKeyMessage(ON, true), { type: "call_mute", on: true });
  assert.deepEqual(muteKeyMessage({ ...ON, muted: true }, true), { type: "call_mute", on: false });
  assert.deepEqual(muteKeyMessage(OFF, true), { type: "voice", on: false });
  assert.deepEqual(muteKeyMessage(null, false), { type: "voice", on: true });
});

test("the start sound rises and the end sound falls", () => {
  const [start, end] = ["start", "end"].map(callTones);
  assert.ok(start.length > 1 && start.every((hz, i) => i === 0 || hz > start[i - 1]), `start ${start}`);
  assert.ok(end.length > 1 && end.every((hz, i) => i === 0 || hz < end[i - 1]), `end ${end}`);
});

test("Stop is on screen while a reply is held, and not otherwise while the orb only listens or speaks", () => {
  const orb = {
    voice: true, loading: {}, speechOff: null, wake: null, enrolling: null, attached: true, waiting: null,
    stopping: false, pttKey: "Space", session: { busy: false, doing: null }, call: ON,
  };
  for (const state of ["listening", "transcribing", "speaking"]) {
    assert.equal(micView({ ...orb, state, paused: true }).stopHidden, false, state);
    assert.equal(micView({ ...orb, state, paused: false }).stopHidden, true, state);
  }
});

test("during a call the mic button is Stop in every state and offers no holding", () => {
  const orb = {
    voice: true, loading: {}, speechOff: null, wake: null, enrolling: null, attached: true, waiting: null,
    stopping: false, pttKey: "Space", session: { busy: false, doing: null }, call: ON,
  };
  for (const state of ["idle", "listening", "transcribing", "thinking", "speaking"]) {
    const view = micView({ ...orb, state });
    assert.deepEqual([view.label, view.stopIcon, view.disabled], ["stop", true, false], state);
    assert.ok(!view.hint.includes("hold Space"), state);
  }
});

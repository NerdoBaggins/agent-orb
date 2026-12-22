const CALL_USUAL_MIC = { deviceId: { exact: "default" }, channelCount: 1, echoCancellation: true, noiseSuppression: true };
const CALL_USUAL_CHUNK = 1280;
const CALL_CHUNK = 480;
const CALL_TONES = { start: [523.25, 783.99], end: [783.99, 523.25], interrupt: [330], send: [1046.5] };
const CALL_TONE_S = 0.09;
const CALL_DEVICE_CHANGE_WAIT_MS = 300;

function callMic(call) {
  return call?.on
    ? { audio: { ...CALL_USUAL_MIC, autoGainControl: false }, chunkSize: CALL_CHUNK }
    : { audio: { ...CALL_USUAL_MIC }, chunkSize: CALL_USUAL_CHUNK };
}

function callTones(name) {
  return CALL_TONES[name] || [];
}

function callView(call) {
  const on = !!call?.on;
  return { buttonHidden: !call?.enabled, buttonActive: on, indicatorHidden: !on, mutedHidden: !(on && call.muted) };
}

function callSkinState(state, call) {
  return state === "idle" && call?.on ? "call" : state;
}

function muteKeyMessage(call, speak) {
  return call?.on ? { type: "call_mute", on: !call.muted } : { type: "voice", on: !speak };
}

async function defaultDeviceLabels() {
  const devices = await navigator.mediaDevices.enumerateDevices();
  const label = (kind) => devices.find((d) => d.kind === kind && d.deviceId === "default")?.label ?? "";
  return { input: label("audioinput"), output: label("audiooutput") };
}

function callPart({ $, orb, send, connected, ptt, changed }) {
  const button = $("call");
  let own = null;
  let tones = null;
  let lostMic = null;

  function show() {
    const view = callView(orb.call);
    button.hidden = view.buttonHidden;
    button.classList.toggle("on", view.buttonActive);
    button.title = view.buttonActive ? "End the call" : "Start a call";
    button.setAttribute("aria-label", button.title);
    $("call-indicator").hidden = view.indicatorHidden;
    $("call-muted").hidden = view.mutedHidden;
    changed();
  }

  function play(name) {
    tones ??= new AudioContext();
    if (tones.state === "suspended") tones.resume();
    callTones(name).forEach((hz, i) => {
      const oscillator = tones.createOscillator();
      const gain = tones.createGain();
      gain.gain.value = 0.15;
      oscillator.frequency.value = hz;
      oscillator.connect(gain).connect(tones.destination);
      const at = tones.currentTime + i * CALL_TONE_S;
      oscillator.start(at);
      oscillator.stop(at + CALL_TONE_S);
    });
  }

  function giveBackMic() {
    if (!own) return;
    clearTimeout(lostMic);
    own = null;
    ptt.micLevel = 0;
    ptt.release_mic();
    if (orb.wake) ptt.ensure();
  }

  async function start() {
    if (own || orb.call?.on || !orb.call?.enabled || !connected()) return;
    own = "opening";
    ptt.release();
    ptt.release_mic();
    if (!(await ptt.ensure())) { giveBackMic(); return; }
    if (ptt.ctx?.state === "suspended") ptt.ctx.resume();
    const labels = await defaultDeviceLabels();
    if (own !== "opening") return;
    own = "asked";
    send({ type: "call_start", ...labels });
  }

  function offer({ enroll }) {
    giveBackMic();
    $("call-offer-enroll").hidden = !enroll;
    $("call-offer").hidden = false;
  }

  function answer(accept) {
    $("call-offer").hidden = true;
    send({ type: "call_offer", accept });
  }

  $("call-offer-accept").addEventListener("click", () => answer(true));
  $("call-offer-decline").addEventListener("click", () => answer(false));
  button.addEventListener("click", () => (orb.call?.on ? send({ type: "call_end", cause: "control" }) : start()));
  addEventListener("keydown", (ev) => {
    if (ev.code !== orb.call?.key || ev.repeat || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.target.tagName === "INPUT" || ev.target.tagName === "TEXTAREA" || ev.target.isContentEditable) return;
    ev.preventDefault();
    button.click();
  });

  return {
    start,
    offer,
    play,
    micSettings: () => callMic(own ? { on: true } : null),
    owns: () => own !== null,
    sendsFrames: () => own === "asked",
    apply(call) {
      orb.call = call || null;
      if (!orb.call?.on && own === "asked") giveBackMic();
      show();
    },
    micEnded() {
      if (own !== "asked") return;
      clearTimeout(lostMic);
      lostMic = setTimeout(() => send({ type: "call_end", cause: "mic" }), CALL_DEVICE_CHANGE_WAIT_MS);
    },
    async devicesChanged() {
      clearTimeout(lostMic);
      ptt.release_mic();
      const opened = await ptt.ensure();
      if (own !== "asked") return;
      send(opened ? { type: "call_devices", ...(await defaultDeviceLabels()) } : { type: "call_end", cause: "mic" });
    },
    lost() {
      if (orb.call?.on && own) play("end");
      if (orb.call) orb.call = { ...orb.call, on: false, muted: false };
      $("call-offer").hidden = true;
      giveBackMic();
      show();
    },
  };
}

if (typeof module !== "undefined") module.exports = { callMic, callTones, callView, callSkinState, muteKeyMessage };

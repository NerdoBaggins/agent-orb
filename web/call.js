const CALL_USUAL_MIC = { deviceId: { exact: "default" }, channelCount: 1, echoCancellation: true, noiseSuppression: true };
const CALL_USUAL_CHUNK = 1280;
const CALL_CHUNK = 480;
const CALL_TONES = { start: [523.25, 783.99], end: [783.99, 523.25], working: [392], asking: [880, 659.25, 880] };
const CALL_TONE_GAINS = { working: 0.05 };
const CALL_TONE_GAIN = 0.15;
const CALL_TONE_S = 0.09;
const DEVICE_SETTLE_MS = 500;
const CALL_SETTLE_MS = 1000;
const CALL_MIC_QUIET_MS = 1000;
const CALL_MIC_SAID_MS = 2000;
const CALL_MIC_HUNG_MS = 3000;
const CALL_MIC_RECONNECTING = "The microphone stopped; reconnecting.";
const CALL_MIC_CHECK_MS = 250;
const CALL_NAMES_AGAIN_MS = 2000;
const NO_DEVICES = { input: "", output: "" };
const SERVER_CAPTURE_MIC = "server capture";

function callMic(call) {
  return call?.on
    ? { audio: { ...CALL_USUAL_MIC, autoGainControl: false }, chunkSize: CALL_CHUNK }
    : { audio: { ...CALL_USUAL_MIC }, chunkSize: CALL_USUAL_CHUNK };
}

function echoMic(phase) {
  const mic = callMic({ on: true });
  return phase === "uncancelled" ? { ...mic, audio: { ...mic.audio, echoCancellation: false } } : mic;
}

function callTones(name) {
  return CALL_TONES[name] || [];
}

function callView(call, asking) {
  const on = !!call?.on;
  const starting = !!asking && !on;
  return {
    buttonHidden: !call?.enabled, buttonActive: on, starting,
    indicatorHidden: !(on || starting), mutedHidden: !(on && call.muted),
  };
}

function callSkinState(state, call) {
  return state === "idle" && call?.on ? "call" : state;
}

function muteKeyMessage(call, speak) {
  return call?.on ? { type: "call_mute", on: !call.muted } : { type: "voice", on: !speak };
}

function micName(mic) {
  return mic.replace(/^Default - /, "") || "unknown microphone";
}

function enrollWords(mic, voiceprints) {
  if (!mic) return "Enroll my voice";
  const again = voiceprints.some((voiceprint) => voiceprint.mic === mic);
  return `${again ? "Enroll again" : "Enroll"} on ${micName(mic)}`;
}

function voiceprintRow({ mic, made }, kept, remove) {
  const row = document.createElement("li");
  const who = document.createElement("span");
  const when = document.createElement("small");
  const button = document.createElement("button");
  who.textContent = micName(mic);
  when.textContent = new Date(made).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  who.append(when);
  button.type = "button";
  button.textContent = "Delete";
  button.setAttribute("aria-label", `Delete the voiceprint for ${micName(mic)}`);
  button.disabled = kept;
  button.addEventListener("click", () => remove(mic));
  row.append(who, button);
  return row;
}

async function defaultDeviceLabels() {
  const devices = await navigator.mediaDevices.enumerateDevices();
  const label = (kind) => devices.find((d) => d.kind === kind && d.deviceId === "default")?.label ?? "";
  return { input: label("audioinput"), output: label("audiooutput") };
}

function callPart({ $, orb, send, connected, ptt, notice, changed, isShortcut, showOrb }) {
  const button = $("call");
  let own = null;
  let tones = null;
  let gapSaid = false;
  let echo = null;
  let told = NO_DEVICES;
  let deviceChanges = 0;
  let namingAgain = null;
  let enrollMic = "";
  let enrollNamings = 0;

  async function micLabel() {
    if (orb.serverCapture || !navigator.mediaDevices) return "";
    return (await defaultDeviceLabels()).input;
  }

  function showEnrollButton() {
    const voiceprints = orb.call?.voiceprints ?? [];
    const captured = voiceprints.some((voiceprint) => voiceprint.mic === SERVER_CAPTURE_MIC) ? SERVER_CAPTURE_MIC : "";
    $("voiceprint-enroll").textContent = enrollWords(orb.serverCapture ? captured : enrollMic, voiceprints);
  }

  async function nameEnrollMic() {
    const asOf = ++enrollNamings;
    const label = await micLabel();
    if (asOf !== enrollNamings) return;
    enrollMic = label;
    showEnrollButton();
  }

  function showVoiceprints(call) {
    const kept = call.voiceprints.length === 1 && call.voice_auth;
    const remove = (mic) => send({ type: "voiceprint_delete", mic });
    $("voiceprints").replaceChildren(...call.voiceprints.map((voiceprint) => voiceprintRow(voiceprint, kept, remove)));
    $("voiceprints-none").hidden = call.voiceprints.length > 0;
    $("voiceprint-last").hidden = !kept;
    showEnrollButton();
    nameEnrollMic();
  }

  function showSettings() {
    const call = orb.call;
    if (!call) return;
    $("call-mode").checked = call.enabled;
    $("call-idle").value = call.idle_s;
    $("call-voice-auth").checked = call.voice_auth;
    $("call-voice-auth").disabled = !!call.voice_auth_fixed_by;
    $("call-voice-auth-note").hidden = !call.voice_auth_fixed_by;
    $("call-voice-auth-note").textContent = call.voice_auth_fixed_by
      ? `Set by ${call.voice_auth_fixed_by}; change it there.` : "";
    showVoiceprints(call);
  }

  function echoStatus(text) {
    $("echo-test-status").textContent = text;
  }

  function endEcho(status) {
    if (!echo) return;
    echo = null;
    $("echo-test").disabled = false;
    echoStatus(status);
    ptt.micLevel = 0;
    ptt.release_mic();
    if (orb.wake) ptt.ensure();
  }

  function closeQuestion(status) {
    if ($("echo-headphones").hidden) return false;
    $("echo-headphones").hidden = true;
    echoStatus(status);
    return true;
  }

  function cancelEcho(status) {
    if (echo) {
      send({ type: "echo_test_end" });
      endEcho(status);
    } else if (closeQuestion(status)) {
      send({ type: "echo_test_end" });
    }
  }

  function askAboutHeadphones() {
    if (!echo) return;
    endEcho("The microphone did not hear that. Did you hear it in headphones?");
    $("echo-headphones").hidden = false;
  }

  async function answerHeadphones(heard) {
    $("echo-headphones").hidden = true;
    send({ type: "echo_test_headphones", heard, ...(await defaultDeviceLabels()) });
  }

  async function startEcho() {
    if (echo || !connected()) return;
    if (own || orb.call?.on) { echoStatus("End the call before running the echo test."); return; }
    if (orb.serverCapture) { echoStatus("The echo test needs this window's microphone."); return; }
    $("echo-headphones").hidden = true;
    const test = echo = { phase: null, sending: false };
    $("echo-test").disabled = true;
    echoStatus("Stay quiet. The orb reads a short passage twice and listens for itself.");
    ptt.release();
    ptt.release_mic();
    if (!(await ptt.ensure())) { endEcho("The microphone is not available."); return; }
    const labels = await defaultDeviceLabels();
    if (echo !== test) return;
    send({ type: "echo_test", ...labels });
  }

  async function echoPhase(phase) {
    const test = echo;
    if (!test) return;
    test.phase = phase;
    test.sending = false;
    ptt.release_mic();
    if (!(await ptt.ensure())) { cancelEcho("The microphone is not available."); return; }
    if (echo !== test || test.phase !== phase) return;
    if (ptt.ctx?.state === "suspended") ptt.ctx.resume();
    test.sending = true;
    send({ type: "echo_test_ready", phase });
  }

  function echoDone(result) {
    const text = result === "passed"
      ? "The echo test passed: you can talk over replies on this microphone and speaker." : result;
    $("echo-headphones").hidden = true;
    if (echo) endEcho(text);
    else echoStatus(text);
  }

  function tellDevices(type, labels) {
    told = labels;
    send({ type, ...labels });
  }

  async function nameDevices() {
    const asOf = deviceChanges;
    const labels = await defaultDeviceLabels();
    if (own !== "asked" || asOf !== deviceChanges) return;
    if (labels.input !== told.input || labels.output !== told.output) tellDevices("call_devices", labels);
  }

  async function nameDevicesAgain() {
    await nameDevices();
    if (own === "asked" && !(told.input && told.output)) {
      notice("I can't tell which microphone and speaker are in use, so I listen only between replies.");
    }
  }

  function keepCallMic() {
    if (own !== "asked" || !orb.call?.on) return;
    const now = performance.now();
    const quiet = now - ptt.heardAt;
    if (quiet < CALL_MIC_QUIET_MS) {
      if (gapSaid && $("notice").textContent === CALL_MIC_RECONNECTING) notice("");
      gapSaid = false;
      return;
    }
    if (quiet >= CALL_MIC_SAID_MS && !gapSaid) {
      gapSaid = true;
      notice(CALL_MIC_RECONNECTING, "error");
    }
    if (now - ptt.triedAt < (ptt.opening ? CALL_MIC_HUNG_MS : CALL_MIC_QUIET_MS)) return;
    ptt.release_mic();
    ptt.ensure();
  }

  function show() {
    const view = callView(orb.call, own !== null);
    button.hidden = view.buttonHidden;
    button.classList.toggle("on", view.buttonActive);
    button.classList.toggle("starting", view.starting);
    button.title = view.starting ? "Starting the call…" : view.buttonActive ? "End the call" : "Start a call";
    button.setAttribute("aria-label", button.title);
    $("call-words").textContent = view.starting ? "starting the call…" : "in a call";
    $("call-indicator").hidden = view.indicatorHidden;
    $("call-muted").hidden = view.mutedHidden;
    showSettings();
    changed();
  }

  function play(name) {
    tones ??= new AudioContext();
    if (tones.state === "suspended") tones.resume();
    callTones(name).forEach((hz, i) => {
      const oscillator = tones.createOscillator();
      const gain = tones.createGain();
      gain.gain.value = CALL_TONE_GAINS[name] ?? CALL_TONE_GAIN;
      oscillator.frequency.value = hz;
      oscillator.connect(gain).connect(tones.destination);
      const at = tones.currentTime + i * CALL_TONE_S;
      oscillator.start(at);
      oscillator.stop(at + CALL_TONE_S);
    });
  }

  function giveBackMic() {
    if (!own) return;
    own = null;
    ptt.micLevel = 0;
    ptt.release_mic();
    if (orb.wake) ptt.ensure();
    show();
  }

  function settle() {
    button.classList.add("settling");
    setTimeout(() => button.classList.remove("settling"), CALL_SETTLE_MS);
  }

  function press() {
    if (!orb.call?.on) start();
    else if (!button.classList.contains("settling")) send({ type: "call_end" });
  }

  async function start() {
    if (own || orb.call?.on || !orb.call?.enabled || !connected()) return;
    cancelEcho("The echo test stopped because a call started.");
    own = "opening";
    show();
    ptt.release();
    ptt.release_mic();
    if (!(await ptt.ensure())) { giveBackMic(); return; }
    if (ptt.ctx?.state === "suspended") ptt.ctx.resume();
    const labels = await defaultDeviceLabels();
    if (own !== "opening") return;
    own = "asked";
    tellDevices("call_start", labels);
  }

  function offer({ enroll }) {
    cancelEcho("The echo test stopped because a call started.");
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
  button.addEventListener("click", press);
  const setting = (id, name, value) => $(id).addEventListener("change", (ev) => {
    send({ type: "call_setting", name, value: value(ev.target) });
  });
  setting("call-mode", "on", (input) => input.checked);
  setting("call-voice-auth", "voice_auth", (input) => input.checked);
  setting("call-idle", "idle_s", (input) => Number(input.value));
  $("echo-test").addEventListener("click", startEcho);
  $("voiceprint-enroll").addEventListener("click", () => {
    send({ type: "enroll" });
    showOrb();
  });
  $("echo-headphones-yes").addEventListener("click", () => answerHeadphones(true));
  $("echo-headphones-no").addEventListener("click", () => answerHeadphones(false));
  setInterval(keepCallMic, CALL_MIC_CHECK_MS);
  addEventListener("keydown", (ev) => {
    if (ev.code !== orb.call?.key || !isShortcut(ev)) return;
    ev.preventDefault();
    button.click();
  });

  return {
    start,
    offer,
    play,
    micLabel,
    nameEnrollMic,
    micSettings: () => (echo?.phase ? echoMic(echo.phase) : callMic(own ? { on: true } : null)),
    owns: () => own !== null || echo !== null,
    sendsFrames: () => own === "asked" || !!echo?.sending,
    retriesMic: () => own === "asked",
    echo(message) {
      if (message.phase === "done") echoDone(message.result);
      else if (message.phase === "unheard") askAboutHeadphones();
      else echoPhase(message.phase);
    },
    settingsClosed: () => cancelEcho("The echo test stopped when the settings were closed."),
    apply(call) {
      const ended = orb.call?.on && !call?.on;
      if (own === "asked" && !orb.call?.on && call?.on) {
        settle();
        ptt.heardAt = performance.now();
      }
      orb.call = call || null;
      if (own === "asked" && (ended || call?.refused)) giveBackMic();
      show();
    },
    micEnded() {
      cancelEcho("The microphone stopped; run the test again.");
      if (own === "asked") ptt.release_mic();
    },
    devicesChanging() {
      nameEnrollMic();
      deviceChanges += 1;
      clearTimeout(namingAgain);
      if (!own) namingAgain = setTimeout(nameEnrollMic, CALL_NAMES_AGAIN_MS);
      cancelEcho("The audio devices changed; run the test again.");
      if (own === "asked" && (told.input || told.output)) tellDevices("call_devices", NO_DEVICES);
    },
    async devicesChanged() {
      const change = deviceChanges;
      ptt.release_mic();
      await Promise.race([ptt.ensure(), new Promise((resolve) => setTimeout(resolve, CALL_MIC_HUNG_MS))]);
      if (!own || change !== deviceChanges) return;
      await nameDevices();
      clearTimeout(namingAgain);
      namingAgain = setTimeout(nameDevicesAgain, CALL_NAMES_AGAIN_MS);
    },
    lost() {
      if (orb.call?.on && own) play("end");
      if (orb.call) orb.call = { ...orb.call, on: false, muted: false };
      $("call-offer").hidden = true;
      endEcho("The connection was lost; run the test again.");
      closeQuestion("The connection was lost; run the test again.");
      giveBackMic();
      show();
    },
  };
}

if (typeof module !== "undefined") module.exports = { callMic, callTones, callView, callSkinState, muteKeyMessage, echoMic };

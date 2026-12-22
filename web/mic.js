const STATE_WORDS = { listening: "listening", transcribing: "transcribing…", thinking: "thinking…", speaking: "speaking" };

function loadingWords(loading, kinds) {
  return Object.entries(loading).filter(([kind]) => kinds.includes(kind)).map(([kind, said]) => `${kind}: ${said}`).join("; ");
}

function speechHint(o) {
  const speech = loadingWords(o.loading, ["stt", "tts"]);
  return o.speechOff ? `speech off: ${o.speechOff}` : speech ? `loading speech engines (${speech})` : "speech engines not loaded";
}

function speechPending(o) {
  return o.voice ? !!o.loading.wake && !o.wake : !!(o.speechOff || loadingWords(o.loading, ["stt", "tts"]));
}

function holdHint(o) {
  const wake = o.loading.wake;
  return `or hold ${o.pttKey} while this window has focus${o.wake ? `, or say “${o.wake.phrase}”` : wake ? `; loading the wake word (${wake})` : ""}`;
}

function outsideTurn(o) {
  return o.state === "idle" && o.session.busy;
}

function micView(o) {
  const busy = o.state !== "idle";
  const working = o.state === "thinking";
  const outside = outsideTurn(o);
  const doing = (working || outside) && o.session.doing;
  const pending = speechPending(o);
  const calling = !!o.call?.on;
  const how = calling ? `${o.pttKey} or this button stops the agent`
    : o.enrolling ? `enrolling ${o.enrolling.index + 1} of ${o.enrolling.total}: hold and read — “${o.enrolling.phrase}”`
    : o.voice ? holdHint(o) : speechHint(o);
  return {
    disabled: !calling && (working ? !o.voice : !busy && !((o.attached || o.enrolling) && o.voice)),
    label: calling ? "stop" : working ? "hold to ask" : busy ? (o.state === "listening" ? "release to send" : "stop") : "hold to talk",
    stopIcon: calling || (busy && !working && o.state !== "listening"),
    active: busy,
    caption: o.stopping ? "stopping…" : (STATE_WORDS[o.state] || (outside ? "working…" : "")),
    stopHidden: !working && !outside && !o.paused,
    hint: working && o.waiting ? `waiting for ${o.waiting} to finish` : doing ? `working: ${o.session.doing}` : outside ? "working…" : how,
    hintShown: !!o.enrolling || (working && !!o.waiting) || !!doing || outside || pending,
    hintLoading: !doing && !outside && pending,
  };
}

function stopSettled(o) {
  return o.state !== "thinking" && !outsideTurn(o);
}

if (typeof module !== "undefined") module.exports = { micView, stopSettled, speechPending };

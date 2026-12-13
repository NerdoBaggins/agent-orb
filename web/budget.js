const ACTIVE_STATES = ["listening", "speaking", "thinking"];
const VSYNC_SLACK_MS = 2;

function pixelRatio(width, height, deviceRatio, { max_dpr, max_megapixels }) {
  const ratio = Math.min(deviceRatio, max_dpr);
  const area = width * height;
  const budget = max_megapixels * 1e6;
  return area * ratio * ratio > budget ? Math.sqrt(budget / area) : ratio;
}

function paintRate({ state, visibility, focused, rendering }, { fps, idle_fps }) {
  if (visibility === "hidden") return 0;
  const busy = ACTIVE_STATES.includes(state) && focused && !rendering;
  return busy ? fps : Math.min(fps, idle_fps);
}

function isPaintDue(now, lastPaint, rate) {
  return rate > 0 && now - lastPaint >= 1000 / rate - VSYNC_SLACK_MS;
}

if (typeof module !== "undefined") module.exports = { VSYNC_SLACK_MS, pixelRatio, paintRate, isPaintDue };

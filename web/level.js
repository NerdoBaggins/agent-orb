const LEVEL_PEAK_DECAY_SECONDS = 3;
const LEVEL_PEAK_FLOOR = 0.15;
const LEVEL_NOISE_FLOOR = 0.03;

function decayedPeak(peak, level, seconds) {
  return Math.max(peak * Math.exp(-seconds / LEVEL_PEAK_DECAY_SECONDS), level);
}

function levelAgainstPeak(level, peak) {
  return Math.max(0, level - LEVEL_NOISE_FLOOR) / Math.max(peak, LEVEL_PEAK_FLOOR);
}

if (typeof module !== "undefined") module.exports = { LEVEL_PEAK_DECAY_SECONDS, LEVEL_PEAK_FLOOR, LEVEL_NOISE_FLOOR, decayedPeak, levelAgainstPeak };

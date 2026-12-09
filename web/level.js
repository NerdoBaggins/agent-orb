const LEVEL_PEAK_DECAY_SECONDS = 3;
const LEVEL_PEAK_FLOOR = 0.15;

function decayedPeak(peak, level, seconds) {
  return Math.max(peak * Math.exp(-seconds / LEVEL_PEAK_DECAY_SECONDS), level);
}

function levelAgainstPeak(level, peak) {
  return level / Math.max(peak, LEVEL_PEAK_FLOOR);
}

if (typeof module !== "undefined") module.exports = { LEVEL_PEAK_DECAY_SECONDS, LEVEL_PEAK_FLOOR, decayedPeak, levelAgainstPeak };

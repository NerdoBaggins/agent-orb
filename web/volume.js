const VOLUME_MAX = 3;
const LIMITER_KNEE = 0.9;
const LIMITER_POINTS = 4097;

function limited(sample) {
  const size = Math.abs(sample);
  if (size <= LIMITER_KNEE) return sample;
  const room = 1 - LIMITER_KNEE;
  return Math.sign(sample) * (LIMITER_KNEE + room * Math.tanh((size - LIMITER_KNEE) / room));
}

function limiterCurve() {
  return Float32Array.from({ length: LIMITER_POINTS }, (_, i) => limited(((2 * i) / (LIMITER_POINTS - 1) - 1) * VOLUME_MAX));
}

if (typeof module !== "undefined") module.exports = { VOLUME_MAX, LIMITER_KNEE, limited, limiterCurve };

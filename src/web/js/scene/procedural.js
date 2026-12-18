// Helpers shared by the procedural backdrop, lawn and water.
import { luminance, mix, smoothstep, uniform, vec3 } from 'three/tsl';

// A redraw after a pause moves the wind on by at most this much: above the Ambient
// motion lease's gap (1/30 s plus up to one display frame), so its frames lose no time.
const WIND_STEP = 1 / 20;

/**
 * Seconds of breeze for the lawn and the water, as a uniform. It advances only
 * on frames already drawn (by one step at most after a pause), so it never
 * schedules frames; shared, it moves both by the same time.
 */
export function createWindClock() {
  const clock = uniform(0);
  let lastFrame = null;
  clock.onFrameUpdate(() => {
    const now = performance.now();
    if (lastFrame !== null) clock.value += Math.min((now - lastFrame) / 1000, WIND_STEP);
    lastFrame = now;
    return clock.value;
  });
  return clock;
}

// While another environment preset is prepared, the shown scenery fades toward a dim grey.
const LOADING_FADE = Object.freeze({ saturation: 0.3, brightness: 0.45 });

/** `rgb` faded by `loading`, a 0/1 uniform, so the fade never changes a shader. */
export function loadingFade(rgb, loading) {
  const faded = mix(vec3(luminance(rgb)), rgb, LOADING_FADE.saturation).mul(LOADING_FADE.brightness);
  return mix(rgb, faded, loading);
}

/** A seeded random source in [0, 1), so generated scenery is the same every run. */
export function mulberry32(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Visibility of a feature with the given repeat, from the pixel footprint. */
export function resolved(footprint, period) {
  return smoothstep(period * 0.15, period * 0.6, footprint).oneMinus();
}

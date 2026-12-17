// Helpers shared by the procedural backdrop, lawn and water.
import { smoothstep } from 'three/tsl';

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

// Percentages are shared by the toolbar, preference restore and live material uniforms.
import { uniform } from 'three/tsl';

export const lightingControls = {
  ambientFill: { initial: 100, max: 200 },
  cameraFill: { initial: 100, max: 200 },
  warmth: { initial: 0, max: 100 },
  shadowTint: { initial: 100, max: 200 },
  diffuseWrap: { initial: 28, max: 100 },
  highlightCompression: { initial: 100, max: 200 },
  studioShading: { initial: 65, max: 100 },
  selfShadow: { initial: 62, max: 100 },
  shadowBrightness: { initial: 100, max: 200 },
  shadowSoftness: { initial: 100, max: 200 },
  lightCoverage: { initial: 100, max: 200 },
  rimStrength: { initial: 100, max: 200 },
};

export const lighting = Object.fromEntries(
  Object.entries(lightingControls).map(([name, { initial }]) => [name, uniform(initial / 100)]),
);

// Broad cloth-like reflections are the safe fallback for unclassified surfaces.
// A body may contain several materials, so only narrow the lobe with evidence.
export function studioRoughness(data) {
  const kind = data.materialKindOverride || (data.materialKindReliable && data.materialKind);
  if (kind === 'hair') return 0.42;
  if (kind === 'face') return 0.62;
  if (kind === 'eye') return 0.3;
  return 0.82;
}

export function setCharacterLighting(name, value) {
  if (!Object.hasOwn(lightingControls, name) || !Number.isFinite(value)) return;
  lighting[name].value = Math.max(0, Math.min(lightingControls[name].max, Math.round(value))) / 100;
}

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

// Viewer look budgets multiply the user's existing controls without changing them.

export const lookLighting = Object.fromEntries(
  ['fill', 'diffuseIBL', 'specularIBL', 'lift'].map((name) => [name, uniform(1)]),
);
export const modernLook = uniform(0);
const lookBudgets = {
  classic: [1, 1, 1, 1],
  inspection: [0.48, 0.42, 0.9, 0.25],
  'anime-studio': [0.48, 0.45, 0.95, 0.45],
  'environment-matched': [0.55, 0.48, 1, 0.5],
};
export const characterLooks = Object.keys(lookBudgets);
export const isNeutralLook = (look) => look === 'inspection' || look === 'anime-studio';

let currentLook = 'classic';
export function getCharacterLook() {
  return currentLook;
}
export function setCharacterLook(value) {
  if (!characterLooks.includes(value)) return false;
  currentLook = value;
  modernLook.value = value === 'classic' ? 0 : 1;
  Object.keys(lookLighting).forEach((name, index) => {
    lookLighting[name].value = lookBudgets[value][index];
  });
  return true;
}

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

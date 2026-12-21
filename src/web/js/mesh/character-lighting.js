// Percentages are shared by the toolbar, preference restore and live material uniforms.
import { uniform } from 'three/tsl';

export const lightingControls = {
  ambientFill: { initial: 100, max: 200 },
  cameraFill: { initial: 100, max: 200 },
  warmth: { initial: 0, max: 100 },
  shadowTint: { initial: 100, max: 200 },
  diffuseWrap: { initial: 28, max: 100 },
  highlightCompression: { initial: 100, max: 200 },
  selfShadow: { initial: 62, max: 100 },
};

export const lighting = Object.fromEntries(
  Object.entries(lightingControls).map(([name, { initial }]) => [name, uniform(initial / 100)]),
);

export function setCharacterLighting(name, value) {
  if (!Object.hasOwn(lightingControls, name) || !Number.isFinite(value)) return;
  lighting[name].value = Math.max(0, Math.min(lightingControls[name].max, Math.round(value))) / 100;
}

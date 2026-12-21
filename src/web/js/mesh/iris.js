import { Vector3 } from 'three/webgpu';
import { diffuseColor, float, mix, uniform, uv, vec3, vec4 } from 'three/tsl';
import { headLightDirection } from './face-frame.js';

const MASK = '_EyeMaskWithMatcap';
const BASE = '_BaseMatcapTex';

export function irisSlots(iris) {
  return [MASK, BASE, ...iris.layers.map((layer) => layer.slot)];
}

export function irisKeys(mesh) {
  const { materialFeatures: proof, materialProfile, materialKind, materialKindOverride } = mesh.userData;
  if (
    materialProfile?.texture_api !== 'gimi' ||
    materialKind !== 'eye' ||
    (materialKindOverride && materialKindOverride !== 'eye') ||
    !proof?.features?.includes('layered_iris') ||
    !proof.iris?.layers?.length
  )
    return null;
  const keys = {};
  for (const slot of irisSlots(proof.iris)) {
    const key = proof.textures?.[slot];
    if (!key?.startsWith(slot === MASK ? 'light_map::' : 'diffuse::')) return null;
    keys[slot] = key;
  }
  return keys;
}

export function bindIris(state, iris, createBinding) {
  // Both discs have the same UV orientation. Use one view direction in
  // posed head space so the two pupils stay aligned at oblique angles.
  const view = uniform(new Vector3()).onObjectUpdate(({ object, camera }) =>
    headLightDirection(object, camera.getWorldDirection(new Vector3()).negate()),
  );
  const offset = view.xy.clamp(-0.8, 0.8);
  const disc = uv();
  const matcap = disc.sub(0.5).div(iris.size).add(0.5).add(offset.mul(0.08));
  state.bindings[MASK] = createBinding(MASK, disc);
  state.bindings[BASE] = createBinding(BASE, matcap.clamp(0.002, 0.998));
  for (const layer of iris.layers) {
    const coord = disc.add(offset.mul(layer.scale).clamp(-0.04, 0.04));
    state.bindings[layer.slot] = createBinding(layer.slot, coord.clamp(0.002, 0.998));
  }
  state.iris = iris;
}

export function irisLighting(state, lit) {
  if (!state.iris) return lit;
  const { bindings, iris } = state;
  const mask = bindings[MASK].textureNode;
  const base = bindings[BASE].textureNode;
  let enabled = bindings.diffuse.enabledNode.and(bindings[MASK].enabledNode).and(bindings[BASE].enabledNode);
  let paint = diffuseColor.rgb;
  for (const layer of iris.layers) {
    const binding = bindings[layer.slot];
    enabled = enabled.and(binding.enabledNode);
    const sample = binding.textureNode;
    const amount = sample.a.mul(layer.intensity).clamp(0, 1);
    paint = layer.additive ? paint.add(sample.rgb.mul(amount)) : mix(paint, sample.rgb, amount);
  }
  // Keep painted glints independent of direct-light visibility. Alpha is
  // disc coverage, while the grayscale mask modulates the matcap reflection.
  const glint = base.rgb.mul(base.a.add(mask.r).clamp(0, 1)).mul(iris.intensity);
  const reflected = paint.add(glint.mul(vec3(1).sub(paint).max(0)));
  // Roll off overlapping highlights together to preserve their painted hue.
  const peak = reflected.r.max(reflected.g).max(reflected.b);
  const color = reflected.div(peak.sub(0.5).max(0).add(1));
  const coverage = enabled.select(mask.a, float(0));
  return vec4(mix(lit.rgb, color, coverage), lit.a);
}

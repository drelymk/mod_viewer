import { TSL } from 'three/webgpu';

// Keep the approximation local to the direct key. The surrounding graph
// retains ambient, shadowing, outlines and the original paint alpha.
export function packedReflection(state, diffuse, direct, lightDirection) {
  const b = state.bindings;
  const effects = state.surface.packed.effects || [state.surface.packed];
  let result = diffuse;
  for (const config of effects) result = applyEffect(state, config, result, direct, lightDirection, b);
  return result;
}

function readyFor(b, config, packed = false) {
  let ready = b.diffuse.enabledNode.and(b.light_map.enabledNode);
  for (const slot of config.slots) ready = ready.and(b[slot].enabledNode);
  if (packed) ready = ready.and(b.material_map.enabledNode);
  return ready;
}

function applyEffect(state, config, diffuse, direct, lightDirection, b) {
  if (config.kind === 'metal') {
    const mask = b.light_map.textureNode.r;
    const sphere = b.packed_metal.textureNode.r.mul(config.brightness).clamp(0, 1);
    const tint = TSL.mix(TSL.vec3(...config.dark), TSL.vec3(...config.light), sphere);
    return readyFor(b, config).and(mask.greaterThan(0.89)).select(diffuse.mul(tint), diffuse);
  }
  if (config.kind === 'shadow') {
    const facing = TSL.normalView.dot(lightDirection).mul(0.5).add(0.5).clamp(0, 1);
    const x = facing.sub(0.5).mul(config.width).add(config.area).clamp(0, 1);
    const ramp = b.packed_shadow.textureNode.sample(TSL.vec2(x, 0.5)).rgb;
    return readyFor(b, config).select(diffuse.mul(ramp), diffuse);
  }
  if (config.kind === 'stockings') {
    const detail = b.packed_stockings.textureNode.r;
    const sheen = detail.sub(0.5).mul(config.strength).add(0.5).clamp(0, 1);
    const facing = TSL.normalView.dot(lightDirection.add(TSL.positionViewDirection).normalize()).clamp(0, 1).pow(24);
    const tint = TSL.mix(TSL.vec3(0.72), TSL.vec3(1.18), sheen.add(facing.mul(0.35)).clamp(0, 1));
    return readyFor(b, config).select(diffuse.mul(tint), diffuse);
  }
  // The five material bands descend from high R to low R. Unsupported
  // bands retain their original lighting even when adjacent bands reflect.
  const mask = b.light_map.textureNode.r;
  const region = TSL.float(4).sub(mask.mul(5).floor()).max(0);
  const coverage = b.material_map.textureNode.b;
  let result = diffuse;
  for (const layer of config.layers) {
    const map = b[layer.slot].textureNode;
    const color = map.rgb
      .mul(TSL.vec3(...layer.tint))
      .mul(layer.color)
      .clamp(0, 4);
    const weight = coverage.mul(map.a).mul(layer.alpha).clamp(0, 1);
    const lit = color.mul(direct).mul(1 / Math.PI);
    let response = lit;
    if (layer.mode === 1) response = diffuse.add(lit);
    if (layer.mode === 2) {
      const base = b.diffuse.textureNode.rgb;
      const blend = color.clamp(0, 1);
      const low = base.mul(blend).mul(2);
      const high = base.oneMinus().mul(blend.oneMinus()).mul(2).oneMinus();
      response = TSL.mix(low, high, TSL.step(TSL.vec3(0.5), base))
        .mul(direct)
        .mul(1 / Math.PI);
    }
    result = region.equal(layer.region).select(TSL.mix(diffuse, response, weight), result);
  }
  return readyFor(b, config, true).select(result, diffuse);
}

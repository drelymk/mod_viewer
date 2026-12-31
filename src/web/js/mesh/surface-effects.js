import { TSL } from 'three/webgpu';

// Auxiliary maps use the same stable bindings as portrait materials.
// Matcaps are sampled in view space.
export function bindSurface(state, settings, bind) {
  state.surface = settings;
  for (const config of [settings.hair, settings.relief]) {
    if (!config) continue;
    for (const slot of config.slots) state.bindings[slot] = bind(slot, TSL.uv(config.uv));
  }
  if (settings.relief) {
    const displaced = TSL.Fn(() => {
      const coord = TSL.uv().toVar();
      TSL.If(activeMaps(state.bindings, settings.relief), () => {
        coord.assign(reliefUv(state.bindings, settings.relief));
      });
      return coord;
    })();
    // Keep the paint and its packed material maps on the same surface.
    for (const role of ['diffuse', 'normal_map', 'normal_data', 'light_map', 'material_map']) {
      state.bindings[role].textureNode.uvNode = displaced;
    }
  }
  if (settings.matcap && !state.bindings.matcap) {
    state.bindings.matcap = bind('matcap', TSL.normalView.xy.mul(0.49).add(0.5));
  }
}

export function surfaceSpecular(state, reflectedLight, before) {
  const cap = state.bindings.matcap;
  if (!state.surface?.matcap || !cap || !before) return;
  const active = cap.enabledNode.and(state.bindings.diffuse.enabledNode);
  let strength = TSL.float(state.surface.matcapStrength);
  if (state.surface.matcapMetalStrength != null && state.profile?.metal_route) {
    strength = TSL.mix(strength, TSL.float(state.surface.matcapMetalStrength), state.metalRouteNode);
  }
  // Keep the view-space response within the light's specular contribution.
  const specular = reflectedLight.directSpecular.sub(before);
  reflectedLight.directSpecular.addAssign(active.select(specular.mul(cap.textureNode.rgb).mul(strength), TSL.vec3(0)));
}

function activeMaps(bindings, config) {
  return config.slots.reduce((enabled, slot) => enabled.and(bindings[slot].enabledNode), bindings.diffuse.enabledNode);
}

function sample(binding, coord) {
  return binding.textureNode.sample(coord).setUpdateMatrix(true);
}

// A profile supplies the ramp layout and blend operations. Only the key light
// contributes, keeping the highlight attached to the strand direction field.
export function hairResponse(state, diffuse, direction, light) {
  const b = state.bindings;
  const config = state.surface.hair;
  const result = diffuse.toVar();
  TSL.If(activeMaps(b, config), () => {
    result.assign(layeredResponse(b, config, diffuse, direction, light));
  });
  return result;
}

function layeredResponse(b, config, diffuse, direction, light) {
  const c = config.controls;
  const field = b.hair_uv.textureNode[config.direction].mul(2).sub(1);
  const half = direction.add(TSL.positionViewDirection);
  const h = half.div(half.length().max(0.0001));
  const facing = TSL.normalView.dot(h).mul(0.5).add(0.5);
  let offset = field.dot(h.xy).mul(c.hair_width);
  if (b.hair_noise) {
    offset = offset.add(b.hair_noise.textureNode[config.noise].sub(0.5).mul(config.noise_gain * c.hair_noise));
  }
  const u = facing
    .add(offset)
    .sub(c.hair_center)
    .div(Math.max(0.001, c.hair_width * 2))
    .add(0.5)
    .clamp(0, 1);
  const mask = b.diffuse.textureNode[config.mask].mul(config.mask_gain).clamp(0, 1);
  let response = diffuse;
  config.rows.forEach((row, i) => {
    const ramp = sample(b.hair_ramp, TSL.vec2(u, row)).rgb;
    const contribution = ramp.mul(light);
    if (config.blend[i] === 'multiply') response = response.mul(ramp);
    else if (config.blend[i] === 'screen') response = response.add(response.clamp(0, 1).oneMinus().mul(contribution));
    else response = response.add(contribution);
  });
  const strength = mask.mul(c.hair_gain * config.strength).clamp(0, 1);
  return TSL.mix(diffuse, response, strength);
}

// Derive the view ray in the UV frame from the deformed position. Avoid
// depending on a normal map that itself needs the displaced coordinates.
function reliefUv(b, config) {
  const c = config.controls;
  const uv = TSL.uv(config.uv);
  const dx = TSL.dFdx(uv);
  const dy = TSL.dFdy(uv);
  const px = TSL.dFdx(TSL.positionView);
  const py = TSL.dFdy(TSL.positionView);
  const sign = dx.x.mul(dy.y).sub(dx.y.mul(dy.x)).sign();
  const axis = (v) => v.div(v.length().max(1e-8)).mul(sign);
  const tangent = axis(px.mul(dy.y).sub(py.mul(dx.y)));
  const bitangent = axis(py.mul(dx.x).sub(px.mul(dy.x)));
  const view = TSL.positionViewDirection;
  const ray = TSL.vec2(view.dot(tangent), view.dot(bitangent));
  const facing = TSL.normalViewGeometry.dot(view).abs().clamp(0, 1);
  const depth = TSL.mix(TSL.float(c.relief_max), TSL.float(c.relief_min), facing);
  const coverage = config.mask ? b.coverage.textureNode[config.mask].mul(c.coverage_gain).clamp(0, 1) : TSL.float(1);
  const flow = sample(b.flow_map, uv.mul(c.flow_scale).fract())[config.direction].mul(2).sub(1);
  const bend = flow
    .mul(TSL.vec2(...config.flow_sign))
    .mul(c.relief_flow)
    .mul(ray.length());
  const scale = depth
    .mul(config.depth_scale * c.relief_height)
    .mul(coverage)
    .mul(facing)
    .min(0.025);
  const step = ray.add(bend).mul(scale).div(config.steps);
  let offset = TSL.vec2(0);
  for (let i = 0; i < config.steps; i++) {
    const coord = uv.sub(offset).mul(c.relief_scale).fract();
    const height = sample(b.height_map, coord)[config.height];
    const fraction = height.mul(config.steps).sub(i).clamp(0, 1);
    offset = offset.add(step.mul(fraction));
  }
  return TSL.uv().sub(offset.clamp(-0.025, 0.025));
}

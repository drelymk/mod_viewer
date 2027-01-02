import { TSL } from 'three/webgpu';

// Auxiliary maps use the same stable bindings as portrait materials.
// Matcaps are sampled in view space.
export function bindSurface(state, settings, bind) {
  state.surface = settings;
  for (const config of [settings.hair, settings.masked_band, settings.relief, settings.highlights]) {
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
  if (settings.packed) {
    const effects = settings.packed.effects || [settings.packed];
    for (const effect of effects) {
      const scale = effect.scale ?? 1;
      const coord =
        effect.kind === 'stockings'
          ? TSL.uv(0).mul(scale).fract()
          : TSL.normalView.xy.mul(TSL.vec2(scale, 1)).mul(0.5).add(0.5).fract();
      for (const slot of effect.slots) state.bindings[slot] = bind(slot, coord);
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
export function hairResponse(state, diffuse, direction) {
  const b = state.bindings;
  const config = state.surface.hair;
  const result = diffuse.toVar();
  TSL.If(activeMaps(b, config), () => {
    result.assign(layeredResponse(b, config, diffuse, direction));
  });
  return result;
}

function layeredResponse(b, config, diffuse, direction) {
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
    // Scale both brightening layers by the original lit paint. A mid-gray
    // ramp sampled across a whole strand would otherwise add white light.
    const contribution = ramp.mul(diffuse);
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

// Bounded key-light previews. The compiled permutation establishes the inputs,
// while view-space reflections and the strand lobe approximate the response.
export function highlightResponse(state, direction, light) {
  const b = state.bindings;
  const config = state.surface.highlights;
  const c = config.controls;
  const n = TSL.normalView;
  const facing = n.dot(direction).mul(0.5).add(0.5).clamp(0, 1);
  let contribution;
  if (config.kind === 'regions') {
    contribution = regionReflection(b, config, facing);
  } else if (config.kind === 'luster') {
    contribution = luster(b, direction, c);
  } else if (config.kind === 'coat') {
    const mask = b.coat.textureNode;
    const xy = mask.rg.mul(2).sub(1).mul(c.normal);
    const perturbed = n.add(TSL.vec3(xy, 0)).normalize();
    const coord = perturbed.xy.mul(0.49).add(0.5);
    const gain = TSL.mix(TSL.float(c.shade), TSL.float(c.lit), facing).mul(c.scale * c.thickness);
    contribution = sample(b.reflection, coord).rgb.mul(mask.a).mul(gain).mul(0.25);
  } else if (config.kind === 'strand' || config.kind === 'hair_highlight') {
    const half = direction.add(TSL.positionViewDirection).normalize();
    const tangent = strandDirection();
    const alignment = tangent.dot(half);
    if (config.kind === 'strand') {
      const width = Math.max(0.25, c.stretch ?? 1);
      const lobe = strandLobe(alignment.add(c.offset), 48 / width);
      contribution = TSL.vec3(
        b.strand.textureNode[config.mask_channel || 'r']
          .mul(lobe)
          .mul(facing)
          .mul(c.power * 0.5),
      );
    } else {
      // Approximate the authored Kajiya lobes in the same strand frame as NTE.
      // The mask's red channel is a preview assumption until the shader is traced.
      let lobes = TSL.vec3(0);
      for (const lobe of config.lobes) {
        const exponent = Math.max(1, (2 / (lobe.roughness * lobe.roughness) - 2) / Math.max(0.1, lobe.width));
        // Use the authored tint when available. Older exports without color
        // controls follow the paint so a neutral lobe cannot wash out dark hair.
        const tint = lobe.color ? TSL.vec3(...lobe.color) : TSL.diffuseColor.rgb;
        lobes = lobes.add(tint.mul(strandLobe(alignment.add(lobe.shift), Math.min(256, exponent))));
      }
      contribution = lobes.mul(b.specular_mask.textureNode.r).mul(facing).mul(0.5);
    }
  } else {
    contribution = reflectionLayer(b.single, c, facing, 0.25);
  }
  return activeMaps(b, config).select(contribution.clamp(-0.25, 1).mul(light), TSL.vec3(0));
}

function strandLobe(alignment, exponent) {
  return alignment.mul(alignment).oneMinus().clamp(0, 1).pow(exponent);
}

function strandDirection() {
  const rest = TSL.attribute('strandRestNormal', 'vec3').normalize();
  const axis = TSL.attribute('strandAxis', 'vec3');
  const posed = TSL.normalGeometry.normalize();
  const sum = rest.add(posed);
  const denominator = TSL.float(1).add(rest.dot(posed));
  // Rotate the rest strand frame with the current vertex normal. Interpolate
  // the result so adjacent triangles share the same direction at their edges.
  const rotated = axis.sub(sum.mul(axis.dot(posed).div(denominator.max(1e-4))));
  const projected = axis.sub(posed.mul(axis.dot(posed)));
  const local = denominator.greaterThan(1e-4).select(rotated, projected);
  return TSL.transformNormalToView(local).toVarying('v_strandAxisView').normalize();
}

// Accept small block-compression errors, leaving boundary pixels unclassified.
function regionMask(b, code) {
  return b.region.textureNode.r.mul(255).sub(code).abs().lessThanEqual(4);
}

export function regionDiffuse(state, diffuse, direction) {
  const b = state.bindings;
  const config = state.surface.highlights;
  const u = TSL.normalView
    .dot(direction)
    .mul(0.5)
    .add(0.5)
    .clamp(0.5 / 128, 127.5 / 128);
  let tint = TSL.vec3(1);
  for (const layer of config.layers) {
    const uv = TSL.vec2(u, 1 - (layer.row + 0.5) / 128);
    const curve = sample(b.atlas, uv).level(0).rgb.mul(4);
    tint = regionMask(b, layer.code).select(curve, tint);
  }
  return activeMaps(b, config).select(diffuse.mul(tint), diffuse);
}

// Atlas rows are verified during extraction. The encoded atlas stores linear RGB / 4.
export function strandDiffuse(state, diffuse, direction) {
  const config = state.surface.highlights;
  if (config.row == null) return diffuse;
  const b = state.bindings;
  const u = TSL.normalView
    .dot(direction)
    .mul(0.5)
    .add(0.5)
    .clamp(0.5 / 128, 127.5 / 128);
  const uv = TSL.vec2(u, 1 - (config.row + 0.5) / 128);
  const tint = sample(b.atlas, uv).level(0).rgb.mul(4);
  return activeMaps(b, config).select(diffuse.mul(tint), diffuse);
}

function reflectionLayer(binding, controls, facing, scale) {
  const cap = sample(binding, TSL.normalView.xy.mul(0.49).add(0.5)).rgb;
  const weight = TSL.mix(TSL.float(controls.low), TSL.float(controls.high), cap.clamp(0, 1));
  return cap
    .mul(weight)
    .mul(controls.gain * scale)
    .mul(facing);
}

function regionReflection(b, config, facing) {
  let result = TSL.vec3(0);
  for (const layer of config.layers) {
    if (!layer.slot) continue;
    const reflection = reflectionLayer(b[layer.slot], layer, facing, 0.18);
    result = regionMask(b, layer.code).select(reflection, result);
  }
  return result;
}

function directionalHighlight(b, half, c) {
  const axis = strandDirection();
  const normal = TSL.normalView;
  const lobe = (angle, roughness, offset) => {
    const tangent = axis.mul(Math.cos(angle * Math.PI)).add(normal.cross(axis).mul(Math.sin(angle * Math.PI)));
    const distance = tangent.dot(half).add(offset);
    return distance
      .mul(distance)
      .oneMinus()
      .clamp(0, 1)
      .pow(8 / Math.max(0.04, roughness * roughness));
  };
  let shine = lobe(c.direction, c.roughness, 0);
  if (c.power_two != null) shine = shine.add(lobe(c.direction_two, c.roughness_two, c.offset_two).mul(c.power_two));
  const tint = TSL.mix(TSL.vec3(1), b.diffuse.textureNode.rgb, Math.max(0, Math.min(1, c.blend)));
  return tint.mul(shine).mul(b.anisotropy.textureNode.r).mul(0.22);
}

function glitterStar(uv, cell, noise) {
  const jitter = TSL.vec2(noise, cell.dot(TSL.vec2(39.346, 11.135)).sin().mul(24634.6345).fract())
    .sub(0.5)
    .mul(0.8);
  const p = uv.fract().sub(0.5).sub(jitter);
  const footprint = TSL.dFdx(uv).abs().add(TSL.dFdy(uv).abs()).mul(0.4);
  const gaussian = (x, y) => {
    const sigma = footprint
      .mul(footprint)
      .add(TSL.vec2(x * x, y * y))
      .sqrt();
    const q = p.div(sigma);
    return q
      .dot(q)
      .mul(-1)
      .exp()
      .mul(TSL.float(x * y).div(sigma.x.mul(sigma.y)));
  };
  return gaussian(0.045, 0.045)
    .add(gaussian(0.22, 0.012))
    .add(gaussian(0.012, 0.22))
    .clamp(0, 1)
    .mul(noise.mul(noise).mul(1.3).add(0.3));
}

function luster(b, direction, c) {
  const view = TSL.positionViewDirection;
  const half = direction.add(view).normalize();
  const n = TSL.normalView;
  const facing = n.dot(half).clamp(0, 1);
  let result = b.anisotropy ? directionalHighlight(b, half, c) : TSL.vec3(0);
  if (b.crystal) {
    const shift = n.xy.sub(view.xy).mul(c.distortion * 0.06);
    const color = sample(b.sparkle, TSL.uv().add(shift).fract()).rgb;
    const shine = facing.pow(8).mul(0.75).add(0.25);
    result = result.add(color.mul(shine).mul(b.crystal.textureNode.r).mul(c.scatter));
  }
  if (b.glitter || b.glitter_map) {
    const scale = Math.max(0.125, c.scale_one);
    const tiling = c.glitter_tiling || [4 / scale, 4 / scale, 0, 0];
    const patternUv = TSL.uv().mul(TSL.vec2(tiling[0], tiling[1])).add(TSL.vec2(tiling[2], tiling[3]));
    const cell = b.glitter_map
      ? patternUv.floor()
      : TSL.uv()
          .mul(64 / scale)
          .floor();
    const noise = cell.dot(TSL.vec2(12.9898, 78.233)).add(c.seed).sin().mul(43758.5453).fract();
    const phase = noise.add(n.dot(view).mul(c.camera_speed)).fract().sub(0.5).abs();
    const mask = b.glitter ? b.glitter.textureNode.r : TSL.float(1);
    // The authored pattern already contains sparse bright flakes. Keep them
    // visible while the view changes, and use procedural flakes for mask-only inputs.
    const sparkle = b.glitter_map
      ? phase.mul(2).oneMinus().mul(0.5).add(0.5)
      : TSL.smoothstep(0.005, 0.05, phase).oneMinus();
    // The extracted pattern contains the authored top mip. Sample it directly.
    const pattern = c.glitter_star
      ? sample(b.glitter_map, TSL.vec2(0.5))
          .level(0)
          .rgb.mul(glitterStar(patternUv, cell, noise))
      : b.glitter_map
        ? sample(b.glitter_map, patternUv).level(0).rgb
        : TSL.vec3(1);
    const gold = c.glitter_color ? TSL.vec3(...c.glitter_color.slice(0, 3)) : TSL.vec3(1);
    const hue = Math.max(0, Math.min(1, c.glitter_hue ?? 0));
    const tint = TSL.mix(gold, TSL.vec3(1, 0.25, 0.4), noise.mul(hue));
    const highlight = Math.max(0, Math.min(4, (c.glitter_highlight ?? 8) / 8));
    result = result.add(
      pattern
        .mul(tint)
        .mul(mask)
        .mul(sparkle)
        .mul(facing)
        .mul(c.glitter_gain * highlight * (b.glitter_map ? 0.75 : 0.3)),
    );
  }
  return result.mul(n.dot(direction).mul(0.5).add(0.5).clamp(0, 1));
}

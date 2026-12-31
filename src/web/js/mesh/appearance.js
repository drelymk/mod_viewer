import {
  attribute,
  dFdx,
  dFdy,
  float,
  fwidth,
  mix,
  normalView,
  positionView,
  positionViewDirection,
  smoothstep,
  uniform,
  uv,
  vec2,
  vec3,
} from 'three/tsl';

export function bindAppearance(state, settings, bind) {
  state.appearanceEnabled = uniform(false);
  state.appearanceActive = state.appearanceEnabled.and(state.bindings.diffuse.enabledNode);
  if (settings.shadow_response?.slots.length) state.bindings.body_mask = bind('body_mask', uv());
  const regions = settings.material_regions;
  if (regions) {
    const mask = (state.bindings.type_mask = bind('type_mask', uv()));
    const id = mask.textureNode[regions.channel];
    state.skinRegion = mask.enabledNode.and(id.greaterThan(regions.skin_min));
    state.fabricRegion = mask.enabledNode
      .and(id.greaterThan(regions.fabric_min))
      .and(id.lessThanEqual(regions.skin_min));
  }
  const decal = settings.surface_decal;
  if (decal) {
    const coord = uv(decal.uv)
      .sub(0.5)
      .mul(vec2(decal.sx, decal.sy))
      .add(vec2(0.5 - decal.x, 0.5 + decal.y));
    state.decalInside = coord.x.sub(0.5).abs().max(coord.y.sub(0.5).abs()).lessThan(0.5);
    state.bindings.decal = bind('decal', coord.clamp(0.001, 0.999));
  }
}

function saturateColor(rgb, amount) {
  const gray = vec3(rgb.dot(vec3(0.2126, 0.7152, 0.0722)));
  return mix(gray, rgb, amount).clamp(0, 1);
}

function gradient(base, config, value, skin) {
  const coordinate = config.invert ? value.oneMinus() : value;
  const weight = coordinate.mul(config.scale).add(config.process).clamp(0, 1).oneMinus();
  const intensity =
    skin && config.skin != null ? skin.select(float(config.skin), float(config.intensity)) : float(config.intensity);
  const tint = vec3(...config.tint).mul(intensity);
  const target = config.blend === 'replace' ? tint : base.mul(tint);
  return mix(base, saturateColor(target, config.saturation), weight.mul(config.strength));
}

export function authoredColor(state, base) {
  const { uv_gradient: map, vertex_gradient: vertex, surface_decal: decal } = state.surface || {};
  if (!map && !vertex && !decal) return base;
  let result = base;
  if (map) result = gradient(result, map, uv(map.uv)[map.channel], state.skinRegion);
  if (vertex) result = gradient(result, vertex, attribute('authoredColor', 'vec4')[vertex.channel]);
  if (decal) {
    const mask = state.bindings.decal;
    const amount = smoothstep(
      decal.threshold - decal.softness,
      decal.threshold + decal.softness,
      mask.textureNode[decal.channel],
    );
    result = mask.enabledNode.and(state.decalInside).select(mix(result, vec3(...decal.tint), amount), result);
  }
  return state.appearanceActive.select(result, base);
}

export function shadowResponse(state, direction, factor, shade, band) {
  const config = state.surface.shadow_response;
  const mask = config.alpha ? state.bindings.diffuse : state.bindings.body_mask;
  const visibility = config.alpha ? mask.textureNode.a : mask.textureNode[config.channel];
  const width = Math.min(1, config.width + config.padding) / 2;
  const coverage = band(normalView.dot(direction).add(config.offset), float(config.threshold + width), float(width));
  const response = mix(shade, vec3(1), coverage.mul(visibility));
  return state.appearanceActive.and(mask.enabledNode).select(mix(factor, response, config.strength), factor);
}

export function shadowPalette(state, direct, factor, strength) {
  const config = state.surface.shadow_palette;
  const palette =
    config.skin && state.skinRegion
      ? state.skinRegion.select(vec3(...config.skin), vec3(...config.tint))
      : vec3(...config.tint);
  const tint = saturateColor(palette, config.saturation);
  const shade = factor
    .dot(vec3(1 / 3))
    .clamp(0, 1)
    .oneMinus();
  return state.appearanceActive.select(
    direct.mul(mix(vec3(1), tint, shade.mul(config.strength).mul(strength).clamp(0, 1))),
    direct,
  );
}

// Project a half-vector into the deformed UV frame. Squared projections
// are invariant to mirrored handedness. Collapse singular frames to zero.
export function fabric(state, direction) {
  const config = state.surface.directional_specular;
  const dx = dFdx(uv(config.uv));
  const dy = dFdy(uv(config.uv));
  const determinant = dx.x.mul(dy.y).sub(dx.y.mul(dy.x)).abs();
  const axis = dFdx(positionView).mul(dy.y).sub(dFdy(positionView).mul(dx.y));
  const projected = axis.sub(normalView.mul(axis.dot(normalView)));
  const length = projected.length();
  const tangent = projected.div(length.max(1e-10));
  const sum = direction.add(positionViewDirection);
  const half = sum.div(sum.length().max(1e-5));
  const u = half.dot(tangent);
  const v = half.dot(normalView.cross(tangent));
  // Filter with first derivatives only. Differentiating the derived
  // tangent again would introduce undefined higher-order derivatives.
  const footprint = fwidth(normalView).length().add(fwidth(positionViewDirection).length());
  const variance = footprint.mul(footprint);
  const distance = u.mul(u).mul(config.u).add(v.mul(v).mul(config.v));
  const lobe = distance.mul(-16).exp().div(variance.mul(32).add(1));
  const valid = determinant.greaterThan(1e-12).and(length.greaterThan(1e-10)).and(state.appearanceActive);
  const facing = normalView.dot(direction).clamp(0, 1);
  const fresnel = normalView.dot(positionViewDirection).abs().clamp(0, 1).oneMinus().pow(5);
  const enabled = config.masked ? valid.and(state.fabricRegion) : valid;
  return enabled.select(lobe.mul(facing).mul(fresnel.add(1)).mul(config.strength), float(0));
}

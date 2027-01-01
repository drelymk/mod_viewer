import { AdditiveBlending, MultiplyBlending, NormalBlending, TSL } from 'three/webgpu';

const { float, mix, normalView, smoothstep, uv, vec2, vec3, vec4 } = TSL;

export function bindPortrait(state, settings, bind) {
  state.portrait = settings;
  state.portraitEnabled = TSL.uniform(false);
  const bindings = state.bindings;
  if (settings.layer === 'iris') {
    const angle = settings.eyeRotation || 0;
    let glintUv = uv();
    if (settings.eyePosition || angle) {
      const delta = glintUv.sub(vec2(...(settings.eyePosition || [0.5, 0.5])));
      const c = Math.cos(angle);
      const s = Math.sin(angle);
      glintUv = vec2(delta.x.mul(c).sub(delta.y.mul(s)), delta.x.mul(s).add(delta.y.mul(c))).add(0.5);
    }
    if (settings.eyePosition || angle || settings.glintChannel) glintUv = glintUv.clamp(0, 1);
    bindings.glint = bind('glint', glintUv);
    if (settings.eyeMask) bindings.eye_mask = bind('eye_mask', uv());
  }
  if (settings.layer === 'face') {
    for (const slot of ['specular', 'transition', 'occlusion']) bindings[slot] = bind(slot, uv());
    if (!settings.blush) bindings.expression = bind('expression', uv());
  }
  if (settings.layer === 'cornea') bindings.matcap = bind('matcap', normalView.xy.mul(0.49).add(0.5));
  if (settings.layer === 'cornea' || settings.layer === 'pupil') bindings.glow = bind('glow', uv());
}

export function updatePortrait(material, state, maps) {
  if (!Object.hasOwn(maps, 'portraitEnabled')) return false;
  const changed = state.portraitEnabled.value !== maps.portraitEnabled;
  state.portraitEnabled.value = maps.portraitEnabled;
  const layer = maps.portraitEnabled && state.portrait.layer;
  const blend = layer === 'ring' ? AdditiveBlending : layer === 'lash' ? MultiplyBlending : NormalBlending;
  if (material.blending === blend) return changed;
  material.blending = blend;
  return true;
}

// The model coefficients and material values are supplied by the game profile
// and the proven native material section respectively.
export function portraitBaseColor(state, base) {
  if (state.portrait?.layer !== 'face') return base;
  const faceColor = state.portrait.faceColor;
  const sdf = state.bindings.face_sdf;
  if (faceColor && sdf) {
    const [near, far] = state.portrait.faceColorFade;
    const fade = float(far)
      .add(TSL.positionView.z)
      .div(far - near)
      .clamp(0, 1);
    const amount = state.portraitEnabled
      .and(state.bindings.diffuse.enabledNode)
      .and(sdf.enabledNode)
      .select(sdf.textureNode[state.portrait.faceColorChannel].oneMinus().mul(fade), float(0));
    return base.mul(mix(vec3(1), vec3(...faceColor), amount));
  }
  const blush = state.portrait.blush;
  if (blush?.model !== 'mirrored_uv') return base;
  const coord = uv().sub(vec2(...blush.center));
  const delta = vec2(coord.x.abs().sub(blush.offset_x), coord.y.sub(blush.offset_y * blush.offset_y_scale));
  const distance = delta.dot(delta);
  const mask = smoothstep(
    (blush.width - blush.smooth) * blush.radius_scale,
    (blush.width + blush.smooth) * blush.radius_scale,
    distance,
  ).oneMinus();
  const amount = state.portraitEnabled.and(state.bindings.diffuse.enabledNode).select(mask, float(0));
  return base.mul(mix(vec3(1), vec3(...blush.color), amount));
}

// Authored masks with a bounded preview response. The game shader's exact transfer curve is unknown.
export function portraitShade(state, authored, band, key, specular, active, falloff) {
  const { bindings, portrait } = state;
  const red = (slot) => bindings[slot].enabledNode.select(bindings[slot].textureNode.r, float(0));
  const lip = red('transition');
  const strength = mix(float(portrait.lipShade ?? 0), float(portrait.lip ?? 0), band);
  const shine = red('specular').mul(band.mul(portrait.highlight ?? 0.5).add(lip.mul(strength)));
  specular.addAssign(key.mul(active.select(shine.mul(0.24).mul(falloff), float(0))));
  if (portrait.blush) return authored;
  const tint = vec3(1, 1, 1).sub(vec3(0, 0.16, 0.1).mul(red('expression')));
  return authored.mul(tint);
}

export function portraitOutput(state, lit) {
  const { portrait, bindings } = state;
  if (!portrait || portrait.layer === 'face') return lit;
  const base = bindings.diffuse.textureNode;
  const active = bindings.diffuse.enabledNode.and(state.portraitEnabled);
  if (portrait.layer === 'iris') {
    const mask = bindings.glint;
    const facing = smoothstep(-0.5, 0.8, state.faceLight.z);
    const channel = mask.textureNode[portrait.glintChannel || 'r'];
    let shine = channel.mul(portrait.glintPower ?? 0.35).mul(facing.mul(0.7).add(0.3));
    if (portrait.eyeScale != null) shine = shine.mul(portrait.eyeScale);
    const eyeMask = bindings.eye_mask;
    if (eyeMask) {
      const width = portrait.eyeWidth || [1, 1];
      const secondaryUv = uv().sub(0.5).div(vec2(width[0], width[1])).add(0.5).clamp(0, 1);
      const sampled = eyeMask.textureNode.sample(secondaryUv);
      const secondary = sampled[portrait.eyeMaskChannel].mul(
        eyeMask.textureNode[portrait.eyeMaskCutoutChannel].oneMinus(),
      );
      shine = shine.add(eyeMask.enabledNode.select(secondary.mul(portrait.glintPower ?? 0.35), float(0)));
    }
    return active.and(mask.enabledNode).select(vec4(lit.rgb.add(shine), lit.a), lit);
  }
  if (portrait.layer === 'lash') {
    // Multiply blends use white for uncovered pixels.
    return active.select(vec4(mix(vec3(1), base.rgb, lit.a), 1), lit);
  }
  if (portrait.layer === 'ring') return active.select(vec4(base.rgb, lit.a), lit);
  const glow = bindings.glow.enabledNode.select(bindings.glow.textureNode.rgb.mul(portrait.glowGain ?? 1), vec3(0));
  if (portrait.layer === 'pupil') return active.select(vec4(lit.rgb.add(glow), lit.a), lit);
  const reflection = bindings.matcap.textureNode;
  const facing = smoothstep(-0.4, 0.7, state.faceLight.z);
  const intensity = mix(float(portrait.reflectionShade ?? 1), float(portrait.reflection ?? 1), facing);
  const color = reflection.rgb.mul(intensity).add(glow);
  return active.and(bindings.matcap.enabledNode).select(vec4(color, lit.a.mul(reflection.a)), lit);
}

import { TSL } from 'three/webgpu';

// Auxiliary maps use the same stable bindings as portrait materials.
// Matcaps are sampled in view space.
export function bindSurface(state, settings, bind) {
  state.surface = settings;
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

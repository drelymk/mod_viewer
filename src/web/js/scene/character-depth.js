// One opaque model pass shared by edge and projected coverage consumers.
// Never bind the beauty depth attachment or render the environment recursively.
import * as THREE from 'three/webgpu';
import {
  cameraProjectionMatrix,
  Fn,
  If,
  float,
  mix,
  normalView,
  positionView,
  screenUV,
  smoothstep,
  texture,
  uniform,
  vec2,
  vec3,
  vec4,
} from 'three/tsl';
import { lighting } from '../mesh/character-lighting.js';

const empty = new THREE.DataTexture(new Uint16Array(4), 1, 1, THREE.RGBAFormat, THREE.HalfFloatType);
empty.needsUpdate = true;
const field = texture(empty);
const pixel = uniform(new THREE.Vector2());
let sourceCamera = null;
const available = uniform(false).onObjectUpdate(({ camera, object }) => camera === sourceCamera && eligible(object));
const projectionActive = uniform(false);
const depth = positionView.z.negate();
// One CSS pixel expressed in view units at the shaded point, for either projection.
const units = pixel.y
  .mul(2)
  .mul(cameraProjectionMatrix.mul(vec4(positionView, 1)).w.abs())
  .div(cameraProjectionMatrix[1][1].abs().max(1e-6))
  .max(1e-6);

function sample(offset) {
  return field.sample(screenUV.add(offset.mul(pixel)).clamp(0, 1)).level(0);
}

export function depthRim(state, tint, weight) {
  const config = state.surface?.depth_rim;
  if (!config) return vec3(0);
  const offset = normalView.xy.mul(vec2(1, -1)).mul(config.width);
  const near = sample(offset).r;
  const gap = near
    .equal(0)
    .select(float(1), smoothstep(config.threshold, config.threshold * 2, near.sub(depth).div(units)));
  let active = available.and(state.appearanceActive).and(state.rimEnabledNode);
  if (config.require_band) active = active.and(state.bindings.band_mask.enabledNode);
  const light = tint
    .mul(vec3(...config.tint))
    .mul(weight)
    .mul(config.strength);
  return Fn(() => {
    const edge = float(0).toVar();
    If(active, () => edge.assign(gap));
    return light.mul(edge);
  })();
}

export function projectedShadow(state, direction, blocked, direct) {
  const config = state.surface?.projected_hair_shadow;
  if (config?.role !== 'receiver') return direct;
  const offset = direction.xy.mul(vec2(1, -1)).mul(config.offset);
  const coverage = (delta) => {
    const tap = sample(offset.add(delta));
    return tap.g.mul(smoothstep(0, 1, depth.sub(tap.r).div(units)));
  };
  const blur = vec2(config.softness, 0);
  const mask = coverage(vec2(0)).mul(2).add(coverage(blur)).add(coverage(blur.negate())).mul(0.25);
  const amount = mask
    .mul(smoothstep(0, 0.5, direction.z))
    .mul(blocked.oneMinus())
    .mul(config.strength)
    .mul(lighting.selfShadow);
  const shadow = mix(vec3(1), vec3(...config.tint), amount);
  return Fn(() => {
    const result = direct.toVar();
    If(available.and(projectionActive).and(state.appearanceActive), () => result.mulAssign(shadow));
    return result;
  })();
}

function eligible(mesh) {
  const state = mesh.material?.userData?.gameMaterial;
  return (
    state &&
    !mesh.material.transparent &&
    !mesh.material.wireframe &&
    mesh.material.visible &&
    state.blend?.cutoff == null &&
    !state.blend?.seeThrough &&
    !state.blend?.effectsMask &&
    !state.debugModeNode.value &&
    !mesh.userData.blendLayer &&
    !mesh.userData.viewerOutline?.userData.selectionSelected
  );
}

export function createCharacterDepth(renderer, scene, camera) {
  const proxies = new Map();
  const pass = new THREE.Scene();
  const size = new THREE.Vector2();
  let target, material;
  const caster = uniform(0).onObjectUpdate(({ object }) => object.userData.caster);
  function release() {
    for (const proxy of proxies.values()) proxy.dispatchEvent({ type: 'dispose' });
    proxies.clear();
    pass.clear();
    finish();
    target?.dispose();
    material?.dispose();
    target = material = null;
  }

  function prepare(suppressed) {
    let edges = false,
      casts = false,
      receives = false;
    const visible = new Set();
    if (!suppressed && renderer.backend?.isWebGPUBackend && !renderer.backend.compatibilityMode) {
      scene.traverseVisible((mesh) => {
        if (!mesh.isMesh || !eligible(mesh) || !mesh.layers.test(camera.layers)) return;
        const state = mesh.material.userData.gameMaterial;
        visible.add(mesh);
        if (!state.appearanceEnabled?.value || !state.bindings.diffuse.enabledNode.value) return;
        const role = state.surface.projected_hair_shadow?.role;
        casts ||= role === 'caster' && state.bindings.band_mask?.enabledNode.value;
        receives ||=
          role === 'receiver' && state.surface.projected_hair_shadow.strength > 0 && lighting.selfShadow.value > 0;
        edges ||=
          state.surface.depth_rim?.strength > 0 &&
          state.rimEnabledNode.value &&
          lighting.rimStrength.value > 0 &&
          (!state.surface.depth_rim.require_band || state.bindings.band_mask?.enabledNode.value);
      });
    }
    if (!edges && !(casts && receives)) {
      if (target) release();
      return false;
    }
    if (!target) {
      target = new THREE.RenderTarget(1, 1, {
        type: THREE.HalfFloatType,
        minFilter: THREE.NearestFilter,
        magFilter: THREE.NearestFilter,
      });
      pass.background = new THREE.Color(0);
      material = new THREE.MeshBasicNodeMaterial({ side: THREE.DoubleSide });
      material.fragmentNode = vec4(depth, caster, 0, 1);
    }
    renderer.getDrawingBufferSize(size);
    target.setSize(size.x, size.y);
    pixel.value.set(renderer.getPixelRatio() / size.x, renderer.getPixelRatio() / size.y);
    for (const [mesh, proxy] of proxies) {
      if (visible.has(mesh)) continue;
      pass.remove(proxy);
      proxy.dispatchEvent({ type: 'dispose' });
      proxies.delete(mesh);
    }
    // Bones may be siblings of their skinned draws. Bring the whole pose
    // current before the first pass consumes the shared skeleton.
    if (scene.matrixWorldAutoUpdate) scene.updateMatrixWorld();
    for (const mesh of visible) {
      let proxy = proxies.get(mesh);
      if (!proxy) {
        proxy = mesh.isSkinnedMesh
          ? new THREE.SkinnedMesh(mesh.geometry, material)
          : new THREE.Mesh(mesh.geometry, material);
        proxy.matrixAutoUpdate = false;
        pass.add(proxy);
        proxies.set(mesh, proxy);
      }
      proxy.matrix.copy(mesh.matrixWorld);
      proxy.matrixWorldNeedsUpdate = true;
      proxy.geometry = mesh.geometry;
      proxy.morphTargetInfluences = mesh.morphTargetInfluences;
      proxy.layers.mask = mesh.layers.mask;
      proxy.frustumCulled = mesh.frustumCulled;
      if (mesh.isSkinnedMesh) {
        proxy.skeleton = mesh.skeleton;
        proxy.bindMode = mesh.bindMode;
        proxy.bindMatrix.copy(mesh.bindMatrix);
        proxy.bindMatrixInverse.copy(mesh.bindMatrixInverse);
        proxy.frustumCulled = false;
      }
      const state = mesh.material.userData.gameMaterial;
      proxy.userData.caster = Number(
        !!(
          state.surface?.projected_hair_shadow?.role === 'caster' &&
          state.appearanceEnabled.value &&
          state.bindings.diffuse.enabledNode.value &&
          state.bindings.band_mask?.enabledNode.value
        ),
      );
    }
    const previous = renderer.getRenderTarget();
    try {
      renderer.setRenderTarget(target);
      renderer.render(pass, camera);
    } finally {
      renderer.setRenderTarget(previous);
    }
    projectionActive.value = !!(casts && receives);
    field.value = target.texture;
    sourceCamera = camera;
    return true;
  }

  function finish() {
    projectionActive.value = false;
    sourceCamera = null;
    field.value = empty;
  }
  return { prepare, finish, dispose: release };
}

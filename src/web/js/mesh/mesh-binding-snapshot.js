// Roll back a failed semantic transaction without asking the failing binder to run again.
import { restoreMeshMaterial } from './material-sharing.js';
import { detachTextureUser, textureUserKeys, trackTextureUser } from './texture-users.js';

export function captureMeshBindings(mesh) {
  const material = mesh.material;
  const state = material?.userData?.gameMaterial;
  const nodes = [];
  const save = (node) => {
    if (!node) return;
    const value = node.value;
    nodes.push([node, value?.isVector2 || value?.isVector3 || value?.isVector4 ? value.clone() : value]);
  };
  for (const binding of Object.values(state?.bindings || {})) {
    save(binding.textureNode);
    save(binding.enabledNode);
  }
  for (const node of [
    state?.normalScaleNode,
    state?.studioPortrait,
    state?.studioRoughness,
    state?.portraitEnabled,
    state?.ramp?.enabled,
    state?.packed?.flags,
  ])
    save(node);
  return {
    material,
    nodes,
    blending: material?.blending,
    keys: textureUserKeys(mesh),
    drawRange: { ...mesh.geometry?.drawRange },
    pendingAlpha: mesh.userData.pendingAlpha,
    materialFeatures: mesh.userData.materialFeatures,
  };
}

export function restoreMeshBindings(mesh, snapshot) {
  restoreMeshMaterial(mesh, snapshot.material);
  if (mesh.material) mesh.material.blending = snapshot.blending;
  for (const [node, value] of snapshot.nodes) {
    if (value?.isVector2 || value?.isVector3 || value?.isVector4) node.value.copy(value);
    else node.value = value;
  }
  detachTextureUser(mesh);
  for (const key of snapshot.keys) trackTextureUser(mesh, key);
  if (snapshot.drawRange.start !== undefined) {
    mesh.geometry.setDrawRange(snapshot.drawRange.start, snapshot.drawRange.count);
  }
  mesh.userData.pendingAlpha = snapshot.pendingAlpha;
  mesh.userData.materialFeatures = snapshot.materialFeatures;
}

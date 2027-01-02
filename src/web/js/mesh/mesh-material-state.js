// Runtime material replacement and metadata state for an existing mesh.

import {
  captureGameMaterialViewerState,
  createGameMaterial,
  usesPackedNormal,
  restoreGameMaterialViewerState,
} from './material-profile.js';
import { releaseMeshMaterial } from './material-sharing.js';
import { bindMeshTextures } from './mesh-textures.js';
import { syncMeshColorAdjustment } from './mesh-color-session.js';
import { getSkinningBaseMaterial, withSkinningBaseMaterial } from '../weight-rig/weight-rig-feature.js';
import { initializeMeshRenderModes } from '../scene/render-modes.js';
import { requestRender } from '../scene/render-scheduler.js';
import { syncLoosePartMaterial } from './loose-parts.js';
import { syncBlendLayers } from './blend-layers.js';
import { materialConstruction } from './material-construction.js';
import { liveMaterialSelection } from './material-evidence.js';
import { captureMeshBindings, restoreMeshBindings } from './mesh-binding-snapshot.js';

export const materialStateFields = [
  'materialKind',
  'materialKindReliable',
  'materialKindReason',
  'materialKindOverride',
  'materialProfile',
  'materialChoices',
  'materialEvidence',
  'materialFeatures',
];

export function replacementInputs(mesh, profile, { materialEvidence: evidence = mesh.userData.materialEvidence }) {
  return materialConstruction(profile, evidence, {
    hasUv: !!mesh.geometry?.attributes?.uv,
    blend: mesh.userData.blend,
    ramp: mesh.userData.shadingRamp,
  });
}

/** Replace one mesh material without replacing its mesh or geometry. */
export function replaceMeshMaterial(
  mesh,
  profile,
  state = {},
  { render = true, disposeOld = true, inputs = replacementInputs(mesh, profile, state) } = {},
) {
  const oldMaterial = mesh.material;
  const bindings = captureMeshBindings(mesh);
  const viewerState = captureGameMaterialViewerState(oldMaterial);
  const previousMetadata = Object.fromEntries(materialStateFields.map((key) => [key, mesh.userData[key]]));
  const previousNormal = mesh.userData.normalMapKey;
  const nextMaterial = createGameMaterial(profile, mesh.userData.fallbackColor ?? 0xcccccc, inputs);
  try {
    mesh.material = nextMaterial;
    syncBlendLayers(mesh);
    syncLoosePartMaterial(mesh);
    initializeMeshRenderModes(mesh);
    restoreGameMaterialViewerState(nextMaterial, viewerState);
    Object.assign(mesh.userData, state, { materialProfile: profile });
    const data = mesh.userData;
    const selected = Object.hasOwn(data, 'selectedNormalMapKey')
      ? data.selectedNormalMapKey
      : data.resolvedNormalMapKey;
    data.normalMapKey = usesPackedNormal(nextMaterial) ? null : selected || null;
    bindMeshTextures(mesh, { render: false });
    syncMeshColorAdjustment(mesh, { render: false });
  } catch (error) {
    Object.assign(mesh.userData, previousMetadata);
    mesh.userData.normalMapKey = previousNormal;
    restoreMeshBindings(mesh, bindings);
    throw error;
  }
  if (disposeOld) releaseMeshMaterial(mesh, oldMaterial);
  if (render) requestRender();
  // The mesh may have joined an equal shared material in place of the new one.
  return disposeOld ? true : { material: mesh.material, oldMaterial };
}

// Select once per input change. Replacement and texture readiness bind directly.
export function refreshMeshTexture(mesh, { render = true } = {}) {
  if (mesh.userData.materialPending) return false;
  const selection = liveMaterialSelection(mesh);
  if (selection && selection.materialProfile !== mesh.userData.materialProfile) {
    withSkinningBaseMaterial(mesh, () => replaceMeshMaterial(mesh, selection.materialProfile, selection, { render }));
    return true;
  }
  if (selection) Object.assign(mesh.userData, selection);
  return bindMeshTextures(mesh, { render });
}

function applyTextureKeys(mesh, state) {
  mesh.userData.texKey = state.diffuse || null;
  mesh.userData.selectedNormalMapKey = state.normal_map || null;
  mesh.userData.normalMapKey = usesPackedNormal(getSkinningBaseMaterial(mesh)) ? null : state.normal_map || null;
  if (Object.hasOwn(state, 'normal_data')) {
    mesh.userData.normalDataKey = state.normal_data || null;
  }
  mesh.userData.lightMapKey = state.light_map || null;
  mesh.userData.materialMapKey = state.material_map || null;
  mesh.userData.emissionMapKey = state.emission_map || null;
  mesh.userData.opacityMapKey = state.opacity_map || null;
}

/** Update the complete resolved texture state with one material refresh. */
export function setMeshTextureState(mesh, state, { render = true } = {}) {
  if (mesh.userData.materialPending) {
    applyTextureKeys(mesh, state);
    return false;
  }
  const fields = [
    'texKey',
    'normalMapKey',
    'selectedNormalMapKey',
    'normalDataKey',
    'lightMapKey',
    'materialMapKey',
    'emissionMapKey',
    'opacityMapKey',
    'materialKind',
    'materialKindReliable',
    'materialKindReason',
    'materialFeatures',
  ];
  const previous = Object.fromEntries(fields.map((field) => [field, mesh.userData[field]]));
  applyTextureKeys(mesh, state);
  let textureChanged;
  try {
    textureChanged = withSkinningBaseMaterial(mesh, () => refreshMeshTexture(mesh, { render: false }));
  } catch (error) {
    Object.assign(mesh.userData, previous);
    throw error;
  }
  const colorChanged = syncMeshColorAdjustment(mesh, { render: false });
  if (render && (textureChanged || colorChanged) && mesh.visible) {
    requestRender();
  }
  return textureChanged || colorChanged;
}

export function activateMeshTextures(mesh, { render = true } = {}) {
  mesh.userData.textureRequestsDeferred = false;
  mesh.userData.materialPending = false;
  const changed = refreshMeshTexture(mesh, { render });
  return syncMeshColorAdjustment(mesh, { render }) || changed;
}

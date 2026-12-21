// Session-scoped Asset-fill transaction and its toolbar state.

import { viewerState, samePath } from './state.js';
import { adoptModelMeshes, fitTo, invalidateCharacterShadowVisibility, prepareToDraw } from '../scene/scene.js';
import { requestRender } from '../scene/render-scheduler.js';
import { addTexture, hasTexture, removeTextures } from '../mesh/mesh-factory.js';
import { buildPayloadMeshes } from '../mesh/mesh-model-builder.js';
import { activeMeshes, removeMesh } from '../mesh/visibility.js';
import { appendMeshPanel, removeAssetFillMeshPanel } from '../panels/mesh-panel.js';
import { alertDialog } from '../ui/dialogs.js';
import { setGeometryBlob } from '../textures/decode.js';
import { createIcon } from '../ui/ui-icons.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { getLoadedWeightRigFeature } from '../weight-rig/weight-rig-feature.js';

const $ = (id) => document.getElementById(id);

// Restored parts join the scene, playback and texture loading at once but stay out
// of every render layer until their textures settle and their shaders are built
// (and, for automatic restoration, until the default clip has posed them), so they
// appear in one step instead of flashing untextured, stalling the viewport or
// showing their bind pose. `visible` is left alone because playback and texture
// requests key off it.
let heldFill = null;

function holdFillMeshes(meshes, operation, path) {
  const masks = new Map();
  meshes.forEach((mesh) =>
    mesh.traverse((object) => {
      masks.set(object, object.layers.mask);
      object.layers.mask = 0;
    }),
  );
  heldFill = { operation, path, masks, prepared: null };
}

function heldFillIsCurrent(held) {
  return heldFill === held && assetFillOperationIsCurrent(held.operation, held.path);
}

// Started once per hold; failures never keep the parts hidden.
function prepareHeldFill(held) {
  held.prepared ??= prepareToDraw(held.masks, () => heldFillIsCurrent(held)).catch((error) =>
    console.warn('Could not prepare restored Asset parts:', error),
  );
  return held.prepared;
}

/** Show restored parts held back by loadMissingAssetParts once they are ready to draw. */
export async function revealMissingAssetParts() {
  const held = heldFill;
  if (!held) return false;
  await prepareHeldFill(held);
  if (!heldFillIsCurrent(held)) return false;
  heldFill = null;
  held.masks.forEach((mask, object) => {
    object.layers.mask = mask;
  });
  invalidateCharacterShadowVisibility({ request: false });
  requestRender();
  return true;
}

export function updateAssetFillButton() {
  const button = $('asset-fill-btn');
  if (!button) return;
  const { assetFill } = viewerState;
  const available = assetFill.available && viewerState.currentSource?.kind === 'mod' && !!viewerState.currentModPath;
  const state = assetFill.loading ? 'loading' : assetFill.loaded ? 'remove' : 'load';
  const label =
    state === 'remove'
      ? t('mesh.removeMissingParts')
      : state === 'loading'
        ? assetFill.loaded
          ? t('mesh.removingMissingParts')
          : t('mesh.loadingMissingParts')
        : t('mesh.loadMissingParts');
  button.disabled = !available || assetFill.loading;
  button.dataset.state = state;
  button.setAttribute('aria-label', label);
  button.setAttribute('aria-pressed', String(assetFill.loaded));
  button.replaceChildren(createIcon(state === 'remove' ? 'close' : 'mesh-add'));
  button.dataset.tip = assetFill.loaded ? t('mesh.removeOriginalParts') : t('mesh.addOriginalParts');
}

window.addEventListener(LANGUAGE_CHANGED, updateAssetFillButton);

export function resetAssetFillState() {
  const { assetFill } = viewerState;
  removeTextures(assetFill.textureKeys);
  assetFill.textureKeys = new Set();
  heldFill = null;
  assetFill.fillId = null;
  assetFill.available = false;
  assetFill.loaded = false;
  assetFill.loading = false;
}

function assetFillOperationIsCurrent(operation, path) {
  return (
    operation === viewerState.assetFill.epoch &&
    viewerState.currentSource?.kind === 'mod' &&
    samePath(viewerState.currentModPath, path)
  );
}

function rollbackAssetFillFrontend(addedMeshes, textureKeys) {
  heldFill = null;
  const targetMeshes = [...new Set(addedMeshes || [])];
  const removedFromPanel = removeAssetFillMeshPanel(targetMeshes);
  const remaining = targetMeshes.filter((mesh) => activeMeshes.includes(mesh));
  remaining.forEach(removeMesh);
  const removed = [...new Set([...removedFromPanel, ...remaining])];
  if (removed.length) requestRender();

  const keys = new Set(textureKeys || []);
  removeTextures(keys);
  keys.forEach((key) => viewerState.assetFill.textureKeys.delete(key));
  viewerState.assetFill.loaded = false;
  viewerState.assetFill.fillId = null;
}

async function releaseBackendAssetFill(path, fillId = null) {
  try {
    const result = await window.pywebview.api.remove_missing_asset_parts(path, fillId);
    if (result?.status === 'error') {
      console.warn('Could not roll back missing Asset parts:', result.error);
    }
  } catch (error) {
    console.warn('Could not roll back missing Asset parts:', error);
  }
}

async function rollbackAssetFill(path, operation, fillId, addedMeshes, textureKeys) {
  if (assetFillOperationIsCurrent(operation, path)) {
    rollbackAssetFillFrontend(addedMeshes, textureKeys);
  } else {
    // A stale operation must not touch the scene or global fill state. Texture
    // entries are still owned by this transaction, so release only those.
    const keys = new Set(textureKeys || []);
    removeTextures(keys);
    keys.forEach((key) => viewerState.assetFill.textureKeys.delete(key));
  }
  await releaseBackendAssetFill(path, fillId);
}

// With deferReveal the restored parts stay held until revealMissingAssetParts().
export async function loadMissingAssetParts({ automatic = false, deferReveal = false } = {}) {
  const state = viewerState;
  if (
    !state.currentModPath ||
    state.currentSource?.kind !== 'mod' ||
    state.assetFill.loading ||
    state.assetFill.loaded
  ) {
    return false;
  }
  const path = state.currentModPath;
  const operation = ++state.assetFill.epoch;
  let backendLoaded = false;
  let rolledBack = false;
  let transactionFillId = null;
  let addedMeshes = [];
  const transactionTextureKeys = new Set();
  const rollback = async () => {
    if (rolledBack) return;
    rolledBack = true;
    if (backendLoaded) {
      await rollbackAssetFill(path, operation, transactionFillId, addedMeshes, transactionTextureKeys);
    }
  };
  state.assetFill.loading = true;
  updateAssetFillButton();
  try {
    const result = await window.pywebview.api.load_missing_asset_parts(path);
    if (!assetFillOperationIsCurrent(operation, path)) {
      if (result?.status === 'loaded') {
        backendLoaded = true;
        transactionFillId = result.fill_id || null;
      }
      await rollback();
      return false;
    }
    if (result?.status !== 'loaded') {
      if (automatic) return false;
      const messages = {
        nothing_missing: t('errors.assetFillNothing'),
        asset_ambiguous: t('errors.assetFillAmbiguous'),
        asset_not_found: t('errors.assetFillNotFound'),
      };
      if (result?.error) throw new Error(result.error);
      await alertDialog(messages[result?.status] || t('errors.assetFillDefault'));
      return false;
    }
    backendLoaded = true;
    transactionFillId = result.fill_id || null;
    if (!assetFillOperationIsCurrent(operation, path)) {
      await rollback();
      return false;
    }
    const payload = result.payload || {};
    const geometry = payload.geometry;
    if (geometry) {
      const response = await fetch(geometry.url, { cache: 'no-store' });
      if (!response.ok) throw new Error(`Geometry download failed (${response.status}).`);
      const blob = await response.arrayBuffer();
      if (blob.byteLength !== geometry.length) {
        throw new Error('Geometry download was incomplete.');
      }
      if (!assetFillOperationIsCurrent(operation, path)) {
        await rollback();
        return false;
      }
      setGeometryBlob(blob);
    }
    for (const [key, uri] of Object.entries(payload.textures || {})) {
      // A key the mod already shows is the same role and file: share its live
      // texture. Replacing it would dispose a texture the mod's materials still
      // sample, and a later fill removal would take it from them.
      if (hasTexture(key)) continue;
      if (addTexture(key, uri)) {
        state.assetFill.textureKeys.add(key);
        transactionTextureKeys.add(key);
      }
    }
    if (!assetFillOperationIsCurrent(operation, path)) {
      await rollback();
      return false;
    }
    const before = new Set(activeMeshes);
    try {
      const entries = payload.meshes || {};
      const liveMeshes = buildPayloadMeshes(entries, null, {}, payload.metadata?.material_profiles || {}, {
        texturePools: payload.texture_pools || {},
        animations: payload.animations || {},
        animationRigToken: payload.metadata?.asset?.rig_session,
      });
      appendMeshPanel(entries, liveMeshes, null, {
        replace: false,
        texturePools: payload.texture_pools || {},
        readOnlySource: true,
      });
    } finally {
      addedMeshes = activeMeshes.filter((mesh) => !before.has(mesh));
      holdFillMeshes(addedMeshes, operation, path);
    }
    adoptModelMeshes(addedMeshes);
    if (!assetFillOperationIsCurrent(operation, path)) {
      await rollback();
      return false;
    }
    state.assetFill.loaded = true;
    state.assetFill.fillId = transactionFillId;
    const weightRig = getLoadedWeightRigFeature();
    // Only an already published library follows the new parts; filling never loads Animation.
    if (weightRig?.getModelWeightState().loaded) await weightRig.loadRigAnimationLibrary({ onlyIfPublished: true });
    if (!assetFillOperationIsCurrent(operation, path)) {
      await rollback();
      return false;
    }
    fitTo(activeMeshes, {
      preserveCamera: true,
      preserveHomeView: true,
    });
    requestRender();
    if (deferReveal) {
      if (heldFill) void prepareHeldFill(heldFill);
    } else {
      await revealMissingAssetParts();
    }
    return true;
  } catch (error) {
    await rollback();
    if (!assetFillOperationIsCurrent(operation, path)) return false;
    if (!automatic) await alertDialog(t('errors.loadMissingAsset', { detail: error.message }));
    return false;
  } finally {
    if (operation === state.assetFill.epoch) {
      state.assetFill.loading = false;
      updateAssetFillButton();
    }
  }
}

export async function removeMissingAssetParts() {
  const state = viewerState;
  if (!state.currentModPath || !state.assetFill.loaded || state.assetFill.loading) {
    return false;
  }
  const path = state.currentModPath;
  const operation = ++state.assetFill.epoch;
  state.assetFill.loading = true;
  updateAssetFillButton();
  try {
    const result = await window.pywebview.api.remove_missing_asset_parts(path, state.assetFill.fillId);
    if (!assetFillOperationIsCurrent(operation, path)) return false;
    if (result?.status === 'error') throw new Error(result.error);
    if (result?.stale) return false;
    const fillMeshes = activeMeshes.filter((mesh) => mesh.userData.assetFill === true).slice();
    removeAssetFillMeshPanel(fillMeshes);
    fillMeshes.forEach(removeMesh);
    removeTextures(state.assetFill.textureKeys);
    state.assetFill.textureKeys = new Set();
    state.assetFill.loaded = false;
    state.assetFill.fillId = null;
    requestRender();
    return true;
  } catch (error) {
    if (!assetFillOperationIsCurrent(operation, path)) return false;
    await alertDialog(t('errors.removeMissingAsset', { detail: error.message }));
    return false;
  } finally {
    if (operation === state.assetFill.epoch) {
      state.assetFill.loading = false;
      updateAssetFillButton();
    }
  }
}

export async function toggleMissingAssetParts() {
  return viewerState.assetFill.loaded ? removeMissingAssetParts() : loadMissingAssetParts();
}

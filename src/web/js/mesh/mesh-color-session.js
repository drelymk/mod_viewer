// Viewer-owned per-mesh diffuse color adjustment state.

import { isAssetTextureKey, splitTextureKey } from '../textures/texture-key.js';
import { viewerState } from '../app/state.js';
import { setGameMaterialColorAdjustment } from './material-profile.js';
import { claimMeshMaterial } from './material-sharing.js';
import { DEFAULT_COLOR_ADJUSTMENT, isNeutralColorAdjustment, normalizeColorAdjustment } from './color-adjustment.js';
import { requestRender } from '../scene/render-scheduler.js';
import { bridgeReady, reportPersistenceFailure } from '../app/bridge.js';

const persistenceTails = new WeakMap();
const persistenceResults = new WeakMap();

export function getMeshColorAdjustment(mesh) {
  return normalizeColorAdjustment(mesh?.userData?.colorAdjustment);
}

function persistenceValue(adjustment) {
  return {
    hue: adjustment.hue,
    saturation: adjustment.saturation,
    brightness: adjustment.brightness,
    contrast: adjustment.contrast,
    red: adjustment.red,
    green: adjustment.green,
    blue: adjustment.blue,
    tint: adjustment.tint,
  };
}

function persistMeshColorAdjustment(mesh, adjustment = getMeshColorAdjustment(mesh)) {
  if (viewerState.currentSource?.kind === 'asset' || viewerState.currentSource?.readOnly === true) return null;
  const path = mesh?.userData?.modPath;
  const key = mesh?.userData?.metadataKey;
  if (!path || !key) return null;
  const value = persistenceValue(adjustment);
  const previous = persistenceTails.get(mesh) || Promise.resolve();
  const request = previous
    .catch(() => {})
    .then(() => bridgeReady())
    .then((api) => api.save_mesh_color_adjustment(path, key, value))
    .then((result) => {
      if (result?.error) throw new Error(result.error);
      return result;
    });
  const settled = request.catch(reportPersistenceFailure);
  persistenceTails.set(mesh, settled);
  persistenceResults.set(mesh, request);
  return request;
}

/** Queue the current live color state even when no write is already pending. */
export function persistCurrentMeshColorAdjustment(mesh) {
  return persistMeshColorAdjustment(mesh, getMeshColorAdjustment(mesh));
}

/** Wait for queued color writes and propagate failures to destructive flows. */
export function flushMeshColorAdjustmentPersistence(mesh) {
  return persistenceResults.get(mesh) || Promise.resolve();
}

/** Return the active diffuse editability and the reason when it is blocked. */
export function canEditMeshColor(mesh) {
  const key = mesh?.userData?.texKey;
  const parsed = splitTextureKey(key);
  if (!parsed || parsed.role !== 'diffuse') {
    return { editable: false, reason: 'no-diffuse' };
  }
  if (isAssetTextureKey(key)) {
    return { editable: false, reason: 'asset-texture' };
  }
  return { editable: true, reason: null };
}

export function syncMeshColorAdjustment(mesh, { render = true } = {}) {
  if (!mesh?.material) return false;
  const adjustment = getMeshColorAdjustment(mesh);
  const eligibility = canEditMeshColor(mesh);
  const changed = setGameMaterialColorAdjustment(claimMeshMaterial(mesh), adjustment, {
    enabled: eligibility.editable && !isNeutralColorAdjustment(adjustment),
  });
  if (render && (changed || mesh.visible)) requestRender();
  return changed;
}

export function setMeshColorAdjustment(mesh, adjustment, { render = true, persist = false, sync = true } = {}) {
  if (!mesh) return DEFAULT_COLOR_ADJUSTMENT;
  const normalized = normalizeColorAdjustment(adjustment);
  mesh.userData.colorAdjustment = normalized;
  if (sync) syncMeshColorAdjustment(mesh, { render });
  const eligibility = canEditMeshColor(mesh);
  if (persist && eligibility.editable) {
    // Capture the normalized value before another UI event can mutate the
    // mesh while the serialized persistence queue is waiting.
    persistMeshColorAdjustment(mesh, normalized);
  }
  return normalized;
}

export function resetMeshColorAdjustment(mesh, options = {}) {
  return setMeshColorAdjustment(mesh, DEFAULT_COLOR_ADJUSTMENT, options);
}

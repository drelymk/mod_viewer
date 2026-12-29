// Direct package previews enrich one installed model. Only the bridge owns the job and its inputs.
import { viewerState } from './state.js';
import { updatePackageWarnings } from './package-mod.js';
import { getLoadBenchmark, markLoadMilestone } from './load-benchmark.js';
import { getRenderCount } from '../scene/scene.js';
import { requestRender } from '../scene/render-scheduler.js';
import { activeMeshes, applyTextureVariant } from '../mesh/mesh-state.js';
import { refreshAutomaticTextureBoundaries } from '../mesh/mesh-texture-runs.js';
import { notifyMeshStateChanged } from '../mesh/mesh-state-events.js';
import { addTexture, getTexturePreviewSource, waitForModelTextures } from '../mesh/mesh-factory.js';
import { setWeightRigAssetContext, refreshPackageRig } from '../weight-rig/weight-rig-feature.js';

let session = null;

function offerCandidates(entry, key, status) {
  if (!entry.package_material || entry.packageChoices || !Object.keys(status.candidates || {}).length) return false;
  const automatic = status.automatic?.[key] || {};
  const selected = { ...automatic, ...status.selections?.[key] };
  entry.packageChoices = {
    session: status.session,
    items: status.candidates,
    suggestions: status.suggestions?.[key],
    persistent: status.persistent_choices !== false,
    automatic,
  };
  entry.tex_key = selected.diffuse ?? null;
  entry.normal_map_key = selected.normal_map ?? null;
  entry.texture_pending = !!entry.tex_key;
  return true;
}

export function cancelPackagePreview(id) {
  if (session === id) {
    session = null;
    setRigPending(false);
  }
  void window.pywebview.api
    .cancel_package_preview(id)
    .catch((error) => console.warn('Package cancellation failed', error));
}

function setRigPending(pending) {
  const panel = document.getElementById('weight-rig-panel');
  if (panel) {
    panel.inert = pending;
    panel.setAttribute('aria-busy', String(pending));
  }
}

export function clearPackagePreview() {
  if (!session) return;
  cancelPackagePreview(session);
}

export function preparePackagePreview(payload) {
  const direct = payload.metadata.package_mod.direct;
  session = direct.session;
  setRigPending(!direct.rig_session && !direct.done);
  // The panel and live mesh keep the same array for the entire preview.
  for (const [key, entry] of Object.entries(payload.meshes)) {
    if (entry.tex_key) entry.texture_pending = true;
    offerCandidates(entry, key, direct);
    if (!entry.texture_pool_id) {
      entry.texture_pool_id = key;
      payload.texture_pools[key] = [];
    }
  }
}

export function recordPackageFrame(source, direct) {
  if (!getLoadBenchmark()) return;
  const current = () => source === viewerState.currentSource && activeMeshes.length > 0;
  if (!direct) void measureTextures(current);
  const before = getRenderCount();
  function checkFrame() {
    if (!current()) return;
    if (getRenderCount() > before) markLoadMilestone('package_first_visible_frame');
    else requestAnimationFrame(checkFrame);
  }
  requestRender();
  requestAnimationFrame(checkFrame);
}

function applyTextures(status) {
  for (const [key, url] of Object.entries(status.textures)) {
    if (!getTexturePreviewSource(key)) addTexture(key, url);
  }
  const changed = [];
  for (const mesh of activeMeshes) {
    const data = mesh.userData;
    // Once the complete inventory is installed, subsequent rig snapshots repeat the
    // original bindings. Keep the live per-section choices, including explicit clears.
    const installed = data.assetEntry.packageChoices;
    const key = installed ? data.defaultTexKey : status.bindings[data.semanticKey];
    let mapChanged = false;
    for (const [bindings, slot, field] of [
      [installed ? null : status.normal_bindings, 'defaultNormalMapKey', 'normal_map_key'],
      [status.material_bindings, 'defaultMaterialMapKey', 'material_map_key'],
      [status.emission_bindings, 'defaultEmissionMapKey', 'emission_map_key'],
    ]) {
      const map = bindings?.[data.semanticKey];
      if (!map || data[slot] === map) continue;
      data[slot] = map;
      data.assetEntry[field] = map;
      mapChanged = true;
    }
    const diffuseChanged = key && key !== data.defaultTexKey;
    if (diffuseChanged) {
      const file = key.split('/').pop();
      if (!data.texturePool.some((item) => item.tex_key === key)) {
        data.texturePool.push({ tex_key: key, file, label: file.slice(0, -4) });
      }
      data.defaultTexKey = key;
      data.assetEntry.tex_key = key;
    }
    if (offerCandidates(data.assetEntry, data.semanticKey, status)) {
      data.defaultTexKey = data.assetEntry.tex_key;
      data.defaultNormalMapKey = data.assetEntry.normal_map_key || null;
      mapChanged = true;
    }
    const missingDiffuse = status.textures_complete && !data.defaultTexKey && data.pendingAlpha;
    if (missingDiffuse) {
      data.pendingAlpha = false;
      mesh.geometry.setDrawRange(0, Infinity);
    }
    if (diffuseChanged || mapChanged) applyTextureVariant(mesh, { render: false });
    else if (!missingDiffuse) continue;
    changed.push(mesh);
  }
  if (changed.length) {
    refreshAutomaticTextureBoundaries();
    notifyMeshStateChanged(changed);
    requestRender();
  }
}

function installRig(status) {
  const skinned = new Set(status.skinned);
  for (const mesh of activeMeshes) {
    const data = mesh.userData;
    data.skinningAvailable = skinned.has(data.semanticKey);
    data.assetEntry.skinning_available = data.skinningAvailable;
  }
  setWeightRigAssetContext({ token: status.rig_session });
  setRigPending(false);
}

async function measureTextures(current) {
  if (!getLoadBenchmark()) return;
  await waitForModelTextures(current);
  if (current()) markLoadMilestone('package_textures_settled');
}

export async function displayPackageUpdates(info, source, autoLoad) {
  let status = info.direct;
  const id = status.session;
  const current = () => source === viewerState.currentSource && session === id;
  if (status.textures_complete) void measureTextures(current);
  if (status.rig_session) markLoadMilestone('package_rig_ready');
  try {
    while (current() && !status.done) {
      await new Promise((resolve) => setTimeout(resolve, 100));
      if (!current()) return;
      const next = await window.pywebview.api.get_package_preview(id, status.revision);
      if (!current()) return;
      if (next.error) throw new Error(next.error);
      if (next.unchanged) continue;
      if (next.session !== id || next.revision <= status.revision) return;
      applyTextures(next);
      if (!status.textures_complete && next.textures_complete) void measureTextures(current);
      updatePackageWarnings(info, next.warnings);
      if (next.rig_session && !status.rig_session) {
        installRig(next);
        markLoadMilestone('package_rig_ready');
      } else if (next.rig_session && next.done) {
        await refreshPackageRig(next.rig_session);
        if (!current()) return;
      }
      status = next;
    }
    if (!current()) return;
    setRigPending(false);
    if (status.rig_session) {
      markLoadMilestone('package_rig_complete');
      void autoLoad(source);
    }
  } catch (error) {
    if (!current()) return;
    setRigPending(false);
    applyTextures({ ...status, textures_complete: true });
    updatePackageWarnings(info, [...status.warnings, { code: 'preview_error', message: error.message }]);
  }
}

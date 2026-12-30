// Model/source loading lifecycle and the application-facing transition flow.

import { viewerState, samePath } from './state.js';
import { syncModelExportAvailability } from './model-export.js';
import { expandConditionTable } from './condition-table.js';
import {
  assetTextureExportState,
  exportAssetTextures,
  initializeAssetTextureExport,
  stageAssetSectionRemoval,
} from './asset-texture-export.js';
import {
  loadMissingAssetParts,
  resetAssetFillState,
  revealMissingAssetParts,
  updateAssetFillButton,
} from './asset-fill.js';
import { getAutoLoadSections, shouldAutoRestoreMissingAssetParts } from '../ui/settings.js';
import {
  fitTo,
  isRendererAvailable,
  resetEmptyViewport,
  setBloomSuppressedByDebug,
  warmModelShaders,
} from '../scene/scene.js';
import { requestRender } from '../scene/render-scheduler.js';
import { setRightDockEnabled } from '../panels/right-dock.js';
import { clearSelection, resetMeshEditState } from '../scene/selection.js';
import { clearInspector } from '../panels/inspector-panel.js';
import { activeMeshes, refreshAll, removeMeshes, reset, setStateRules } from '../mesh/visibility.js';
import { activateMeshTextures, setTextures, waitForModelTextures } from '../mesh/mesh-factory.js';
import { buildPayloadMeshes } from '../mesh/mesh-model-builder.js';
import { clearModelSkinningPrefetch, prefetchModelSkinning } from './model-skinning-prefetch.js';
import { resetAnimationRuntime } from '../mesh/animation-runtime.js';
import { buildMeshPanel, hasUnappliedMeshChanges, removeMeshPanelMeshes } from '../panels/mesh-panel.js';
import { setMeshesAvailable } from '../panels/left-dock.js';
import { buildTogglePanel } from '../panels/toggle-panel.js';
import { buildMenuPanel } from '../panels/menu-panel.js';
import { buildPresentPanel } from '../panels/present-panel.js';
import { alertDialog, confirmDialog } from '../ui/dialogs.js';
import { setGeometryBlob } from '../textures/decode.js';
import { refreshHealthReport, setAssetResolution, setHealthLoader, setHealthReport } from '../panels/health-report.js';
import {
  setPendingHumanoidRigMetadata,
  setPendingRigMetadata,
  setWeightRigAssetContext,
  loadWeightRigFeature,
} from '../weight-rig/weight-rig-feature.js';
import { setIniEditorContext } from '../editing/ini-editor.js';
import { setOutlineSuppressedByDebug } from '../scene/outline-renderer.js';
import { beginLoadBenchmark, finishLoadBenchmark, measureAsyncLoadStage, measureLoadStage } from './load-benchmark.js';
import { LANGUAGE_CHANGED, t } from '../i18n/index.js';
import { findDefaultAnimationId, gameKindFromPayload } from './default-animation.js';
import { gameProfile } from './game-profiles.js';
import { announceLoadMessage, hidePackageCharacters, isPackagePayload, showPackageMod } from './package-mod.js';
import {
  cancelPackagePreview,
  clearPackagePreview,
  preparePackagePreview,
  displayPackageUpdates,
  recordPackageFrame,
} from './package-preview.js';

const $ = (id) => document.getElementById(id);

function sourceName(path) {
  return (
    String(path || '')
      .replace(/[\\/]+$/, '')
      .split(/[\\/]/)
      .pop() || ''
  );
}

function syncSourceLabelLanguage() {
  const element = $('mod-path');
  if (!element) return;
  const source = viewerState.currentSource;
  if (!source) {
    element.textContent = t('toolbar.noModLoaded');
    element.dataset.tip = '';
    return;
  }
  if (source.kind === 'asset') {
    const path = source.path || '';
    element.textContent = t('model.assetPreviewSeparator', {
      name: sourceName(path),
    });
    element.dataset.tip = path;
  } else if (source.kind === 'mod') {
    element.textContent = source.imported
      ? t('model.importedMod', { name: sourceName(source.path) })
      : sourceName(source.path);
  }
}

window.addEventListener(LANGUAGE_CHANGED, syncSourceLabelLanguage);

export function syncViewportControlPlacement() {
  setRightDockEnabled(viewerState.rightDockEnabled);
}

function showLoading(on, message) {
  if (message) $('status-text').textContent = message;
  $('loading').classList.toggle('show', on);
}

function hasUnwiredToggle() {
  return Object.values(viewerState.lastToggles).some((info) => info.wired === false);
}

// Reflect the currently open mod's staged-but-not-yet-exported edits onto
// the toolbar: Export only enables once there's something to export, and the
// indicator is the persistent signal that something is unsaved.
export async function refreshPendingState(path = viewerState.currentModPath, guard = null) {
  if (viewerState.currentSource?.kind === 'asset') {
    syncModelExportAvailability();
    return;
  }
  const pending = path ? await window.pywebview.api.has_pending_changes(path) : false;
  if ((guard && !guard()) || (path && !samePath(viewerState.currentModPath, path))) {
    return false;
  }
  const unapplied = hasUnappliedMeshChanges();
  const edited = pending || unapplied;
  $('pending-indicator').classList.toggle('show', edited);
  const imported = viewerState.currentSource?.imported === true;
  const blocked = imported || unapplied || (pending && hasUnwiredToggle());
  const readOnlySource = viewerState.currentSource?.kind === 'mod' && viewerState.currentSource?.readOnly === true;
  $('export-btn').disabled = readOnlySource || !pending || blocked;
  $('export-btn').dataset.tip = imported
    ? t('model.importExportUnavailable')
    : unapplied
      ? t('errors.exportBlocked', { detail: t('mesh.unappliedChangesDetail') })
      : readOnlySource
        ? t('errors.exportBlocked', { detail: t('model.exportCompressedDetail') })
        : blocked
          ? t('errors.exportBlocked', { detail: t('model.unwiredToggleDetail') })
          : t('toolbar.export');
  window.dispatchEvent(new CustomEvent('mod-viewer-pending-state-changed'));
}

window.addEventListener('mod-viewer-mesh-edit-state', () => {
  void refreshPendingState();
});

export function clearScene({ preserveModelOrientation = false } = {}) {
  clearPackagePreview();
  resetAnimationRuntime();
  clearSelection();
  clearInspector();
  viewerState.rightDockEnabled = false;
  reset({ preserveModelOrientation });
  // Debug mode is material-local and does not survive a reload; keep outline
  // suppression in the same lifecycle rather than carrying stale state onto
  // the next mod's normal materials.
  setOutlineSuppressedByDebug(false);
  setBloomSuppressedByDebug(false);
  resetAssetFillState();
  setTextures(null);
  setGeometryBlob(null);
  viewerState.lastToggles = {};
  $('mesh-list').innerHTML = '';
  $('camera-panel').style.display = 'none';
  $('toggle-list').innerHTML = '';
  $('toggle-panel').style.display = 'none';
  $('present-list').innerHTML = '';
  $('present-panel').style.display = 'none';
  $('menu-list').innerHTML = '';
  $('menu-panel').style.display = 'none';
  setMeshesAvailable(false);
  setRightDockEnabled(false);
  syncViewportControlPlacement();
  updateAssetFillButton();
}

function clearPendingState() {
  $('pending-indicator').classList.remove('show');
  $('export-btn').disabled = true;
  $('export-btn').dataset.tip = t('toolbar.export');
  syncModelExportAvailability();
}

function setSourceUi(kind) {
  const asset = kind === 'asset';
  document.body.classList.toggle('asset-preview-mode', asset);
  if (kind !== 'mod') {
    setHealthLoader(null);
    setHealthReport(null, null);
    setIniEditorContext(null, null);
  }
  $('pending-indicator').classList.toggle('show', false);
  $('pending-indicator').setAttribute('aria-hidden', String(asset));
  if (asset) $('export-btn').disabled = true;
  updateAssetFillButton();
}

/** Commit the UI to a new folder before asking the backend to load it. */
function beginModLoad(path, message, { preserveModelOrientation = false, onReload = null } = {}) {
  beginLoadBenchmark();
  viewerState.assetFill.epoch += 1;
  viewerState.currentModPath = path;
  viewerState.currentSource = { kind: 'mod', path, readOnly: false };
  hidePackageCharacters();
  setSourceUi('mod');
  viewerState.semanticRefreshEpoch += 1;
  clearScene({ preserveModelOrientation });
  clearPendingState();
  clearModelSkinningPrefetch();
  window.dispatchEvent(
    new CustomEvent('mod-viewer-mod-load-started', {
      detail: { path },
    }),
  );
  $('hint').style.display = 'none';
  $('empty-actions').style.display = 'none';
  $('mod-path').textContent = path;
  $('mod-path').dataset.tip = path;
  setHealthReport(null);
  setHealthLoader(() => window.pywebview.api.get_diagnostics(path));
  setIniEditorContext(path, onReload || reloadCurrentMod);
  showLoading(true, message);
}

function beginAssetLoad(path, entry, message = t('status.loadingAsset'), { preserveModelOrientation = false } = {}) {
  viewerState.assetFill.epoch += 1;
  viewerState.currentModPath = null;
  viewerState.currentSource = {
    kind: 'asset',
    path,
    assetType: entry?.asset_type || null,
  };
  hidePackageCharacters();
  viewerState.semanticRefreshEpoch += 1;
  clearScene({ preserveModelOrientation });
  clearPendingState();
  setSourceUi('asset');
  window.dispatchEvent(
    new CustomEvent('mod-viewer-asset-load-started', {
      detail: { path, entry },
    }),
  );
  $('hint').style.display = 'none';
  $('empty-actions').style.display = 'none';
  $('mod-path').textContent = t('model.assetPreviewSeparator', { name: path });
  $('mod-path').dataset.tip = path;
  setAssetResolution(null);
  showLoading(true, message);
}

export async function displayMeshPayload(
  payload,
  {
    preserveCamera = false,
    onToggleChange = null,
    onPresentChange = null,
    onMaterialKindChanged = reloadCurrentMod,
    onReload = reloadCurrentMod,
  } = {},
) {
  // Every display entry point expands bridge condition tables (no-op if absent).
  expandConditionTable(payload);
  const geometry = payload.geometry;
  if (geometry) {
    await measureAsyncLoadStage('geometry_fetch_arraybuffer', async () => {
      const response = await fetch(geometry.url, { cache: 'no-store' });
      if (!response.ok) throw new Error(`Geometry download failed (${response.status}).`);
      const blob = await response.arrayBuffer();
      if (blob.byteLength !== geometry.length) throw new Error('Geometry download was incomplete.');
      setGeometryBlob(blob);
    });
  } else {
    setGeometryBlob(null);
  }

  const controls = payload.controls || {};
  const state = payload.state || {};
  const meshes = payload.meshes || {};
  // Both package builders produce a read-only source with no writable folder state.
  const packageMode = isPackagePayload(payload);
  const direct = packageMode && payload.metadata.package_mod?.direct;
  if (direct) preparePackagePreview(payload);
  const assetMode = viewerState.currentSource?.kind === 'asset' || payload.metadata?.source_kind === 'asset';
  const sourceReadOnly = !assetMode && payload.metadata?.source_read_only === true;
  if (!assetMode && viewerState.currentSource?.kind === 'mod') {
    viewerState.currentSource = {
      ...viewerState.currentSource,
      readOnly: sourceReadOnly,
      sourceKind: payload.metadata?.source_kind || 'directory',
      imported: payload.metadata?.import?.export_supported === false,
    };
  }
  viewerState.assetFill.available = !assetMode && Number(payload.asset_resolution?.configured_roots || 0) > 0;
  if (assetMode && viewerState.currentSource?.kind !== 'asset') {
    viewerState.currentSource = {
      kind: 'asset',
      path: payload.metadata?.asset?.path || '',
      assetType: payload.metadata?.asset?.type || null,
    };
    setSourceUi('asset');
  }
  const modelPath = assetMode || packageMode ? null : viewerState.currentModPath;
  setWeightRigAssetContext(
    (assetMode || packageMode) && payload.metadata?.asset?.rig_session
      ? { token: payload.metadata.asset.rig_session }
      : null,
  );
  setPendingRigMetadata(assetMode || packageMode ? null : payload.metadata?.rig);
  setPendingHumanoidRigMetadata(assetMode || packageMode ? null : payload.metadata?.rig);
  viewerState.lastToggles = controls.toggles || {};
  setStateRules(state.rules || [], state.defaults || {}, {
    toggles: controls.toggles || {},
    menu: controls.menu || {},
  });
  setTextures(payload.textures);
  let liveMeshes;
  measureLoadStage('build_mesh_panel', () => {
    liveMeshes = buildPayloadMeshes(
      meshes,
      modelPath,
      payload.metadata?.mesh_names || {},
      payload.metadata?.material_profiles || {},
      {
        colorAdjustments: payload.metadata?.mesh_color_adjustments || {},
        texturePools: payload.texture_pools || {},
        animations: payload.animations || {},
        deferTextureRequests: true,
      },
    );
    buildMeshPanel(meshes, liveMeshes, modelPath, {
      onToggleChange: assetMode ? null : onToggleChange,
      onMaterialKindChanged: assetMode ? null : onMaterialKindChanged,
      texturePools: payload.texture_pools || {},
      assetResolution: payload.asset_resolution || null,
      // Asset Preview has no INI/mesh edit session. An archive mod is read-only
      // only at the persistence boundary; viewer controls can still stage
      // session-local state while Export remains disabled.
      readOnlySource: assetMode,
      meshEditReadOnly: assetMode || sourceReadOnly,
      canPersistMetadata: !assetMode && !sourceReadOnly,
      iniSections: !assetMode,
      texturePicker: assetMode
        ? (role) => window.pywebview.api.pick_asset_texture_file(viewerState.currentSource.path, role)
        : null,
      assetSections: assetMode ? payload.metadata?.asset?.sections : null,
      onRemoveAssetSection: assetMode
        ? (source) => {
            const parts = stageAssetSectionRemoval(source);
            if (!parts) return;
            const removed = activeMeshes.filter((mesh) => parts.has(mesh.userData.semanticKey));
            removeMeshPanelMeshes(removed);
            removeMeshes(removed);
            requestRender();
          }
        : null,
      onRemoveIni:
        !assetMode && !sourceReadOnly
          ? (source) => removeModIni(source, { onToggleChange, onPresentChange, onMaterialKindChanged, onReload })
          : null,
      onAllMeshChangesApplied: assetMode ? null : onReload,
    });
  });
  measureLoadStage('control_panels', () => {
    buildTogglePanel(controls.toggles, {
      modPath: viewerState.currentModPath,
      onChange: onToggleChange,
    });
    buildMenuPanel(controls.menu, {
      modPath: assetMode ? null : viewerState.currentModPath,
      readOnly: viewerState.currentSource?.readOnly,
      onChange: onToggleChange,
    });
    buildPresentPanel(controls.present, {
      modPath: viewerState.currentModPath,
      onChange: onPresentChange,
    });
  });
  measureLoadStage('refresh_all', () =>
    refreshAll({
      force: { visibility: true, textures: true, shapes: true },
    }),
  );
  measureLoadStage('activate_textures', () => {
    liveMeshes.forEach((mesh) => activateMeshTextures(mesh, { render: false }));
  });
  setMeshesAvailable(true);
  viewerState.rightDockEnabled = true;
  syncViewportControlPlacement();
  viewerState.gameKind = gameKindFromPayload(payload.metadata);
  const gameId = payload.metadata?.game?.id || null;
  measureLoadStage('fit_to', () =>
    fitTo(activeMeshes, {
      preserveCamera,
      gameId,
      // The game profile decides the initial facing relative to the viewer's default front
      // view. Keep this as a model base transform so camera controls and viewer-only
      // orientation state remain independent.
      initialRotationY: ((gameProfile(gameId)?.view?.initialRotationYDeg || 0) * Math.PI) / 180,
    }),
  );
  // Frames are held, with the loading overlay up, while the first frame's shaders build;
  // the load itself goes on, so the bridge work that follows overlaps the build.
  const warmingSource = viewerState.currentSource;
  const warmed = measureAsyncLoadStage('warm_shaders', () => warmModelShaders([...liveMeshes.values()]));

  updateAssetFillButton();
  initializeAssetTextureExport(payload.metadata?.asset?.texture_session, payload.metadata?.asset?.sections);
  syncModelExportAvailability();
  void warmed.then(() => {
    // A newer load owns the overlay.
    if (viewerState.currentSource === warmingSource) {
      showLoading(false);
      if (packageMode) recordPackageFrame(warmingSource, direct);
    }
  });
}

async function loadModAt(path, disabledIni, handlers = {}, importing = false, character = null) {
  const preserveViewerPose = samePath(viewerState.displayedModPath, path);
  beginModLoad(path, t('status.loadingModel'), {
    preserveModelOrientation: preserveViewerPose,
    onReload: handlers.onReload,
  });

  let data;
  try {
    data = await measureAsyncLoadStage('bridge_load_mod', () =>
      importing
        ? window.pywebview.api.import_mod(path, disabledIni === true)
        : character
          ? window.pywebview.api.load_package_mod_character(path, character, disabledIni === true, true)
          : window.pywebview.api.load_mod(path, disabledIni === true, true),
    );
  } catch (error) {
    finishLoadBenchmark({ success: false, error: error?.message || String(error) });
    throw error;
  }
  setHealthReport(data?.health, data?.asset_resolution);
  if (data && data.error) {
    showLoading(false);
    await measureAsyncLoadStage('refresh_pending_state', () => refreshPendingState());
    finishLoadBenchmark({ success: false, error: data.error });
    await alertDialog(t('errors.loadMod', { detail: data.error }));
    return false;
  }
  // Mirrors the weight session's eligible meshes; it reads the preview by `modPath`.
  const skinned = Object.values(data?.meshes || {}).some(
    (entry) =>
      entry?.asset_fill !== true && (entry?.skinning_available === true || entry?.rig_attachment_available === true),
  );
  const packageMod = isPackagePayload(data);
  const direct = packageMod && data.metadata.package_mod?.direct;
  if (skinned && !packageMod && samePath(viewerState.currentModPath, path)) {
    prefetchModelSkinning(viewerState.currentModPath);
  }
  try {
    await displayMeshPayload(data, {
      preserveCamera: preserveViewerPose,
      ...handlers,
    });
  } catch (error) {
    if (direct) cancelPackagePreview(direct.session);
    clearScene({ preserveModelOrientation: preserveViewerPose });
    clearPendingState();
    showLoading(false);
    await measureAsyncLoadStage('refresh_pending_state', () => refreshPendingState());
    finishLoadBenchmark({ success: false, error: error?.message || String(error) });
    await alertDialog(t('errors.loadGeometry', { detail: error.message }));
    return false;
  }
  await measureAsyncLoadStage('refresh_pending_state', () => refreshPendingState());

  // Lead with the folder name; the full path is long and rarely the useful part.
  const folderName = path.replace(/\\/g, '/').split('/').filter(Boolean).at(-1);
  $('mod-path').textContent = viewerState.currentSource?.imported
    ? t('model.importedMod', { name: folderName })
    : folderName;
  $('mod-path').dataset.tip = path;
  viewerState.displayedModPath = path;
  viewerState.displayedSource = { ...viewerState.currentSource };
  window.dispatchEvent(
    new CustomEvent('mod-viewer-mod-loaded', {
      detail: { path },
    }),
  );
  if (packageMod) {
    // Its report is the bridge's warnings; there are no INI diagnostics to compute.
    showPackageMod(data, (selected) => {
      void runModTransition(() => loadModAt(path, disabledIni, handlers, false, selected));
    });
  }
  finishLoadBenchmark({
    success: true,
    active_meshes: activeMeshes.length,
    payload_meshes: Object.keys(data?.meshes || {}).length,
  });
  // Optional restoration must not hold the mod transition open. A delayed
  // preference read still belongs to this load, including same-path reloads.
  const assetFillEpoch = viewerState.assetFill.epoch;
  const source = viewerState.currentSource;
  if (direct) {
    void displayPackageUpdates(data.metadata.package_mod, source, autoLoadWeightRig);
    return true;
  }
  void (async () => {
    const revealOwner = Symbol();
    try {
      const enabled = await shouldAutoRestoreMissingAssetParts();
      if (
        enabled &&
        viewerState.assetFill.epoch === assetFillEpoch &&
        samePath(viewerState.currentModPath, path) &&
        viewerState.assetFill.available
      ) {
        await loadMissingAssetParts({ automatic: true, deferReveal: revealOwner });
      }
      // Reveal as soon as the first pose is ready, while other rig branches finish.
      let pending;
      try {
        pending = await autoLoadWeightRig(source);
      } finally {
        await revealMissingAssetParts(revealOwner);
      }
      await pending?.settled;
    } catch (error) {
      console.error('Automatic post-load preparation failed:', error);
    } finally {
      // Health checks can be CPU intensive. Keep them behind the current
      // model's automatic preparation so they do not delay fill or playback.
      if (!packageMod && viewerState.currentSource === source) void refreshHealthReport();
    }
  })();
  return true;
}

async function loadAssetAt(path, entry = {}, handlers = {}) {
  const preserveViewerPose =
    viewerState.displayedSource?.kind === 'asset' && samePath(viewerState.displayedSource.path, path);
  beginAssetLoad(path, entry, t('status.loadingAsset'), {
    preserveModelOrientation: preserveViewerPose,
  });
  const data = await window.pywebview.api.load_asset(path);
  if (data && data.error) {
    showLoading(false);
    await alertDialog(t('errors.loadAsset', { detail: data.error }));
    return false;
  }
  try {
    await displayMeshPayload(data, {
      preserveCamera: preserveViewerPose,
      ...handlers,
    });
  } catch (error) {
    clearScene({ preserveModelOrientation: preserveViewerPose });
    clearPendingState();
    showLoading(false);
    await alertDialog(t('errors.loadAssetGeometry', { detail: error.message }));
    return false;
  }
  const folderName = path.replace(/\\/g, '/').split('/').filter(Boolean).at(-1);
  $('mod-path').textContent = t('model.assetPreviewSeparator', { name: folderName });
  $('mod-path').dataset.tip = path;
  viewerState.displayedModPath = null;
  viewerState.displayedSource = { ...viewerState.currentSource };
  window.dispatchEvent(
    new CustomEvent('mod-viewer-asset-loaded', {
      detail: { path, entry, source: viewerState.displayedSource },
    }),
  );
  void autoLoadWeightRig(viewerState.currentSource);
  return true;
}

// Resolves once the default clip has posed the model (or none will play); Rig and
// Physics keep loading after that.
async function autoLoadWeightRig(source) {
  let settled = Promise.resolve();
  try {
    const isCurrent = () => viewerState.currentSource === source;
    const auto = await getAutoLoadSections();
    const names = Object.keys(auto).filter((name) => auto[name]);
    if (!names.length || !isCurrent()) return;
    await waitForModelTextures(isCurrent);
    if (!isCurrent()) return;
    const feature = await loadWeightRigFeature();
    if (!isCurrent()) return;
    // Animation expands in its own request so the default clip starts without waiting
    // for the Rig or Physics; the requests share the weight decode.
    const others = names.filter((name) => name !== 'animation');
    if (others.length) {
      settled = feature
        .expandWeightRigSections(others)
        .catch((error) => console.error('Automatic Weight/Rig loading failed:', error));
    }
    if (auto.animation) {
      const { stale } = await feature.expandWeightRigSections(['animation']);
      if (!isCurrent() || stale) return { settled };
      // A manual early open can have cached an empty Animation branch before the catalog arrived.
      const animation = feature.getRigAnimationState();
      if (animation.clips?.length && !animation.selected && !feature.hasManualPose()) {
        await feature.selectRigAnimation(findDefaultAnimationId(animation) ?? animation.clips[0].id);
      }
    }
  } catch (error) {
    console.error('Automatic Weight/Rig loading failed:', error);
  }
  return { settled };
}

async function performModSwitch(path, handlers = {}, importing = false) {
  if (assetTextureExportState().pending && !(await confirmDialog(t('confirm.unsavedAssetTextures')))) return false;
  // Switching to a different folder while the current one has staged,
  // not-yet-exported edits would silently strand them in memory, so ask first.
  if (
    viewerState.currentSource?.kind === 'mod' &&
    viewerState.currentModPath &&
    !samePath(viewerState.currentModPath, path) &&
    (hasUnappliedMeshChanges() || (await window.pywebview.api.has_pending_changes(viewerState.currentModPath)))
  ) {
    const proceed = await confirmDialog(t('confirm.unsavedSwitch'));
    if (!proceed) return false;
    await window.pywebview.api.discard_changes(viewerState.currentModPath);
  }

  const disabledIni = $('open-disabled-mod')?.checked === true;
  return await loadModAt(path, disabledIni, handlers, importing);
}

async function confirmLeaveCurrentModIfDirty(message = 'confirm.unsavedAsset') {
  if (viewerState.currentSource?.kind === 'asset') {
    return !assetTextureExportState().pending || (await confirmDialog(t('confirm.unsavedAssetTextures')));
  }
  if (viewerState.currentSource?.kind !== 'mod' || !viewerState.currentModPath) return true;
  if (!hasUnappliedMeshChanges() && !(await window.pywebview.api.has_pending_changes(viewerState.currentModPath))) {
    return true;
  }
  const proceed = await confirmDialog(t(message));
  if (!proceed) return false;
  const result = await window.pywebview.api.discard_changes(viewerState.currentModPath);
  if (result?.error) throw new Error(result.error);
  return true;
}

export async function clearCurrentSource() {
  if ($('clear-mod-btn').disabled) return false;
  return await runModTransition(async () => {
    try {
      if (!(await confirmLeaveCurrentModIfDirty('confirm.unsavedClear'))) return false;
      await window.pywebview.api.clear_model_preview();
      viewerState.currentModPath = null;
      viewerState.currentSource = null;
      viewerState.displayedModPath = null;
      viewerState.displayedSource = null;
      viewerState.gameKind = null;
      viewerState.assetFill.epoch += 1;
      viewerState.semanticRefreshEpoch += 1;
      clearModelSkinningPrefetch();
      setWeightRigAssetContext(null);
      setPendingRigMetadata(null);
      setPendingHumanoidRigMetadata(null);
      resetMeshEditState();
      clearScene();
      resetEmptyViewport();
      initializeAssetTextureExport();
      hidePackageCharacters();
      setSourceUi(null);
      clearPendingState();
      syncSourceLabelLanguage();
      $('open-disabled-mod').checked = false;
      $('hint').style.display = '';
      $('empty-actions').style.display = '';
      showLoading(false);
      window.dispatchEvent(new CustomEvent('mod-viewer-source-cleared'));
      return true;
    } catch (error) {
      await alertDialog(t('errors.unexpected', { detail: error.message || String(error) }));
      return false;
    }
  });
}

export async function switchAsset(path, entry = {}, handlers = {}) {
  if (!path || !entry?.asset) return false;
  return await runModTransition(async () => {
    try {
      if (!(await confirmLeaveCurrentModIfDirty())) return false;
      return await loadAssetAt(path, entry, handlers);
    } catch (error) {
      showLoading(false);
      await alertDialog(t('errors.unexpectedAsset', { detail: error }));
      return false;
    }
  });
}

export async function runModTransition(operation) {
  if (viewerState.modTransitionInFlight || assetTextureExportState().saving || !isRendererAvailable()) return false;
  viewerState.modTransitionInFlight = true;
  syncModelExportAvailability();
  const button = $('open-btn');
  button.disabled = true;
  try {
    return await operation();
  } finally {
    viewerState.modTransitionInFlight = false;
    syncModelExportAvailability();
    button.disabled = !isRendererAvailable();
  }
}

export async function switchMod(path, handlers = {}) {
  if (!path) return false;
  return await runModTransition(async () => {
    try {
      return await performModSwitch(path, handlers);
    } catch (error) {
      showLoading(false);
      await alertDialog(t('errors.unexpected', { detail: error }));
      return false;
    }
  });
}

async function openModFromPicker(picker, handlers = {}, importing = false) {
  return await runModTransition(async () => {
    try {
      const path = await picker();
      if (!path) return false;
      return await performModSwitch(path, handlers, importing);
    } catch (error) {
      showLoading(false);
      await alertDialog(t('errors.unexpected', { detail: error }));
      return false;
    }
  });
}

export async function openMod(handlers = {}) {
  return await openModFromPicker(() => window.pywebview.api.select_folder(), handlers);
}

export async function importMod(handlers = {}) {
  return await openModFromPicker(() => window.pywebview.api.select_folder(), handlers, true);
}

export async function openArchiveMod(handlers = {}) {
  return await openModFromPicker(() => window.pywebview.api.select_archive_mod(), handlers);
}

// Re-render the current authoritative edit session after a staged authoring
// change, using the same load path as an ordinary reopen.
export async function reloadCurrentMod(handlers = {}) {
  if (!viewerState.currentModPath) return false;
  return await runModTransition(async () => {
    try {
      if (hasUnappliedMeshChanges()) {
        const proceed = await confirmDialog(t('confirm.unsavedAsset'));
        if (!proceed) return false;
      }
      return await loadModAt(viewerState.currentModPath, undefined, handlers);
    } catch (error) {
      showLoading(false);
      await alertDialog(t('errors.unexpectedReload', { detail: error }));
      return false;
    }
  });
}

async function removeModIni(source, handlers) {
  return await runModTransition(async () => {
    const path = viewerState.currentModPath;
    if (!path || viewerState.currentSource?.kind !== 'mod' || viewerState.currentSource.readOnly) return false;
    try {
      if (hasUnappliedMeshChanges() && !(await confirmDialog(t('confirm.unsavedAsset')))) return false;
      const result = await window.pywebview.api.remove_ini(path, source);
      if (result?.error || !result?.saved) throw new Error(result?.error || t('mesh.removeIniFailed'));
      return await loadModAt(path, undefined, handlers);
    } catch (error) {
      showLoading(false);
      await alertDialog(t('errors.removeIni', { detail: error.message || String(error) }));
      return false;
    }
  });
}

export async function exportChanges() {
  if (viewerState.modEditsExporting || viewerState.modTransitionInFlight) return;
  if (viewerState.currentSource?.kind === 'asset') return exportAssetTextures();
  if (!viewerState.currentModPath) return;
  const button = $('export-btn');
  button.disabled = true;
  viewerState.modEditsExporting = true;
  syncModelExportAvailability();
  try {
    const result = await window.pywebview.api.export_changes(viewerState.currentModPath);
    if (result.error) {
      // Refused outright — e.g. a newly-added toggle is still unwired. The
      // button is normally already disabled for this case, so reaching here
      // means the panel was momentarily stale; nothing was written either way.
      await alertDialog(t('errors.exportBlocked', { detail: result.error }));
    } else if ((result.failed && result.failed.length) || (result.buffers_failed && result.buffers_failed.length)) {
      const failures = [
        ...(result.failed || []).map((failure) => `${failure.ini}: ${failure.error}`),
        ...(result.buffers_failed || []).map((failure) => `${failure.buffer}: ${failure.error}`),
      ];
      const detail = failures.join('\n');
      await alertDialog(
        t('errors.exportPartial', {
          saved: (result.saved || []).length + (result.buffers_saved || []).length,
          failed: failures.length,
          detail,
        }),
      );
    }
    if (
      Object.hasOwn(result, 'buffers_saved') &&
      (result.buffers_saved?.length || result.saved?.length) &&
      !result.buffers_failed?.length &&
      !result.failed?.length
    ) {
      await reloadCurrentMod();
    }
    await refreshPendingState();
    void refreshHealthReport();
  } catch (error) {
    await alertDialog(t('errors.export', { detail: error }));
    await refreshPendingState();
  } finally {
    viewerState.modEditsExporting = false;
    syncModelExportAvailability();
  }
}

window.addEventListener('mod-viewer-load-message', (event) => announceLoadMessage(event.detail, showLoading));

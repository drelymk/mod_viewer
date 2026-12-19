// Entry point: composes frontend application flows and initializes the UI.

import {
  camera,
  controls,
  renderer,
  scene,
  getAmbientOcclusionStrength,
  getBloomEnabled,
  getEnvironmentPreset,
  getRenderCount,
  isRendererAvailable,
  rendererReady,
  resetView,
  rotateModelHorizontalQuarterTurn,
  rotateModelQuarterTurn,
  setAmbientOcclusionStrength,
  setBloomAvailable,
  setBloomEnabled,
  setBloomSuppressedByDebug,
} from './scene/scene.js';
import { activeMeshes, resetMeshState } from './mesh/visibility.js';
import { refreshMeshTexture } from './mesh/mesh-factory.js';
import { initSelection } from './scene/selection.js';
import { initModFolderPanel } from './panels/mod-folder-panel.js';
import { bridgeReady } from './app/bridge.js';
import { loadGameProfiles } from './app/game-profiles.js';
import { checkForUpdate } from './app/update-check.js';
import { initAssetFolderPanel } from './panels/asset-folder-panel.js';
import { initLeftDock, setLeftDockTab } from './panels/left-dock.js';
import { getMaterialDebugMode, setMaterialDebugMode } from './mesh/material-profile.js';
import { requestRender } from './scene/render-scheduler.js';
import { initInspectorPanel } from './panels/inspector-panel.js';
import { initRightDock } from './panels/right-dock.js';
import { initDockAutoHide } from './ui/dock-autohide.js';
import { initFullscreen } from './ui/fullscreen.js';
import { initDockLayout } from './ui/dock-layout.js';
import { getLoadedWeightRigFeature, loadWeightRigFeature } from './weight-rig/weight-rig-feature.js';
import { alertDialog } from './ui/dialogs.js';
import { LANGUAGE_CHANGED, t } from './i18n/index.js';
import { getOutlineState as getMeshOutlineState, setOutlineSuppressedByDebug } from './scene/outline-renderer.js';
import {
  clearCurrentSource,
  displayMeshPayload as displayMeshPayloadFlow,
  exportChanges as exportChangesFlow,
  openMod as openModFlow,
  importMod as importModFlow,
  openArchiveMod as openArchiveModFlow,
  refreshPendingState,
  reloadCurrentMod as reloadCurrentModFlow,
  switchAsset as switchAssetFlow,
  switchMod as switchModFlow,
  syncViewportControlPlacement,
} from './app/model-flow.js';
import { toggleMissingAssetParts, updateAssetFillButton } from './app/asset-fill.js';
import {
  refreshSemanticState as refreshSemanticStateFlow,
  refreshControlSemantics as refreshControlSemanticsFlow,
  refreshMeshSemantics as refreshMeshSemanticsFlow,
  refreshPresentState as refreshPresentStateFlow,
} from './app/semantic-refresh.js';
import { viewerState } from './app/state.js';
import { initExportMenu } from './app/model-export.js';
import { getLoadBenchmark } from './app/load-benchmark.js';
import { initEnvironmentControl, initToolPopovers, initToolbarOverflow } from './ui/toolbar.js';
import { initPanelCollapse } from './ui/panel-utils.js';
import { initViewerPreferences } from './ui/viewer-preferences.js';
import { initSettingsDialog } from './ui/settings.js';
import { initTooltips } from './ui/tooltip.js';
import { initAnimationPlayback } from './ui/animation-playback.js';
import { initPersistenceFeedback } from './ui/persistence-feedback.js';

const $ = (id) => document.getElementById(id);

initPersistenceFeedback();

let weightRigActivationPromise = null;
let rigOverlayController = null;

function initializeWeightRigOverlay(feature) {
  if (rigOverlayController) return;
  const runtime = feature;
  rigOverlayController = feature.createRigOverlayController({
    scene,
    camera,
    canvas: renderer.domElement,
    arcballControls: controls,
    getMeshes: () => activeMeshes,
    getRigState: runtime.getModelRigState,
    getHumanoidRigEditSnapshot: runtime.getHumanoidRigEditSnapshot,
    getRigJointPoseFrame: runtime.getRigJointPoseFrame,
    setRigJointRotation: runtime.setRigJointRotation,
    solveRigIkTarget: runtime.solveRigIkTarget,
    finishRigJointPose: runtime.finishRigJointPose,
    onRigJointPicked: runtime.handleRigJointPicked,
    onRigSurfacePickRequested: runtime.pickRigJointFromModelSurface,
    onRigJointPickCancelled: runtime.cancelRigJointPicking,
    onHumanoidControlSelected: runtime.selectHumanoidControl,
    beginHumanoidControlCarry: runtime.beginHumanoidControlCarry,
    updateHumanoidControlDraft: runtime.updateHumanoidControlDraft,
    finishHumanoidControlCarry: runtime.finishHumanoidControlCarry,
    cancelHumanoidControlCarry: runtime.cancelHumanoidControlCarry,
    onTransformControlsUnavailable: () =>
      runtime.setRigPoseControlStatus(runtime.weightRigStatus('weightRig.status.poseGizmoUnavailable')),
    requestRender,
  });
}

function activateWeightRig() {
  if (weightRigActivationPromise) return weightRigActivationPromise;
  const loadedFeature = getLoadedWeightRigFeature();
  if (loadedFeature) {
    initializeWeightRigOverlay(loadedFeature);
    weightRigActivationPromise = Promise.resolve(loadedFeature);
    return weightRigActivationPromise;
  }
  weightRigActivationPromise = loadWeightRigFeature().then((feature) => {
    initializeWeightRigOverlay(feature);
    window.dispatchEvent(
      new CustomEvent('mod-viewer-right-dock-tab-changed', {
        detail: { tab: 'weight-rig', open: true },
      }),
    );
    return feature;
  });
  return weightRigActivationPromise;
}

window.addEventListener('mod-viewer-right-dock-tab-changed', (event) => {
  if (event.detail?.tab === 'weight-rig' && event.detail?.open) {
    void activateWeightRig();
  }
});

function semanticHandlers() {
  return {
    onPresentChange: handlePresentChange,
    onToggleChange: handleToggleChange,
    refreshPendingState,
    syncViewportControlPlacement,
  };
}

function modelHandlers() {
  return {
    onMaterialKindChanged: () => refreshMeshSemanticsFlow(semanticHandlers()),
    onPresentChange: handlePresentChange,
    onReload: reloadCurrentMod,
    onToggleChange: handleToggleChange,
  };
}

async function handlePresentChange(change = {}) {
  // PRESENT authoring can insert or remove lines in every participating INI,
  // shifting draw provenance just like toggle Add/Edit. Refresh the combined
  // geometry-free semantics once while keeping the existing rendered meshes.
  if (
    [
      'add-key',
      'complete-key',
      'edit-key',
      'delete-key',
      'new-position',
      'update-position',
      'delete-position',
    ].includes(change.type)
  ) {
    return refreshSemanticStateFlow(semanticHandlers(), change);
  }
  return refreshPresentStateFlow(change, semanticHandlers());
}

async function handleToggleChange(change = {}) {
  if (change.type === 'delete') {
    // Deleting a toggle rewrites every safe branch that references its
    // variable, including resource bindings before drawindexed. The draw
    // label can survive while its geometry identity changes, so semantic
    // patching is not safe here; rebuild from the authoritative session.
    return reloadCurrentMod();
  }
  if (change.type === 'add' || change.type === 'edit' || change.type === 'record') {
    return refreshSemanticStateFlow(semanticHandlers());
  }
  return refreshControlSemanticsFlow(semanticHandlers());
}

function displayMeshPayload(payload, options = {}) {
  return displayMeshPayloadFlow(payload, {
    ...options,
    ...modelHandlers(),
  });
}

function openMod() {
  return openModFlow(modelHandlers());
}

function openArchiveMod() {
  return openArchiveModFlow(modelHandlers());
}

function initOpenModMenu() {
  const trigger = $('open-menu-btn');
  const menu = $('open-mod-menu');
  if (!trigger || !menu) return;

  const close = () => {
    menu.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
  };
  const open = () => {
    menu.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
  };

  trigger.addEventListener('click', (event) => {
    event.stopPropagation();
    if (menu.hidden) open();
    else close();
  });
  menu.addEventListener('click', (event) => {
    const choice = event.target.closest('[data-open-source]');
    if (!choice) return;
    close();
    if (choice.dataset.openSource === 'import') void importModFlow(modelHandlers());
    else if (choice.dataset.openSource === 'archive') void openArchiveMod();
    else void openMod();
  });
  document.addEventListener('click', (event) => {
    if (!event.target.closest('#open-mod-control, #open-mod-menu')) close();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') close();
  });
}

function switchMod(path) {
  return switchModFlow(path, modelHandlers());
}

async function openStartupMod() {
  let request;
  try {
    const api = await bridgeReady();
    request = await api.consume_startup_request();
  } catch (error) {
    await alertDialog(
      t('errors.startupMod', {
        detail: error?.message || String(error),
      }),
    );
    return true;
  }
  if (!request) return true;
  if (request.error) {
    await alertDialog(t('errors.startupMod', { detail: request.error }));
    return true;
  }

  await applyLaunchRequest(request);
  return true;
}

let pendingLaunchRequest = null;
let launchRequestRunning = false;

// A mod forwarded by another viewer launch goes through the same switch as the
// startup mod. It waits for any load or unsaved-edit prompt in flight, and a
// newer request replaces one that has not started yet.
async function applyLaunchRequest(request) {
  pendingLaunchRequest = request;
  if (launchRequestRunning) return;
  launchRequestRunning = true;
  try {
    while (pendingLaunchRequest) {
      const next = pendingLaunchRequest;
      pendingLaunchRequest = null;
      while (viewerState.modTransitionInFlight) {
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      if (typeof next.disabled_ini === 'boolean') {
        const checkbox = $('open-disabled-mod');
        if (checkbox) checkbox.checked = next.disabled_ini;
      }
      await switchMod(next.path);
    }
  } finally {
    launchRequestRunning = false;
  }
}

function switchAsset(path, entry = {}) {
  return switchAssetFlow(path, entry, modelHandlers());
}

function reloadCurrentMod() {
  return reloadCurrentModFlow(modelHandlers());
}

function exportChanges() {
  return exportChangesFlow();
}

function hasEmissionCapability() {
  return activeMeshes.some((mesh) => {
    const game = mesh.material?.userData?.gameMaterial;
    if (game?.profile?.emission_source !== 'emission_map_rgb') return false;
    return (
      !!mesh.userData.emissionMapKey ||
      !!mesh.userData.defaultEmissionMapKey ||
      !!mesh.userData.resolvedEmissionMapKey ||
      (mesh.userData.emissionMapVariants?.length ?? 0) > 0
    );
  });
}

function syncBloomControl() {
  const button = $('bloom-btn');
  const available = hasEmissionCapability();
  setBloomAvailable(available);
  const enabled = available && getBloomEnabled();
  button.hidden = !available;
  button.disabled = !available;
  button.classList.toggle('off', !enabled);
  button.classList.toggle('active', enabled);
  button.setAttribute('aria-pressed', String(enabled));
  const label = available
    ? t('render.emissionBloom', { state: enabled ? t('common.on') : t('common.off') })
    : t('render.bloomUnavailable');
  button.title = label;
  button.setAttribute('aria-label', label);
  return enabled;
}

initToolbarOverflow();
initTooltips();
initSettingsDialog();
initOpenModMenu();
initExportMenu();

rendererReady.then(async (ready) => {
  if (!ready || !isRendererAvailable()) return;
  try {
    await bridgeReady();
    await loadGameProfiles();
  } catch (error) {
    await alertDialog(t('errors.startupMod', { detail: error?.message || String(error) }));
    return;
  }

  $('open-btn').addEventListener('click', openMod);
  $('clear-mod-btn').addEventListener('click', clearCurrentSource);
  $('open-menu-btn').disabled = false;
  $('export-btn').addEventListener('click', exportChanges);
  $('asset-fill-btn').addEventListener('click', (event) => {
    event.stopPropagation();
    void toggleMissingAssetParts();
  });
  let viewerPreferences;
  const savePreference = (...args) => viewerPreferences?.change(...args);
  const syncToolControls = initToolPopovers(savePreference);
  initAnimationPlayback();
  syncBloomControl();
  window.addEventListener(LANGUAGE_CHANGED, syncBloomControl);
  for (const eventName of [
    'mod-viewer-mod-load-started',
    'mod-viewer-mod-loaded',
    'mod-viewer-asset-load-started',
    'mod-viewer-asset-loaded',
    'mod-viewer-source-cleared',
    'mod-viewer-mesh-state-changed',
  ]) {
    window.addEventListener(eventName, syncBloomControl);
  }
  $('reset-state-btn').addEventListener('click', (event) => {
    event.stopPropagation();
    resetMeshState();
  });
  $('camera-reset-view-btn').addEventListener('click', () => resetView(activeMeshes));
  $('camera-flip-btn').addEventListener('click', () => rotateModelQuarterTurn(activeMeshes));
  $('camera-flip-horizontal-btn').addEventListener('click', () => rotateModelHorizontalQuarterTurn(activeMeshes));
  const applyEnvironmentPreset = initEnvironmentControl(savePreference);
  viewerPreferences = initViewerPreferences({
    applyEnvironmentPreset,
    syncToolControls,
    syncBloomControl,
  });
  initLeftDock();
  initRightDock();
  initDockLayout({ onWidthChange: savePreference });
  initDockAutoHide({ onChange: savePreference });
  initFullscreen();
  initInspectorPanel();
  initSelection();
  const viewportCameraButtons = $('viewport-camera-buttons');
  const cameraButtons = $('camera-buttons');
  if (viewportCameraButtons && cameraButtons) viewportCameraButtons.append(cameraButtons);
  syncViewportControlPlacement();
  updateAssetFillButton();
  initPanelCollapse($('present-panel'), 'present-list');
  initPanelCollapse($('toggle-panel'), 'toggle-list');
  initPanelCollapse($('menu-panel'), 'menu-list');
  const emptyFolderAction = $('empty-add-folder-btn');
  let hasModFolders = false;
  const updateEmptyFolderAction = (hasFolders) => {
    hasModFolders = !!hasFolders;
    emptyFolderAction.textContent = hasModFolders ? t('empty.openModFolder') : t('empty.addModFolder');
    emptyFolderAction.setAttribute('aria-label', emptyFolderAction.textContent);
  };
  updateEmptyFolderAction(false);
  window.addEventListener(LANGUAGE_CHANGED, () => updateEmptyFolderAction(hasModFolders));
  const modFolderPanel = initModFolderPanel({
    switchMod,
    onRegistryChanged: updateEmptyFolderAction,
  });
  const assetFolderPanel = initAssetFolderPanel({ switchAsset, getCurrentSource: () => viewerState.currentSource });
  window.addEventListener('mod-viewer-source-cleared', () => {
    modFolderPanel.setActivePath(null);
    assetFolderPanel.setActivePath(null);
  });
  $('empty-open-btn').disabled = false;
  emptyFolderAction.disabled = false;
  $('empty-open-btn').addEventListener('click', openMod);
  emptyFolderAction.addEventListener('click', () => {
    setLeftDockTab('mod-library');
    if (!hasModFolders) modFolderPanel.openAddDialog();
  });
  $('mod-folder-empty-add')?.addEventListener('click', modFolderPanel.openAddDialog);
  $('asset-folder-empty-add')?.addEventListener('click', assetFolderPanel.openAddDialog);

  // Exposed for automated smoke tests and for poking at the app from the
  // devtools console; the UI itself always goes through the listeners above.
  const getMaterialState = (index) => {
    const mesh = activeMeshes[index];
    const game = mesh?.material?.userData?.gameMaterial;
    return {
      kind: mesh?.userData.materialKind,
      reliable: mesh?.userData.materialKindReliable,
      reason: mesh?.userData.materialKindReason,
      materialKindOverride: mesh?.userData.materialKindOverride || null,
      component: mesh?.userData.component || null,
      profileId: mesh?.userData.materialProfileId,
      profile: mesh?.userData.materialProfile,
      materialIdDecoder: game?.profile?.material_id_decoder || null,
      directShadowModel: game?.profile?.direct_shadow_model || null,
      directSpecularModel: game?.profile?.direct_specular_model || null,
      hasMaterialId: !!game?.hasMaterialId,
      hasSpecularArea: !!game?.hasSpecularArea,
      hasShadowMask: !!game?.hasShadowMask,
      hasNormalData: !!(game?.hasNormalDataB || game?.hasNormalDataA),
      hasNormalDataB: !!game?.hasNormalDataB,
      hasNormalDataA: !!game?.hasNormalDataA,
      diffuseBound: !!game?.bindings?.diffuse?.enabledNode?.value,
      normalMapBound: !!game?.bindings?.normal_map?.enabledNode?.value,
      shadowMaskBound: !!game?.bindings?.light_map?.enabledNode?.value,
      normalSource: game?.normalSource || 'normal_map',
      normalPacking: game?.normalPacking || 'rgb',
      normalSourceBound: !!game?.bindings?.[game?.normalSource || 'normal_map']?.enabledNode?.value,
      normalDataBound: !!game?.bindings?.normal_data?.enabledNode?.value,
      lightMapBound: !!game?.bindings?.light_map?.enabledNode?.value,
      materialMapBound: !!game?.bindings?.material_map?.enabledNode?.value,
      emissionMapBound: !!game?.bindings?.emission_map?.enabledNode?.value,
      emissionSource: game?.profile?.emission_source || null,
      supportedDebugModes: game?.supportedDebugModes || [],
      debugMode: getMaterialDebugMode(mesh?.material),
    };
  };
  const setMaterialDebugModeForMeshes = (mode) => {
    const normalized = setMaterialDebugMode(activeMeshes, mode);
    setOutlineSuppressedByDebug(normalized !== 'off');
    setBloomSuppressedByDebug(normalized !== 'off');
    // Diagnostics use the same stable packed bindings as normal rendering.
    // WuWa's packed normal is already resident when debug mode changes, so a
    // B/A view only changes the diagnostic uniform and binding selection.
    activeMeshes.forEach(refreshMeshTexture);
    requestRender();
    return normalized;
  };
  window.modViewer = {
    displayMeshPayload,
    openMod,
    switchMod,
    switchAsset,
    reloadCurrentMod,
    getLoadBenchmark,
    exportChanges,
    refreshPresentState: handlePresentChange,
    refreshSemanticState: () => refreshSemanticStateFlow(semanticHandlers()),
    refreshControlSemantics: () => refreshControlSemanticsFlow(semanticHandlers()),
    refreshMeshSemantics: () => refreshMeshSemanticsFlow(semanticHandlers()),
    activeMeshes,
    setEnvironmentPreset: applyEnvironmentPreset,
    getEnvironmentPreset,
    getAmbientOcclusionStrength,
    setAmbientOcclusionStrength: (value) => {
      const changed = setAmbientOcclusionStrength(value);
      syncToolControls();
      return changed;
    },
    getBloomEnabled,
    setBloomEnabled: (value) => {
      const changed = setBloomEnabled(value);
      syncBloomControl();
      return changed;
    },
    getMaterialState,
    getRenderCount,
    setMaterialDebugMode: setMaterialDebugModeForMeshes,
    setOutlineEnabled: viewerPreferences.applyOutlines,
    getOutlineState: (index) => getMeshOutlineState(activeMeshes[index]),
    getCurrentSource: () => (viewerState.currentSource ? { ...viewerState.currentSource } : null),
  };
  window.addEventListener('mod-viewer-launch-request', (event) => {
    const request = event.detail;
    if (request && typeof request.path === 'string') void applyLaunchRequest(request);
  });
  void openStartupMod().then(checkForUpdate);
});

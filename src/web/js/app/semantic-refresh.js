// Staged-edit semantic refreshes, guarded against older responses winning.

import { viewerState, samePath } from './state.js';
import { expandConditionTable } from './condition-table.js';
import { refreshAll, setStateRules, updateMeshSemantics } from '../mesh/visibility.js';
import { refreshAutomaticTextureBoundaries, refreshMeshAssetDiagnostics } from '../panels/mesh-panel.js';
import { buildMenuPanel } from '../panels/menu-panel.js';
import { buildPresentPanel } from '../panels/present-panel.js';
import { t } from '../i18n/index.js';
import { buildTogglePanel } from '../panels/toggle-panel.js';
import { refreshHealthReport, setAssetResolution } from '../panels/health-report.js';
import { alertDialog } from '../ui/dialogs.js';

export function beginSemanticRefresh() {
  return {
    path: viewerState.currentModPath,
    epoch: ++viewerState.semanticRefreshEpoch,
  };
}

export function semanticRefreshIsCurrent(path, epoch) {
  return !!path && epoch === viewerState.semanticRefreshEpoch && samePath(viewerState.currentModPath, path);
}

async function finishSemanticRefresh(path, epoch, { refreshPendingState } = {}) {
  if (!semanticRefreshIsCurrent(path, epoch)) return;
  if (refreshPendingState) {
    await refreshPendingState(path, () => semanticRefreshIsCurrent(path, epoch));
  }
  if (semanticRefreshIsCurrent(path, epoch)) void refreshHealthReport();
}

function handlersOrDefault(handlers = {}) {
  return {
    onPresentChange: handlers.onPresentChange || null,
    onToggleChange: handlers.onToggleChange || null,
    refreshPendingState: handlers.refreshPendingState || null,
    syncViewportControlPlacement: handlers.syncViewportControlPlacement || (() => {}),
  };
}

function applyControlSemanticResult(result, path, callbacks, change = {}) {
  const controls = result.controls || {};
  const state = result.state || {};
  viewerState.lastToggles = controls.toggles || {};
  setStateRules(state.rules || [], state.defaults || {}, {
    toggles: controls.toggles || {},
    menu: controls.menu || {},
  });
  buildTogglePanel(controls.toggles, {
    modPath: path,
    onChange: callbacks.onToggleChange,
  });
  buildMenuPanel(controls.menu, {
    modPath: path,
    readOnly: viewerState.currentSource?.readOnly,
    onChange: callbacks.onToggleChange,
  });
  const presentContext = {
    modPath: path,
    onChange: callbacks.onPresentChange,
  };
  if (Object.hasOwn(change, 'selectedPosition')) {
    presentContext.selectedPosition = change.selectedPosition;
    presentContext.applySelection = change.applySelection === true;
  }
  buildPresentPanel(controls.present, presentContext);
}

async function applyMeshSemanticResult(result, afterUpdate = null) {
  const update = updateMeshSemantics(result.meshes, {
    materialProfiles: result.material_profiles || {},
  });
  if (!update.success) {
    await alertDialog(
      t('errors.refreshSemantics', {
        detail: t('semanticRefresh.drawMismatch'),
      }),
    );
    return false;
  }
  refreshAutomaticTextureBoundaries();
  const assetResolution = result.asset_resolution || null;
  refreshMeshAssetDiagnostics(assetResolution);
  setAssetResolution(assetResolution);
  afterUpdate?.();
  refreshAll({
    force: { visibility: true, textures: true },
    additionalMeshes: update.materialChangedMeshes,
  });
  return true;
}

async function requestSemanticResult(path, epoch, request, errorKey) {
  let result;
  try {
    result = expandConditionTable(await request(path));
  } catch (error) {
    if (semanticRefreshIsCurrent(path, epoch)) {
      await alertDialog(t(errorKey, { detail: error }));
    }
    return null;
  }
  if (!semanticRefreshIsCurrent(path, epoch)) return null;
  if (result?.error) {
    await alertDialog(t(errorKey, { detail: result.error }));
    return null;
  }
  return result;
}

async function refreshSemantics(request, errorKey, handlers, applyResult) {
  const callbacks = handlersOrDefault(handlers);
  const { path, epoch } = beginSemanticRefresh();
  try {
    if (!path) return false;
    const result = await requestSemanticResult(path, epoch, request, errorKey);
    if (result === null) return false;
    return await applyResult(result, path, callbacks);
  } finally {
    await finishSemanticRefresh(path, epoch, callbacks);
  }
}

export function refreshPresentState(change = {}, handlers = {}) {
  return refreshControlsOnly(
    (currentPath) => window.pywebview.api.get_present_state(currentPath),
    'errors.refreshPresent',
    handlers,
    (result, path, callbacks) => {
      const context = { modPath: path, onChange: callbacks.onPresentChange };
      if (Object.hasOwn(change, 'selectedPosition')) {
        context.selectedPosition = change.selectedPosition;
        context.applySelection = change.applySelection === true;
      }
      buildPresentPanel(result.present, context);
      callbacks.syncViewportControlPlacement();
      return true;
    },
  );
}

export function refreshControlSemantics(handlers = {}) {
  return refreshControlsOnly(
    (currentPath) => window.pywebview.api.get_control_state(currentPath),
    'errors.refreshControls',
    handlers,
    (result, path, callbacks) => {
      applyControlSemanticResult(result, path, callbacks);
      callbacks.syncViewportControlPlacement();
      refreshAll();
      return true;
    },
  );
}

// A controls-only refresh can supersede a pending material preview. Reapply
// the staged choices against the latest state when the controls request ends.
async function refreshControlsOnly(...args) {
  const epoch = viewerState.semanticRefreshEpoch + 1;
  const path = viewerState.currentModPath;
  const result = await refreshSemantics(...args);
  if (semanticRefreshIsCurrent(path, epoch) && viewerState.pendingMaterialKinds) {
    await refreshMeshSemantics(args[2]);
  }
  return result;
}

async function refreshWithKinds(handlers, request, apply, previous = null, retry = false) {
  const choices = viewerState.pendingMaterialKinds || viewerState.transientMaterialKinds;
  const path = viewerState.currentModPath;
  const epoch = viewerState.semanticRefreshEpoch + 1;
  const result = await refreshSemantics(
    (currentPath) => request(currentPath, choices),
    'errors.refreshSemantics',
    handlers,
    (response, currentPath, callbacks) =>
      apply(response, currentPath, callbacks, () => {
        viewerState.transientMaterialKinds = choices;
        viewerState.pendingMaterialKinds = null;
      }),
  );
  if (!result && semanticRefreshIsCurrent(path, epoch) && viewerState.pendingMaterialKinds === choices) {
    viewerState.pendingMaterialKinds = previous;
    if ((previous || retry) && viewerState.pendingMaterialKinds) {
      await refreshMeshSemantics(handlers);
    }
  }
  return result;
}

export function refreshMeshSemantics(handlers = {}) {
  return refreshWithKinds(
    handlers,
    (path, choices) => window.pywebview.api.get_mesh_semantics(path, choices),
    (result, _path, _callbacks, commit) => applyMeshSemanticResult(result, commit),
  );
}

export function previewComponentMaterialKind(choice, handlers = {}) {
  const previous = viewerState.pendingMaterialKinds;
  const next = (previous || viewerState.transientMaterialKinds).filter(
    (item) => item.source !== choice.source || item.component !== choice.component,
  );
  next.push({
    source: choice.source,
    component: choice.component,
    kind: choice.kind,
  });
  viewerState.pendingMaterialKinds = next;
  const controls = viewerState.pendingSemanticControls;
  if (controls) return refreshSemanticState(controls.handlers, controls.change, previous);
  return refreshWithKinds(
    handlers,
    (path, choices) => window.pywebview.api.get_mesh_semantics(path, choices),
    (result, _path, _callbacks, commit) => applyMeshSemanticResult(result, commit),
    previous,
  );
}

export async function refreshSemanticState(handlers = {}, change = {}, previous = viewerState.pendingMaterialKinds) {
  const controls = { handlers, change };
  viewerState.pendingSemanticControls = controls;
  try {
    return await refreshWithKinds(
      handlers,
      (path, choices) => window.pywebview.api.get_semantic_state(path, choices),
      (result, path, callbacks, commit) =>
        applyMeshSemanticResult(result, () => {
          commit();
          applyControlSemanticResult(result, path, callbacks, change);
          callbacks.syncViewportControlPlacement();
        }),
      previous,
      true,
    );
  } finally {
    if (viewerState.pendingSemanticControls === controls) viewerState.pendingSemanticControls = null;
  }
}

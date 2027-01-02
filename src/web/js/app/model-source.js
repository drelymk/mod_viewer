// Source permissions and UI callbacks belong to the displayed source. Mesh
// construction consumes the same payload for every source.
import { viewerState } from './state.js';
import { stageAssetSectionRemoval } from './asset-texture-export.js';
import { isPackagePayload } from './package-mod.js';
import { preparePackagePreview } from './package-preview.js';
import { activeMeshes, removeMeshes } from '../mesh/visibility.js';
import { removeMeshPanelMeshes } from '../panels/mesh-panel.js';
import { requestRender } from '../scene/render-scheduler.js';
import {
  setPendingHumanoidRigMetadata,
  setPendingRigMetadata,
  setWeightRigAssetContext,
} from '../weight-rig/weight-rig-feature.js';

export function configureModelSource(payload, setSourceUi) {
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
  const assetRig = assetMode || packageMode;
  setWeightRigAssetContext(
    assetRig && payload.metadata?.asset?.rig_session ? { token: payload.metadata.asset.rig_session } : null,
  );
  setPendingRigMetadata(assetRig ? null : payload.metadata?.rig);
  setPendingHumanoidRigMetadata(assetRig ? null : payload.metadata?.rig);
  return {
    assetMode,
    packageMode,
    direct,
    sourceReadOnly,
    modelPath: assetMode || packageMode ? null : viewerState.currentModPath,
  };
}

export function modelPanelOptions(source, payload, handlers, removeModIni) {
  const { assetMode, sourceReadOnly } = source;
  const { onToggleChange, onPresentChange, onMaterialKindChanged, onReload } = handlers;
  return {
    onToggleChange: assetMode ? null : onToggleChange,
    onMaterialKindChanged: assetMode ? null : onMaterialKindChanged,
    texturePools: payload.texture_pools || {},
    assetResolution: payload.asset_resolution || null,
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
        ? (source) =>
            removeModIni(source, {
              onToggleChange,
              onPresentChange,
              onMaterialKindChanged,
              onReload,
            })
        : null,
    onAllMeshChangesApplied: assetMode ? null : onReload,
  };
}

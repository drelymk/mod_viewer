// Component texture propagation, lazy loading and viewer-only persistence.

import { poolLookup } from './mesh-texture-runs.js';
import { activeMeshes } from './mesh-state.js';
import { viewerState } from '../app/state.js';
import { usesPackedNormal } from './material-profile.js';
import { refreshHealthReport, setHealthReport } from '../panels/health-report.js';
import { bridgeReady, reportPersistenceFailure } from '../app/bridge.js';

export {
  clearTextureRunGroups,
  recomputeAllTextureRuns,
  recomputeTextureRuns,
  registerTextureRunGroup,
  unregisterTextureRunGroup,
} from './mesh-texture-runs.js';

export function saveTextureState(modPath) {
  if (viewerState.currentSource?.kind === 'asset' || viewerState.currentSource?.readOnly === true) return;
  if (!modPath) return;
  const state = {};
  const lookup = poolLookup();
  for (const mesh of activeMeshes) {
    let texKey;
    let manual = false;
    if (mesh.userData.manualTexOverride !== undefined) {
      texKey = mesh.userData.manualTexOverride;
      manual = true;
    } else if (mesh.userData.automaticTextureBoundary && !mesh.userData.textureHighlightDisabled) {
      texKey = mesh.userData.resolvedTexKey;
    }
    if (!texKey) continue;
    const option = lookup(mesh.userData.texturePool, texKey)[0];
    // Removing an option also removes its persisted highlight.
    if (!option) continue;
    const savedState = {
      tex_key: texKey,
      label: option.label,
      manual,
      normal_data: option.normal_data || null,
      light_map: option.light_map || null,
      material_map: option.material_map || null,
      emission_map: option.emission_map || null,
      normal_data_manual: !!option.normal_data_manual,
      light_map_manual: !!option.light_map_manual,
      material_map_manual: !!option.material_map_manual,
      emission_map_manual: !!option.emission_map_manual,
    };
    if (!usesPackedNormal(mesh.material)) {
      savedState.normal_map = option.normal_map || null;
      savedState.normal_map_manual = !!option.normal_map_manual;
    }
    state[mesh.userData.metadataKey] = savedState;
  }
  const request = bridgeReady()
    .then((api) => api.save_mesh_textures(modPath, state))
    .then((result) => {
      if (result?.error) throw new Error(result.error);
      if (viewerState.currentModPath === modPath) {
        setHealthReport(null);
        void refreshHealthReport({ force: true });
      }
      return result;
    });
  request.catch(reportPersistenceFailure);
  return request;
}

// Ordered texture propagation belongs to mesh state, not panel rendering.

import { setMeshTextureState } from './mesh-factory.js';
import { usesPackedNormal } from './material-profile.js';

const textureRunGroups = new Set();

function automaticBoundaryIdentity(mesh) {
  const data = mesh.userData;
  const variants = data.textureVariants || [];
  if (!data.defaultTexKey && !variants.length && !data.assetTextureDefaultExplicit) return null;
  return JSON.stringify({
    defaultKey: data.defaultTexKey || null,
    variants: variants.map((variant) => ({ conditions: variant?.conditions || [], tex_key: variant?.tex_key || null })),
  });
}

export function recomputeAutomaticTextureBoundaries(groupMeshes) {
  let previous = null;
  for (const mesh of groupMeshes) {
    const identity = automaticBoundaryIdentity(mesh);
    mesh.userData.automaticTextureBoundary = identity !== null && identity !== previous;
    if (identity !== null) previous = identity;
  }
}

export function refreshAutomaticTextureBoundaries() {
  textureRunGroups.forEach(recomputeAutomaticTextureBoundaries);
}

function resolvedMapsFor(mesh) {
  return {
    ...normalMapsFor(mesh, {
      normal_map: mesh.userData.resolvedNormalMapKey,
      normal_data: mesh.userData.resolvedNormalDataKey,
    }),
    light_map: mesh.userData.resolvedLightMapKey,
    material_map: mesh.userData.resolvedMaterialMapKey,
    emission_map: mesh.userData.resolvedEmissionMapKey,
  };
}

function normalMapsFor(mesh, option) {
  if (usesPackedNormal(mesh.material)) {
    return {
      normal_map: null,
      normal_data: option?.normal_data || null,
    };
  }
  return {
    normal_map: option?.normal_map || null,
    normal_data: option?.normal_data || null,
  };
}

export function registerTextureRunGroup(groupMeshes) {
  if (groupMeshes) textureRunGroups.add(groupMeshes);
}

export function unregisterTextureRunGroup(groupMeshes) {
  textureRunGroups.delete(groupMeshes);
}

export function clearTextureRunGroups() {
  textureRunGroups.clear();
}

export function poolLookup() {
  const indexes = new Map();
  return (pool, key) => {
    if (!pool) return [];
    if (!indexes.has(pool)) {
      const index = new Map();
      for (const option of pool) {
        const key = option.tex_key;
        if (!index.has(key)) index.set(key, []);
        index.get(key).push(option);
      }
      indexes.set(pool, index);
    }
    return indexes.get(pool).get(key) || [];
  };
}

/** Reconcile one ordered component texture run after its texture state changes. */
export function recomputeTextureRuns(groupMeshes, { render = true, lookup = poolLookup() } = {}) {
  let activeKey = null;
  let activeMaps = null;
  const changedMeshes = new Set();
  for (const mesh of groupMeshes) {
    let resolvedMaps;
    if (mesh.userData.manualTexOverride !== undefined) {
      activeKey = mesh.userData.manualTexOverride;
      const option = lookup(mesh.userData.texturePool, activeKey)[0];
      activeMaps = option
        ? {
            ...normalMapsFor(mesh, option),
            light_map: option.light_map || null,
            material_map: option.material_map || null,
            emission_map: option.emission_map || null,
          }
        : null;
    } else if (mesh.userData.automaticTextureBoundary && !mesh.userData.textureHighlightDisabled) {
      // Automatic boundaries use the live resolved diffuse and propagate only
      // until the next boundary in this ordered component.
      activeKey = mesh.userData.resolvedTexKey;
      const diffuseKeys = new Set(
        [
          activeKey,
          mesh.userData.defaultTexKey,
          ...(mesh.userData.textureVariants || []).map((variant) => variant.tex_key),
        ].filter(Boolean),
      );
      resolvedMaps = resolvedMapsFor(mesh);
      const fields = Object.entries(resolvedMaps);
      for (const diffuse of diffuseKeys)
        for (const option of lookup(mesh.userData.texturePool, diffuse)) {
          for (const [field, key] of fields) {
            if (option[`${field}_manual`]) continue;
            if (key) option[field] = key;
            else delete option[field];
          }
        }
      activeMaps = null;
    }
    // The opacity map belongs to the draw itself, never to a diffuse option.
    const maps = {
      ...(activeMaps || resolvedMaps || resolvedMapsFor(mesh)),
      opacity_map: mesh.userData.resolvedOpacityMapKey,
    };
    if (setMeshTextureState(mesh, { diffuse: activeKey, ...maps }, { render })) {
      changedMeshes.add(mesh);
    }
  }
  return changedMeshes;
}

/** Reconcile all registered component runs after a texture-dirty refresh. */
export function recomputeAllTextureRuns({ render = true } = {}) {
  const changedMeshes = new Set();
  const lookup = poolLookup();
  for (const groupMeshes of textureRunGroups) {
    for (const mesh of recomputeTextureRuns(groupMeshes, { render, lookup })) {
      changedMeshes.add(mesh);
    }
  }
  return changedMeshes;
}

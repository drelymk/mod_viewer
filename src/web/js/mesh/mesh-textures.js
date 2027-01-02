import {
  textureUsers,
  clearTextureUsers,
  trackTextureUser,
  detachTextureUser,
  forgetTextureKey,
} from './texture-users.js';
import * as THREE from 'three';
import {
  getGameMaterialSources,
  updateGameMaterialTextures,
  usesLightMapMask,
  usesOpacityMask,
} from './material-profile.js';
import { getMeshView } from './mesh-view-bindings.js';
import { loadDDSTexture, reloadDDSTexture } from '../textures/dds-loader.js';
import { clearDDSPreviews } from '../textures/dds-preview.js';
import { requestRender } from '../scene/render-scheduler.js';
import { oversizedTexture } from '../textures/gpu-limits.js';
import { splitTextureKey } from '../textures/texture-key.js';
import { irisKeys, irisSlots } from './iris.js';
import { claimMeshMaterial, faceSdfKey, isMaterialShared, normalStrength, packedFeatures } from './material-sharing.js';
import { syncMaterialFeatures } from './material-evidence.js';

// Textures arrive as data URIs or same-origin localhost URLs keyed by name;
// loaders are cached so several meshes sharing a texture share one GPU upload.
let registry = {};
const loaders = {};
const readyTextures = new Set();
const failedTextures = new Set();
const reloadTokens = new Map();
const previewIdentities = new Map();
const pendingTextureLoads = new Map();

// Wait only for textures already requested by visible meshes, without making
// hidden maps eager or changing the texture pipeline's concurrency.
export async function waitForModelTextures(isCurrent) {
  while (isCurrent() && pendingTextureLoads.size) {
    await Promise.all([...pendingTextureLoads.values()].map((load) => load.promise));
  }
}
// all: every authored map; diffuse-normal: color + the material's actual
// normal source; diffuse: color only; none: flat colour.
let textureMode = 'all';

function disposeTexture(texture) {
  texture?.dispose?.();
}

export function setTextures(textures) {
  for (const load of pendingTextureLoads.values()) load.finish();
  clearDDSPreviews();
  registry = {};
  for (const [key, uri] of Object.entries(textures || {})) {
    if (splitTextureKey(key)) registry[key] = uri;
  }
  for (const key of Object.keys(loaders)) {
    disposeTexture(loaders[key]);
    delete loaders[key];
  }
  failedTextures.clear();
  readyTextures.clear();
  reloadTokens.clear();
  previewIdentities.clear();
  clearTextureUsers();
}

/** Merge one texture into the shared registry without touching the rest --
 * used when the user adds a texture via the per-component picker (see
 * web/js/panels/mesh-panel.js). View-only/session-scoped: never reaches the ini. */
export function addTexture(key, uri) {
  if (!splitTextureKey(key)) return false;
  pendingTextureLoads.get(key)?.finish();
  const previousSource = getTexturePreviewSource(key);
  if (previousSource) clearDDSPreviews(previousSource);
  previewIdentities.set(key, {});
  registry[key] = uri;
  disposeTexture(loaders[key]);
  delete loaders[key];
  readyTextures.delete(key);
  failedTextures.delete(key);
  reloadTokens.delete(key);
  forgetTextureKey(key);
  return true;
}

export function removeTextures(keys) {
  let removed = 0;
  for (const key of keys || []) {
    if (!Object.hasOwn(registry, key)) continue;
    pendingTextureLoads.get(key)?.finish();
    clearDDSPreviews(getTexturePreviewSource(key));
    delete registry[key];
    disposeTexture(loaders[key]);
    delete loaders[key];
    readyTextures.delete(key);
    failedTextures.delete(key);
    reloadTokens.delete(key);
    previewIdentities.delete(key);
    forgetTextureKey(key);
    removed += 1;
  }
  return removed;
}

/** Reload only baked textures while preserving registry users and bindings. */
function reloadUri(uri, token) {
  if (typeof uri !== 'string' || uri.startsWith('data:')) return uri;
  const hashIndex = uri.indexOf('#');
  const base = hashIndex < 0 ? uri : uri.slice(0, hashIndex);
  const hash = hashIndex < 0 ? '' : uri.slice(hashIndex);
  const separator = base.includes('?') ? (base.endsWith('?') || base.endsWith('&') ? '' : '&') : '?';
  return `${base}${separator}reload=${token}${hash}`;
}

function loadPngReload(key, uri, requestUri, oldTexture, token, keepOld) {
  return new Promise((resolve, reject) => {
    let replacement;
    let loadedBeforeAssignment = false;
    let errorBeforeAssignment = null;
    const finishReady = () => {
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        disposeTexture(replacement);
        resolve(false);
        return;
      }
      if (oversizedTexture(replacement)) {
        finishError(new Error('Texture exceeds the GPU maximum texture size.'));
        return;
      }
      loaders[key] = replacement;
      readyTextures.add(key);
      failedTextures.delete(key);
      if (oldTexture && oldTexture !== replacement) {
        disposeTexture(oldTexture);
      }
      handleTextureReady(key, replacement, uri);
      resolve(true);
    };
    const finishError = (error) => {
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        disposeTexture(replacement);
        resolve(false);
        return;
      }
      if (keepOld && oldTexture && loaders[key] === oldTexture && readyTextures.has(key)) {
        reject(error);
        return;
      }
      loaders[key] = replacement;
      handleTextureError(key, replacement, uri);
      reject(error);
    };
    const onLoad = () => {
      if (!replacement) {
        loadedBeforeAssignment = true;
        return;
      }
      finishReady();
    };
    const onError = (error) => {
      if (!replacement) {
        errorBeforeAssignment = error;
        return;
      }
      finishError(error);
    };
    replacement = new THREE.TextureLoader().load(requestUri, onLoad, undefined, onError);
    replacement.colorSpace = splitTextureKey(key)?.role === 'diffuse' ? THREE.SRGBColorSpace : THREE.NoColorSpace;
    if (!keepOld) loaders[key] = replacement;
    if (loadedBeforeAssignment) finishReady();
    if (errorBeforeAssignment) finishError(errorBeforeAssignment);
  });
}

function reloadNativeTexture(key, uri, requestUri, texture, token) {
  return new Promise((resolve, reject) => {
    let errorHandled = false;
    const onLoad = () => {
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        resolve(false);
        return;
      }
      handleTextureReady(key, texture, uri);
      resolve(true);
    };
    const onError = (error) => {
      errorHandled = true;
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        resolve(false);
        return;
      }
      handleTextureError(key, texture, uri);
      reject(error);
    };
    reloadDDSTexture(
      texture,
      requestUri,
      onLoad,
      onError,
      () => reloadTokens.get(key) === token && registry[key] === uri,
    ).catch((error) => {
      if (!errorHandled) reject(error);
    });
  });
}

function loadNativeReload(key, uri, requestUri, token) {
  return new Promise((resolve, reject) => {
    let texture;
    let loadedBeforeAssignment = false;
    let errorBeforeAssignment = false;
    const finishReady = () => {
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        disposeTexture(texture);
        resolve(false);
        return;
      }
      handleTextureReady(key, texture, uri);
      resolve(true);
    };
    const finishError = (error) => {
      if (reloadTokens.get(key) !== token || registry[key] !== uri) {
        disposeTexture(texture);
        resolve(false);
        return;
      }
      handleTextureError(key, texture, uri);
      reject(error);
    };
    texture = loadDDSTexture(
      requestUri,
      () => {
        if (!texture) loadedBeforeAssignment = true;
        else finishReady();
      },
      (error) => {
        if (!texture) errorBeforeAssignment = error || new Error('DDS load failed');
        else finishError(error);
      },
    );
    loaders[key] = texture;
    if (loadedBeforeAssignment) finishReady();
    if (errorBeforeAssignment) finishError(errorBeforeAssignment);
  });
}

export function reloadTextures(keys, { force = false } = {}) {
  const users = new Set();
  const reloads = [];
  for (const key of keys || []) {
    if (!Object.hasOwn(registry, key)) continue;
    clearDDSPreviews(getTexturePreviewSource(key));
    previewIdentities.set(key, {});
    for (const mesh of textureUsers(key)) users.add(mesh);
    const uri = registry[key];
    const token = (reloadTokens.get(key) || 0) + 1;
    reloadTokens.set(key, token);
    const oldTexture = loaders[key];
    const nativeDDS = isDDSUri(uri);
    if (nativeDDS) {
      reloads.push(
        oldTexture?.isCompressedTexture || oldTexture?.isDataTexture
          ? reloadNativeTexture(key, uri, force ? reloadUri(uri, token) : uri, oldTexture, token)
          : loadNativeReload(key, uri, force ? reloadUri(uri, token) : uri, token),
      );
      continue;
    }

    const requestUri = reloadUri(uri, token);
    if (!force) {
      disposeTexture(oldTexture);
      delete loaders[key];
      readyTextures.delete(key);
      failedTextures.delete(key);
    }
    reloads.push(loadPngReload(key, uri, requestUri, force ? oldTexture : null, token, force));
  }
  return Promise.all(reloads).then((results) => {
    if ([...users].some((mesh) => mesh.visible)) requestRender();
    return { users: users.size, reloaded: results.filter(Boolean).length };
  });
}

export function hasTexture(key) {
  return !!(splitTextureKey(key) && registry[key] && !failedTextures.has(key));
}

/** Published source for on-demand inspection, including in-place texture reloads. */
export function getTexturePreviewSource(key) {
  const uri = registry[key];
  return uri ? (reloadTokens.has(key) ? reloadUri(uri, reloadTokens.get(key)) : uri) : null;
}

/** Replacement identity also changes when a publication reuses its URL. */
export function getTexturePreviewIdentity(key) {
  return previewIdentities.get(key);
}

/** Inspection can borrow an already uploaded texture without owning its lifetime. */
export function getReadyTextureForPreview(key) {
  return readyTextures.has(key) ? loaders[key] : null;
}

function primePendingTexture(mesh, role, texture) {
  claimMeshMaterial(mesh);
  updateGameMaterialTextures(
    mesh,
    { [role]: texture },
    {
      pending: { [role]: true },
    },
  );
}

function handleTextureReady(key, texture, uri) {
  // A manual replacement or a newer model may have evicted this request
  // before the browser reported success. Do not revive the stale texture or
  // mark the replacement as ready.
  if (registry[key] !== uri || loaders[key] !== texture) {
    disposeTexture(texture);
    return;
  }
  if (oversizedTexture(texture)) {
    handleTextureError(key, texture, uri);
    return;
  }
  readyTextures.add(key);
  failedTextures.delete(key);
  texture.wrapS = THREE.RepeatWrapping;
  texture.wrapT = THREE.RepeatWrapping;
  texture.needsUpdate = true;
  for (const mesh of [...textureUsers(key)]) bindMeshTextures(mesh);
}

function handleTextureError(key, texture, uri) {
  // A manual replacement or a newer model may have evicted this request
  // before the browser reported its failure. Do not mark the replacement as
  // unavailable in that case.
  if (registry[key] !== uri || loaders[key] !== texture) {
    disposeTexture(texture);
    return;
  }
  // Read the size before disposal; it explains the failure to the user.
  const oversized = oversizedTexture(texture);
  readyTextures.delete(key);
  failedTextures.add(key);
  if (loaders[key] === texture) delete loaders[key];
  disposeTexture(texture);
  for (const mesh of [...textureUsers(key)]) bindMeshTextures(mesh);
  window.dispatchEvent(
    new CustomEvent('mod-viewer-texture-load-error', {
      detail: { key, oversized },
    }),
  );
}

export function isDDSUri(uri) {
  return typeof uri === 'string' && /\.dds(?:[?#]|$)/i.test(uri);
}

function getTexture(mesh, key, { prime = true } = {}) {
  const parsed = splitTextureKey(key);
  if (!parsed || !registry[key]) return null;
  trackTextureUser(mesh, key);
  if (failedTextures.has(key)) return null;
  if (!loaders[key]) {
    const uri = registry[key];
    const nativeDDS = isDDSUri(uri);
    const requestUri = uri;
    let texture;
    let failedBeforeAssignment = false;
    let readyBeforeAssignment = false;
    let resolveLoad;
    const load = {
      promise: new Promise((resolve) => {
        resolveLoad = resolve;
      }),
      finish() {
        if (pendingTextureLoads.get(key) === load) pendingTextureLoads.delete(key);
        resolveLoad();
      },
    };
    pendingTextureLoads.set(key, load);
    const onError = () => {
      load.finish();
      if (!texture) {
        failedBeforeAssignment = true;
        return;
      }
      handleTextureError(key, texture, uri);
    };
    const onReady = () => {
      load.finish();
      if (!texture) {
        readyBeforeAssignment = true;
        return;
      }
      handleTextureReady(key, texture, uri);
    };
    if (nativeDDS) {
      texture = loadDDSTexture(requestUri, onReady, onError);
    } else {
      texture = new THREE.TextureLoader().load(requestUri, onReady, undefined, onError);
    }
    texture.colorSpace = parsed.role === 'diffuse' ? THREE.SRGBColorSpace : THREE.NoColorSpace;
    loaders[key] = texture;
    if (failedBeforeAssignment) {
      handleTextureError(key, texture, uri);
    }
    if (readyBeforeAssignment) {
      handleTextureReady(key, texture, uri);
    }
  }
  if (prime && !readyTextures.has(key) && loaders[key]) {
    const texture = loaders[key];
    const uri = registry[key];
    queueMicrotask(() => {
      if (registry[key] === uri && loaders[key] === texture && !readyTextures.has(key) && !failedTextures.has(key)) {
        if (textureUsers(key).has(mesh)) primePendingTexture(mesh, parsed.role, texture);
      }
    });
  }
  return readyTextures.has(key) ? loaders[key] : null;
}

// Readiness changes only update bindings. Material selection happens before binding.
export function bindMeshTextures(mesh, { render = true } = {}) {
  detachTextureUser(mesh);
  syncMaterialFeatures(mesh);
  claimMeshMaterial(mesh);
  const requestTextures = mesh.visible !== false && mesh.userData.textureRequestsDeferred !== true;
  // A hidden mesh requests nothing; it must not clear the maps its visible sharers show.
  if (!requestTextures && isMaterialShared(mesh)) return false;
  const showDiffuse = textureMode !== 'none';
  const showMaterialMaps = textureMode === 'all';
  const showNormal = showMaterialMaps || textureMode === 'diffuse-normal';
  const gameMaterialSources = getGameMaterialSources(mesh.material);
  const usePackedSource = (role) => showMaterialMaps && gameMaterialSources.has(role);
  const normalSource = mesh.material?.userData?.gameMaterial?.normalSource || 'normal_map';
  const texture = (key, auxiliaryKey) => {
    if (!requestTextures) return null;
    if (key) return getTexture(mesh, key);
    return auxiliaryKey ? getTexture(mesh, auxiliaryKey, { prime: false }) : null;
  };
  const map = showDiffuse ? texture(mesh.userData.texKey) : null;
  // Hold alpha-dependent package sections out of the draw until the mask is ready.
  // Keep mesh.visible intact so lazy requests, visibility and selection still work.
  if (mesh.userData.pendingAlpha) {
    const key = mesh.userData.texKey;
    const waiting = showDiffuse && !map && !failedTextures.has(key) && mesh.userData.manualTexOverride === undefined;
    mesh.geometry.setDrawRange(0, waiting ? 0 : Infinity);
    if (map || failedTextures.has(key)) mesh.userData.pendingAlpha = false;
  }
  const packed = showMaterialMaps && map ? packedFeatures(mesh) : null;
  const normalMap =
    showNormal && normalSource === 'normal_map' ? texture(mesh.userData.normalMapKey, packed?.normalKey) : null;
  const normalData =
    usePackedSource('normal_data') ||
    (showNormal && normalSource === 'normal_data' && gameMaterialSources.has('normal_data'))
      ? texture(mesh.userData.normalDataKey)
      : null;
  // A light-map see-through mask needs the light map whenever textures show, not only with material maps.
  const lightMap =
    usePackedSource('light_map') || (showDiffuse && usesLightMapMask(mesh.material))
      ? texture(mesh.userData.lightMapKey, packed?.lightKey)
      : null;
  const materialMap = usePackedSource('material_map') ? texture(mesh.userData.materialMapKey) : null;
  const emissionMap = usePackedSource('emission_map') ? texture(mesh.userData.emissionMapKey) : null;
  // An effects mask is the part's own coverage, needed whenever textures show, not only with material maps.
  const opacityMap = showDiffuse && usesOpacityMask(mesh.material) ? texture(mesh.userData.opacityMapKey) : null;
  // The SDF uses a linear light-map registration, but priming that role
  // would overwrite the mesh's independent authored light map.
  const faceKey = requestTextures && showMaterialMaps && map && faceSdfKey(mesh);
  const iris = mesh.material?.userData?.gameMaterial?.iris;
  const auxiliary = {};
  const portrait = mesh.material?.userData?.gameMaterial?.portrait;
  if (portrait) {
    const proof = mesh.userData.materialFeatures;
    const kind = portrait.layer === 'face' ? 'face' : 'eye';
    const allowed =
      requestTextures &&
      showMaterialMaps &&
      map &&
      proof?.portrait &&
      mesh.userData.materialKind === kind &&
      (!mesh.userData.materialKindOverride || mesh.userData.materialKindOverride === kind);
    auxiliary.portraitEnabled = !!allowed;
    for (const slot of Object.keys(mesh.material.userData.gameMaterial.bindings)) {
      if (!['glint', 'eye_mask', 'specular', 'expression', 'occlusion', 'transition', 'glow', 'matcap'].includes(slot))
        continue;
      const key = allowed && proof.textures[slot];
      auxiliary[slot] = key && hasTexture(key) ? getTexture(mesh, key, { prime: false }) : null;
    }
  }
  const surface = mesh.material?.userData?.gameMaterial?.surface;
  if (surface) {
    const proof = mesh.userData.materialFeatures;
    const allowed = requestTextures && showMaterialMaps && map && proof?.surface;
    const slots = [...(surface.hair?.slots || []), ...(surface.relief?.slots || [])];
    if (surface.masked_band) slots.push(...surface.masked_band.slots);
    if (surface.highlights) slots.push(...surface.highlights.slots);
    if (surface.packed) slots.push(...surface.packed.slots);
    if (surface.matcap) slots.push('matcap');
    for (const slot of slots) {
      const key = allowed && proof.textures?.[slot];
      auxiliary[slot] = key && hasTexture(key) ? getTexture(mesh, key, { prime: false }) : null;
    }
  }
  if (iris) {
    const keys = requestTextures && showMaterialMaps && map && irisKeys(mesh);
    const ready = keys && Object.values(keys).every(hasTexture);
    for (const slot of irisSlots(iris)) {
      auxiliary[slot] = ready ? getTexture(mesh, keys[slot], { prime: false }) : null;
    }
  }
  const changed = updateGameMaterialTextures(mesh, {
    ...auxiliary,
    packed,
    diffuse: map,
    rampEnabled: showMaterialMaps && !!map,
    normal_map: normalMap,
    normal_data: normalData,
    light_map: lightMap,
    material_map: materialMap,
    emission_map: emissionMap,
    opacity_map: opacityMap,
    face_sdf: faceKey ? getTexture(mesh, faceKey, { prime: false }) : null,
    normal_map_strength: normalSource === 'normal_map' ? normalStrength(mesh) : 1,
    normal_map_y_sign: mesh.userData.normalMapYSign ?? -1,
  });
  if (!changed) return false;
  getMeshView(mesh)?.onTextureChanged?.();
  if (render && mesh.visible) requestRender();
  return true;
}

export function setTextureMode(mode) {
  textureMode = mode;
}

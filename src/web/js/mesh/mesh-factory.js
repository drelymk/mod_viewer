// Building Three.js meshes from payload entries, plus the texture registry.

import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../textures/decode.js';
import {
  createGameMaterial,
  getGameMaterialSources,
  updateGameMaterialTextures,
  usesLightMapMask,
  usesOpacityMask,
  usesPackedNormal,
} from './material-profile.js';
import { syncMeshColorAdjustment } from './mesh-color-session.js';
import { getMeshView } from './mesh-view-bindings.js';
import { loadDDSTexture, reloadDDSTexture } from '../textures/dds-loader.js';
import { clearDDSPreviews } from '../textures/dds-preview.js';
import { requestRender } from '../scene/render-scheduler.js';
import { oversizedTexture } from '../textures/gpu-limits.js';
import { splitTextureKey } from '../textures/texture-key.js';
import { blendFromPayload } from './blend-state.js';
import { attachBlendLayers } from './blend-layers.js';
import { irisKeys, irisSlots } from './iris.js';
import { claimMeshMaterial, faceSdfKey, isMaterialShared, normalStrength, packedFeatures } from './material-sharing.js';

// Textures arrive as data URIs or same-origin localhost URLs keyed by name;
// loaders are cached so several meshes sharing a texture share one GPU upload.
let registry = {};
const loaders = {};
const readyTextures = new Set();
const failedTextures = new Set();
const textureUsers = new Map();
let meshKeys = new WeakMap();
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
  textureUsers.clear();
  meshKeys = new WeakMap();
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
    for (const mesh of textureUsers.get(key) || []) users.add(mesh);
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

function forgetTextureKey(key) {
  for (const mesh of textureUsers.get(key) || []) meshKeys.get(mesh)?.delete(key);
  textureUsers.delete(key);
}

export function detachTextureUser(mesh) {
  for (const key of meshKeys.get(mesh) || []) {
    const users = textureUsers.get(key);
    users?.delete(mesh);
    if (!users?.size) textureUsers.delete(key);
  }
  meshKeys.delete(mesh);
}

function trackTextureUser(mesh, key) {
  if (!meshKeys.has(mesh)) meshKeys.set(mesh, new Set());
  meshKeys.get(mesh).add(key);
  let users = textureUsers.get(key);
  if (!users) {
    users = new Set();
    textureUsers.set(key, users);
  }
  users.add(mesh);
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
  for (const mesh of [...(textureUsers.get(key) || [])]) refreshMeshTexture(mesh);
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
  for (const mesh of [...(textureUsers.get(key) || [])]) refreshMeshTexture(mesh);
  window.dispatchEvent(new CustomEvent('mod-viewer-texture-load-error', { detail: { key, oversized } }));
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
        if (meshKeys.get(mesh)?.has(key)) primePendingTexture(mesh, parsed.role, texture);
      }
    });
  }
  return readyTextures.has(key) ? loaders[key] : null;
}

export function syncMaterialFeatures(mesh) {
  const evidence = mesh.userData.materialEvidence;
  const bindings = evidence?.bindings;
  mesh.userData.materialFeatures =
    bindings &&
    (bindings.tex_key ?? null) === (mesh.userData.texKey ?? null) &&
    (bindings.light_map_key ?? null) === (mesh.userData.lightMapKey ?? null) &&
    (!Object.hasOwn(bindings, 'material_map_key') || bindings.material_map_key === mesh.userData.materialMapKey) &&
    (!Object.hasOwn(bindings, 'normal_data_key') ||
      (bindings.normal_data_key ?? null) === (mesh.userData.normalDataKey ?? null)) &&
    (bindings.normal_map_key ?? null) === (mesh.userData.normalMapKey ?? null)
      ? evidence
      : null;
}

/** Bind whatever diffuse map the mesh currently wants, honouring the global
 * textures on/off switch. Falls back to the name-guessed flat colour, which is
 * also what an untextured mesh has always shown. */
export function refreshMeshTexture(mesh, { render = true } = {}) {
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
    showNormal && normalSource === 'normal_map' && mesh.userData.normalMapEnabled !== false
      ? texture(mesh.userData.normalMapKey, packed?.normalKey)
      : null;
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
    auxiliary.appearanceEnabled =
      !!allowed &&
      (!mesh.userData.materialKindOverride || mesh.userData.materialKindOverride === mesh.userData.materialKind);
    for (const config of [surface.material_regions, surface.shadow_response, surface.surface_decal]) {
      for (const slot of config?.slots || []) {
        if (auxiliary.appearanceEnabled) slots.push(slot);
        else auxiliary[slot] = null;
      }
    }
    if (surface.masked_band) slots.push(...surface.masked_band.slots);
    if (surface.archive) slots.push(...surface.archive.slots);
    if (surface.unity) slots.push(...surface.unity.slots);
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

/** Keep authored normals at the neutral shape and derive normals only for a
 * shape whose positions have actually changed. */
export function updateGeometryNormals(mesh, deformed) {
  const normal = mesh.geometry.attributes.normal;
  const baseNormals = mesh.userData.baseNormals;
  if (!deformed && baseNormals && normal && normal.array.length === baseNormals.length) {
    normal.array.set(baseNormals);
    normal.needsUpdate = true;
    return;
  }
  if (!computeIndexedVertexNormals(mesh.geometry)) mesh.geometry.computeVertexNormals();
}

/** Typed-array equivalent of three's indexed computeVertexNormals: the same
 * face order, float32 accumulation and normalization, without per-vertex
 * Vector3 traffic. Returns false when the geometry needs three's general path. */
function computeIndexedVertexNormals(geometry) {
  const position = geometry.attributes.position;
  const normal = geometry.attributes.normal;
  const index = geometry.index;
  const plain = (attribute) => attribute && !attribute.isInterleavedBufferAttribute && attribute.itemSize === 3;
  if (!index || !plain(position) || !plain(normal) || normal.array.length !== position.array.length) return false;
  const p = position.array;
  const n = normal.array;
  const faces = index.array;
  n.fill(0);
  for (let face = 0; face + 2 < faces.length; face += 3) {
    const a = faces[face] * 3;
    const b = faces[face + 1] * 3;
    const c = faces[face + 2] * 3;
    const bx = p[b];
    const by = p[b + 1];
    const bz = p[b + 2];
    const cbx = p[c] - bx;
    const cby = p[c + 1] - by;
    const cbz = p[c + 2] - bz;
    const abx = p[a] - bx;
    const aby = p[a + 1] - by;
    const abz = p[a + 2] - bz;
    const nx = cby * abz - cbz * aby;
    const ny = cbz * abx - cbx * abz;
    const nz = cbx * aby - cby * abx;
    n[a] += nx;
    n[a + 1] += ny;
    n[a + 2] += nz;
    n[b] += nx;
    n[b + 1] += ny;
    n[b + 2] += nz;
    n[c] += nx;
    n[c + 1] += ny;
    n[c + 2] += nz;
  }
  for (let offset = 0; offset < n.length; offset += 3) {
    const x = n[offset];
    const y = n[offset + 1];
    const z = n[offset + 2];
    const inverse = 1 / (Math.sqrt(x * x + y * y + z * z) || 1);
    n[offset] = x * inverse;
    n[offset + 1] = y * inverse;
    n[offset + 2] = z * inverse;
  }
  normal.needsUpdate = true;
  return true;
}

/** Update the complete resolved texture state with one material refresh. */
export function setMeshTextureState(mesh, state, { render = true } = {}) {
  mesh.userData.texKey = state.diffuse || null;
  mesh.userData.normalMapKey = usesPackedNormal(mesh.material) ? null : state.normal_map || null;
  if (Object.hasOwn(state, 'normal_data')) {
    mesh.userData.normalDataKey = state.normal_data || null;
  }
  mesh.userData.lightMapKey = state.light_map || null;
  mesh.userData.materialMapKey = state.material_map || null;
  mesh.userData.emissionMapKey = state.emission_map || null;
  mesh.userData.opacityMapKey = state.opacity_map || null;
  const textureChanged = refreshMeshTexture(mesh, { render: false });
  const colorChanged = syncMeshColorAdjustment(mesh, { render: false });
  if (render && (textureChanged || colorChanged) && mesh.visible) {
    requestRender();
  }
  return textureChanged || colorChanged;
}

export function activateMeshTextures(mesh, { render = true } = {}) {
  mesh.userData.textureRequestsDeferred = false;
  return refreshMeshTexture(mesh, { render });
}

export function buildMesh(name, data, materialProfile = null, options = {}) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(decodeF32(data.pos), 3));
  if (data.uv) {
    const uv = new THREE.BufferAttribute(decodeF32(data.uv), 2);
    geo.setAttribute('uv', uv);
    for (const [index, reference] of Object.entries(data.extra_uvs || {})) {
      if (!/^[1-3]$/.test(index)) continue;
      const values = decodeF32(reference);
      if (values.length === uv.array.length) geo.setAttribute('uv' + index, new THREE.BufferAttribute(values, 2));
    }
  }
  if (data.vertex_colors) {
    const packed = decodeU32(data.vertex_colors);
    if (packed.length !== geo.attributes.position.count) throw new Error('Invalid vertex color count.');
    const colors = new Uint8Array(packed.buffer, packed.byteOffset, packed.byteLength);
    geo.setAttribute('authoredColor', new THREE.BufferAttribute(colors, 4, true));
  }
  geo.setIndex(new THREE.BufferAttribute(decodeU32(data.idx), 1));

  if (data.normal) {
    geo.setAttribute('normal', new THREE.BufferAttribute(decodeF32(data.normal), 3));
  } else {
    geo.computeVertexNormals();
  }

  const fallback = 0xcccccc;
  // How the part is see-through (blend-state.js). A masked part's see-through mask is a channel of its own light
  // map or diffuse, so it has nothing of its own to load.
  const blend = blendFromPayload(data);
  const mat = createGameMaterial(materialProfile, fallback, {
    hasUv: !!data.uv,
    blend,
    ramp: data.shading_ramp,
    portrait: data.material_features?.portrait,
    surface: data.material_features?.surface,
    iris: data.material_features?.iris,
    faceSdf: data.material_features?.features?.includes('face_sdf'),
  });

  const mesh = new THREE.Mesh(geo, mat);
  mesh.userData.basePositions = new Float32Array(geo.attributes.position.array);
  // Keep immutable rest positions for the primary geometry-fitted humanoid
  // control rig and its binding diagnostics.
  mesh.userData.humanoidRestPositions = mesh.userData.basePositions;
  mesh.userData.baseNormals = data.normal ? new Float32Array(geo.attributes.normal.array) : null;
  mesh.userData.hasAuthoredNormals = !!data.normal;
  mesh.userData.skinningAvailable = data.skinning_available === true;
  mesh.userData.pendingAlpha =
    data.texture_pending === true && (data.blend_mode === 'masked' || data.blend_mode === 'translucent');
  // Weightless Asset parts join only when an extracted rig proves their native weights.
  mesh.userData.rigAttachmentAvailable = data.rig_attachment_available === true;
  mesh.userData.shapeTargets = (data.shape_targets || []).map((target) => ({
    var: target.var,
    mode: target.mode,
    positions: new Float32Array(decodeF32(target.pos)),
    lowPositions: target.low_pos ? new Float32Array(decodeF32(target.low_pos)) : null,
  }));
  mesh.userData.texKey = data.tex_key || null;
  // The draw's own resolved default (core/geometry/mesh_builder.py's per-draw
  // tex_key) -- what an unselected mesh falls back to once no toggle-driven
  // texture_variants condition matches (see visibility.js's
  // applyTextureVariant). Immutable; setMeshTextureState updates the stable
  // binding state without rebuilding the material.
  mesh.userData.defaultTexKey = data.tex_key || null;
  const authoredNormalMapKey = data.normal_map_key || null;
  mesh.userData.normalMapKey = usesPackedNormal(mat) ? null : authoredNormalMapKey;
  mesh.userData.normalDataKey = data.normal_data_key || null;
  mesh.userData.lightMapKey = data.light_map_key || null;
  mesh.userData.materialMapKey = data.material_map_key || null;
  mesh.userData.emissionMapKey = data.emission_map_key || null;
  mesh.userData.opacityMapKey = data.opacity_map_key || null;
  mesh.userData.materialEvidence = data.material_features || null;
  mesh.userData.materialKind = data.material_kind || 'unknown';
  mesh.userData.materialKindReliable = data.material_kind_reliable === true;
  mesh.userData.materialKindReason = data.material_kind_reason || '';
  mesh.userData.materialKindOverride = data.material_kind_override || null;
  mesh.userData.component = data.component || null;
  mesh.userData.materialProfileId = data.material_profile_id || 'none';
  mesh.userData.materialProfile = materialProfile;
  // The authored blend survives material replacement (profile swaps rebuild the material from it).
  mesh.userData.blend = blend;
  mesh.userData.shadingRamp = data.shading_ramp;
  mesh.userData.normalMapEnabled = data.normal_map_enabled !== false;
  mesh.userData.normalMapYSign = Number.isFinite(data.normal_map_y_sign) ? data.normal_map_y_sign : -1;
  // Keep the authored normal-map default even while a packed profile hides
  // it. A later profile swap may need to restore that role in place.
  mesh.userData.defaultNormalMapKey = authoredNormalMapKey;
  mesh.userData.defaultNormalDataKey = mesh.userData.normalDataKey;
  mesh.userData.defaultLightMapKey = mesh.userData.lightMapKey;
  mesh.userData.defaultMaterialMapKey = mesh.userData.materialMapKey;
  mesh.userData.defaultEmissionMapKey = mesh.userData.emissionMapKey;
  mesh.userData.defaultOpacityMapKey = mesh.userData.opacityMapKey;
  mesh.userData.fallbackColor = fallback;
  mesh.userData.textureRequestsDeferred = options.deferTextureRequests === true;
  // Model meshes with equal material inputs draw with one material (material-sharing.js).
  mesh.userData.sharesMaterial = true;
  mesh.castShadow = mesh.receiveShadow = true;
  attachBlendLayers(mesh);
  try {
    refreshMeshTexture(mesh);
    return mesh;
  } catch (error) {
    detachTextureUser(mesh);
    throw error;
  }
}

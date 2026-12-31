// Copy-on-write sharing of game materials between model meshes.
//
// Three.js builds a material's node graph once per material instance, so a mod
// that splits one textured surface into many draws would otherwise build the same
// shaders once per draw. Meshes whose material construction and material inputs
// (texture keys, normal-map settings, color adjustment) are equal render
// identically, so they share one material. Before a mesh's own state is written
// to its material, `claimMeshMaterial` moves it to the material of its current
// inputs: an existing group's, the one it already holds when it is the only user,
// or a copy. Groups stay alive while the model is loaded, so switching a toggle
// back reuses already-built shaders.

import { studioRoughness } from './character-lighting.js';
import { prepareFaceCoordinates } from './face-frame.js';
import { normalizeColorAdjustment, isNeutralColorAdjustment } from './color-adjustment.js';
import {
  cloneGameMaterial,
  copyGameMaterialRenderModes,
  copyGameMaterialTextures,
  disposeGameMaterial,
} from './material-profile.js';
import { irisKeys } from './iris.js';
import { syncBlendLayers } from './blend-layers.js';
import { syncLoosePartMaterial } from './loose-parts.js';

const INPUT_FIELDS = [
  'texKey',
  'normalMapKey',
  'normalDataKey',
  'lightMapKey',
  'materialMapKey',
  'emissionMapKey',
  'opacityMapKey',
];

// Material inputs -> the group material that renders them.
const groups = new Map();
// Group material -> its key and the meshes currently drawing with it.
const members = new Map();
// Mesh -> the group material it joined.
const memberships = new WeakMap();
const profileIds = new WeakMap();
let nextProfileId = 1;

function profileId(profile) {
  if (!profile || typeof profile !== 'object') return null;
  let id = profileIds.get(profile);
  if (!id) {
    id = nextProfileId++;
    profileIds.set(profile, id);
  }
  return id;
}

export function faceSdfKey(mesh) {
  const { materialFeatures: proof, materialKind, materialKindOverride } = mesh.userData;
  const kind = proof?.portrait?.layer === 'iris' ? 'eye' : 'face';
  if (
    proof?.portrait &&
    proof.features?.includes('face_sdf') &&
    materialKind === kind &&
    (!materialKindOverride || materialKindOverride === kind)
  ) {
    const shadow = proof.textures.face_sdf;
    return shadow?.startsWith('light_map::') ? shadow : null;
  }
  const key = proof?.textures?._FaceSdfMap;
  return mesh.userData.materialProfile?.texture_api === 'gimi' &&
    materialKind === 'face' &&
    (!materialKindOverride || materialKindOverride === 'face') &&
    proof?.features?.includes('face_sdf') &&
    key?.startsWith('light_map::')
    ? key
    : null;
}

// A proven auxiliary key does not change the user's primary texture choice.
// Only live evidence can supply it, including after a toggle or semantic refresh.
export function packedFeatures(mesh) {
  const { materialFeatures: proof, materialProfile, materialKind, materialKindOverride } = mesh.userData;
  if (materialProfile?.texture_api !== 'gimi' || !proof?.features) return null;
  const has = (feature) => proof.features.includes(feature);
  const hair = has('hair_map') && materialKind === 'hair';
  if (
    materialKindOverride &&
    !(hair && materialKindOverride === 'hair') &&
    !(has('layered_iris') && materialKindOverride === 'eye') &&
    !(has('face_sdf') && materialKindOverride === 'face') &&
    !((has('shell') || has('crystal')) && materialKindOverride === 'special')
  )
    return null;
  const light = proof.textures?._LightMapTex;
  const normal = proof.textures?._BumpMap;
  const lightKey = hair && light?.startsWith('light_map::') ? light : null;
  const normalKey = has('normal_b_id') && normal?.startsWith('normal_map::') ? normal : null;
  if (!lightKey && !normalKey) return null;
  return { lightKey, normalKey, hair: !!lightKey };
}

export function normalStrength(mesh) {
  const { materialFeatures: proof, normalMapKey } = mesh.userData;
  const scale = proof?.normal_strength;
  return normalMapKey &&
    proof?.textures?._BumpMap === normalMapKey &&
    proof.features?.includes('normal_strength') &&
    Number.isFinite(scale) &&
    scale >= 0 &&
    scale <= 2
    ? scale
    : 1;
}

function sharingKey(mesh, material) {
  const source = material.userData.gameMaterialSource;
  const data = mesh.userData;
  const color = normalizeColorAdjustment(data.colorAdjustment);
  return JSON.stringify([
    material.type,
    profileId(source.profile),
    source.fallbackColor ?? null,
    source.hasUv,
    studioRoughness(data),
    !!mesh.geometry?.attributes.faceCoord,
    !!mesh.geometry?.attributes.faceDistance,
    packedFeatures(mesh),
    source.portrait,
    source.portrait && [data.materialFeatures?.textures, data.materialKind, data.materialKindOverride],
    source.surface,
    source.surface && [
      data.materialFeatures?.textures,
      data.materialKindOverride,
      data.materialKindOverride && data.materialKind,
    ],
    source.iris,
    irisKeys(mesh),
    source.faceSdf,
    faceSdfKey(mesh),
    source.blend ?? null,
    source.ramp,
    ...INPUT_FIELDS.map((field) => data[field] || null),
    data.normalMapEnabled !== false,
    data.normalMapYSign ?? -1,
    normalStrength(mesh),
    isNeutralColorAdjustment(color) ? null : color,
  ]);
}

function shareable(mesh, material) {
  return (
    mesh.userData?.sharesMaterial === true &&
    !!(material?.userData?.gameMaterial && material.userData.gameMaterialSource)
  );
}

function leave(mesh) {
  const material = memberships.get(mesh);
  memberships.delete(mesh);
  members.get(material)?.users.delete(mesh);
  return material;
}

// A material disposed by any path leaves its group, so nothing joins a disposed material.
function forget({ target: material }) {
  const entry = members.get(material);
  if (entry && groups.get(entry.key) === material) groups.delete(entry.key);
  members.delete(material);
  material.removeEventListener('dispose', forget);
}

function join(mesh, material, key) {
  let entry = members.get(material);
  if (!entry) {
    entry = { key, users: new Set() };
    members.set(material, entry);
    material.addEventListener('dispose', forget);
  }
  if (entry.key !== key) {
    if (groups.get(entry.key) === material) groups.delete(entry.key);
    entry.key = key;
  }
  groups.set(key, material);
  entry.users.add(mesh);
  memberships.set(mesh, material);
}

function retained(material) {
  const entry = members.get(material);
  return !!entry && (entry.users.size > 0 || groups.get(entry.key) === material);
}

function disposeMaterial(material) {
  disposeGameMaterial(material);
  material.dispose(); // fires `forget` for a group member
}

function displayMaterial(mesh, material) {
  mesh.material = material;
  syncBlendLayers(mesh);
  syncLoosePartMaterial(mesh);
}

/**
 * Return the material `mesh` may write its own state to, moving the mesh to the
 * material shared by meshes with the same inputs first. Call it after the mesh's
 * inputs changed and before writing them. Meshes that own their material (not
 * built as model meshes) and non-game materials (debug views) keep theirs.
 */
export function claimMeshMaterial(mesh) {
  const material = mesh?.material;
  if (!mesh || !shareable(mesh, material)) return material;
  prepareFaceCoordinates(mesh);
  const key = sharingKey(mesh, material);
  const joined = memberships.get(mesh);
  if (joined === material && members.get(material)?.key === key) return material;
  if (joined !== undefined) leave(mesh);
  const group = groups.get(key);
  if (group === material) {
    join(mesh, material, key);
    return material;
  }
  if (group) {
    // A group no mesh draws with missed texture reloads and viewer-wide mode changes;
    // take what this mesh shows. A drawn group is already current.
    if (!members.get(group)?.users.size) {
      copyGameMaterialTextures(material, group);
      copyGameMaterialRenderModes(material, group);
    }
    displayMaterial(mesh, group);
    join(mesh, group, key);
    // A material nothing keeps was this mesh's own: a newly built or replaced one.
    if (!retained(material)) disposeMaterial(material);
    return group;
  }
  if (!members.get(material)?.users.size) {
    join(mesh, material, key);
    return material;
  }
  const copy = cloneGameMaterial(material);
  displayMaterial(mesh, copy);
  join(mesh, copy, key);
  return copy;
}

/** Whether other meshes draw with `mesh`'s material, so writes would reach them too. */
export function isMaterialShared(mesh) {
  const material = mesh?.material;
  return memberships.get(mesh) === material && (members.get(material)?.users.size ?? 0) > 1;
}

/** Release `material` from `mesh`; dispose it when no mesh or group keeps it. */
export function releaseMeshMaterial(mesh, material = mesh?.material) {
  if (!material) return;
  if (memberships.get(mesh) === material) leave(mesh);
  if (retained(material)) return;
  disposeMaterial(material);
}

/** Dispose every group material; call once the model's meshes have released theirs. */
export function disposeSharedMaterials() {
  for (const material of [...members.keys()]) disposeMaterial(material);
  groups.clear();
}

/** Material sharing counts for benchmarks and diagnostics. */
export function getMaterialSharingStats() {
  let users = 0;
  for (const entry of members.values()) users += entry.users.size;
  return { groups: groups.size, materials: members.size, users };
}

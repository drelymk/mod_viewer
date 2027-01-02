// Active meshes and the mod control state resolved onto their rendering data.

import {
  invalidateCharacterShadowGeometry,
  invalidateCharacterShadowVisibility,
  forgetModelMeshes as forgetSceneModelMeshes,
  resetCharacterShadows,
  scene,
  resetModelOrientation,
} from '../scene/scene.js';
import { dnfSatisfied, getControlValue } from '../editing/control-state.js';
import { updateFaceSeams } from './face-seam.js';
import {
  claimMeshMaterial,
  disposeSharedMaterials,
  releaseMeshMaterial,
  restoreMeshMaterial,
} from './material-sharing.js';
import { detachTextureUser, refreshMeshTexture, setMeshTextureState, updateGeometryNormals } from './mesh-factory.js';
import { materialStateFields, replacementInputs, replaceMeshMaterial } from './mesh-material-state.js';
import { clearMaterialProfiles, stageMaterialProfiles } from './material-profiles.js';
import { liveMaterialSelection, materialState } from './material-evidence.js';
import { bindMeshTextures } from './mesh-textures.js';
import { matchesMaterialConstruction } from './material-construction.js';
import {
  clearTextureRunGroups,
  recomputeAllTextureRuns,
  refreshAutomaticTextureBoundaries,
} from './mesh-texture-runs.js';
import { attachOutline, detachOutline } from '../scene/outline-renderer.js';
import { detachBlendLayers, syncBlendLayers } from './blend-layers.js';
import { initializeMeshRenderModes } from '../scene/render-modes.js';
import { requestRender } from '../scene/render-scheduler.js';
import { notifyMeshStateChanged } from './mesh-state-events.js';
import { wakeAnimationRuntime } from './animation-runtime.js';
import {
  clearLooseParts,
  getLooseParts,
  getLoosePartSource,
  isLoosePart,
  setLoosePartTopologyCleanup,
} from './loose-parts.js';
import {
  disposeSkinningExperiment,
  getSkinningBaseMaterial,
  destroyModelPhysicsSession,
  registerSkinningMesh,
  refreshSkinningAfterShapeChanges,
  withSkinningBaseMaterial,
} from '../weight-rig/weight-rig-feature.js';

export const activeMeshes = [];

export function refreshFaceSeams() {
  updateFaceSeams(activeMeshes, (mesh) =>
    withSkinningBaseMaterial(mesh, () => {
      claimMeshMaterial(mesh).needsUpdate = true;
      syncBlendLayers(mesh);
    }),
  );
}

const controlDependencies = new WeakMap();
let isolation = null;
let rigAnimationMeshes = null;

/** Playback filters effective visibility without changing eyes, controls or isolation. */
export function setRigAnimationMeshes(meshes) {
  if (rigAnimationMeshes === meshes) return;
  rigAnimationMeshes = meshes;
  const changed = activeMeshes.flatMap((mesh) => [mesh, ...getLooseParts(mesh)]);
  for (const mesh of changed) applyMeshVisibility(mesh, { notify: false, render: false });
  notifyMeshStateChanged(changed);
  requestRender();
}

export function isMeshIsolationActive() {
  return isolation !== null;
}

/** One temporary filter; manual visibility and control state remain authoritative. */
export function setMeshIsolation(meshes) {
  isolation = meshes?.length ? new Set(meshes) : null;
  const changed = activeMeshes.flatMap((mesh) => [mesh, ...getLooseParts(mesh)]);
  for (const mesh of changed) applyMeshVisibility(mesh, { notify: false, render: false });
  notifyMeshStateChanged(changed);
  window.dispatchEvent(new CustomEvent('mod-viewer-isolation-changed'));
  requestRender();
}

export function clearMeshIsolation() {
  if (isolation) setMeshIsolation(null);
}

setLoosePartTopologyCleanup(clearMeshIsolation);

/** Eye controls describe the underlying choice, including while filtered out. */
export function meshUnderlyingVisible(mesh) {
  return mesh.userData.manualVisible !== false;
}

function isolationIncludes(mesh) {
  if (!isolation || isolation.has(mesh)) return true;
  const source = getLoosePartSource(mesh);
  return source ? isolation.has(source) : getLooseParts(mesh).some((part) => isolation.has(part));
}

// These fields all follow the same variants -> default -> resolved -> current
// lifecycle. Keep role-specific rendering policy below this mechanical table.
export const TEXTURE_ROLE_FIELDS = Object.freeze([
  {
    role: 'diffuse',
    variants: 'textureVariants',
    payloadVariants: 'texture_variants',
    default: 'defaultTexKey',
    payloadDefault: 'tex_key',
    resolved: 'resolvedTexKey',
    current: 'texKey',
  },
  {
    role: 'normal_map',
    variants: 'normalMapVariants',
    payloadVariants: 'normal_map_variants',
    default: 'defaultNormalMapKey',
    payloadDefault: 'normal_map_key',
    resolved: 'resolvedNormalMapKey',
    current: 'normalMapKey',
  },
  {
    role: 'normal_data',
    variants: 'normalDataVariants',
    payloadVariants: 'normal_data_variants',
    default: 'defaultNormalDataKey',
    payloadDefault: 'normal_data_key',
    resolved: 'resolvedNormalDataKey',
    current: 'normalDataKey',
  },
  {
    role: 'light_map',
    variants: 'lightMapVariants',
    payloadVariants: 'light_map_variants',
    default: 'defaultLightMapKey',
    payloadDefault: 'light_map_key',
    resolved: 'resolvedLightMapKey',
    current: 'lightMapKey',
  },
  {
    role: 'material_map',
    variants: 'materialMapVariants',
    payloadVariants: 'material_map_variants',
    default: 'defaultMaterialMapKey',
    payloadDefault: 'material_map_key',
    resolved: 'resolvedMaterialMapKey',
    current: 'materialMapKey',
  },
  {
    role: 'emission_map',
    variants: 'emissionMapVariants',
    payloadVariants: 'emission_map_variants',
    default: 'defaultEmissionMapKey',
    payloadDefault: 'emission_map_key',
    resolved: 'resolvedEmissionMapKey',
    current: 'emissionMapKey',
  },
  {
    role: 'opacity_map',
    variants: 'opacityMapVariants',
    payloadVariants: 'opacity_map_variants',
    default: 'defaultOpacityMapKey',
    payloadDefault: 'opacity_map_key',
    resolved: 'resolvedOpacityMapKey',
    current: 'opacityMapKey',
  },
]);

/** Add every variable referenced by an existing DNF condition structure. */
export function variablesFromConditions(conditions, variables = new Set()) {
  for (const group of conditions || []) {
    for (const condition of group || []) {
      if (condition?.var) variables.add(condition.var);
    }
  }
  return variables;
}

function variablesFromVariants(variants, variables) {
  for (const variant of variants || []) {
    variablesFromConditions(variant?.conditions, variables);
  }
}

/** Lazily derive the control categories that can affect one mesh. */
export function dependenciesFor(mesh) {
  let dependencies = controlDependencies.get(mesh);
  if (dependencies) return dependencies;

  const visibility = variablesFromConditions(mesh.userData?.conditions);
  const textures = new Set();
  for (const { variants } of TEXTURE_ROLE_FIELDS) {
    variablesFromVariants(mesh.userData?.[variants], textures);
  }
  const shapes = new Set((mesh.userData?.shapeTargets || []).map((target) => target?.var).filter(Boolean));
  dependencies = { visibility, textures, shapes };
  controlDependencies.set(mesh, dependencies);
  return dependencies;
}

export function invalidateControlDependencies(mesh) {
  controlDependencies.delete(mesh);
}

function disposeMesh(mesh) {
  detachTextureUser(mesh);
  clearLooseParts(mesh);
  disposeSkinningExperiment(mesh);
  detachOutline(mesh);
  detachBlendLayers(mesh);
  scene.remove(mesh);
  mesh.geometry?.dispose?.();
  const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  materials.forEach((material) => releaseMeshMaterial(mesh, material));
}

export function resetMeshes({ preserveModelOrientation = false } = {}) {
  isolation = null;
  rigAnimationMeshes = null;
  window.dispatchEvent(new CustomEvent('mod-viewer-isolation-changed'));
  // Release source-level physics participants before their member geometry is
  // disposed. This keeps teardown callbacks on live meshes.
  destroyModelPhysicsSession();
  activeMeshes.forEach(disposeMesh);
  disposeSharedMaterials();
  clearMaterialProfiles();
  activeMeshes.length = 0;
  clearTextureRunGroups();
  resetModelOrientation({ preserveRotation: preserveModelOrientation });
  resetCharacterShadows();
  requestRender();
}

export function addMesh(mesh, conditions, sources, textureVariants, materialVariants = {}) {
  mesh.userData.manualVisible = true;
  mesh.userData.loadedVisible = true;
  mesh.userData.manuallyToggled = false;
  mesh.userData.conditions = conditions || [];
  mesh.userData.sources = sources || [];
  mesh.userData.textureVariants = textureVariants || [];
  mesh.userData.normalMapVariants = materialVariants.normal_map || [];
  mesh.userData.normalDataVariants = materialVariants.normal_data || [];
  mesh.userData.lightMapVariants = materialVariants.light_map || [];
  mesh.userData.materialMapVariants = materialVariants.material_map || [];
  mesh.userData.emissionMapVariants = materialVariants.emission_map || [];
  mesh.userData.opacityMapVariants = materialVariants.opacity_map || [];
  // The texture selected by the INI under the current control state. Ordered
  // component texture runs may still make a following mesh inherit it.
  mesh.userData.resolvedTexKey = mesh.userData.defaultTexKey;
  // undefined = automatic; string = a sticky manual selection.
  mesh.userData.manualTexOverride = undefined;
  initializeMeshRenderModes(mesh);
  attachOutline(mesh);
  scene.add(mesh);
  activeMeshes.push(mesh);
  registerSkinningMesh(mesh);
  applyTextureVariant(mesh);
}

export function removeMesh(mesh) {
  return !!mesh && removeMeshes([mesh]).length > 0;
}

export function removeMeshes(meshes) {
  const targets = new Set(meshes);
  const removed = activeMeshes.filter((mesh) => targets.has(mesh));
  if (!removed.length) return removed;
  clearMeshIsolation();
  removed.forEach(disposeMesh);
  let next = 0;
  for (const mesh of activeMeshes) if (!targets.has(mesh)) activeMeshes[next++] = mesh;
  activeMeshes.length = next;
  forgetSceneModelMeshes(removed);
  refreshFaceSeams();
  return removed;
}

export function removeAssetFillMeshes() {
  const removed = removeMeshes(activeMeshes.filter((mesh) => mesh.userData.assetFill === true));
  if (removed.length) requestRender();
  return removed.length;
}

export function resetMeshVisibility() {
  clearMeshIsolation();
  const changed = [];
  activeMeshes.forEach((mesh) => {
    mesh.userData.manualVisible = mesh.userData.loadedVisible !== false;
    mesh.userData.manuallyToggled = false;
    const parts = getLooseParts(mesh);
    for (const part of parts) {
      part.userData.manualVisible = true;
      part.userData.manuallyToggled = false;
    }
    for (const target of [mesh, ...parts]) {
      applyMeshVisibility(target, { notify: false, render: false });
      changed.push(target);
    }
  });
  notifyMeshStateChanged(changed);
  requestRender();
}

const SEMANTIC_SNAPSHOT_FIELDS = [
  'conditions',
  'sources',
  'source',
  'component',
  'identity',
  ...TEXTURE_ROLE_FIELDS.flatMap(({ variants, default: defaultField, current, resolved }) => [
    variants,
    defaultField,
    current,
    resolved,
  ]),
  'assetEntry',
  ...materialStateFields,
];

function snapshotMeshSemantics(mesh) {
  const values = {};
  for (const field of SEMANTIC_SNAPSHOT_FIELDS) {
    values[field] = mesh.userData[field];
  }
  return { mesh, values };
}

function restoreMeshSemantics(snapshot) {
  Object.assign(snapshot.mesh.userData, snapshot.values);
}

/** Replace draw visibility, texture and material semantics without reloading. */
export function updateMeshSemantics(semantics, { materialProfiles = {} } = {}) {
  const next = semantics || {};
  const semanticMeshes = activeMeshes.filter((mesh) => mesh.userData.assetFill !== true);
  const keys = semanticMeshes.map((mesh) => mesh.userData.semanticKey);
  if (keys.some((key) => !next[key]) || Object.keys(next).length !== keys.length) {
    return { success: false, materialChangedMeshes: [] };
  }
  const identityMismatch = semanticMeshes.some((mesh) => {
    const currentKey = mesh.userData.identity?.key;
    const nextKey = next[mesh.userData.semanticKey]?.identity?.key;
    return currentKey && nextKey && currentKey !== nextKey;
  });
  if (identityMismatch) {
    return { success: false, materialChangedMeshes: [] };
  }

  let stagedProfiles, updates;
  try {
    stagedProfiles = stageMaterialProfiles(materialProfiles);
    const lookup = (id) => {
      const profile = stagedProfiles.profiles[id];
      if (id && id !== 'none' && !profile) throw Error('Missing material profile');
      return profile || null;
    };
    updates = semanticMeshes.map((mesh) => {
      const semantic = next[mesh.userData.semanticKey];
      if (!Object.hasOwn(semantic, 'material_profile_id')) return { mesh, semantic };
      const state = materialState(semantic, lookup(semantic.material_profile_id), {
        sourceProfile: lookup(semantic.material_source_profile_id),
        baseProfile: lookup(semantic.material_base_profile_id),
      });
      if (!Object.hasOwn(semantic, 'material_features')) state.materialEvidence = mesh.userData.materialEvidence;
      Object.assign(state, liveMaterialSelection(mesh, state));
      const profile = state.materialProfile;
      const inputs = replacementInputs(mesh, profile, state);
      const reuse = matchesMaterialConstruction(getSkinningBaseMaterial(mesh), profile, inputs);
      return { mesh, semantic, state, inputs: reuse ? null : inputs };
    });
  } catch (error) {
    console.error('Could not resolve refreshed material construction', error);
    return { success: false, materialChangedMeshes: [] };
  }
  const snapshots = semanticMeshes.map(snapshotMeshSemantics);
  const materialChangedMeshes = [];
  const rebind = [];
  const replacements = [];
  try {
    updates.forEach(({ mesh, semantic, state, inputs }) => {
      mesh.userData.conditions = semantic.conditions || [];
      mesh.userData.sources = semantic.sources || [];
      if (Object.hasOwn(semantic, 'source')) {
        mesh.userData.source = semantic.source;
      }
      if (Object.hasOwn(semantic, 'component')) {
        mesh.userData.component = semantic.component;
      }
      if (Object.hasOwn(semantic, 'identity')) {
        mesh.userData.identity = semantic.identity || null;
      }
      for (const { variants, payloadVariants } of TEXTURE_ROLE_FIELDS) {
        mesh.userData[variants] = semantic[payloadVariants] || [];
      }
      for (const { default: defaultField, payloadDefault } of TEXTURE_ROLE_FIELDS) {
        if (Object.hasOwn(semantic, payloadDefault)) {
          mesh.userData[defaultField] = semantic[payloadDefault] || null;
        }
      }
      const assetEntry = { ...(mesh.userData.assetEntry || {}) };
      for (const field of ['asset_binding', 'texture_resolution', 'asset_slot_evidence']) {
        if (Object.hasOwn(semantic, field)) assetEntry[field] = semantic[field];
        else delete assetEntry[field];
      }
      mesh.userData.assetEntry = assetEntry;
      if (inputs) {
        const replacement = withSkinningBaseMaterial(mesh, () =>
          replaceMeshMaterial(mesh, state.materialProfile, state, {
            render: false,
            disposeOld: false,
            inputs,
          }),
        );
        replacements.push({ mesh, oldMaterial: replacement.oldMaterial });
        materialChangedMeshes.push(mesh);
      } else if (state && Object.keys(state).some((key) => mesh.userData[key] !== state[key])) {
        Object.assign(mesh.userData, state);
        rebind.push(mesh);
        materialChangedMeshes.push(mesh);
      }
      invalidateControlDependencies(mesh);
    });
    for (const mesh of rebind) {
      withSkinningBaseMaterial(mesh, () => bindMeshTextures(mesh, { render: false }));
    }
    refreshFaceSeams();
  } catch (error) {
    console.error('Could not apply mesh semantic material update', error);
    snapshots.forEach(restoreMeshSemantics);
    for (const { mesh, oldMaterial } of replacements.reverse()) {
      withSkinningBaseMaterial(mesh, () => {
        restoreMeshMaterial(mesh, oldMaterial);
      });
    }
    for (const mesh of rebind) {
      try {
        withSkinningBaseMaterial(mesh, () => bindMeshTextures(mesh, { render: false }));
      } catch (restoreError) {
        console.error('Could not refresh restored mesh textures', restoreError);
      }
    }
    return { success: false, materialChangedMeshes: [] };
  }
  stagedProfiles.commit();
  replacements.forEach(({ mesh, oldMaterial }) => releaseMeshMaterial(mesh, oldMaterial));
  return { success: true, materialChangedMeshes };
}

/** Refresh committed Asset defaults without replacing newer live choices. */
export function updateAssetTextureDefaults(assignments) {
  for (const mesh of activeMeshes) {
    const roles = assignments[mesh.userData.semanticKey];
    if (!roles || mesh.userData.assetFill) continue;
    for (const { role, default: defaultField, resolved, payloadDefault } of TEXTURE_ROLE_FIELDS) {
      if (!Object.hasOwn(roles, role)) continue;
      mesh.userData[defaultField] = roles[role];
      mesh.userData[resolved] = roles[role];
      mesh.userData.assetEntry = {
        ...mesh.userData.assetEntry,
        [payloadDefault]: roles[role],
      };
      if (role === 'diffuse') mesh.userData.assetTextureDefaultExplicit = true;
    }
  }
  refreshAutomaticTextureBoundaries();
}

/** Pin or clear one mesh's highlighted diffuse. */
export function setManualTexOverride(mesh, value, { notify = true } = {}) {
  mesh.userData.manualTexOverride = value;
  applyTextureVariant(mesh);
  if (notify) notifyMeshStateChanged([mesh]);
  requestRender();
}

export function conditionsSatisfied(mesh) {
  return dnfSatisfied(mesh.userData.conditions);
}

export function applyTextureVariant(mesh, { render = true } = {}) {
  const previous = TEXTURE_ROLE_FIELDS.flatMap(({ resolved, current }) => [
    mesh.userData[resolved],
    mesh.userData[current],
  ]);
  const resolve = (variants, fallback) => {
    variants = variants || [];
    const variant = variants.findLast
      ? variants.findLast((item) => dnfSatisfied(item.conditions))
      : [...variants].reverse().find((item) => dnfSatisfied(item.conditions));
    return variant ? variant.tex_key : fallback;
  };
  for (const { variants, default: defaultField, resolved } of TEXTURE_ROLE_FIELDS) {
    mesh.userData[resolved] = resolve(mesh.userData[variants], mesh.userData[defaultField]);
  }
  const textureState = {};
  for (const { role, resolved } of TEXTURE_ROLE_FIELDS) {
    textureState[role] =
      role === 'diffuse' && mesh.userData.manualTexOverride !== undefined
        ? mesh.userData.manualTexOverride
        : mesh.userData[resolved];
  }
  const materialChanged = setMeshTextureState(mesh, textureState, { render });
  const next = TEXTURE_ROLE_FIELDS.flatMap(({ resolved, current }) => [
    mesh.userData[resolved],
    mesh.userData[current],
  ]);
  return materialChanged || next.some((value, index) => !Object.is(value, previous[index]));
}

// Manual visibility stays authoritative until a wired visibility control changes
// or an explicit reset/reload replaces it.
export function applyMeshVisibility(mesh, { notify = true, render = true } = {}) {
  const previous = mesh.visible;
  mesh.visible =
    meshUnderlyingVisible(mesh) &&
    isolationIncludes(mesh) &&
    (!rigAnimationMeshes || rigAnimationMeshes.has(getLoosePartSource(mesh) || mesh));
  const changed = previous !== mesh.visible;
  const owner = getLoosePartSource(mesh) || mesh;
  if (changed && owner.userData.animationState) wakeAnimationRuntime();
  if (changed && mesh.visible && owner.visible && owner.userData.textureRequestsDeferred !== true) {
    refreshMeshTexture(owner, { render: false });
  }
  if (changed) invalidateCharacterShadowVisibility({ request: render });
  if (notify) notifyMeshStateChanged([mesh]);
  if (render) requestRender();
  return changed;
}

/** Set viewer visibility without changing the authored control state. */
export function setManualMeshVisibility(mesh, visible, options) {
  mesh.userData.manualVisible = visible;
  mesh.userData.manuallyToggled = isLoosePart(mesh) || visible !== conditionsSatisfied(mesh);
  return applyMeshVisibility(mesh, options);
}

/** Rebuild one mesh's shaped geometry. Callers refresh the Weight rig and
 * character shadows once for the whole batch of changed meshes. */
function applyShapeTargets(mesh) {
  const targets = mesh.userData.shapeTargets || [];
  if (!targets.length) return false;
  const controlValues = targets.map((target) => getControlValue(target.var) ?? 0);
  const previous = mesh.userData.shapeControlValues;
  if (previous?.length === controlValues.length && controlValues.every((value, index) => value === previous[index]))
    return false;
  mesh.userData.shapeControlValues = controlValues;

  const attr = mesh.geometry.attributes.position;
  const base = mesh.userData.basePositions;
  attr.array.set(base);
  const midpointTargets = targets.filter((target) => target.mode === 'midpoint_pair');
  for (const target of targets) {
    const weight = Number(getControlValue(target.var) ?? 0);
    if (!Number.isFinite(weight)) continue;
    if (target.mode === 'midpoint_pair') {
      const endpoint = weight <= 0.5 ? target.lowPositions : target.positions;
      // Preserve the shader's endpoint extrapolation. Independently-shaped
      // midpoint targets are averaged, so each uses a 0..2 delta factor.
      const factor = weight <= 0.5 ? 2 - weight * 4 : weight * 4 - 2;
      const divisor = midpointTargets.length || 1;
      for (let index = 0; index < attr.array.length; index++) {
        const shaped = base[index] + (endpoint[index] - base[index]) * factor;
        attr.array[index] += (shaped - base[index]) / divisor;
      }
      continue;
    }
    if (weight === 0) continue;
    for (let index = 0; index < attr.array.length; index++) {
      attr.array[index] += (target.positions[index] - base[index]) * weight;
    }
  }
  const deformed = attr.array.some((value, index) => value !== base[index]);
  attr.needsUpdate = true;
  updateGeometryNormals(mesh, deformed);
  mesh.geometry.computeBoundingBox();
  mesh.geometry.computeBoundingSphere();
  // Shape targets define the rest geometry for semantic fitting. Capture it
  // before the Weight runtime re-baselines or applies any pose/Physics state.
  mesh.userData.humanoidRestPositions = deformed ? new Float32Array(attr.array) : base;
  const normal = mesh.geometry.attributes.normal;
  if (normal) {
    mesh.userData.humanoidRestNormals = new Float32Array(normal.array);
  }
  return true;
}

function intersects(left, right) {
  for (const value of left) if (right.has(value)) return true;
  return false;
}

/** Apply only mesh categories affected by the final control-state diff. */
export function refreshMeshes(options) {
  const { changedVariables = new Set(), force = {}, additionalMeshes = [] } = options;
  const changed = changedVariables instanceof Set ? changedVariables : new Set(changedVariables || []);
  const visibilityForced = force.visibility === true;
  const texturesForced = force.textures === true;
  const shapesForced = force.shapes === true;
  const normalMeshes = activeMeshes.filter((mesh) => mesh.userData.assetFill !== true);
  const textureDirty =
    texturesForced || normalMeshes.some((mesh) => intersects(dependenciesFor(mesh).textures, changed));
  // A control refresh can reveal a mesh before its conditional variant and
  // ordered component run have settled. Suppress requests across that whole
  // transaction so only the final visible binding reaches the loader.
  const requestDeferred = (textureDirty ? normalMeshes : []).filter(
    (mesh) => mesh.userData.textureRequestsDeferred !== true,
  );
  requestDeferred.forEach((mesh) => {
    mesh.userData.textureRequestsDeferred = true;
  });
  const changedMeshes = new Set();
  for (const mesh of additionalMeshes || []) {
    if (activeMeshes.includes(mesh)) changedMeshes.add(mesh);
  }
  let visibilityChanged = false;
  let texturesChanged = false;
  let shapesChanged = false;
  const shapedMeshes = [];

  try {
    for (const mesh of activeMeshes) {
      const dependencies = dependenciesFor(mesh);
      const needsVisibility = visibilityForced || intersects(dependencies.visibility, changed);
      if (needsVisibility) {
        mesh.userData.manualVisible = conditionsSatisfied(mesh);
        mesh.userData.manuallyToggled = false;
        visibilityChanged =
          applyMeshVisibility(mesh, {
            notify: false,
            render: false,
          }) || visibilityChanged;
        changedMeshes.add(mesh);
        if (!mesh.userData.defaultCaptured) {
          mesh.userData.loadedVisible = meshUnderlyingVisible(mesh);
          mesh.userData.defaultCaptured = true;
        }
      }

      if (textureDirty && mesh.userData.assetFill !== true) {
        const changed = applyTextureVariant(mesh, { render: false });
        texturesChanged = changed || texturesChanged;
        if (changed) changedMeshes.add(mesh);
      }

      if (shapesForced || intersects(dependencies.shapes, changed)) {
        if (applyShapeTargets(mesh)) {
          shapesChanged = true;
          changedMeshes.add(mesh);
          shapedMeshes.push(mesh);
        }
      }
    }
    if (shapedMeshes.length) {
      // One slider usually reshapes every draw of a body, so the model-wide rig
      // teardown and shadow invalidation run once rather than per mesh.
      refreshSkinningAfterShapeChanges(shapedMeshes);
      invalidateCharacterShadowGeometry({ request: false });
    }

    if (textureDirty) {
      const runChangedMeshes = recomputeAllTextureRuns({ render: false });
      for (const mesh of runChangedMeshes) changedMeshes.add(mesh);
      if ([...runChangedMeshes].some((mesh) => mesh.userData.materialChoices?.verified.materialKind === 'face'))
        refreshFaceSeams();
      texturesChanged = runChangedMeshes.size > 0 || texturesChanged;
    }
  } finally {
    requestDeferred.forEach((mesh) => {
      mesh.userData.textureRequestsDeferred = false;
    });
  }
  requestDeferred.forEach((mesh) => {
    if (mesh.visible) refreshMeshTexture(mesh, { render: false });
  });

  const changedList = [...changedMeshes];
  if (changedList.length) notifyMeshStateChanged(changedList);
  if (visibilityChanged || texturesChanged || shapesChanged || (additionalMeshes?.length && changedMeshes.size))
    requestRender();
  return {
    visibilityChanged,
    texturesChanged,
    shapesChanged,
    changedMeshes: changedList,
  };
}

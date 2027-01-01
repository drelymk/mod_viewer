// Shared ModelRig engine and Weight/Rig composition root. This module is
// imported by the optional Weight/Rig feature boundary on first use.

import * as THREE from 'three';
import { bridgeReady } from '../app/bridge.js';
import {
  camera,
  controls,
  getModelTransformState,
  invalidateCharacterShadowGeometry,
  prepareToDraw,
  renderer,
  scene,
  setCharacterGroundAnchor,
} from '../scene/scene.js';
import { rigGroundAnchor } from './rig-ground.js';
import { requestRender } from '../scene/render-scheduler.js';
import { rebuildModelRestFrames, rebuildSourceRigRestFrames } from './weight-rig-frames.js';
import { buildModelRigCooperative, sourceBoneKey } from './weight-rig-reconcile.js';
import { createRigAnimation } from './rig-animation.js';
import { animationComputePending, animationComputeSettled } from '../mesh/deformation-gpu.js';
import { buildAnimationMeshBinding, createAnimationMeshSession } from './rig-animation-meshes.js';
import { createAnimationProps } from './rig-animation-props.js';
import { createGameMaterial } from '../mesh/material-profile.js';
import { addTexture, refreshMeshTexture, removeTextures } from '../mesh/mesh-factory.js';
import { setRigAnimationMeshes } from '../mesh/mesh-state.js';
import { buildGameRigReconciliation } from './game-rig.js';
import { buildAuthoredHumanoidControlRig, mergeAuthoredHumanoidMappings } from './game-rig-humanoid.js';
import {
  selectionMapFromEntries,
  selectionRecordsFromMap,
  sourceSelectionEntries,
  selectedBoneCount,
  serializeBoneSelection,
} from './weight-selection.js';
import { raycastModelAtClientPoint } from '../scene/model-picking.js';
import { createWeightPhysicsRuntime } from './weight-physics-runtime.js';
import { modelRigSnapshot } from './weight-rig-snapshots.js';
import { buildJointSignatureIndex, resolveRigPreset } from './weight-rig-presets.js';
import { createRigPresetSession } from './rig-preset-session.js';
import { createWeightModelSession, createWeightPickingSession } from './weight-model-session.js';
import { createSkinningRuntime } from './skinning-runtime.js';
import { createRigModelSession, createRigSourceSession } from './rig-model-session.js';
import { createWeightRigActivationSession } from './weight-rig-activation-session.js';
import { createRigPoseRuntime } from './rig-pose-runtime.js';
import {
  createRigRuntimeState,
  createWeightRuntimeState,
  matrixIsIdentity,
  RIG_LIMB_ROLES,
  RIG_ROTATION_SNAP_DEGREES,
} from './weight-runtime.js';
import { createWorkBudget } from './cooperative-scheduler.js';
import { prewarmSurfaceGraphWorkers } from './surface-graph-pool.js';
import { characterAxesFromOrientation } from './humanoid-orientation.js';
import { buildHumanoidRigBinding } from './humanoid-rig-binding.js';
import {
  applyHumanoidControlRigOverrides,
  buildHumanoidControlRig,
  resolveHumanoidControlMappings,
} from './humanoid-control-rig.js';
import { mergeHumanoidLimbPose, solveHumanoidControlIk } from './humanoid-rig-ik.js';
import { createHumanoidRigEditSession } from './humanoid-rig-edit-session.js';

const weightRuntime = createWeightRuntimeState();
const { states, knownMeshes, modelWeightState, stateFor } = weightRuntime;

function humanoidSemanticAxes({ requireReady = false } = {}) {
  const orientationState = getModelTransformState?.();
  if (requireReady && orientationState?.orientationInitialized !== true) return null;
  const axes = characterAxesFromOrientation(orientationState);
  if (axes) return axes;
  if (requireReady) return null;
  return {
    up: new THREE.Vector3(0, 1, 0),
    forward: new THREE.Vector3(0, 0, 1),
    right: new THREE.Vector3(1, 0, 0),
  };
}
const rigRuntime = createRigRuntimeState();
const { modelRigState, rigPresetState } = rigRuntime;
const sourceSkinningRigs = new Map();
let modelSkinningRig = null;
let skinningRuntime = null;
let rigModelSession = null;
let rigPoseRuntime = null;
let rigSourceSession = null;
let weightModelSession = null;
let weightPickingSession = null;
let rigPresetSession = null;
let weightRigActivationSession = null;
let modelWeightGeneration = 0;
let humanoidControlRigCacheKey = '';
let humanoidControlRigSnapshotCache = null;
let humanoidRigEditSession = null;
let assetRigContext = null;
let animationBinding = null;
let animationBindingGeneration = -1;
let animationLibraryPublished = false;

function getAnimationBinding() {
  if (!modelWeightState.loaded) return null;
  if (animationBindingGeneration !== modelWeightGeneration) {
    animationBinding = buildAnimationMeshBinding(knownMeshes, states);
    animationBindingGeneration = modelWeightGeneration;
  }
  return animationBinding;
}

export function setWeightRigAssetContext(context) {
  assetRigContext = context || null;
}

// Weight may already own an active pose when the package's optional library arrives.
// Refresh the rig metadata without installing the skin buffers a second time.
export async function refreshPackageRig(token) {
  const current = () => assetRigContext?.token === token;
  if (!current() || (!modelWeightState.loaded && !modelWeightState.loading)) return;
  await weightModelSession.ensureLoaded();
  if (!current() || !modelWeightState.loaded) return;
  const api = await bridgeReady();
  if (!current()) return;
  const preview = await api.get_asset_skinning_preview(token, true);
  if (!current()) return;
  if (preview.error) throw new Error(preview.error);
  const rigs = new Map(Object.values(preview.game_rigs || {}).map((rig) => [rig.id, rig]));
  function enrich(rig) {
    const updated = rig && rigs.get(rig.id);
    if (updated) Object.assign(rig, updated, { boneMap: rig.boneMap });
  }
  for (const mesh of knownMeshes) {
    const state = states.get(mesh);
    const entry = preview.meshes?.[mesh.userData.semanticKey];
    if (!state?.gameRig || !entry) continue;
    enrich(state.gameRig);
    state.gameMorphBinding = entry.game_morph_binding || null;
  }
  for (const source of sourceSkinningRigs.values()) enrich(source.gameRig);
  enrich(modelSkinningRig?.gameRig);
  animationBindingGeneration = -1;
  notifyModelWeightChanged();
  notifyModelRigChanged();
}

function invalidateHumanoidDetection() {
  humanoidControlRigCacheKey = '';
  humanoidControlRigSnapshotCache = null;
  modelRigState.humanoidControlRig = null;
  modelRigState.humanoidPose = {};
  modelRigState.humanoidStructureRevision = null;
}

function cloneModelComponent(component) {
  return {
    componentId: component.componentId,
    rootId: component.rootId,
    nodeIds: [...(component.nodeIds || [])],
    parentById: { ...(component.parentById || {}) },
    childrenById: Object.fromEntries(
      Object.entries(component.childrenById || {}).map(([id, children]) => [id, [...children]]),
    ),
    depthById: { ...(component.depthById || {}) },
    maxDepth: component.maxDepth,
    edges: (component.edges || []).map((edge) => ({ ...edge })),
  };
}

function cloneSourceForest(forest) {
  return {
    ...forest,
    components: (forest?.components || []).map(cloneModelComponent),
    componentByBoneId: { ...(forest?.componentByBoneId || {}) },
    edges: (forest?.edges || []).map((edge) => ({ ...edge })),
    nodeIds: [...(forest?.nodeIds || [])],
  };
}

const physicsRuntime = createWeightPhysicsRuntime({
  states,
  knownMeshes,
  modelWeightState,
  selectedBoneCount,
  eligibleSkinningMesh,
  getSourceSkinningRig: (sourceKey) => sourceSkinningRigs.get(sourceKey),
  ensureSourceSkinningRigCooperatively,
  getModelTransformState,
  notifyModelRigChanged,
  getGeneration: () => modelWeightGeneration,
  getModelSkinningRig: () => modelSkinningRig,
  applyDeformation: (...args) => skinningRuntime?.applyDeformation(...args),
  finalizePhysicsGeometry: (...args) => skinningRuntime?.finalizeDeformationGeometry(...args),
  markFinalBoundsDirty: (...args) => skinningRuntime?.markFinalBoundsDirty(...args),
});
const { modelPhysicsSession } = physicsRuntime;

skinningRuntime = createSkinningRuntime({
  states,
  knownMeshes,
  stateFor,
  requestRender,
});

rigSourceSession = createRigSourceSession({
  states,
  knownMeshes,
  modelWeightState,
  sourceSkinningRigs,
  ensureRigMeshPrepared: (...args) => skinningRuntime.ensureRigMeshPrepared(...args),
  ensureInfluenceGraphCooperative: (...args) => skinningRuntime.ensureInfluenceGraphCooperative(...args),
  rebuildRestFrames: (rig) => rebuildSourceRigRestFrames(rig, () => ++rigRuntime.structureRevision),
  cloneForest: cloneSourceForest,
});

weightPickingSession = createWeightPickingSession({
  modelWeightState,
  states,
  knownMeshes,
  canvas: renderer.domElement,
  camera,
  controls,
  notifyChanged: notifyModelWeightChanged,
  requestRender,
});

rigPresetSession = createRigPresetSession({
  state: rigPresetState,
  getModelRig: () => modelSkinningRig,
  getModelRigState: () => modelRigState,
  getKnownMeshes: () => knownMeshes,
  resolveRigPreset,
  applyResolvedPreset: (resolved, options) => rigPoseRuntime?.applyResolvedPreset(resolved, options),
  notifyChanged: () => notifyModelRigChanged(),
});

weightModelSession = createWeightModelSession({
  modelWeightState,
  states,
  stateFor,
  knownMeshes,
  modelWeightSnapshot,
  selectionMapFromEntries,
  sourceSelectionEntries: (selectionMap) => sourceSelectionEntries(selectionMap, modelWeightState.sourceDescriptors),
  refreshSelectedWeightMask: (...args) => skinningRuntime.refreshSelectedWeightMask(...args),
  updateModelWeightHeatmap: (...args) => skinningRuntime.updateModelWeightHeatmap(...args),
  installSkinningEntry: (...args) => skinningRuntime.installSkinningEntry(...args),
  syncPhysicsToSelection: physicsRuntime.syncToSelection,
  serializeBoneSelection,
  eligibleSkinningMesh,
  getAssetContext: () => assetRigContext,
  // Start the Rig's surface-graph workers while the backend decodes weights.
  onWeightsLoadStarted: prewarmSurfaceGraphWorkers,
  onWeightsInstalled: () => {
    animationBindingGeneration = -1;
  },
  notifyChanged: () => notifyModelWeightChanged(),
  requestRender,
  getGeneration: () => modelWeightGeneration,
});

rigPoseRuntime = createRigPoseRuntime({
  state: modelRigState,
  getRig: () => modelSkinningRig,
  sourceSkinningRigs,
  skinningRuntime,
  physicsRuntime,
  modelPhysicsSession,
  getModelTransformState,
  invalidateShadow: invalidateCharacterShadowGeometry,
  quaternionIsIdentity,
  getModelJointId: modelJointIdForSourceBone,
  hasActivePhysics: physicsRuntime.hasActivePhysics,
  cloneForest: cloneSourceForest,
  nextStructureRevision: () => ++rigRuntime.structureRevision,
  notifyChanged: notifyModelRigChanged,
  notifyPoseChanged: notifyModelRigPoseChanged,
  requestRender,
  getPrimaryLimb: (role) => primaryHumanoidLimb(role),
  solveControlIk: solveHumanoidControlIk,
  mergeLimbPose: mergeHumanoidLimbPose,
});

humanoidRigEditSession = createHumanoidRigEditSession({
  getModelRig: () => modelSkinningRig,
  getAutomaticRig: () => modelSkinningRig?.humanoidAutomaticControlRig,
  resetCurrentPoseForHumanoidRigEdit: (...args) => rigPoseRuntime?.resetForHumanoidEdit(...args) || false,
  setPhysicsSuspended: (...args) => rigPoseRuntime?.setHumanoidEditPhysicsSuspended(...args) || false,
  getKnownMeshes: () => knownMeshes,
  resolveMappings: ({ savedOverrides, modelRig }) =>
    mergeAuthoredHumanoidMappings(
      modelRig?.humanoidAutomaticControlRig,
      resolveHumanoidControlMappings({ savedOverrides, modelRig }),
      savedOverrides,
    ),
  persist: async (path, value) => (await bridgeReady()).save_humanoid_control_rig(path, value),
  clearPersist: async (path) => (await bridgeReady()).clear_humanoid_control_rig(path),
  cancelWeightPicking: (...args) => weightPickingSession?.cancel(...args),
  cancelRigPicking: (...args) => rigModelSession?.cancelJointPicking(...args),
  refreshHumanoidRig: async (savedOverrides) => {
    if (!modelSkinningRig) return;
    applySavedHumanoidRig(modelSkinningRig, savedOverrides);
    modelRigState.humanoidPose = {};
    rigPoseRuntime?.applyPose({ request: false });
  },
  notifyChanged: notifyModelRigChanged,
  requestRender,
});

rigModelSession = createRigModelSession({
  state: modelRigState,
  modelWeightState,
  getGeneration: () => modelWeightGeneration,
  ensureModelWeightsLoaded: () => weightModelSession.ensureLoaded(),
  buildAllSourceSkinningRigsCooperatively,
  buildModelSkinningRig,
  getSnapshot: () => rigSnapshot(),
  notifyChanged: notifyModelRigChanged,
  requestRender,
  getModelJointId: (sourceKey, boneId) => modelJointIdForSourceBone(sourceKey, boneId),
  pickFromSurface: ({ clientX, clientY } = {}) => {
    const intersection = raycastModelAtClientPoint({
      clientX,
      clientY,
      canvas: renderer.domElement,
      camera,
      meshes: [...knownMeshes].filter((mesh) => mesh?.userData?.assetFill !== true),
    });
    const sampled = weightPickingSession?.sampleAtIntersection(intersection);
    return rigModelSession?.modelJointFromSkinningSample(sampled)?.jointId ?? null;
  },
  rotationSnapValues: RIG_ROTATION_SNAP_DEGREES,
});

// Weight branch: saved selection first, then Physics for whatever it selected.
// Either step returns false when it did not finish, which retries the branch.
async function activateWeightSelection({ isCurrent }) {
  const selection = await weightModelSession.restoreSavedSelection({ isCurrent });
  if (selection === false || !isCurrent()) return false;
  const physics = await physicsRuntime.syncToSelection();
  // Physics attached under a clip that started meanwhile must stay suspended.
  if (isCurrent()) rigAnimation.rebind();
  return physics === false ? false : { selection, physics };
}

// The shared stage. Asset Fill meshes registered while the model's weights
// decoded load in a second, fill-only pass (immediate when none are pending).
async function ensureAllWeightsLoaded() {
  const weights = await weightModelSession.ensureLoaded();
  return weights?.loaded && !weights.error ? weightModelSession.ensureLoaded() : weights;
}

weightRigActivationSession = createWeightRigActivationSession({
  getGeneration: () => modelWeightGeneration,
  ensureWeightsLoaded: ensureAllWeightsLoaded,
  branches: {
    weight: activateWeightSelection,
    rig: () => rigModelSession.ensureLoaded(),
    animation: () => publishAnimationLibrary(),
  },
});

function beginWeightModelPicking(...args) {
  rigModelSession?.cancelJointPicking();
  return weightPickingSession?.begin(...args) || false;
}

function beginRigJointPicking(...args) {
  weightPickingSession?.cancel();
  return rigModelSession?.beginJointPicking(...args) || false;
}

const animationMeshes = createAnimationMeshSession({
  states,
  skinningRuntime,
  setVisibility: setRigAnimationMeshes,
  invalidateShadow: invalidateCharacterShadowGeometry,
  requestRender,
});
const PROP_TEXTURE_ROLES = ['diffuse', 'light_map', 'material_map'];

// Textured props share the body's game material profile; their textures live in the
// shared registry under prop-scoped keys until the props are disposed.
function propMaterial(descriptor, reference, session) {
  const keys = {};
  for (const role of PROP_TEXTURE_ROLES) {
    const url = descriptor.textures?.[role];
    const key = `${role}::game-prop/${session}/${descriptor.id}`;
    if (typeof url === 'string' && addTexture(key, url)) keys[role] = key;
  }
  if (!Object.keys(keys).length) return null;
  return {
    material: createGameMaterial(reference?.userData?.materialProfile || null, 0xcccccc, { hasUv: true }),
    bind(mesh) {
      Object.assign(mesh.userData, {
        texKey: keys.diffuse,
        lightMapKey: keys.light_map,
        materialMapKey: keys.material_map,
      });
      refreshMeshTexture(mesh);
    },
    dispose() {
      removeTextures(Object.values(keys));
    },
  };
}

// Asset previews and Asset Fill serve their own animation sessions; mods use the model's.
const assetAnimationSource = () => assetRigContext || getAnimationBinding()?.rig.animation_source === 'asset';
const animationProps = createAnimationProps({
  loadProps: async (token, clips, held) => {
    const api = await bridgeReady();
    return assetAnimationSource()
      ? api.get_asset_animation_props(token, clips, held)
      : api.get_model_animation_props(token, clips, held);
  },
  getScene: () => scene,
  requestRender,
  materialFor: propMaterial,
  // A prop that cannot precompile is simply built by its first visible frame.
  whenReady: (meshes, isCurrent) =>
    prepareToDraw(
      meshes.map((mesh) => [mesh, mesh.layers.mask]),
      isCurrent,
    ).catch(() => {}),
});
// Props sample the pose the meshes show, so while a clip switch still compiles a mesh's
// GPU session (every mesh keeps its previous pose until then) they keep theirs too.
let waitingPropsPose = null;
function applyPropsPose(transforms, playback) {
  if (!animationComputePending()) {
    waitingPropsPose = null;
    animationProps.apply(transforms, playback);
    return;
  }
  const waiting = waitingPropsPose;
  waitingPropsPose = { transforms, playback };
  if (waiting) return;
  animationComputeSettled().then(() => {
    const latest = waitingPropsPose;
    waitingPropsPose = null;
    if (latest) animationProps.apply(latest.transforms, latest.playback);
  });
}
const rigAnimation = createRigAnimation({
  // Clips exist for the viewer only once the Animation section published its library.
  getRig: () => (animationLibraryPublished ? getAnimationBinding()?.rig || modelSkinningRig?.gameRig || null : null),
  loadClip: async (token, id) => {
    const api = await bridgeReady();
    return assetAnimationSource() ? api.get_asset_animation(token, id) : api.get_model_animation(token, id);
  },
  prepare: (clips) => {
    humanoidRigEditSession.cancel();
    rigPoseRuntime.resetPose({ request: false });
    const binding = getAnimationBinding();
    animationMeshes.prepare(binding, { deform: !modelSkinningRig?.gameRig });
    // Clips stand on the game's ground, not on the bind pose's lowest point.
    const rig = binding?.rig || modelSkinningRig?.gameRig;
    // Uncaptured game props (weapons) follow the body's model transform.
    animationProps.prepare(rig, [...(binding?.meshes.keys() || knownMeshes)][0], clips);
    setCharacterGroundAnchor(rigGroundAnchor(rig, binding?.meshes.keys() || knownMeshes));
  },
  suspendPhysics: (value) => rigPoseRuntime.setHumanoidEditPhysicsSuspended(value),
  hasCharacters: () => animationMeshes.hasCharacters(getAnimationBinding()),
  waitForPose: animationComputeSettled,
  applyPose: (transforms, { finalize = false, morphs = null, playback = null, keyed = null } = {}) => {
    animationMeshes.setMorphs(getAnimationBinding(), morphs);
    if (!transforms) {
      animationMeshes.stop();
      waitingPropsPose = null;
      animationProps.hide();
      setCharacterGroundAnchor(null);
    }
    if (transforms) {
      animationMeshes.apply(transforms, { finalize, keyed });
      applyPropsPose(transforms, playback);
      if (!modelSkinningRig?.gameRig) return;
    }
    if (!modelSkinningRig) return;
    modelSkinningRig.animationTransforms = transforms;
    rigPoseRuntime.applyPose({ dragging: !!transforms && !finalize });
    if (finalize || !transforms) {
      for (const source of modelSkinningRig.sourceRigs) {
        physicsRuntime.forEachRigMesh(source, (mesh, state) =>
          skinningRuntime.finalizeDeformationGeometry(mesh, state),
        );
      }
    }
    notifyModelRigPoseChanged(
      null,
      null,
      modelSkinningRig.joints.map((joint) => joint.jointId),
    );
  },
  notify: (detail) => window.dispatchEvent(new CustomEvent('mod-viewer-model-animation-changed', { detail })),
});
// The clip library needs only installed weights: rebuild the binding and publish it.
function publishAnimationLibrary() {
  animationLibraryPublished = true;
  animationBindingGeneration = -1;
  notifyModelWeightChanged();
  return rigAnimation.snapshot();
}

function manualPose(action) {
  return (...args) => {
    if (rigAnimation.snapshot().selected) rigAnimation.stop();
    return action(...args);
  };
}

export const weightRigApi = Object.freeze({
  hasManualPose: () =>
    !!modelSkinningRig?.poseRotationByJointId.size || Object.keys(modelRigState.humanoidPose || {}).length > 0,
  getRigAnimationState: rigAnimation.snapshot,
  // `onlyIfPublished` rebuilds a library the Animation section already published
  // (after new parts) instead of publishing one.
  loadRigAnimationLibrary: async ({ onlyIfPublished = false } = {}) => {
    const generation = modelWeightGeneration;
    await ensureAllWeightsLoaded();
    if (onlyIfPublished && !animationLibraryPublished) return null;
    return { ...publishAnimationLibrary(), stale: generation !== modelWeightGeneration };
  },
  selectRigAnimation: rigAnimation.select,
  selectFacialLayer: rigAnimation.selectFacial,
  setFacialWeight: rigAnimation.setFacialWeight,
  setSecondaryMotion: rigAnimation.setSecondaryMotion,
  // Every game prop shows unless the viewer turns them off (the snapshot's `hasProps` says whether any exist).
  getRigPropsShown: () => animationProps.showProps,
  setRigPropsShown: (value) => animationProps.setShowProps(value),
  // Playback hides the characters the clip never moves unless the viewer turns that off.
  getRigStillHidden: () => animationMeshes.hideStill,
  setRigStillHidden: (value) => animationMeshes.setHideStill(value),
  setRigAnimationPlaying: rigAnimation.setPlaying,
  stopRigAnimation: rigAnimation.stop,
  seekRigAnimation: rigAnimation.seek,
  getModelWeightState: weightModelSession.getState,
  activateWeightRig: weightRigActivationSession.activate,
  setBoneSelected: weightModelSession.setBoneSelected,
  clearSelectedBones: weightModelSession.clearSelectedBones,
  loadSavedBoneSelection: weightModelSession.loadSavedBoneSelection,
  saveModelWeightSelection: weightModelSession.saveSelection,
  setModelWeightHeatmap: weightModelSession.setHeatmap,

  beginWeightModelPicking,
  cancelWeightModelPicking: weightPickingSession.cancel,
  setWeightPickerViewMode: weightPickingSession.setViewMode,

  getModelRigState: rigModelSession.getState,
  beginRigJointPicking,
  cancelRigJointPicking: rigModelSession.cancelJointPicking,
  clearRigJointSelection: rigModelSession.clearJointSelection,
  selectRigJoint: rigModelSession.selectJoint,
  handleRigJointPicked: rigModelSession.handleJointPicked,
  pickRigJointFromModelSurface: rigModelSession.pickJointFromSurface,
  setRigRotationSnapDegrees: rigModelSession.setRotationSnapDegrees,

  finishRigJointPose: rigPoseRuntime.finishPose,
  getRigJointPoseFrame: rigPoseRuntime.getFrame,
  resetRigJoint: manualPose(rigPoseRuntime.resetJoint),
  resetRigPose,
  setRigJointRoot: manualPose(rigPoseRuntime.setRoot),
  setRigJointRotation: manualPose(rigPoseRuntime.setRotation),
  setRigPoseControlStatus: rigPoseRuntime.setStatus,

  setRigActiveLimbRole: rigPoseRuntime.setActiveLimbRole,
  setRigIkEnabled: rigPoseRuntime.setIkEnabled,
  selectHumanoidControl: rigPoseRuntime.selectControl,
  solveRigIkTarget: manualPose(rigPoseRuntime.solveTarget),

  getHumanoidRigEditSnapshot: humanoidRigEditSession.snapshot,
  setHumanoidRigMetadata: humanoidRigEditSession.setMetadata,
  beginHumanoidRigEdit: manualPose(humanoidRigEditSession.begin),
  cancelHumanoidRigEdit: humanoidRigEditSession.cancel,
  saveHumanoidRigEdit: humanoidRigEditSession.save,
  resetHumanoidRig: humanoidRigEditSession.reset,
  beginHumanoidControlCarry: humanoidRigEditSession.beginCarry,
  updateHumanoidControlDraft: humanoidRigEditSession.updateDraft,
  finishHumanoidControlCarry: humanoidRigEditSession.finishCarry,
  cancelHumanoidControlCarry: humanoidRigEditSession.cancelCarry,

  setRigMetadata: rigPresetSession.setMetadata,
  applyRigPosePresetById: manualPose(rigPresetSession.applyById),
  saveRigPosePreset: rigPresetSession.save,
  renameRigPosePreset: rigPresetSession.rename,
  deleteRigPosePreset: rigPresetSession.remove,

  getModelPhysicsState: physicsRuntime.getState,
  resetModelPhysics: physicsRuntime.reset,
  setPhysicsFrequency: physicsRuntime.setFrequency,
  setPhysicsDamping: physicsRuntime.setDamping,
  setPhysicsMotionStrength: physicsRuntime.setMotionStrength,
  setPhysicsLinearMotionStrength: physicsRuntime.setLinearMotionStrength,
  setPhysicsContinuousLinearResponse: physicsRuntime.setContinuousLinearResponse,
  setPhysicsGravityEnabled: physicsRuntime.setGravityEnabled,
  setPhysicsGravityScale: physicsRuntime.setGravityScale,
  setPhysicsConstraintsEnabled: physicsRuntime.setConstraintsEnabled,
  setPhysicsMaxBendDegrees: physicsRuntime.setMaxBendDegrees,
});

export { skinningRuntime as weightRigSkinningRuntime };

function modelWeightSnapshot() {
  const selectedBones = selectionRecordsFromMap(
    modelWeightState.selectedBonesBySource,
    modelWeightState.sourceDescriptors,
  );
  const savedBones = selectionRecordsFromMap(modelWeightState.savedBonesBySource, modelWeightState.sourceDescriptors);
  return {
    canPersist: !assetRigContext,
    loaded: modelWeightState.loaded,
    loading: modelWeightState.loading,
    generation: modelWeightGeneration,
    error: modelWeightState.error,
    noWeights: modelWeightState.noWeights,
    sources: modelWeightState.sources.map((source) => ({
      ...source,
      availableBoneIds: [...source.availableBoneIds],
      boneStats: Object.fromEntries(Object.entries(source.boneStats || {}).map(([id, stats]) => [id, { ...stats }])),
    })),
    selectedBones,
    savedBones,
    selectedBoneCount: selectedBoneCount(selectedBones),
    pickedPoint: modelWeightState.pickedPoint
      ? {
          ...modelWeightState.pickedPoint,
          point: [...modelWeightState.pickedPoint.point],
          influences: modelWeightState.pickedPoint.influences.map((influence) => ({ ...influence })),
        }
      : null,
    pickerViewMode: modelWeightState.pickerViewMode,
    pickStatus: modelWeightState.pickStatus,
    picking: modelWeightState.picking,
    savedSelectionApplied: modelWeightState.savedSelectionApplied,
    savedSelectionMasksRestored: modelWeightState.savedSelectionMasksRestored,
    savingSelection: modelWeightState.savingSelection,
    selectionSaveError: modelWeightState.selectionSaveError,
    heatmapEnabled: modelWeightState.heatmapEnabled,
    loadedMeshCount: modelWeightState.loadedMeshCount,
    failedMeshCount: modelWeightState.failedMeshCount,
  };
}

function cloneRigQuaternion(value) {
  if (value?.isQuaternion) return value.clone().normalize();
  const values =
    Array.isArray(value) || ArrayBuffer.isView(value)
      ? [...value].slice(0, 4).map(Number)
      : [value?.x, value?.y, value?.z, value?.w].map(Number);
  return values.length === 4 && values.every(Number.isFinite)
    ? new THREE.Quaternion(...values).normalize()
    : new THREE.Quaternion();
}

function quaternionIsIdentity(value) {
  const x = Number(value?.x);
  const y = Number(value?.y);
  const z = Number(value?.z);
  const w = Number(value?.w);
  return (
    Number.isFinite(x) &&
    Number.isFinite(y) &&
    Number.isFinite(z) &&
    Number.isFinite(w) &&
    Math.abs(x) < 1e-8 &&
    Math.abs(y) < 1e-8 &&
    Math.abs(z) < 1e-8 &&
    Math.abs(Math.abs(w) - 1) < 1e-8
  );
}

function modelRigSnapshotForState() {
  const snapshot = modelRigSnapshot(modelSkinningRig, {
    quaternionIsIdentity,
    matrixIsIdentity,
  });
  if (snapshot) {
    snapshot.humanoidControlRig = humanoidControlRigSnapshot();
    snapshot.jointBuild = modelSkinningRig?.jointBuildDiagnostics
      ? { ...modelSkinningRig.jointBuildDiagnostics }
      : null;
  }
  return snapshot;
}

function humanoidControlRigSnapshot() {
  const rig = modelSkinningRig?.humanoidControlRig || modelRigState.humanoidControlRig;
  const orientationState = getModelTransformState?.();
  const orientationRevision = Number.isFinite(Number(orientationState?.modelOrientationRevision))
    ? Number(orientationState.modelOrientationRevision)
    : 0;
  const cacheKey = `${modelRigState.humanoidStructureRevision ?? 'none'}:${orientationRevision}:${
    modelSkinningRig?.poseRevision || 0
  }`;
  if (humanoidControlRigSnapshotCache && humanoidControlRigCacheKey === cacheKey) {
    return humanoidControlRigSnapshotCache;
  }
  if (!rig) {
    humanoidControlRigSnapshotCache = {
      version: 1,
      source: 'humanoid_control_rig',
      mode: 'primary_driver',
      available: false,
      accepted: false,
      confidence: 'low',
      controls: {},
      diagnostics: { reason: 'rig_not_loaded' },
    };
  } else {
    const controls = Object.fromEntries(
      Object.entries(rig.controls || {}).map(([key, control]) => [
        key,
        {
          ...control,
          position: Array.isArray(modelRigState.humanoidPose?.[key])
            ? [...modelRigState.humanoidPose[key]]
            : [...(control.position || [0, 0, 0])],
        },
      ]),
    );
    humanoidControlRigSnapshotCache = {
      version: Number(rig.version) || 1,
      source: 'humanoid_control_rig',
      mode: 'primary_driver',
      available: rig.available !== false,
      accepted: rig.accepted === true,
      confidence: rig.confidence || 'low',
      confidenceByRegion: { ...(rig.confidenceByRegion || {}) },
      controls,
      diagnostics: {
        reason: rig.diagnostics?.reason || null,
        templatePoints: { ...(rig.diagnostics?.templatePoints || {}) },
        structureRevision: modelRigState.humanoidStructureRevision,
        modelOrientationRevision: orientationRevision,
      },
    };
  }
  humanoidControlRigCacheKey = cacheKey;
  modelRigState.humanoidControlRig = humanoidControlRigSnapshotCache;
  return humanoidControlRigSnapshotCache;
}

function primaryHumanoidLimb(role = modelRigState.activeLimbRole) {
  const keys = {
    left_arm: ['leftShoulder', 'leftElbow', 'leftHand'],
    right_arm: ['rightShoulder', 'rightElbow', 'rightHand'],
    left_leg: ['leftHip', 'leftKnee', 'leftFoot'],
    right_leg: ['rightHip', 'rightKnee', 'rightFoot'],
  }[role];
  const rig = modelSkinningRig?.humanoidControlRig;
  const available = !!(keys && rig?.accepted && keys.every((key) => rig.controls?.[key]?.position));
  return {
    role,
    keys: keys || [],
    available,
    bendSign: 1,
  };
}

function ikSnapshot() {
  const active = primaryHumanoidLimb();
  const mappings = Object.fromEntries(
    RIG_LIMB_ROLES.map((role) => {
      const limb = primaryHumanoidLimb(role);
      return [
        role,
        {
          role,
          available: limb.available,
          confidence: limb.available ? 'high' : 'low',
          bendSign: limb.bendSign,
          controlKeys: [...limb.keys],
          reason: limb.available ? null : 'control_unavailable',
        },
      ];
    }),
  );
  return {
    enabled: !!modelRigState.ikEnabled,
    activeLimbRole: modelRigState.activeLimbRole,
    selectedHumanoidControlKey: modelRigState.selectedHumanoidControlKey || null,
    available: active.available,
    controlKeys: [...active.keys],
    confidence: active.available ? 'high' : 'low',
    reason: active.available ? null : 'control_unavailable',
    bendSign: active.bendSign,
    mappings,
  };
}

function rigSnapshot() {
  return {
    canPersist: !assetRigContext,
    loaded: modelRigState.loaded,
    loading: modelRigState.loading,
    error: modelRigState.error,
    sourceErrors: rigSourceSession.getErrors(),
    jointPickIntent: modelRigState.jointPickIntent ? { ...modelRigState.jointPickIntent } : null,
    structureRevision: modelRigState.structureRevision,
    selectedJointId: modelRigState.selectedJointId,
    selectedHumanoidControlKey: modelRigState.selectedHumanoidControlKey || null,
    physicsActive: physicsRuntime.hasActivePhysics(),
    rotationSnapDegrees: modelRigState.rotationSnapDegrees,
    ik: ikSnapshot(),
    pickStatus: modelRigState.pickStatus,
    rigPresets: rigPresetSession?.snapshot() || null,
    humanoidRigEdit: humanoidRigEditSession?.snapshot(),
    humanoidControlRig: modelRigState.loaded ? humanoidControlRigSnapshot() : null,
    model: modelRigState.loaded ? modelRigSnapshotForState() : null,
  };
}

// A replaced model starts with every Weight/Rig section collapsed and unloaded.
function notifyWeightRigReset() {
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('mod-viewer-weight-rig-reset'));
}

function notifyModelRigChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent('mod-viewer-model-rig-changed', {
        detail: rigSnapshot(),
      }),
    );
  }
}

function notifyModelRigPoseChanged(rig, boneId, changedJointIds = null) {
  if (typeof window !== 'undefined') {
    const quaternion = rig?.poseRotationByBoneId?.get(boneId);
    const jointId = modelJointIdForSourceBone(rig?.sourceKey, boneId);
    const modelQuaternion = Number.isInteger(jointId) ? modelSkinningRig?.poseRotationByJointId?.get(jointId) : null;
    const jointIds = Array.isArray(changedJointIds)
      ? changedJointIds.map(Number).filter(Number.isInteger)
      : Number.isInteger(jointId)
        ? [jointId]
        : [];
    window.dispatchEvent(
      new CustomEvent('mod-viewer-model-rig-pose-changed', {
        detail: {
          jointId: Number.isInteger(jointId) ? jointId : null,
          jointIds,
          quaternion: (modelQuaternion || quaternion)?.toArray() || [0, 0, 0, 1],
        },
      }),
    );
  }
}

function notifyModelWeightChanged() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent('mod-viewer-model-weight-changed', {
        detail: modelWeightSnapshot(),
      }),
    );
  }
}

function eligibleSkinningMesh(mesh) {
  return (
    (mesh?.userData?.skinningAvailable === true || mesh?.userData?.rigAttachmentAvailable === true) &&
    mesh.userData?.assetFill !== true &&
    (!!mesh.userData?.modPath || !!assetRigContext) &&
    !!mesh.userData?.semanticKey
  );
}

function resetRigPose() {
  rigAnimation.stop();
  const presetWasSelected = rigPresetSession?.clearApplicationState?.() || false;
  const changed = rigPoseRuntime?.resetPose({ request: false }) || false;
  notifyModelRigChanged();
  requestRender();
  return changed || presetWasSelected;
}

function resetModelWeightState() {
  rigAnimation.stop();
  waitingPropsPose = null;
  animationProps.dispose();
  weightRigActivationSession?.invalidate();
  modelWeightGeneration += 1;
  animationBinding = null;
  animationBindingGeneration = -1;
  animationLibraryPublished = false;
  humanoidControlRigCacheKey = '';
  humanoidControlRigSnapshotCache = null;
  rigPresetSession?.reset();
  humanoidRigEditSession?.resetSession();
  weightPickingSession?.reset();
  sourceSkinningRigs.clear();
  rigSourceSession?.reset?.();
  modelSkinningRig = null;
  weightRuntime.resetModelWeightState();
  weightModelSession?.reset();
  rigRuntime.resetModelRigState();
  rigRuntime.resetRigPresetState();
  notifyModelWeightChanged();
  notifyModelRigChanged();
  notifyWeightRigReset();
}

export function registerWeightRigMesh(mesh) {
  if (!mesh) return;
  const wasKnown = knownMeshes.has(mesh);
  if (!wasKnown && rigAnimation.snapshot().selected) rigAnimation.stop();
  knownMeshes.add(mesh);
  if (!wasKnown) {
    animationBindingGeneration = -1;
    invalidateHumanoidDetection();
  }
  if (modelWeightState.loaded) weightModelSession?.refreshModelWeightSummary({ refreshStats: true });
  if (!physicsRuntime.getState().enabled) return;
  const state = stateFor(mesh);
  if (!eligibleSkinningMesh(mesh)) {
    state.physicsParticipantStatus = 'unavailable';
    physicsRuntime.markUnavailable(mesh, 'skinning-unavailable');
    return;
  }
  if (state.loaded) physicsRuntime.syncParticipants();
}

export function unregisterWeightRigMesh(mesh) {
  if (rigAnimation.snapshot().selected) rigAnimation.stop();
  if (modelWeightState.pickedPoint?.meshKey && modelWeightState.pickedPoint.meshKey === mesh?.userData?.semanticKey) {
    weightPickingSession?.clearPickedPoint();
  }
  const wasKnown = knownMeshes.delete(mesh);
  if (wasKnown) {
    animationBindingGeneration = -1;
    invalidateHumanoidDetection();
    weightRigActivationSession?.invalidate();
  }
  if (mesh?.userData?.assetFill) {
    notifyModelWeightChanged();
    return;
  }
  const sourceKey = states.get(mesh)?.skinningSourceKey;
  if (sourceKey) {
    physicsRuntime.invalidateSource(sourceKey);
    sourceSkinningRigs.delete(sourceKey);
  }
  weightModelSession?.refreshModelWeightSummary({ refreshStats: true });
  if (sourceKey && physicsRuntime.getState().enabled) {
    physicsRuntime.syncParticipants(new Set([sourceKey]));
  }
  if (rigModelSession?.isActive()) void rigModelSession.rebuild();
  notifyModelRigChanged();
  notifyModelWeightChanged();
}

/**
 * Rebaseline every reshaped mesh after one control change. The model-wide rig,
 * pose, detection and activation state is torn down once for the batch; each
 * loaded mesh keeps its shaped geometry as its new skinning baseline.
 */
export function refreshWeightRigAfterShapeChanges(meshes) {
  invalidateHumanoidDetection();
  weightPickingSession?.clearPickedPoint();
  const shaped = [];
  for (const mesh of meshes || []) {
    const state = states.get(mesh);
    const position = mesh?.geometry?.attributes?.position;
    if (!state?.loaded || !position) continue;
    const normal = mesh.geometry.attributes.normal;
    shaped.push({
      mesh,
      state,
      position,
      normal,
      positions: new Float32Array(position.array),
      normals: normal ? new Float32Array(normal.array) : null,
    });
  }
  if (!shaped.length) return false;
  const preservedRootSignatures = new Set(modelRigState.explicitRootSignatures);
  weightRigActivationSession?.invalidate();
  // Stopping animation and resetting the pose may write the previous rest pose back.
  rigAnimation.stop();
  const physicsSourceKeys = new Set();
  for (const entry of shaped) {
    entry.position.array.set(entry.positions);
    if (entry.normal && entry.normals) entry.normal.array.set(entry.normals);
    const sourceKey = entry.state.skinningSourceKey;
    const physicsWasEnabled = physicsRuntime.invalidateSource(sourceKey) || entry.state.physicsEnabled;
    if (physicsWasEnabled && sourceKey) physicsSourceKeys.add(sourceKey);
    if (sourceKey) sourceSkinningRigs.delete(sourceKey);
  }
  if (modelSkinningRig) rigPoseRuntime?.resetPose({ request: false });
  rigModelSession?.invalidate();
  modelSkinningRig = null;
  modelRigState.selectedJointId = null;
  modelRigState.structureRevision = 0;
  modelRigState.ikEnabled = false;
  modelRigState.activeLimbRole = 'left_arm';
  modelRigState.selectedHumanoidControlKey = null;
  modelRigState.explicitRootSignatures = preservedRootSignatures;
  rigPresetSession?.clearLastApplyResult?.();
  notifyModelRigChanged();
  let rebased = false;
  const heatmapSourceKeys = new Set();
  for (const entry of shaped) {
    rebased =
      skinningRuntime.rebaseAfterShapeChange(entry.mesh, { positions: entry.positions, normals: entry.normals }) ||
      rebased;
    if (entry.state.heatmapMode) heatmapSourceKeys.add(entry.state.skinningSourceKey);
  }
  if (physicsSourceKeys.size && physicsRuntime.getState().enabled) {
    physicsRuntime.syncParticipants(physicsSourceKeys);
    physicsRuntime.wake();
  }
  if (heatmapSourceKeys.size) {
    skinningRuntime.updateModelWeightHeatmap(heatmapSourceKeys, modelWeightState.heatmapEnabled);
  }
  return rebased;
}

export function disposeWeightRigMesh(mesh, { preserveRegistration = false } = {}) {
  if (rigAnimation.snapshot().selected) rigAnimation.stop();
  if (preserveRegistration) {
    const sourceKey = states.get(mesh)?.skinningSourceKey;
    if (sourceKey) physicsRuntime.detachSource(sourceKey);
  } else {
    unregisterWeightRigMesh(mesh);
  }
  skinningRuntime.disposeMesh(mesh);
}

export function destroyWeightRigModel() {
  rigAnimation.stop();
  physicsRuntime.destroy();
  for (const mesh of knownMeshes) skinningRuntime.disposeMesh(mesh);
  knownMeshes.clear();
  resetModelWeightState();
}

function ensureSourceSkinningRigCooperatively(sourceKey, members, options) {
  return rigSourceSession?.ensureCooperative(sourceKey, members, options) || Promise.resolve(null);
}

function buildAllSourceSkinningRigsCooperatively(options) {
  return rigSourceSession?.buildAllCooperative(options) || Promise.resolve([]);
}

function modelJointIdForSourceBone(sourceKeyValue, boneId) {
  return modelSkinningRig?.sourceBoneToModelJointId?.get(sourceBoneKey(sourceKeyValue, boneId));
}

async function buildModelSkinningRig(
  sourceRigs = [...sourceSkinningRigs.values()],
  { generation = null, isCurrent = () => true } = {},
) {
  const budget = createWorkBudget();
  const checkpoint = async () => {
    if (generation !== null && !isCurrent()) return false;
    await budget.checkpoint();
    return generation === null || isCurrent();
  };
  if (!(await checkpoint())) return null;
  const previousSelectedJointId = modelRigState.selectedJointId;
  const previousRootSignatures = new Set(modelRigState.explicitRootSignatures);
  const reconciliation =
    buildGameRigReconciliation(sourceRigs) ||
    (await buildModelRigCooperative(
      sourceRigs,
      {},
      {
        budget,
        isCurrent: () => generation === null || isCurrent(),
      },
    ));
  if (!reconciliation) return null;
  if (!(await checkpoint())) return null;
  const joints = reconciliation.joints || [];
  const rig = {
    key: 'model-rig',
    sourceKey: 'model-rig',
    sourceRigs: [...sourceRigs],
    sourceBindingMode: reconciliation.sourceBindingMode || 'shared',
    modelReferenceRadius:
      reconciliation.modelReferenceRadius || reconciliation.reconciliation?.modelReferenceRadius || 0,
    reconciliation,
    gameRigId: reconciliation.reconciliation?.skeletonId || null,
    gameRig: reconciliation.gameRig || null,
    authoredRestFrames: reconciliation.authoredRestFrames || null,
    authoredRestPivots: reconciliation.authoredRestPivots || null,
    authoredHumanoidControls: reconciliation.authoredHumanoidControls || null,
    joints,
    edges: reconciliation.edges || [],
    inferredForest: {
      components: reconciliation.components || [],
      componentByBoneId: reconciliation.componentByJointId || new Map(),
    },
    components: reconciliation.components || [],
    componentByJointId: reconciliation.componentByJointId || new Map(),
    centerByJointId:
      reconciliation.centerByJointId || new Map(joints.map((joint) => [joint.jointId, joint.restCenter || [0, 0, 0]])),
    jointPivotByJointId:
      reconciliation.jointPivotByJointId ||
      new Map(joints.map((joint) => [joint.jointId, joint.restPivot || joint.restCenter || [0, 0, 0]])),
    jointPivotByEdgeKey: reconciliation.jointPivotByEdgeKey || null,
    restFrameByJointId: reconciliation.restFrameByJointId
      ? new Map([...reconciliation.restFrameByJointId].map(([jointId, frame]) => [jointId, cloneRigQuaternion(frame)]))
      : new Map(joints.map((joint) => [joint.jointId, cloneRigQuaternion(joint.restFrame)])),
    restDirectionByJointId: new Map(),
    restFrameEvidenceByJointId: new Map(),
    restContinuationChildByJointId: new Map(),
    sourceBoneToModelJointId: reconciliation.sourceBoneToModelJointMap || new Map(),
    sourceTransformAliases: new Map(),
    sourceRotationAliases: new Map(),
    poseRotationByJointId: new Map(),
    poseTransforms: new Map(),
    poseRotations: new Map(),
    manualPoseTransforms: new Map(),
    poseTransformCache: new Map(),
    poseAffectedJointIds: new Set(),
    poseActiveJointKey: '',
    poseActiveVerticesByMesh: new Map(),
    poseSourceBoneIdsByMesh: new Map(),
    poseRevision: 0,
    structureRevision: 0,
    jointBuildDiagnostics: {
      mergeCount: reconciliation.reconciliation?.equivalenceClusterCount || 0,
      sourceBoneCount: reconciliation.reconciliation?.sourceBoneCount || 0,
      componentCount: (reconciliation.components || []).length,
      edgeCount: (reconciliation.edges || []).length,
    },
  };
  if (!(await checkpoint())) return null;
  // Install provenance-derived edge pivots before capturing the default
  // orientation. Reset Pose must restore the same pivots used on first load.
  rebuildModelRestFrames(rig, rig.inferredForest);
  rig.defaultComponents = rig.components.map(cloneModelComponent);
  rig.defaultComponentByJointId = new Map(rig.componentByJointId);
  rig.defaultRootIdByComponent = new Map(
    rig.defaultComponents.map((component) => [Number(component.componentId), Number(component.rootId)]),
  );
  rig.defaultJointPivotByJointId = new Map(
    [...rig.jointPivotByJointId].map(([jointId, pivot]) => [jointId, [...pivot]]),
  );
  rig.defaultRestFrameByJointId = new Map(
    [...rig.restFrameByJointId].map(([jointId, frame]) => [jointId, frame.clone()]),
  );
  rig.defaultRestDirectionByJointId = new Map(
    [...rig.restDirectionByJointId].map(([jointId, direction]) => [jointId, direction.toArray?.() || [...direction]]),
  );
  rig.defaultRestContinuationChildByJointId = new Map(rig.restContinuationChildByJointId);
  let restoredRootSignatures = new Set();
  if (previousRootSignatures.size) {
    const rootRestore = rigPoseRuntime.applyRootSignatures(rig, [...previousRootSignatures], { updateRevision: false });
    const signatureIndex = buildJointSignatureIndex(rig).resolvedBySignature;
    restoredRootSignatures = new Set(
      rootRestore.appliedRoots.filter((signature) => {
        const jointId = signatureIndex.get(signature);
        const componentId = rig.defaultComponentByJointId.get(jointId);
        return (
          Number.isInteger(Number(componentId)) && rig.defaultRootIdByComponent.get(Number(componentId)) !== jointId
        );
      }),
    );
  }
  if (!(await checkpoint())) return null;
  if (modelSkinningRig) rigPoseRuntime?.resetPose({ request: false });
  rigRuntime.structureRevision += 1;
  rig.structureRevision = rigRuntime.structureRevision;
  if (restoredRootSignatures.size) rig.structureRevision = ++rigRuntime.structureRevision;
  modelRigState.explicitRootSignatures = restoredRootSignatures;
  rigPresetSession?.clearLastApplyResult?.();
  sourceRigs.forEach((sourceRig) => {
    rig.sourceTransformAliases.set(sourceRig.sourceKey, new Map());
    rig.sourceRotationAliases.set(sourceRig.sourceKey, new Map());
    sourceRig.poseRotationByBoneId.clear();
    sourceRig.poseTransforms = new Map();
    sourceRig.poseRotations = new Map();
    sourceRig.poseTransformCache.clear();
    sourceRig.poseFrameCache.clear();
  });
  modelSkinningRig = rig;
  buildPrimaryHumanoidRig(rig);
  skinningRuntime.updateModelWeightHeatmap(null, modelWeightState.heatmapEnabled);
  modelRigState.structureRevision = rig.structureRevision;
  modelRigState.selectedJointId =
    Number.isInteger(previousSelectedJointId) && joints[previousSelectedJointId] ? previousSelectedJointId : null;
  // A clip that started while the rig built keeps playing, now through the rig.
  rigAnimation.rebind();
  return rig;
}

function buildPrimaryHumanoidRig(rig) {
  humanoidControlRigCacheKey = '';
  humanoidControlRigSnapshotCache = null;
  const orientationState = getModelTransformState?.();
  const automaticRig = buildHumanoidControlRig({
    meshes: [...knownMeshes],
    axes: humanoidSemanticAxes(),
    orientationState,
  });
  rig.humanoidAutomaticControlRig = buildAuthoredHumanoidControlRig(automaticRig, rig) || automaticRig;
  applySavedHumanoidRig(rig, humanoidRigEditSession?.getSavedOverrides?.());
}

function applySavedHumanoidRig(rig, savedOverrides = null) {
  if (!rig) return;
  humanoidControlRigCacheKey = '';
  humanoidControlRigSnapshotCache = null;
  const orientationState = getModelTransformState?.();
  const automaticRig = rig.humanoidAutomaticControlRig;
  const savedMappings = automaticRig?.accepted
    ? resolveHumanoidControlMappings({
        savedOverrides,
        modelRig: rig,
      })
    : new Map();
  const controlMappings = mergeAuthoredHumanoidMappings(automaticRig, savedMappings, savedOverrides);
  const controlRig = automaticRig?.accepted
    ? applyHumanoidControlRigOverrides({
        automaticRig,
        savedOverrides,
        modelRig: rig,
        resolvedMappings: controlMappings,
      })
    : automaticRig;
  const binding = controlRig?.accepted ? buildHumanoidRigBinding({ controlRig, modelRig: rig, controlMappings }) : null;
  rig.humanoidControlRig = controlRig;
  rig.humanoidControlMappings = controlMappings;
  rig.humanoidBinding = binding;
  rig.humanoidOrientationRevision = Number(orientationState?.modelOrientationRevision) || 0;
  modelRigState.humanoidControlRig = controlRig;
  modelRigState.humanoidStructureRevision = rig.structureRevision;
}

function handleModelTransformChanged(event) {
  const detail = event.detail || {};
  modelPhysicsSession.handleModelTransform({
    ...detail,
    modelTransform: detail.modelTransform || getModelTransformState(),
  });
}

function handleModelOrientationChanged() {
  const pose = { ...(modelRigState.humanoidPose || {}) };
  invalidateHumanoidDetection();
  modelRigState.humanoidPose = pose;
  if (modelSkinningRig && modelRigState.loaded) {
    buildPrimaryHumanoidRig(modelSkinningRig);
    rigPoseRuntime?.applyPose({ request: false });
  }
  notifyModelRigChanged();
}

function handleVirtualModelMotion(event) {
  modelPhysicsSession.handleVirtualMotion(event.detail);
}

if (typeof window !== 'undefined') {
  window.addEventListener('mod-viewer-model-transform-changed', handleModelTransformChanged);
  window.addEventListener('mod-viewer-model-orientation-changed', handleModelOrientationChanged);
  window.addEventListener('mod-viewer-virtual-model-motion', handleVirtualModelMotion);
  window.addEventListener('mod-viewer-mesh-state-changed', (event) => {
    modelPhysicsSession.handleMeshStateChanged(event.detail?.meshes || []);
  });
}

export async function loadModelExportSkinning(meshes) {
  const result = await weightModelSession.ensureLoaded();
  if (result.error) throw new Error(result.error);
  return new Map(meshes.map((mesh) => [mesh, skinningRuntime.getSkinningState(mesh)]));
}

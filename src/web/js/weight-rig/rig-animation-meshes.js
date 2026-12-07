import { Matrix3 } from 'three';
import { t } from '../i18n/index.js';
import { isGameRigSkeleton } from './game-rig.js';
import { getLooseParts } from '../mesh/loose-parts.js';
import { bindAnimationMorphs } from './animation-morphs.js';
import { holdAnimationCompute } from '../mesh/deformation-gpu.js';

// Used IDs of a loaded mesh resolved to joints of its game skeleton, or null for an
// invalid palette. IDs the proven palette lacks get no transform and stay at rest.
function gameBoneMapping(state) {
  const rig = state?.gameRig;
  if (!state?.loaded || !rig?.bones?.length || !state.boneIds?.length) return null;
  const mapping = new Map();
  for (const bone of state.boneIds) {
    if (!Object.hasOwn(rig.boneMap || {}, bone)) continue;
    const target = rig.boneMap[bone];
    if (!Number.isInteger(target) || target < 0 || target >= rig.bones.length) return null;
    mapping.set(bone, target);
  }
  return mapping;
}

// Playback bindings stay per mesh; they never promote inferred model joints to game bones.
export function buildAnimationMeshBinding(meshes, states) {
  const candidates = [...meshes].filter(
    (mesh) => states.get(mesh)?.gameRig?.animations?.length && gameBoneMapping(states.get(mesh)),
  );
  if (!candidates.length) return null;
  const rig = states.get(candidates[0]).gameRig;
  if (candidates.some((mesh) => states.get(mesh).gameRig.id !== rig.id)) return null;
  if (!isGameRigSkeleton(rig)) return null;
  // The backend shares one skeleton array across its per-mesh palettes.
  // Compare detached equivalents once per array, never once per draw or frame.
  const skeletons = new Map([[rig.bones, true]]);
  let bones = null;
  const sameSkeleton = (candidate) => {
    if (!skeletons.has(candidate)) {
      bones ??= JSON.stringify(rig.bones);
      skeletons.set(candidate, JSON.stringify(candidate) === bones);
    }
    return skeletons.get(candidate);
  };
  const members = new Map();
  for (const mesh of meshes) {
    const state = states.get(mesh);
    if (state?.gameRig?.id !== rig.id || !sameSkeleton(state.gameRig.bones)) continue;
    const mapping = gameBoneMapping(state);
    if (mapping) members.set(mesh, mapping);
  }
  return { rig, meshes: members };
}

const characterCache = new WeakMap();

// The characters a prefab's meshes belong to, or null when the skeleton has none to tell
// apart. Each character owns the subtree under the bone that follows the trunk every mesh
// bone shares (the game's common root); the grouping holds only with two or more
// characters and no mesh skinned across them, so one character's own limbs never split.
// Meshes skinned only to the trunk, and bones outside every character, belong to none.
export function animationCharacters(binding) {
  const bones = binding?.rig?.bones;
  if (!bones?.length || !binding.meshes?.size) return null;
  if (characterCache.has(binding)) return characterCache.get(binding);
  const paths = [];
  const pathOf = (bone) => {
    if (!paths[bone]) paths[bone] = bones[bone].parent < 0 ? [bone] : [...pathOf(bones[bone].parent), bone];
    return paths[bone];
  };
  const skinned = new Set();
  for (const mapping of binding.meshes.values()) for (const bone of mapping.values()) skinned.add(bone);
  const first = skinned.size ? pathOf([...skinned][0]) : [];
  let trunk = first.length;
  for (const bone of skinned) {
    const path = pathOf(bone);
    let length = 0;
    while (length < trunk && length < path.length && path[length] === first[length]) length += 1;
    trunk = length;
  }
  let result = null;
  if (trunk) {
    const tip = first[trunk - 1];
    const characterOf = (bone) => {
      const path = pathOf(bone);
      return path.length > trunk && path[trunk - 1] === tip ? path[trunk] : null;
    };
    const characters = new Map();
    let straddles = false;
    for (const [mesh, mapping] of binding.meshes) {
      const owners = new Set([...mapping.values()].map(characterOf));
      owners.delete(null);
      if (owners.size > 1) straddles = true;
      else if (owners.size) {
        const [owner] = owners;
        if (!characters.has(owner)) characters.set(owner, new Set());
        characters.get(owner).add(mesh);
      }
    }
    if (!straddles && characters.size > 1) {
      const owners = bones.map((_bone, index) => characterOf(index));
      result = { characters, ownerOf: (bone) => owners[bone] ?? null };
    }
  }
  characterCache.set(binding, result);
  return result;
}

// Characters whose skeleton none of the clips moves; empty when any clip lacks keyed bones or
// the clips move no character at all.
export function stillCharacters(characters, keyedLists) {
  if (!characters || !keyedLists?.length || keyedLists.some((keyed) => !Array.isArray(keyed))) return [];
  const moved = new Set();
  for (const keyed of keyedLists) for (const bone of keyed) moved.add(characters.ownerOf(bone));
  moved.delete(null);
  if (!moved.size) return [];
  return [...characters.characters.keys()].filter((owner) => !moved.has(owner));
}

export function createAnimationMeshSession({
  states,
  skinningRuntime,
  setVisibility,
  invalidateShadow,
  requestRender,
}) {
  const participants = new Map();
  const rotations = new Map();
  // Playback hides the characters the playing clips never move (a viewer option, on by default).
  let hideStill = true;
  let active = null;
  let keyedSources = null;
  let hidden = null;
  function filterCharacters() {
    if (!active) return;
    const characters = animationCharacters(active);
    const still = hideStill ? stillCharacters(characters, keyedSources) : [];
    const key = still.join(',');
    if (key === hidden) return;
    hidden = key;
    const visible = new Set(active.meshes.keys());
    for (const owner of still) for (const mesh of characters.characters.get(owner)) visible.delete(mesh);
    setVisibility(visible);
  }
  function setKeyed(sources) {
    const same =
      keyedSources === sources ||
      (keyedSources &&
        sources &&
        keyedSources.length === sources.length &&
        keyedSources.every((keyed, index) => keyed === sources[index]));
    if (same) return;
    keyedSources = sources;
    filterCharacters();
  }
  let morphSource = null;
  const morphStates = new Set();
  function setMorphs(binding, morphs) {
    if (morphSource === morphs) return;
    for (const state of morphStates) state.animationMorph = null;
    morphStates.clear();
    morphSource = morphs;
    for (const mesh of binding?.meshes.keys() || []) {
      const state = states.get(mesh);
      state.animationMorph = bindAnimationMorphs(state, morphs);
      if (state.animationMorph) morphStates.add(state);
    }
  }
  function prepare(binding, { deform = false } = {}) {
    if (!binding) return;
    participants.clear();
    for (const [mesh, mapping] of binding.meshes) {
      if (!deform && !mesh.userData?.assetFill) continue;
      participants.set(mesh, {
        state: states.get(mesh),
        mapping,
        vertices: null,
        transforms: new Map(),
        rotations: new Map(),
      });
    }
    active = binding;
    keyedSources = null;
    hidden = null;
    setVisibility(new Set(binding.meshes.keys()));
  }
  // ``keyed`` lists the bones each playing clip moves; characters none of them moves stay hidden.
  function apply(transforms, { finalize = false, keyed = null } = {}) {
    setKeyed(keyed);
    for (const [bone, matrix] of transforms) {
      if (!rotations.has(bone)) rotations.set(bone, new Matrix3());
      rotations.get(bone).getNormalMatrix(matrix);
    }
    let changed = false;
    const deform = () => {
      for (const [mesh, participant] of participants) {
        if (!finalize && !mesh.visible && !getLooseParts(mesh).some((part) => part.visible)) continue;
        const { state, mapping } = participant;
        if (!participant.vertices) {
          if (!skinningRuntime.ensureRigMeshPrepared(mesh, state))
            throw Object.assign(new Error(t('animation.skinUnavailable')), {
              translationKey: 'animation.skinUnavailable',
            });
          participant.vertices = Uint32Array.from(
            { length: mesh.geometry.attributes.position.count },
            (_, index) => index,
          );
        }
        for (const [bone, target] of mapping) {
          participant.transforms.set(bone, transforms.get(target));
          participant.rotations.set(bone, rotations.get(target));
        }
        state.poseTransforms = participant.transforms;
        state.poseRotations = participant.rotations;
        state.poseActiveVertices = participant.vertices;
        changed =
          skinningRuntime.applyDeformation(mesh, state, { request: false, invalidateShadow: false, gpu: true }) ||
          changed;
        if (finalize) skinningRuntime.finalizeDeformationGeometry(mesh, state);
      }
    };
    // A new facial morph set rebuilds that mesh's GPU session, which starts a moment later.
    // Hold every mesh until then so a clip switch shows all of them in the new pose together.
    const rebuilding = [...participants.values()].some(
      ({ state }) => state.animationGpu && state.animationGpu.morph !== (state.animationMorph || null),
    );
    if (rebuilding) holdAnimationCompute(deform);
    else deform();
    if (changed) invalidateShadow({ request: false });
    requestRender();
  }
  function stop() {
    for (const state of morphStates) state.animationMorph = null;
    morphStates.clear();
    morphSource = null;
    let changed = false;
    for (const [mesh, { state, vertices }] of participants) {
      if (!vertices) continue;
      state.poseTransforms = null;
      state.poseRotations = null;
      state.poseActiveVertices = new Uint32Array();
      changed = skinningRuntime.applyDeformation(mesh, state, { request: false, invalidateShadow: false }) || changed;
      skinningRuntime.finalizeDeformationGeometry(mesh, state);
    }
    participants.clear();
    rotations.clear();
    active = null;
    keyedSources = null;
    hidden = null;
    setVisibility(null);
    if (changed) invalidateShadow({ request: false });
    requestRender();
  }
  return {
    prepare,
    apply,
    stop,
    setMorphs,
    hasCharacters: (binding) => !!animationCharacters(binding),
    get hideStill() {
      return hideStill;
    },
    setHideStill(value) {
      hideStill = !!value;
      hidden = null;
      filterCharacters();
      requestRender();
    },
  };
}

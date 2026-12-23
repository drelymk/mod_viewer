// Authored skeletons retain the source-scoped weight IDs as transform aliases.
import { Matrix4, Quaternion, Vector3 } from 'three';
import { sourceBoneKey } from './weight-rig-reconcile-evidence.js';
import { orientModelForest } from './weight-rig-reconcile-forest.js';

// Keep equal to REST_SCALE_NOISE in app/assets/animation_conversion.py.
const REST_SCALE_NOISE = 1e-2;

export function isGameRigSkeleton(reference) {
  if (!reference?.id || !Array.isArray(reference.bones) || !reference.bones.length || reference.bones.length > 4096)
    return false;
  const names = new Set();
  for (const [jointId, bone] of reference.bones.entries()) {
    if (
      !bone ||
      typeof bone.name !== 'string' ||
      !bone.name ||
      names.has(bone.name) ||
      !Number.isInteger(bone.parent) ||
      bone.parent < -1 ||
      bone.parent >= jointId ||
      !Array.isArray(bone.translation) ||
      bone.translation.length !== 3 ||
      !bone.translation.every(Number.isFinite) ||
      !Array.isArray(bone.rotation) ||
      bone.rotation.length !== 4 ||
      !bone.rotation.every(Number.isFinite)
    )
      return false;
    names.add(bone.name);
    if (Math.abs(Math.sqrt(bone.rotation.reduce((sum, value) => sum + value * value, 0)) - 1) > 0.001) return false;
    const scale = bone.scale || [1, 1, 1];
    if (
      !Array.isArray(scale) ||
      scale.length !== 3 ||
      // Same tolerance as the backend validate_rig: authoring noise on otherwise uniform scales, and uniform negative
      // (mirrored) scales.
      !scale.every(
        (v) =>
          Number.isFinite(v) &&
          Math.abs(v) >= 1e-6 &&
          Math.abs(v) <= 1e6 &&
          (reference.version === 2 || Math.abs(v - scale[0]) <= REST_SCALE_NOISE * Math.abs(scale[0])),
      )
    )
      return false;
  }
  return true;
}

export function mergeGameRigBindings(members = []) {
  const reference = members[0]?.gameRig;
  if (!isGameRigSkeleton(reference)) return null;
  const boneMap = {};
  const skeletons = new Map([[reference.bones, true]]);
  let bones = null;
  for (const member of members) {
    const candidate = member?.gameRig;
    if (candidate?.id !== reference.id || !member.boneIds?.length) return null;
    if (!skeletons.has(candidate.bones)) {
      bones ??= JSON.stringify(reference.bones);
      skeletons.set(candidate.bones, JSON.stringify(candidate.bones) === bones);
    }
    if (!skeletons.get(candidate.bones)) return null;
    for (const bone of member.boneIds) {
      if (!Number.isInteger(bone) || bone < 0) return null;
      // IDs the member's proven palette lacks stay unaliased and at rest.
      if (!Object.hasOwn(candidate.boneMap || {}, bone)) continue;
      const target = candidate.boneMap[bone];
      if (
        !Number.isInteger(target) ||
        target < 0 ||
        target >= reference.bones.length ||
        (Object.hasOwn(boneMap, bone) && boneMap[bone] !== target)
      )
        return null;
      boneMap[bone] = target;
    }
  }
  return { ...reference, boneMap };
}

export function buildGameRigReconciliation(sourceRigs = []) {
  const reference = sourceRigs[0]?.gameRig;
  if (!isGameRigSkeleton(reference) || sourceRigs.some((source) => source.gameRig?.id !== reference.id)) return null;
  const worlds = [];
  const frames = new Map();
  const pivots = new Map();
  const roots = new Map();
  const joints = [];
  const edges = [];
  for (const [jointId, bone] of reference.bones.entries()) {
    const rotation = new Quaternion(...bone.rotation);
    const scale = bone.scale || [1, 1, 1];
    const world = new Matrix4().compose(new Vector3(...bone.translation), rotation.normalize(), new Vector3(...scale));
    if (bone.parent >= 0) world.premultiply(worlds[bone.parent]);
    else roots.set(jointId, 1);
    worlds.push(world);
    const position = new Vector3().setFromMatrixPosition(world).toArray();
    const frame = new Quaternion();
    const worldScale = new Vector3();
    world.decompose(new Vector3(), frame, worldScale);
    // A mirrored (uniform negative) world scale makes decompose turn the frame 180° about its X axis.
    if (reference.version !== 2 && worldScale.x < 0) frame.multiply(new Quaternion(1, 0, 0, 0));
    frame.normalize();
    pivots.set(jointId, position);
    frames.set(jointId, frame);
    joints.push({
      jointId,
      jointKey: `game:${reference.id}:${jointId}`,
      name: bone.name,
      members: [],
      representativeMember: null,
      restCenter: position,
      restPivot: position,
      restFrame: frame.toArray(),
      evidence: { totalWeight: 0, affectedVertexCount: 0, memberCount: 0 },
    });
    if (bone.parent >= 0)
      edges.push({
        jointA: bone.parent,
        jointB: jointId,
        parentId: bone.parent,
        childId: jointId,
        relationshipType: 'authored',
        score: 1,
        jointCenter: position,
        sourceEdges: [],
      });
  }
  const aliases = new Map();
  for (const source of sourceRigs) {
    for (const boneId of source.boneIds || []) {
      if (!Object.hasOwn(source.gameRig.boneMap || {}, boneId)) continue;
      const target = source.gameRig.boneMap[boneId];
      if (!Number.isInteger(target) || target < 0 || target >= joints.length) return null;
      const key = sourceBoneKey(source.sourceKey, boneId);
      if (aliases.has(key) && aliases.get(key) !== target) return null;
      aliases.set(key, target);
      const member = { sourceKey: source.sourceKey, boneId, sourceBoneKey: key };
      if (source.legacySourceKey) {
        member.legacySourceBoneKey = sourceBoneKey(
          source.legacySourceKey,
          boneId + Number(source.legacyBoneIdOffset || 0),
        );
      }
      joints[target].members.push(member);
      joints[target].representativeMember ||= member;
    }
  }
  joints.forEach((joint) => {
    joint.members.sort((left, right) => left.sourceBoneKey.localeCompare(right.sourceBoneKey));
    joint.signature = JSON.stringify(
      joint.members.length
        ? joint.members.map((member) => member.sourceBoneKey)
        : [`game:${reference.id}:${joint.jointId}`],
    );
    joint.evidence.memberCount = joint.members.length;
    if (joint.members.some((member) => member.legacySourceBoneKey)) {
      joint.legacySignature = JSON.stringify(
        joint.members
          .map((member) => member.legacySourceBoneKey || member.sourceBoneKey)
          .sort((left, right) => left.localeCompare(right)),
      );
    }
  });
  const forest = orientModelForest(joints, edges, roots);
  const positions = [...pivots.values()];
  const minimum = positions.reduce((a, b) => a.map((v, i) => Math.min(v, b[i])), [...positions[0]]);
  const maximum = positions.reduce((a, b) => a.map((v, i) => Math.max(v, b[i])), [...positions[0]]);
  const radius = Math.max(1e-8, new Vector3(...minimum).distanceTo(new Vector3(...maximum)) / 2);
  return {
    joints,
    edges,
    ...forest,
    sourceBoneToModelJointMap: aliases,
    modelReferenceRadius: radius,
    gameRig: reference,
    authoredRestFrames: frames,
    authoredRestPivots: pivots,
    authoredHumanoidControls: reference.humanoid_controls || null,
    reconciliation: {
      identityMode: 'game-skeleton',
      sourceBoneCount: aliases.size,
      equivalenceClusterCount: joints.filter((joint) => joint.members.length > 1).length,
      skeletonId: reference.id,
      modelReferenceRadius: radius,
    },
  };
}

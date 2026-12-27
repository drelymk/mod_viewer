// Neutral skin joints carry authored source-scoped weights into Blender groups.
import * as THREE from 'three';

export function attachExportWeights(geometry, vertices, state) {
  const count = state.influenceCount;
  const vertexCount = state.indices.length / count;
  if (![1, 2, 4, 8].includes(count) || !Number.isInteger(vertexCount) || state.weights.length !== state.indices.length)
    throw new Error('Invalid export skin data.');
  let unweightedVertices = 0;
  const boneIds = new Set();

  for (const vertex of vertices.keys()) {
    if (vertex >= vertexCount) throw new Error('Export skin data does not match geometry.');
    let weighted = false;
    for (let slot = 0; slot < count; slot += 1) {
      const offset = vertex * count + slot;
      const id = state.indices[offset],
        weight = state.weights[offset];
      if (!Number.isInteger(id) || id < 0 || !Number.isFinite(weight) || weight < 0) {
        throw new Error('Invalid export skin influence.');
      }
      if (weight > 0) {
        weighted = true;
        boneIds.add(id);
      }
    }
    if (!weighted) unweightedVertices++;
  }
  const ids = [...boneIds].sort((a, b) => a - b);
  // JOINTS_n are unsigned shorts; use a compact palette, never truncate u32 IDs.
  if (ids.length + 1 + Number(unweightedVertices > 0) > 65536) throw new Error('Export skin has too many joints.');
  const root = new THREE.Bone();
  root.name = 'WeightRoot';
  const bones = [root];
  const palette = new Map();
  for (const id of ids) {
    const bone = new THREE.Bone();
    bone.name = String(id);
    bone.userData.modViewer = {
      sourceKey: state.skinningSourceKey,
      boneId: id,
    };
    palette.set(id, bones.length);
    bones.push(bone);
    root.add(bone);
  }
  const unweightedIndex = bones.length;
  if (unweightedVertices) {
    const bone = new THREE.Bone();
    bone.name = 'Unweighted';
    bones.push(bone);
    root.add(bone);
  }
  const sets = Array.from({ length: Math.ceil(count / 4) }, () => ({
    joints: new Uint16Array(vertices.size * 4),
    weights: new Float32Array(vertices.size * 4),
  }));
  const keys = new Array(count);
  const sums = new Float64Array(count);
  let row = 0;
  for (const vertex of vertices.keys()) {
    let length = 0;
    for (let slot = 0; slot < count; slot++) {
      const offset = vertex * count + slot;
      const weight = state.weights[offset];
      if (!weight) continue;
      const id = state.indices[offset];
      let i = 0;
      while (i < length && keys[i] !== id) i++;
      if (i === length) {
        keys[length++] = id;
        sums[i] = 0;
      }
      sums[i] += weight;
    }
    let total = 0;
    for (let i = 0; i < length; i++) total += sums[i];
    if (!length) {
      sets[0].joints[row] = unweightedIndex;
      sets[0].weights[row] = 1;
    }
    for (let i = 0; i < length; i++) {
      const buffer = sets[i >> 2];
      buffer.joints[row + (i % 4)] = palette.get(keys[i]);
      buffer.weights[row + (i % 4)] = sums[i] / total;
    }
    row += 4;
  }
  for (const [set, { joints, weights }] of sets.entries()) {
    geometry.setAttribute(set ? `JOINTS_${set}` : 'skinIndex', new THREE.BufferAttribute(joints, 4));
    geometry.setAttribute(set ? `WEIGHTS_${set}` : 'skinWeight', new THREE.BufferAttribute(weights, 4));
  }
  geometry.userData.exportWeights = {
    root,
    bones,
    metadata: {
      sourceKey: state.skinningSourceKey,
      sourceFile: state.skinningSourceFile,
      boneIdOffset: state.skinningBoneOffset,
      influenceCount: count,
      normalized: true,
      joints: 'neutral placeholders',
      unweightedVertices,
    },
  };
}

import { Matrix3, Matrix4 } from 'three';
import { Fn, If, Loop, float, uint, instanceIndex, vec3 } from 'three/tsl';
import { createGpuDeformation, gpuDeformationSupported } from '../mesh/deformation-gpu.js';
import { applyWeightedNormalDeformationInto, applyWeightedTransformDeformationInto } from './weight-deformation.js';
import { morphBaseline } from './animation-morphs.js';

/** Whether the mesh's GPU session was built for another facial morph set and must be rebuilt. */
export const animationGpuStale = (state) =>
  !!state.animationGpu && state.animationGpu.morph !== (state.animationMorph || null);

// Asset clips retain their authored linear blend skinning and all eight influences.
export function createAnimationSkinningGpu(mesh, state) {
  // Reconstructed animation already owns a GPU buffer session for this mesh.
  if (mesh.userData.animationState) return null;
  const bones = state.boneIds;
  const vertexCount = state.baselinePositions.length / 3;
  const stride = 27; // position matrix, normal matrix, independent presence flags
  const rotationMatrix = new Matrix4();
  const normalMatrix = new Matrix3();
  const morph = state.animationMorph || null;
  const paletteSize = (bones.length + 1) * stride;
  const sourceLength = state.baselinePositions.length + (morph ? morph.ranges.length + morph.entries.length : 0);
  if (
    !gpuDeformationSupported([
      sourceLength * Float32Array.BYTES_PER_ELEMENT,
      state.baselineNormals?.byteLength || 0,
      state.indices.byteLength,
      state.weights.byteLength,
      vertexCount * 4,
      (paletteSize + (morph?.weights.length || 0)) * Float32Array.BYTES_PER_ELEMENT,
    ])
  )
    return null;
  const sourcePositions = morph ? new Float32Array(sourceLength) : state.baselinePositions;
  // Reuse the existing bindings for morph records and weights within WebGPU's buffer limit.
  if (morph) {
    sourcePositions.set(state.baselinePositions);
    sourcePositions.set(morph.ranges, state.baselinePositions.length);
    sourcePositions.set(morph.entries, state.baselinePositions.length + morph.ranges.length);
  }
  const slots = new Map(bones.map((bone, index) => [Number(bone), index + 1]));
  const gpu = createGpuDeformation(mesh, {
    normal: !!state.baselineNormals,
    deferUntilCompiled: true,
    splitMirror: true,
    // `outputs` names the buffers to land (all when omitted): picking reads only positions.
    materialize({ values, vertices }, outputs = null) {
      const transforms = new Map();
      const rotations = new Map();
      for (const [bone, slot] of slots) {
        const offset = slot * stride;
        if (values[offset + 25]) transforms.set(bone, new Matrix4().fromArray(values, offset));
        if (values[offset + 26]) rotations.set(bone, new Matrix3().fromArray(values, offset + 16));
      }
      const baseline = morphBaseline(state, morph ? { ...morph, weights: values.subarray(paletteSize) } : null);
      if (!outputs || outputs.has('position')) {
        const position = mesh.geometry.attributes.position.array;
        position.set(baseline.positions);
        applyWeightedTransformDeformationInto(
          position,
          baseline.positions,
          state.indices,
          state.weights,
          state.influenceCount,
          transforms,
          vertices,
        );
      }
      if (state.baselineNormals && (!outputs || outputs.has('normal'))) {
        const normal = mesh.geometry.attributes.normal.array;
        normal.set(baseline.normals);
        applyWeightedNormalDeformationInto(
          normal,
          baseline.normals,
          state.indices,
          state.weights,
          state.influenceCount,
          rotations,
          vertices,
        );
      }
    },
  });
  const { readBuffer } = gpu;
  const positions = readBuffer(sourcePositions);
  const normals = state.baselineNormals ? readBuffer(state.baselineNormals) : null;
  const weights = readBuffer(state.weights);
  const indices = readBuffer(
    Uint32Array.from(state.indices, (bone) => slots.get(bone) || 0),
    'uint',
  );
  const palette = readBuffer(new Float32Array(paletteSize + (morph?.weights.length || 0)));
  const values = new Float64Array(palette.value.array.length);
  const active = readBuffer(new Uint32Array(vertexCount), 'uint');
  const read3 = (buffer, offset) =>
    vec3(buffer.element(offset), buffer.element(offset.add(1)), buffer.element(offset.add(2)));
  const compute = Fn(() => {
    const offset = instanceIndex.mul(3);
    const p = read3(positions, offset).toVar();
    const n = normals ? read3(normals, offset).toVar() : null;
    if (morph) {
      const range = instanceIndex.mul(2).add(vertexCount * 3);
      const start = uint(positions.element(range));
      const end = uint(positions.element(range.add(1)));
      Loop({ start, end, type: 'uint', condition: '<' }, ({ i }) => {
        const source = i.mul(7).add(vertexCount * 5);
        const weight = palette.element(uint(positions.element(source)).add(paletteSize));
        p.addAssign(read3(positions, source.add(1)).mul(weight));
        if (n) n.addAssign(read3(positions, source.add(4)).mul(weight));
      });
      if (n) If(end.greaterThan(start), () => n.assign(n.div(n.length().max(1e-20))));
    }
    If(active.element(instanceIndex).greaterThan(0), () => {
      const sumPosition = vec3(0).toVar();
      const sumNormal = vec3(0).toVar();
      const positionWeight = float(0).toVar();
      const normalWeight = float(0).toVar();
      for (let influence = 0; influence < state.influenceCount; influence += 1) {
        const blend = instanceIndex.mul(state.influenceCount).add(influence);
        const weight = weights.element(blend);
        If(weight.greaterThan(0), () => {
          const bone = indices.element(blend).mul(stride);
          If(palette.element(bone.add(25)).greaterThan(0), () => {
            const transformed = read3(palette, bone)
              .mul(p.x)
              .add(read3(palette, bone.add(4)).mul(p.y))
              .add(read3(palette, bone.add(8)).mul(p.z))
              .add(read3(palette, bone.add(12)));
            sumPosition.addAssign(transformed.mul(weight));
            positionWeight.addAssign(weight);
          });
          if (n)
            If(palette.element(bone.add(26)).greaterThan(0), () => {
              const rotated = read3(palette, bone.add(16))
                .mul(n.x)
                .add(read3(palette, bone.add(19)).mul(n.y))
                .add(read3(palette, bone.add(22)).mul(n.z));
              sumNormal.addAssign(rotated.mul(weight));
              normalWeight.addAssign(weight);
            });
        });
      }
      p.assign(p.mul(positionWeight.oneMinus().max(0)).add(sumPosition));
      if (n) {
        const transformed = n.mul(normalWeight.oneMinus().max(0)).add(sumNormal).toVar();
        const length = transformed.length().toVar();
        n.assign(length.greaterThan(1e-10).select(transformed.div(length.max(1e-10)), n.div(n.length().max(1e-20))));
      }
    });
    for (const [axis, component] of ['x', 'y', 'z'].entries()) {
      gpu.position.element(offset.add(axis)).assign(p[component]);
      if (n) gpu.normal.element(offset.add(axis)).assign(n[component]);
    }
  })().compute(vertexCount);
  let previousVertices = null;
  return {
    morph,
    materialize: gpu.materialize,
    dispose: gpu.dispose,
    update(transforms, rotations, vertices) {
      if (vertices !== previousVertices) {
        active.value.array.fill(0);
        for (const vertex of vertices) active.value.array[vertex] = 1;
        active.value.needsUpdate = true;
        previousVertices = vertices;
      }
      // Updates and lazy reads are synchronous; reuse the last applied palette.
      values.fill(0);
      for (const [bone, slot] of slots) {
        const offset = slot * stride;
        const matrix = transforms.get(bone);
        const rotation = rotations?.get(bone);
        if (matrix) {
          matrix.toArray(values, offset);
          values[offset + 25] = 1;
        }
        if (rotation) {
          const normal = rotation.isMatrix3
            ? rotation
            : normalMatrix.setFromMatrix4(rotationMatrix.makeRotationFromQuaternion(rotation));
          normal.toArray(values, offset + 16);
          values[offset + 26] = 1;
        }
      }
      if (morph) values.set(morph.weights, paletteSize);
      palette.value.array.set(values);
      palette.value.needsUpdate = true;
      gpu.dispatch(compute, { values, vertices });
    },
  };
}

import { Matrix4, Vector3 } from 'three';
import { applyWeightedTransformDeformationInto } from '../weight-rig/weight-deformation.js';

const frames = new WeakMap();

function basis(points) {
  const [left, right, bottom, top] = [0, 3, 6, 9].map((i) => new Vector3().fromArray(points, i));
  const x = right.sub(left).normalize();
  const z = x.clone().cross(top.sub(bottom)).normalize();
  if (!z.lengthSq()) return null;
  return new Matrix4().makeBasis(x, z.clone().cross(x), z);
}

// Two spans from the immutable rest mesh follow the same palette as the draw.
// Sampling the live position attribute here would force a CPU mirror during GPU playback.
function createFrame(state) {
  const rest = state.baselinePositions;
  const vertices = [0, 0, 0, 0];
  for (let i = 1; i < rest.length / 3; i++) {
    for (let axis = 0; axis < 2; axis++) {
      const value = rest[3 * i + axis];
      if (value < rest[3 * vertices[2 * axis] + axis]) vertices[2 * axis] = i;
      if (value > rest[3 * vertices[2 * axis + 1] + axis]) vertices[2 * axis + 1] = i;
    }
  }
  const sample = (values, width) =>
    new values.constructor(vertices.flatMap((v) => Array.from(values.subarray(v * width, (v + 1) * width))));
  const points = sample(rest, 3);
  return {
    rest,
    points,
    reference: basis(points),
    posed: new Float32Array(12),
    indices: sample(state.indices, state.influenceCount),
    weights: sample(state.weights, state.influenceCount),
  };
}

export function updateFaceFrame(mesh, state, transforms) {
  const evidence = mesh.userData.materialEvidence;
  if (!transforms || !(evidence?.iris || evidence?.features?.includes('face_sdf'))) {
    frames.delete(mesh);
    return;
  }
  let frame = frames.get(mesh);
  if (frame?.rest !== state.baselinePositions) {
    frame = createFrame(state);
    frames.set(mesh, frame);
  }
  if (!frame.reference) return;
  applyWeightedTransformDeformationInto(
    frame.posed,
    frame.points,
    frame.indices,
    frame.weights,
    state.influenceCount,
    transforms,
  );
  const posed = basis(frame.posed);
  frame.inverse = posed && frame.reference.clone().multiply(posed.transpose());
}

export function headLightDirection(mesh, key) {
  const local = key.clone().transformDirection(new Matrix4().copy(mesh.matrixWorld).invert());
  const parent = mesh.parent;
  const owner = parent?.userData.blendLayers?.layer === mesh ? parent : mesh;
  const inverse = frames.get(owner)?.inverse;
  return inverse ? local.transformDirection(inverse) : local;
}

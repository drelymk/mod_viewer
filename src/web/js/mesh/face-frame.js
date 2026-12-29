import { BufferAttribute, Matrix4, Vector3 } from 'three';
import { applyWeightedTransformDeformationInto } from '../weight-rig/weight-deformation.js';

import { faceVertical, surfaceKind } from './face-seam.js';

const frames = new WeakMap();

// Interpolate coordinates before measuring distance so even large triangles
// retain a full-strength center. Vertex attributes follow both CPU and GPU poses.
export function prepareFaceCoordinates(mesh) {
  const { geometry, userData: data } = mesh;
  const kind = surfaceKind(data);
  const position = geometry?.attributes.position;
  if (!position || geometry.attributes.faceCoord || kind !== 'face') return;
  const rest = data.humanoidRestPositions ?? position.array;
  const vertical = faceVertical(data);
  const index = geometry.index?.array;
  let left = Infinity;
  let right = -Infinity;
  let bottom = Infinity;
  let top = -Infinity;
  for (let i = 0; i < (index?.length ?? position.count); i++) {
    const offset = (index ? index[i] : i) * 3;
    left = Math.min(left, rest[offset]);
    right = Math.max(right, rest[offset]);
    bottom = Math.min(bottom, rest[offset + vertical]);
    top = Math.max(top, rest[offset + vertical]);
  }
  if (!(right > left && top > bottom)) return;
  const coords = new Float32Array(position.count * 2);
  for (let i = 0; i < position.count; i++) {
    coords[2 * i] = (2 * (rest[3 * i] - left)) / (right - left) - 1;
    coords[2 * i + 1] = (2 * (rest[3 * i + vertical] - bottom)) / (top - bottom) - 1;
  }
  geometry.setAttribute('faceCoord', new BufferAttribute(coords, 2));
  mesh.material.needsUpdate = true;
}

function basis(points) {
  const [left, right, bottom, top] = [0, 3, 6, 9].map((i) => new Vector3().fromArray(points, i));
  const x = right.sub(left).normalize();
  const z = x.clone().cross(top.sub(bottom)).normalize();
  if (!z.lengthSq()) return null;
  return new Matrix4().makeBasis(x, z.clone().cross(x), z);
}

// Two spans from the immutable rest mesh follow the same palette as the draw.
// Sampling the live position attribute here would force a CPU mirror during GPU playback.
function createFrame(state, vertical) {
  const rest = state.baselinePositions;
  const vertices = [0, 0, 0, 0];
  for (let i = 1; i < rest.length / 3; i++) {
    for (let axis = 0; axis < 2; axis++) {
      const component = axis ? vertical : 0;
      const value = rest[3 * i + component];
      if (value < rest[3 * vertices[2 * axis] + component]) vertices[2 * axis] = i;
      if (value > rest[3 * vertices[2 * axis + 1] + component]) vertices[2 * axis + 1] = i;
    }
  }
  const sample = (values, width) =>
    new values.constructor(vertices.flatMap((v) => Array.from(values.subarray(v * width, (v + 1) * width))));
  const points = sample(rest, 3);
  return {
    rest,
    vertical,
    points,
    reference: basis(points),
    posed: new Float32Array(12),
    indices: sample(state.indices, state.influenceCount),
    weights: sample(state.weights, state.influenceCount),
  };
}

export function updateFaceFrame(mesh, state, transforms) {
  const evidence = mesh.userData.materialEvidence;
  if (!transforms || !(evidence?.portrait || evidence?.iris || evidence?.features?.includes('face_sdf'))) {
    frames.delete(mesh);
    return;
  }
  let frame = frames.get(mesh);
  const vertical = evidence.portrait?.forward.endsWith('y') ? 2 : 1;
  if (frame?.rest !== state.baselinePositions || frame.vertical !== vertical) {
    frame = createFrame(state, vertical);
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

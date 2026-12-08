// Lazy, time-sliced triangle BVH used by viewport picking. Three's default
// Mesh.raycast tests every triangle of every mesh, which stalls the UI on
// multi-million-triangle mods. The hierarchy is built per geometry from the
// authored positions/index/drawRange, rebuilt only when those change, and can be
// advanced in small slices so it never blocks input. Queries mirror Mesh.raycast
// (face winding, material side culling, draw-range-inclusive face indices).

import * as THREE from 'three';

const LEAF_SIZE = 8;
const BOX_PAD = 1e-6;
const states = new WeakMap();

const now = () => performance.now();

function drawWindow(geometry, entryTotal) {
  const start = Math.max(0, Number(geometry.drawRange?.start) || 0);
  const requested = Number(geometry.drawRange?.count);
  const available = Math.max(0, entryTotal - start);
  const count = Number.isFinite(requested) ? Math.min(available, Math.max(0, requested)) : available;
  return { start, triangles: Math.floor(count / 3) };
}

/** Typed-array fast path only; anything unusual falls back to three's raycast. */
export function bvhEligible(mesh) {
  const geometry = mesh?.geometry;
  const position = geometry?.getAttribute?.('position');
  const index = geometry?.index;
  return !!(
    mesh?.isMesh &&
    !mesh.isSkinnedMesh &&
    !Object.prototype.hasOwnProperty.call(mesh, 'raycast') &&
    mesh.material &&
    !Array.isArray(mesh.material) &&
    (position?.isBufferAttribute || (position?.isInterleavedBufferAttribute && position.data?.stride >= 3)) &&
    !position.normalized &&
    position.itemSize >= 3 &&
    !geometry.morphAttributes?.position?.length &&
    (!index || (index.isBufferAttribute && !index.isInterleavedBufferAttribute))
  );
}

// GPU deformation writes posed vertices into the interleaved buffer without a version bump,
// so it publishes a dispatch counter on the buffer for consumers like this one.
function backingBuffer(position) {
  return position.isInterleavedBufferAttribute ? position.data : position;
}

/** Same triangles (index, draw window, vertex count), whatever position attribute backs them. */
function sameTriangles(state, geometry) {
  const position = geometry.getAttribute('position');
  const index = geometry.index;
  const total = index ? index.count : position.count;
  const window = drawWindow(geometry, total);
  return (
    state.positionCount === position.count &&
    state.index === index &&
    state.indexVersion === (index ? index.version : 0) &&
    state.start === window.start &&
    state.triangles === window.triangles
  );
}

/**
 * Point the state at a position attribute. `mirror` reads `array`, which lands a pending
 * GPU pose on the CPU (a CPU skinning pass on large meshes); otherwise `peekArray` takes
 * the array as it stands, tagged with the pose it holds.
 */
function bindPositions(state, position, mirror) {
  const buffer = backingBuffer(position);
  const interleaved = position.isInterleavedBufferAttribute;
  const peek = !mirror && buffer.peekArray;
  state.position = position;
  state.array = peek ? buffer.peekArray() : buffer.array;
  state.stride = interleaved ? buffer.stride : position.itemSize;
  state.offset = interleaved ? position.offset : 0;
  state.positionVersion = buffer.version;
  state.epoch = peek ? buffer.mirroredEpoch : buffer.poseEpoch || 0;
}

/**
 * GPU deformation binding (or releasing) its storage swaps the position attribute without
 * changing a triangle, so the tree is kept and only re-measured on the next query.
 */
function adoptPosition(state, geometry) {
  const position = geometry.getAttribute('position');
  if (state.position === position) return;
  bindPositions(state, position, false);
  state.positionVersion = NaN;
}

function createState(geometry, mirror) {
  const position = geometry.getAttribute('position');
  const index = geometry.index;
  const { start, triangles } = drawWindow(geometry, index ? index.count : position.count);
  const capacity = Math.max(16, triangles);
  const state = {
    position: null,
    array: null,
    stride: 3,
    offset: 0,
    positionVersion: 0,
    epoch: 0,
    positionCount: position.count,
    index,
    indexVersion: index ? index.version : 0,
    start,
    triangles,
    complete: triangles === 0,
    leafFirst: null,
    leafCount: null,
    leafVertices: null,
    phase: 0,
    cursor: 0,
    order: new Uint32Array(triangles),
    triBounds: new Float32Array(triangles * 6),
    centroids: new Float32Array(triangles * 3),
    nodeCount: 0,
    nodeBounds: new Float32Array(capacity * 6),
    nodeLeft: new Int32Array(capacity),
    nodeStart: new Uint32Array(capacity),
    nodeSize: new Uint32Array(capacity),
    pending: [],
    invalid: null,
  };
  bindPositions(state, position, mirror);
  return state;
}

function growNodes(state, needed) {
  if (needed <= state.nodeLeft.length) return;
  const capacity = Math.max(needed, state.nodeLeft.length * 2);
  const bounds = new Float32Array(capacity * 6);
  bounds.set(state.nodeBounds);
  const left = new Int32Array(capacity);
  left.set(state.nodeLeft);
  const first = new Uint32Array(capacity);
  first.set(state.nodeStart);
  const size = new Uint32Array(capacity);
  size.set(state.nodeSize);
  state.nodeBounds = bounds;
  state.nodeLeft = left;
  state.nodeStart = first;
  state.nodeSize = size;
}

function vertexOf(state, entry) {
  return state.index ? state.index.array[entry] : entry;
}

function fillTriangleBounds(state, until) {
  const { triBounds, centroids, array, stride, offset: base0 } = state;
  const vertexLimit = state.positionCount;
  let triangle = state.cursor;
  for (; triangle < until; triangle += 1) {
    const base = state.start + triangle * 3;
    let minX = Infinity;
    let minY = Infinity;
    let minZ = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    let maxZ = -Infinity;
    let valid = true;
    for (let corner = 0; corner < 3; corner += 1) {
      const vertex = vertexOf(state, base + corner);
      if (!(vertex >= 0 && vertex < vertexLimit)) {
        valid = false;
        break;
      }
      const offset = base0 + vertex * stride;
      const x = array[offset];
      const y = array[offset + 1];
      const z = array[offset + 2];
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (z < minZ) minZ = z;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
      if (z > maxZ) maxZ = z;
    }
    if (!valid || !Number.isFinite(minX + minY + minZ + maxX + maxY + maxZ)) {
      // An unusable triangle can never be hit; keep it as an empty point box.
      minX = minY = minZ = maxX = maxY = maxZ = 0;
      (state.invalid ??= new Uint8Array(state.triangles))[triangle] = 1;
    }
    const slot = triangle * 6;
    triBounds[slot] = minX;
    triBounds[slot + 1] = minY;
    triBounds[slot + 2] = minZ;
    triBounds[slot + 3] = maxX;
    triBounds[slot + 4] = maxY;
    triBounds[slot + 5] = maxZ;
    centroids[triangle * 3] = (minX + maxX) * 0.5;
    centroids[triangle * 3 + 1] = (minY + maxY) * 0.5;
    centroids[triangle * 3 + 2] = (minZ + maxZ) * 0.5;
    state.order[triangle] = triangle;
  }
  state.cursor = triangle;
}

function splitNode(state, node, first, last) {
  const { order, triBounds, centroids } = state;
  let minX = Infinity;
  let minY = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  let maxZ = -Infinity;
  let cMinX = Infinity;
  let cMinY = Infinity;
  let cMinZ = Infinity;
  let cMaxX = -Infinity;
  let cMaxY = -Infinity;
  let cMaxZ = -Infinity;
  for (let i = first; i < last; i += 1) {
    const t = order[i];
    const b = t * 6;
    if (triBounds[b] < minX) minX = triBounds[b];
    if (triBounds[b + 1] < minY) minY = triBounds[b + 1];
    if (triBounds[b + 2] < minZ) minZ = triBounds[b + 2];
    if (triBounds[b + 3] > maxX) maxX = triBounds[b + 3];
    if (triBounds[b + 4] > maxY) maxY = triBounds[b + 4];
    if (triBounds[b + 5] > maxZ) maxZ = triBounds[b + 5];
    const c = t * 3;
    if (centroids[c] < cMinX) cMinX = centroids[c];
    if (centroids[c] > cMaxX) cMaxX = centroids[c];
    if (centroids[c + 1] < cMinY) cMinY = centroids[c + 1];
    if (centroids[c + 1] > cMaxY) cMaxY = centroids[c + 1];
    if (centroids[c + 2] < cMinZ) cMinZ = centroids[c + 2];
    if (centroids[c + 2] > cMaxZ) cMaxZ = centroids[c + 2];
  }
  const slot = node * 6;
  const nb = state.nodeBounds;
  nb[slot] = minX - BOX_PAD;
  nb[slot + 1] = minY - BOX_PAD;
  nb[slot + 2] = minZ - BOX_PAD;
  nb[slot + 3] = maxX + BOX_PAD;
  nb[slot + 4] = maxY + BOX_PAD;
  nb[slot + 5] = maxZ + BOX_PAD;
  state.nodeStart[node] = first;
  state.nodeSize[node] = last - first;
  state.nodeLeft[node] = -1;
  const count = last - first;
  if (count <= LEAF_SIZE) return;

  const extentX = cMaxX - cMinX;
  const extentY = cMaxY - cMinY;
  const extentZ = cMaxZ - cMinZ;
  const axis = extentX >= extentY && extentX >= extentZ ? 0 : extentY >= extentZ ? 1 : 2;
  const extent = axis === 0 ? extentX : axis === 1 ? extentY : extentZ;
  let middle = first + (count >> 1);
  if (extent > 0) {
    const split = (axis === 0 ? cMinX : axis === 1 ? cMinY : cMinZ) + extent * 0.5;
    let i = first;
    let j = last - 1;
    while (i <= j) {
      if (centroids[order[i] * 3 + axis] < split) i += 1;
      else {
        const swap = order[i];
        order[i] = order[j];
        order[j] = swap;
        j -= 1;
      }
    }
    // A one-sided partition (clustered centroids) falls back to an even split.
    if (i > first && i < last) middle = i;
  }
  growNodes(state, state.nodeCount + 2);
  const left = state.nodeCount;
  state.nodeCount += 2;
  state.nodeLeft[node] = left;
  state.pending.push(left, first, middle, left + 1, middle, last);
}

/** Advance the build. Returns true once the hierarchy is complete. */
function advanceBvh(state, budgetMs = Infinity) {
  if (state.complete) return true;
  const deadline = Number.isFinite(budgetMs) ? now() + budgetMs : Infinity;
  if (state.phase === 0) {
    const chunk = 32768;
    while (state.cursor < state.triangles) {
      fillTriangleBounds(state, Math.min(state.triangles, state.cursor + chunk));
      if (now() >= deadline) return false;
    }
    state.phase = 1;
    state.nodeCount = 1;
    state.pending.push(0, 0, state.triangles);
  }
  let steps = 0;
  const { pending } = state;
  while (pending.length) {
    const last = pending.pop();
    const first = pending.pop();
    const node = pending.pop();
    splitNode(state, node, first, last);
    steps += 1;
    if ((steps & 31) === 0 && now() >= deadline && pending.length) return false;
  }
  state.triBounds = null;
  state.centroids = null;
  state.pending = null;
  collectLeafVertices(state);
  state.complete = true;
  return true;
}

/**
 * Each leaf's distinct, usable vertices, so a refit reads every vertex about once
 * instead of once per triangle corner (shared by ~6 triangles on a closed mesh).
 */
function collectLeafVertices(state) {
  const { nodeCount, nodeLeft, nodeStart, nodeSize, order, invalid } = state;
  const indexArray = state.index ? state.index.array : null;
  const leafFirst = new Uint32Array(nodeCount);
  const leafCount = new Uint32Array(nodeCount);
  const leafVertices = new Uint32Array(state.triangles * 3);
  const seen = new Int32Array(state.positionCount).fill(-1);
  let fill = 0;
  for (let node = 0; node < nodeCount; node += 1) {
    if (nodeLeft[node] >= 0) continue;
    leafFirst[node] = fill;
    const first = nodeStart[node];
    const last = first + nodeSize[node];
    for (let i = first; i < last; i += 1) {
      const triangle = order[i];
      if (invalid !== null && invalid[triangle]) continue;
      const base = state.start + triangle * 3;
      for (let corner = 0; corner < 3; corner += 1) {
        const vertex = indexArray ? indexArray[base + corner] : base + corner;
        if (seen[vertex] === node) continue;
        seen[vertex] = node;
        leafVertices[fill] = vertex;
        fill += 1;
      }
    }
    leafCount[node] = fill - leafFirst[node];
  }
  state.leafFirst = leafFirst;
  state.leafCount = leafCount;
  state.leafVertices = leafVertices.slice(0, fill);
}

function positionsChanged(state) {
  const buffer = backingBuffer(state.position);
  return state.positionVersion !== buffer.version || state.epoch !== (buffer.poseEpoch || 0);
}

/**
 * Recompute every node box from the current vertex values without changing the tree.
 * A pose or shape change keeps the triangles, so this is one pass over the vertices
 * instead of a rebuild, and queries stay exact because boxes only ever bound them.
 */
function refitBvh(state) {
  // The query needs the current pose, so this read lands a lazily mirrored GPU pose.
  bindPositions(state, state.position, true);
  const { array, stride, offset: base0, nodeBounds: nb, nodeLeft, leafFirst, leafCount, leafVertices } = state;
  for (let node = state.nodeCount - 1; node >= 0; node -= 1) {
    const slot = node * 6;
    const left = nodeLeft[node];
    let minX = Infinity;
    let minY = Infinity;
    let minZ = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    let maxZ = -Infinity;
    if (left < 0) {
      const first = leafFirst[node];
      const last = first + leafCount[node];
      for (let i = first; i < last; i += 1) {
        const offset = base0 + leafVertices[i] * stride;
        const x = array[offset];
        const y = array[offset + 1];
        const z = array[offset + 2];
        // NaN (unusable vertex) fails every comparison, so it never widens the box.
        if (x < minX) minX = x;
        if (y < minY) minY = y;
        if (z < minZ) minZ = z;
        if (x > maxX) maxX = x;
        if (y > maxY) maxY = y;
        if (z > maxZ) maxZ = z;
      }
    } else {
      const a = left * 6;
      const b = a + 6;
      minX = Math.min(nb[a], nb[b]);
      minY = Math.min(nb[a + 1], nb[b + 1]);
      minZ = Math.min(nb[a + 2], nb[b + 2]);
      maxX = Math.max(nb[a + 3], nb[b + 3]);
      maxY = Math.max(nb[a + 4], nb[b + 4]);
      maxZ = Math.max(nb[a + 5], nb[b + 5]);
      // Children were already padded; undo so padding does not accumulate per level.
      minX += BOX_PAD;
      minY += BOX_PAD;
      minZ += BOX_PAD;
      maxX -= BOX_PAD;
      maxY -= BOX_PAD;
      maxZ -= BOX_PAD;
    }
    if (!(minX <= maxX && minY <= maxY && minZ <= maxZ)) {
      minX = minY = minZ = maxX = maxY = maxZ = 0;
    }
    nb[slot] = minX - BOX_PAD;
    nb[slot + 1] = minY - BOX_PAD;
    nb[slot + 2] = minZ - BOX_PAD;
    nb[slot + 3] = maxX + BOX_PAD;
    nb[slot + 4] = maxY + BOX_PAD;
    nb[slot + 5] = maxZ + BOX_PAD;
  }
}

/** Current (possibly still building) state for a geometry; rebuilt only when its triangles change. */
function currentState(mesh, mirror) {
  const geometry = mesh.geometry;
  let state = states.get(geometry);
  if (state && !sameTriangles(state, geometry)) state = null;
  if (state) adoptPosition(state, geometry);
  else {
    state = createState(geometry, mirror);
    states.set(geometry, state);
  }
  return state;
}

/**
 * A query-ready hierarchy: completes a pending build synchronously, then re-measures it
 * when the pose moved since its boxes were taken (also after a build that spanned a pose
 * change, whose early boxes measured older vertices).
 */
export function ensureBvh(mesh) {
  const state = currentState(mesh, true);
  advanceBvh(state);
  if (state.triangles > 0 && positionsChanged(state)) refitBvh(state);
  return state;
}

/** Whether a complete hierarchy exists; a changed pose only needs a cheap refit at query time. */
export function hasBvh(mesh) {
  const geometry = mesh?.geometry;
  const state = geometry ? states.get(geometry) : null;
  return !!state && state.complete && sameTriangles(state, geometry);
}

const edgeA = new THREE.Vector3();
const edgeB = new THREE.Vector3();

function triangleDistance(state, triangle, ox, oy, oz, dx, dy, dz, mode, far) {
  const { array, stride, offset } = state;
  const base = state.start + triangle * 3;
  const i0 = offset + vertexOf(state, base) * stride;
  const i1 = offset + vertexOf(state, base + 1) * stride;
  const i2 = offset + vertexOf(state, base + 2) * stride;
  // mode 0: FrontSide (cull back), 1: BackSide (swapped winding, cull), 2: DoubleSide.
  let ax;
  let ay;
  let az;
  let bx;
  let by;
  let bz;
  let cx;
  let cy;
  let cz;
  if (mode === 1) {
    ax = array[i2];
    ay = array[i2 + 1];
    az = array[i2 + 2];
    bx = array[i1];
    by = array[i1 + 1];
    bz = array[i1 + 2];
    cx = array[i0];
    cy = array[i0 + 1];
    cz = array[i0 + 2];
  } else {
    ax = array[i0];
    ay = array[i0 + 1];
    az = array[i0 + 2];
    bx = array[i1];
    by = array[i1 + 1];
    bz = array[i1 + 2];
    cx = array[i2];
    cy = array[i2 + 1];
    cz = array[i2 + 2];
  }
  const e1x = bx - ax;
  const e1y = by - ay;
  const e1z = bz - az;
  const e2x = cx - ax;
  const e2y = cy - ay;
  const e2z = cz - az;
  const nx = e1y * e2z - e1z * e2y;
  const ny = e1z * e2x - e1x * e2z;
  const nz = e1x * e2y - e1y * e2x;
  let ddn = dx * nx + dy * ny + dz * nz;
  let sign;
  if (ddn > 0) {
    if (mode !== 2) return -1;
    sign = 1;
  } else if (ddn < 0) {
    sign = -1;
    ddn = -ddn;
  } else return -1;
  const qx = ox - ax;
  const qy = oy - ay;
  const qz = oz - az;
  // dot(d, cross(q, e2))
  const ddqxe2 = sign * (dx * (qy * e2z - qz * e2y) + dy * (qz * e2x - qx * e2z) + dz * (qx * e2y - qy * e2x));
  if (ddqxe2 < 0) return -1;
  // dot(d, cross(e1, q))
  const dde1xq = sign * (dx * (e1y * qz - e1z * qy) + dy * (e1z * qx - e1x * qz) + dz * (e1x * qy - e1y * qx));
  if (dde1xq < 0) return -1;
  if (ddqxe2 + dde1xq > ddn) return -1;
  const qdn = -sign * (qx * nx + qy * ny + qz * nz);
  if (qdn < 0) return -1;
  const distance = qdn / ddn;
  return distance <= far ? distance : -1;
}

function boxEntry(bounds, slot, ox, oy, oz, ix, iy, iz, far) {
  let tMin = 0;
  let tMax = far;
  let t1 = (bounds[slot] - ox) * ix;
  let t2 = (bounds[slot + 3] - ox) * ix;
  if (t1 > t2) {
    const swap = t1;
    t1 = t2;
    t2 = swap;
  }
  if (t1 > tMin) tMin = t1;
  if (t2 < tMax) tMax = t2;
  t1 = (bounds[slot + 1] - oy) * iy;
  t2 = (bounds[slot + 4] - oy) * iy;
  if (t1 > t2) {
    const swap = t1;
    t1 = t2;
    t2 = swap;
  }
  if (t1 > tMin) tMin = t1;
  if (t2 < tMax) tMax = t2;
  t1 = (bounds[slot + 2] - oz) * iz;
  t2 = (bounds[slot + 5] - oz) * iz;
  if (t1 > t2) {
    const swap = t1;
    t1 = t2;
    t2 = swap;
  }
  if (t1 > tMin) tMin = t1;
  if (t2 < tMax) tMax = t2;
  return tMin <= tMax ? tMin : -1;
}

let traversalStack = new Int32Array(64);

function growStack() {
  const grown = new Int32Array(traversalStack.length * 2);
  grown.set(traversalStack);
  traversalStack = grown;
}

/**
 * Intersect a complete hierarchy with a mesh-local ray whose direction keeps the
 * world ray's parameterisation. Returns [{distance, triangle, entry}]: the face index
 * three reports and the triangle's first index slot. `firstOnly` keeps just the nearest
 * hit and `far` bounds the search so callers can share the best distance across meshes.
 */
export function raycastBvh(
  state,
  origin,
  direction,
  { side = THREE.FrontSide, far = Infinity, firstOnly = false } = {},
) {
  const hits = [];
  if (!state.complete || state.triangles === 0) return hits;
  const mode = side === THREE.BackSide ? 1 : side === THREE.DoubleSide ? 2 : 0;
  const { x: ox, y: oy, z: oz } = origin;
  const { x: dx, y: dy, z: dz } = direction;
  const ix = 1 / dx;
  const iy = 1 / dy;
  const iz = 1 / dz;
  const { invalid, order, nodeLeft, nodeStart, nodeSize } = state;
  const bounds = state.nodeBounds;
  let limit = far;
  let top = 0;
  if (boxEntry(bounds, 0, ox, oy, oz, ix, iy, iz, limit) < 0) return hits;
  traversalStack[top++] = 0;
  while (top > 0) {
    const node = traversalStack[--top];
    const left = nodeLeft[node];
    if (left < 0) {
      const first = nodeStart[node];
      const last = first + nodeSize[node];
      for (let i = first; i < last; i += 1) {
        const triangle = order[i];
        if (invalid !== null && invalid[triangle]) continue;
        const distance = triangleDistance(state, triangle, ox, oy, oz, dx, dy, dz, mode, limit);
        if (distance < 0) continue;
        const face = Math.floor(state.start / 3) + triangle;
        if (firstOnly) {
          hits.length = 0;
          limit = distance;
        }
        hits.push({ distance, triangle: face, entry: state.start + triangle * 3 });
      }
      continue;
    }
    const nearLeft = boxEntry(bounds, left * 6, ox, oy, oz, ix, iy, iz, limit);
    const nearRight = boxEntry(bounds, (left + 1) * 6, ox, oy, oz, ix, iy, iz, limit);
    // A midpoint split can be lopsided, so depth is not bounded by log2(triangles).
    if (top + 2 > traversalStack.length) growStack();
    if (nearLeft >= 0 && nearRight >= 0) {
      // Push the farther child first so the nearer one is visited next.
      if (nearLeft <= nearRight) {
        traversalStack[top++] = left + 1;
        traversalStack[top++] = left;
      } else {
        traversalStack[top++] = left;
        traversalStack[top++] = left + 1;
      }
    } else if (nearLeft >= 0) traversalStack[top++] = left;
    else if (nearRight >= 0) traversalStack[top++] = left + 1;
  }
  return hits;
}

/** Fill a three-compatible face record for a hit's first index slot. */
export function bvhFace(state, base) {
  const a = vertexOf(state, base);
  const b = vertexOf(state, base + 1);
  const c = vertexOf(state, base + 2);
  const { array, stride, offset } = state;
  const pa = offset + a * stride;
  const pb = offset + b * stride;
  const pc = offset + c * stride;
  edgeA.set(array[pc] - array[pb], array[pc + 1] - array[pb + 1], array[pc + 2] - array[pb + 2]);
  edgeB.set(array[pa] - array[pb], array[pa + 1] - array[pb + 1], array[pa + 2] - array[pb + 2]);
  return { a, b, c, normal: new THREE.Vector3().crossVectors(edgeA, edgeB).normalize(), materialIndex: 0 };
}

// ---------------------------------------------------------------------------
// Idle prewarm so the first click after a load never pays for the builds. It never
// mirrors a GPU pose: it indexes the array as it stands and the query re-measures.

const prewarmQueue = new Set();
let prewarmTimer = 0;
const PREWARM_SLICE_MS = 6;

function runPrewarmSlice() {
  prewarmTimer = 0;
  const started = now();
  for (const mesh of prewarmQueue) {
    const budget = Math.max(0.5, PREWARM_SLICE_MS - (now() - started));
    if (!bvhEligible(mesh) || advanceBvh(currentState(mesh, false), budget)) prewarmQueue.delete(mesh);
    if (now() - started >= PREWARM_SLICE_MS) break;
  }
  if (prewarmQueue.size) prewarmTimer = setTimeout(runPrewarmSlice, 16);
}

/** Build picking hierarchies for visible, eligible meshes in small idle slices. */
export function prewarmPickingBvh(meshes = []) {
  prewarmQueue.clear();
  for (const mesh of meshes || []) {
    if (mesh?.visible !== false && bvhEligible(mesh) && !hasBvh(mesh)) prewarmQueue.add(mesh);
  }
  if (prewarmQueue.size && !prewarmTimer) prewarmTimer = setTimeout(runPrewarmSlice, 250);
}

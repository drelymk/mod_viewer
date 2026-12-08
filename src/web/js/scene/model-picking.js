// Shared viewport raycasting for model selection and one-shot tools.

import * as THREE from 'three';
import { getLooseParts } from '../mesh/loose-parts.js';
import { bvhEligible, bvhFace, ensureBvh, raycastBvh } from './mesh-bvh.js';

function meshPickTargets(mesh) {
  const parts = getLooseParts(mesh);
  if (!parts.length) return [mesh];
  return mesh?.visible ? parts : [];
}

/** Return the same visible render targets used by single-mesh ray picking. */
export function modelPickTargets(meshes = []) {
  return [...(meshes || [])].flatMap(meshPickTargets).filter((mesh) => mesh?.visible);
}

/** Return the first visible model intersection at a client-space point. */
export function raycastModelAtClientPoint({ clientX, clientY, canvas, camera, meshes } = {}) {
  return raycastModelHitsAtClientPoint({ clientX, clientY, canvas, camera, meshes, firstOnly: true })[0] || null;
}

const inverseWorld = new THREE.Matrix4();
const boundsSphere = new THREE.Sphere();
const sphereHit = new THREE.Vector3();

/** Slab test in mesh space; the unnormalized local direction keeps world distances. */
function boxEntry(box, origin, direction) {
  let near = 0;
  let far = Infinity;
  for (const axis of ['x', 'y', 'z']) {
    const inverse = 1 / direction[axis];
    let t1 = (box.min[axis] - origin[axis]) * inverse;
    let t2 = (box.max[axis] - origin[axis]) * inverse;
    if (t1 > t2) [t1, t2] = [t2, t1];
    if (t1 > near) near = t1;
    if (t2 < far) far = t2;
  }
  return near <= far ? near : -1;
}

/**
 * A BVH pick candidate: its mesh-space ray and where that ray enters its bounds, after
 * the same sphere-then-box rejection as Mesh.raycast. Only bounds are read here, so a
 * mesh off the ray (or behind a nearer hit) never touches or mirrors its positions.
 */
function bvhCandidate(mesh, ray) {
  mesh.updateWorldMatrix(true, false);
  const geometry = mesh.geometry;
  if (geometry.boundingSphere === null) geometry.computeBoundingSphere();
  let entry = 0;
  if (geometry.boundingSphere) {
    boundsSphere.copy(geometry.boundingSphere).applyMatrix4(mesh.matrixWorld);
    if (!ray.intersectSphere(boundsSphere, sphereHit)) return null;
    if (!boundsSphere.containsPoint(ray.origin)) entry = ray.origin.distanceTo(sphereHit);
  }
  inverseWorld.copy(mesh.matrixWorld).invert();
  const origin = ray.origin.clone().applyMatrix4(inverseWorld);
  // Keep the direction unnormalized so the local ray parameter equals world distance.
  inverseWorld.setPosition(0, 0, 0);
  const direction = ray.direction.clone().applyMatrix4(inverseWorld);
  if (geometry.boundingBox) {
    const boxStart = boxEntry(geometry.boundingBox, origin, direction);
    if (boxStart < 0) return null;
    entry = Math.max(entry, boxStart);
  }
  return { mesh, entry, origin, direction };
}

/** Mesh.raycast equivalent over the per-geometry BVH, in the raycaster's world distances. */
function bvhHits({ mesh, origin, direction }, raycaster, far, firstOnly) {
  const state = ensureBvh(mesh);
  return raycastBvh(state, origin, direction, { side: mesh.material.side, far, firstOnly }).map((hit) => ({
    distance: hit.distance,
    point: raycaster.ray.at(hit.distance, new THREE.Vector3()),
    object: mesh,
    face: bvhFace(state, hit.entry),
    faceIndex: hit.triangle,
  }));
}

export function raycastModelHitsAtClientPoint({ clientX, clientY, canvas, camera, meshes, firstOnly = false } = {}) {
  const rect = canvas?.getBoundingClientRect?.();
  const width = Number(rect?.width);
  const height = Number(rect?.height);
  if (!rect || !camera || width <= 0 || height <= 0) return [];

  const pointer = new THREE.Vector2(
    ((Number(clientX) - rect.left) / width) * 2 - 1,
    -((Number(clientY) - rect.top) / height) * 2 + 1,
  );
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(pointer, camera);
  // Nearest bounds first: once a hit is closer than the next mesh's bounds entry, every
  // remaining mesh is skipped before it pays for a refit (and GPU pose mirror) of its tree.
  // Meshes on three's raycast have no cheap entry here and are tested first.
  const candidates = [];
  for (const mesh of modelPickTargets(meshes)) {
    if (!mesh.layers.test(raycaster.layers)) continue;
    if (!bvhEligible(mesh)) candidates.push({ mesh, entry: 0, origin: null });
    else {
      const candidate = bvhCandidate(mesh, raycaster.ray);
      if (candidate) candidates.push(candidate);
    }
  }
  candidates.sort((a, b) => a.entry - b.entry);
  const hits = [];
  let far = Infinity;
  for (const candidate of candidates) {
    if (firstOnly && candidate.entry > far) break;
    const found = candidate.origin
      ? bvhHits(candidate, raycaster, far, firstOnly)
      : raycaster.intersectObject(candidate.mesh, false);
    if (!found.length) continue;
    hits.push(...found);
    if (firstOnly) for (const hit of found) far = Math.min(far, hit.distance);
  }
  hits.sort((a, b) => a.distance - b.distance);
  return firstOnly ? hits.slice(0, 1) : hits;
}

function geometryRange(mesh) {
  const geometry = mesh?.geometry;
  const index = geometry?.index;
  const position = geometry?.getAttribute?.('position');
  const availableEntries = Number(index ? index.count : position?.count || 0);
  const drawStart = Math.max(0, Number(geometry?.drawRange?.start) || 0);
  const drawCount = Number(geometry?.drawRange?.count);
  const entryCount = Math.min(
    Math.max(0, availableEntries - drawStart),
    Number.isFinite(drawCount) ? Math.max(0, drawCount) : availableEntries,
  );
  return { index, position, drawStart, entryCount };
}

/** Resolve a rendered face back to the source mesh's authored triangle ordinal. */
export function authoredTriangleOrdinal(mesh, faceIndex) {
  const face = Number(faceIndex);
  if (!mesh || !Number.isInteger(face) || face < 0) return null;
  const { drawStart, entryCount } = geometryRange(mesh);
  // Raycast faceIndex already includes the index-buffer draw-range offset.
  if (face * 3 < drawStart || face * 3 + 2 >= drawStart + entryCount) return null;
  const partTriangles = mesh.userData?.loosePartTriangles;
  if (Array.isArray(partTriangles)) {
    const triangle = Number(partTriangles[face]);
    return Number.isInteger(triangle) && triangle >= 0 ? triangle : null;
  }
  return face;
}

function normalizedSelectionRect(selectionRect) {
  if (!selectionRect) return null;
  const left = Math.min(Number(selectionRect.left), Number(selectionRect.right));
  const right = Math.max(Number(selectionRect.left), Number(selectionRect.right));
  const top = Math.min(Number(selectionRect.top), Number(selectionRect.bottom));
  const bottom = Math.max(Number(selectionRect.top), Number(selectionRect.bottom));
  return [left, top, right, bottom].every(Number.isFinite) ? { left, top, right, bottom } : null;
}

/** Select a mesh only when one of its drawn triangles crosses the rectangle. */
export function meshIntersectsClientRect(options = {}) {
  return !intersectingClientTriangles(options).next().done;
}

/** Return visible model targets whose drawn triangles intersect. */
export function meshesInClientRect({ meshes, camera, canvas, selectionRect } = {}) {
  return modelPickTargets(meshes).filter((mesh) =>
    meshIntersectsClientRect({
      mesh,
      camera,
      canvas,
      selectionRect,
    }),
  );
}

function pointInRect(point, rect) {
  return point.x >= rect.left && point.x <= rect.right && point.y >= rect.top && point.y <= rect.bottom;
}

function orientation(a, b, c) {
  return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

function pointInTriangle(point, triangle) {
  const signs = triangle.map((vertex, index) => orientation(vertex, triangle[(index + 1) % 3], point));
  const hasPositive = signs.some((value) => value > 1e-7);
  const hasNegative = signs.some((value) => value < -1e-7);
  return !(hasPositive && hasNegative);
}

function onSegment(a, b, point) {
  return (
    point.x >= Math.min(a.x, b.x) - 1e-7 &&
    point.x <= Math.max(a.x, b.x) + 1e-7 &&
    point.y >= Math.min(a.y, b.y) - 1e-7 &&
    point.y <= Math.max(a.y, b.y) + 1e-7
  );
}

function segmentsIntersect(a, b, c, d) {
  const abC = orientation(a, b, c);
  const abD = orientation(a, b, d);
  const cdA = orientation(c, d, a);
  const cdB = orientation(c, d, b);
  const proper =
    ((abC > 1e-7 && abD < -1e-7) || (abC < -1e-7 && abD > 1e-7)) &&
    ((cdA > 1e-7 && cdB < -1e-7) || (cdA < -1e-7 && cdB > 1e-7));
  return (
    proper ||
    (Math.abs(abC) <= 1e-7 && onSegment(a, b, c)) ||
    (Math.abs(abD) <= 1e-7 && onSegment(a, b, d)) ||
    (Math.abs(cdA) <= 1e-7 && onSegment(c, d, a)) ||
    (Math.abs(cdB) <= 1e-7 && onSegment(c, d, b))
  );
}

function triangleIntersectsRect(triangle, rect) {
  if (Math.abs(orientation(...triangle)) <= 1e-7) return false;
  if (
    triangle.every((point) => point.x < rect.left) ||
    triangle.every((point) => point.x > rect.right) ||
    triangle.every((point) => point.y < rect.top) ||
    triangle.every((point) => point.y > rect.bottom)
  )
    return false;
  if (triangle.some((point) => pointInRect(point, rect))) return true;
  const corners = [
    { x: rect.left, y: rect.top },
    { x: rect.right, y: rect.top },
    { x: rect.right, y: rect.bottom },
    { x: rect.left, y: rect.bottom },
  ];
  if (corners.some((corner) => pointInTriangle(corner, triangle))) return true;
  const triangleEdges = triangle.map((point, index) => [point, triangle[(index + 1) % 3]]);
  const rectEdges = corners.map((point, index) => [point, corners[(index + 1) % 4]]);
  return triangleEdges.some(([start, end]) =>
    rectEdges.some(([rectStart, rectEnd]) => segmentsIntersect(start, end, rectStart, rectEnd)),
  );
}

/** Share triangle projection while allowing whole-mesh selection to stop at its first hit. */
function* intersectingClientTriangles({ mesh, camera, canvas, selectionRect } = {}) {
  const targetRect = normalizedSelectionRect(selectionRect);
  const canvasRect = canvas?.getBoundingClientRect?.();
  const width = Number(canvasRect?.width);
  const height = Number(canvasRect?.height);
  const { index, position, drawStart, entryCount } = geometryRange(mesh);
  if (
    !targetRect ||
    !mesh?.visible ||
    !camera ||
    !position ||
    !canvasRect ||
    width <= 0 ||
    height <= 0 ||
    entryCount < 3
  )
    return;

  mesh.updateWorldMatrix?.(true, false);
  const point = new THREE.Vector3();
  for (let face = 0; face * 3 + 2 < entryCount; face += 1) {
    const entries = [drawStart + face * 3, drawStart + face * 3 + 1, drawStart + face * 3 + 2];
    const vertices = entries.map((entry) => (index ? index.getX(entry) : entry));
    if (vertices.some((vertex) => !Number.isInteger(vertex) || vertex < 0 || vertex >= position.count)) continue;
    const triangle = vertices.map((vertex) => {
      point
        .set(position.getX(vertex), position.getY(vertex), position.getZ(vertex))
        .applyMatrix4(mesh.matrixWorld)
        .project(camera);
      return {
        x: canvasRect.left + ((point.x + 1) * width) / 2,
        y: canvasRect.top + ((1 - point.y) * height) / 2,
        z: point.z,
      };
    });
    if (
      !triangle.every((vertex) => [vertex.x, vertex.y, vertex.z].every(Number.isFinite)) ||
      triangle.every((vertex) => vertex.z < -1) ||
      triangle.every((vertex) => vertex.z > 1)
    )
      continue;
    if (triangleIntersectsRect(triangle, targetRect)) yield Math.floor((drawStart + face * 3) / 3);
  }
}

/** Project each drawn triangle once; rectangle selection always selects through. */
export function trianglesInClientRect(options = {}) {
  return [...intersectingClientTriangles(options)]
    .map((face) => authoredTriangleOrdinal(options.mesh, face))
    .filter((triangle) => triangle !== null);
}

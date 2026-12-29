import { Box3, BufferAttribute, Line3, Triangle, Vector3 } from 'three';
import { gameProfile } from '../app/game-profiles.js';

const previous = new WeakMap();

export function faceVertical(data) {
  const forward = data.materialEvidence?.portrait?.forward;
  const zUp = forward ? forward.endsWith('y') : gameProfile(data.materialProfile?.game)?.view?.uprightRotation;
  return zUp ? 2 : 1;
}

export function surfaceKind(data) {
  if (data.materialKindOverride) return data.materialKindOverride;
  if (data.materialKindReliable) return data.materialKind;
  return data.materialKind === 'face' && data.materialEvidence?.features?.includes('face_sdf') ? 'face' : null;
}

function rest(mesh) {
  return mesh.userData.humanoidRestPositions ?? mesh.geometry.attributes.position.array;
}

// Only the temporary graph joins coincident UV splits. Never change draw indices,
// attribute order or the source positions used by skinning.
function topology(mesh, vertical) {
  const positions = rest(mesh);
  const index = mesh.geometry.index.array;
  const points = new Map();
  const vertices = new Array(positions.length / 3);
  let bottom = Infinity;
  let top = -Infinity;
  for (const i of index) {
    if (vertices[i]) continue;
    const point = new Vector3().fromArray(positions, i * 3);
    const key = point.toArray().join(',');
    if (!points.has(key)) {
      points.set(key, { key, point, edges: new Map(), distance: Infinity });
      const height = point.getComponent(vertical);
      bottom = Math.min(bottom, height);
      top = Math.max(top, height);
    }
    vertices[i] = points.get(key);
  }
  for (let i = 0; i + 2 < index.length; i += 3) {
    const a = vertices[index[i]];
    const b = vertices[index[i + 1]];
    const c = vertices[index[i + 2]];
    if (a === b || b === c || a === c) continue;
    for (const [u, v] of [
      [a, b],
      [b, c],
      [c, a],
    ]) {
      const count = (u.edges.get(v) ?? 0) + 1;
      u.edges.set(v, count);
      v.edges.set(u, count);
    }
  }
  const boundary = [...points.values()].filter((v) => [...v.edges.values()].includes(1));
  return { mesh, vertices, points, boundary, bottom, top, links: new Set() };
}

// Sweep only boundary samples in each body's triangle bounds. Measuring to
// the surface also handles a dense face meeting a coarsely tessellated neck.
function matchSurface(boundary, body, tolerance, matched) {
  const positions = rest(body);
  const index = body.geometry.index.array;
  const triangle = new Triangle();
  const { a, b, c } = triangle;
  const nearest = new Vector3();
  for (let i = 0; i + 2 < index.length; i += 3) {
    a.fromArray(positions, 3 * index[i]);
    b.fromArray(positions, 3 * index[i + 1]);
    c.fromArray(positions, 3 * index[i + 2]);
    const low = Math.min(a.x, b.x, c.x) - tolerance;
    const high = Math.max(a.x, b.x, c.x) + tolerance;
    let start = 0;
    let end = boundary.length;
    while (start < end) {
      const middle = (start + end) >>> 1;
      if (boundary[middle].point.x < low) start = middle + 1;
      else end = middle;
    }
    for (let j = start; j < boundary.length && boundary[j].point.x <= high; j++) {
      const vertex = boundary[j];
      const p = vertex.point;
      if (
        matched.has(vertex) ||
        p.y < Math.min(a.y, b.y, c.y) - tolerance ||
        p.y > Math.max(a.y, b.y, c.y) + tolerance ||
        p.z < Math.min(a.z, b.z, c.z) - tolerance ||
        p.z > Math.max(a.z, b.z, c.z) + tolerance
      )
        continue;
      triangle.closestPointToPoint(p, nearest);
      if (nearest.distanceToSquared(p) <= tolerance * tolerance) matched.add(vertex);
    }
  }
}

// Multi-source Dijkstra. Stop beyond the fade band, retaining the first
// outside distances so interpolation on coarse triangles respects the width.
function distances(seeds, width) {
  const queue = seeds.map((vertex) => {
    vertex.distance = 0;
    return { vertex, distance: 0 };
  });
  while (queue.length) {
    const { vertex, distance } = queue[0];
    const last = queue.pop();
    if (queue.length) {
      let i = 0;
      while (2 * i + 1 < queue.length) {
        let child = 2 * i + 1;
        if (queue[child + 1]?.distance < queue[child].distance) child++;
        if (last.distance <= queue[child].distance) break;
        queue[i] = queue[child];
        i = child;
      }
      queue[i] = last;
    }
    if (distance !== vertex.distance) continue;
    for (const neighbor of vertex.edges.keys()) {
      const next = distance + vertex.point.distanceTo(neighbor.point);
      if (next >= neighbor.distance) continue;
      neighbor.distance = next;
      if (next >= width) continue;
      let i = queue.length;
      while (i && queue[(i - 1) >>> 1].distance > next) {
        queue[i] = queue[(i - 1) >>> 1];
        i = (i - 1) >>> 1;
      }
      queue[i] = { vertex: neighbor, distance: next };
    }
  }
}

// Sections can overlap at a material split. Require a shared edge, not just
// a single coincident point, before linking their distance graphs.
function faceGroups(faces, vertical) {
  const sections = faces.map((face) => topology(face, vertical));
  for (const [i, a] of sections.entries()) {
    for (const b of sections.slice(i + 1)) {
      for (const v of a.points.values()) {
        const other = b.points.get(v.key);
        if (!other || ![...v.edges.keys()].some((n) => other.edges.has(b.points.get(n.key)))) continue;
        a.links.add(b);
        b.links.add(a);
        v.edges.set(other, 2);
        other.edges.set(v, 2);
      }
    }
  }
  const groups = [];
  const pending = new Set(sections);
  for (const section of pending) {
    const group = new Set([section]);
    for (const part of group) {
      pending.delete(part);
      for (const link of part.links) group.add(link);
    }
    groups.push([...group]);
  }
  return groups;
}

function openNeighbors(vertex) {
  return [...vertex.edges].filter(([, count]) => count === 1).map(([v]) => v);
}

// Only index candidate edges in the face's rest bounds. Counting by position
// cancels internal edges even if a UV split duplicated their vertex IDs.
function nearbyEdges(mesh, box, vertical, below) {
  const positions = rest(mesh);
  const index = mesh.geometry.index.array;
  const edges = new Map();
  const a = new Vector3(),
    b = new Vector3();
  const bounds = new Box3();
  if (!index.some((i) => positions[3 * i + vertical] < below)) return [];
  for (let i = 0; i + 2 < index.length; i += 3) {
    for (let j = 0; j < 3; j++) {
      a.fromArray(positions, 3 * index[i + j]);
      b.fromArray(positions, 3 * index[i + ((j + 1) % 3)]);
      bounds.min.copy(a).min(b);
      bounds.max.copy(a).max(b);
      if (!box.intersectsBox(bounds) || a.equals(b)) continue;
      const u = a.toArray().join(','),
        v = b.toArray().join(',');
      const key = u < v ? u + '|' + v : v + '|' + u;
      edges.set(key, edges.has(key) ? null : { u, v, line: new Line3(a.clone(), b.clone()) });
    }
  }
  // Separate openings on one draw must not support each other's matches.
  const adjacent = new Map();
  for (const edge of edges.values()) {
    if (!edge) continue;
    for (const key of [edge.u, edge.v]) {
      if (!adjacent.has(key)) adjacent.set(key, []);
      adjacent.get(key).push(edge);
    }
  }
  const runs = [];
  for (const start of adjacent.keys()) {
    const run = new Set();
    const keys = new Set([start]);
    for (const key of keys) {
      for (const { u, v, line } of adjacent.get(key)) {
        keys.add(u);
        keys.add(v);
        run.add(line);
      }
      adjacent.delete(key);
    }
    runs.push([...run]);
  }
  return runs;
}

// A contact with an unknown material must follow an open edge chain on
// both surfaces. Check midpoints too so isolated crossings cannot bridge gaps.
function inferredSeeds(boundary, candidates, vertical, bottom, height) {
  const tolerance = height * 0.005;
  const box = new Box3().setFromPoints(boundary.map((v) => v.point)).expandByScalar(tolerance);
  const nearest = new Vector3();
  const seeds = new Set();
  for (const mesh of candidates) {
    for (const edges of nearbyEdges(mesh, box, vertical, bottom - height * 0.1)) {
      const close = (p) =>
        edges.some((edge) => edge.closestPointToPoint(p, true, nearest).distanceToSquared(p) <= tolerance * tolerance);
      const pending = new Set(boundary.filter((v) => close(v.point)));
      for (const start of pending) {
        const chain = new Set([start]);
        for (const v of chain) {
          pending.delete(v);
          for (const n of openNeighbors(v)) {
            if (pending.has(n) && close(v.point.clone().lerp(n.point, 0.5))) chain.add(n);
          }
        }
        if (chain.size < 4) continue;
        const span = new Box3().setFromPoints([...chain].map((v) => v.point));
        if (span.min.getComponent(vertical) > bottom + height * 0.5 || span.min.distanceTo(span.max) < height * 0.08)
          continue;
        for (const v of chain) seeds.add(v);
      }
    }
  }
  return [...seeds];
}

function solve(group, bodies, candidates, vertical, results) {
  const boundary = group.flatMap((section) => section.boundary);
  const bottom = Math.min(...group.map((section) => section.bottom));
  const height = Math.max(...group.map((section) => section.top)) - bottom;
  if (!boundary.length || !(height > 0)) return;
  boundary.sort((a, b) => a.point.x - b.point.x);
  const matched = new Set();
  for (const body of bodies) matchSurface(boundary, body, height * 0.005, matched);
  let seeds = boundary.filter((v) => matched.has(v) && openNeighbors(v).some((n) => matched.has(n)));
  if (!seeds.length) seeds = inferredSeeds(boundary, candidates, vertical, bottom, height);
  if (!seeds.length) return;
  const width = height * 0.15;
  distances(seeds, width);
  for (const { mesh, vertices } of group) {
    results.set(
      mesh,
      Float32Array.from(vertices, (v) => (Number.isFinite(v?.distance) ? v.distance / width : 1)),
    );
  }
}

function sameMeshes(a, b) {
  return a.length === b.length && a.every((m, i) => m === b[i]);
}

export function updateFaceSeams(meshes, refresh) {
  const bodies = [],
    candidates = [],
    faces = [];
  for (const mesh of meshes) {
    const data = mesh.userData;
    const kind = surfaceKind(data);
    if (mesh.geometry?.index && kind === 'face') {
      faces.push(mesh);
      continue;
    }
    if (previous.delete(mesh) && mesh.geometry?.hasAttribute('faceDistance')) {
      mesh.geometry.deleteAttribute('faceDistance');
      refresh(mesh);
    }
    if (!mesh.geometry?.index) continue;
    if (kind === 'body') bodies.push(mesh);
    else if ((!kind || kind === 'unknown') && (!data.materialKind || data.materialKind === 'unknown'))
      candidates.push(mesh);
  }
  for (const vertical of [1, 2]) {
    const parts = faces.filter((m) => faceVertical(m.userData) === vertical);
    if (!parts.length) continue;
    const cached = previous.get(parts[0]);
    if (
      cached?.vertical === vertical &&
      sameMeshes(cached.parts, parts) &&
      sameMeshes(cached.bodies, bodies) &&
      sameMeshes(cached.candidates, candidates)
    )
      continue;
    const snapshot = { parts, bodies, candidates, vertical };
    const results = new Map();
    if (bodies.length || candidates.length) {
      for (const group of faceGroups(parts, vertical)) solve(group, bodies, candidates, vertical, results);
    }
    for (const face of parts) {
      previous.set(face, snapshot);
      const values = results.get(face);
      const geometry = face.geometry;
      const attribute = geometry.attributes.faceDistance;
      if (values && attribute?.count === values.length) {
        attribute.array.set(values);
        attribute.needsUpdate = true;
        continue;
      }
      if (values) geometry.setAttribute('faceDistance', new BufferAttribute(values, 1));
      else if (attribute) geometry.deleteAttribute('faceDistance');
      else continue;
      refresh(face);
    }
  }
}

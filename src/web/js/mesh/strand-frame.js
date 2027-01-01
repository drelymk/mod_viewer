// Build a vertex strand frame from the authored UVs without welding seams.
// Fragment derivatives describe individual triangles and create faceted highlights.
export function prepareStrandFrame(geometry, THREE) {
  const { position, normal, uv } = geometry.attributes;
  if (!geometry.index || !position || !normal || !uv) return false;

  const frame = new THREE.BufferGeometry();
  frame.setIndex(geometry.index);
  frame.setAttribute('position', position);
  frame.setAttribute('normal', normal);
  frame.setAttribute('uv', uv);
  frame.computeTangents();
  const tangent = frame.attributes.tangent;
  if (!tangent) return false;

  const axis = new Float32Array(normal.count * 3);
  const restNormal = new Float32Array(normal.count * 3);
  const n = new THREE.Vector3();
  const t = new THREE.Vector3();
  const b = new THREE.Vector3();
  for (let i = 0; i < normal.count; i += 1) {
    n.fromBufferAttribute(normal, i).normalize();
    t.fromBufferAttribute(tangent, i);
    // The V direction is the bitangent of the UV frame.
    b.crossVectors(n, t).multiplyScalar(tangent.getW(i));
    if (!Number.isFinite(b.lengthSq()) || b.lengthSq() < 1e-12) {
      // Degenerate UVs have no strand direction. Use a stable local frame.
      t.set(Math.abs(n.x) < 0.8 ? 1 : 0, Math.abs(n.x) < 0.8 ? 0 : 1, 0);
      b.crossVectors(n, t);
    }
    b.normalize();
    n.toArray(restNormal, i * 3);
    b.toArray(axis, i * 3);
  }
  geometry.setAttribute('strandAxis', new THREE.BufferAttribute(axis, 3));
  geometry.setAttribute('strandRestNormal', new THREE.BufferAttribute(restNormal, 3));
  return true;
}

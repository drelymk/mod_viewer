// Nearest-surface depth pre-pass for a mod's own constant-alpha blended draws.

import * as THREE from 'three/webgpu';

// A blended draw that overlaps itself (crossing coat flaps, a sash over its suit) would otherwise show its
// farther surface wherever the index buffer happens to draw it first: a triangle mosaic. Writing the
// draw's depth first keeps only its nearest surface per pixel, whatever its triangle order. The offset
// pushes the pre-pass slightly behind the colour pass, so the nearest surface passes its own depth.
const materials = new Map();

function prepassMaterial(side) {
  let material = materials.get(side);
  if (!material) {
    material = new THREE.MeshBasicNodeMaterial({
      side,
      // Sorted with the transparent parts, just ahead of its own colour pass.
      transparent: true,
      colorWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: 1,
      polygonOffsetUnits: 1,
    });
    materials.set(side, material);
  }
  return material;
}

/** Attach one depth-only child drawn just before *mesh*; it shares the mesh's (deformed) geometry. */
export function attachBlendDepthPrepass(mesh, renderOrder) {
  const prepass = new THREE.Mesh(mesh.geometry, prepassMaterial(mesh.material.side));
  prepass.name = `${mesh.name || 'mesh'}-blend-depth`;
  prepass.renderOrder = renderOrder;
  prepass.layers.mask = mesh.layers.mask;
  prepass.castShadow = false;
  // Its parent's bounds can be stale while a rig drags it; never cull the pre-pass on its own.
  prepass.frustumCulled = false;
  prepass.raycast = () => {};
  mesh.add(prepass);
  mesh.userData.blendDepthPrepass = prepass;
}

/** Remove the child; its material is shared and never disposed, so this event releases its RenderObject. */
export function detachBlendDepthPrepass(mesh) {
  const prepass = mesh?.userData?.blendDepthPrepass;
  if (!prepass) return;
  mesh.remove(prepass);
  prepass.dispatchEvent({ type: 'dispose' });
  delete mesh.userData.blendDepthPrepass;
}

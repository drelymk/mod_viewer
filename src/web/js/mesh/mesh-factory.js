// Geometry construction and the public mesh API.
import * as THREE from 'three';
import { decodeF32, decodeU32 } from '../textures/decode.js';
import { prepareStrandFrame } from './strand-frame.js';
import { createGameMaterial, usesPackedNormal } from './material-profile.js';
import { materialConstruction } from './material-construction.js';
import { detachTextureUser } from './texture-users.js';
import { materialState } from './material-evidence.js';
import { refreshMeshTexture } from './mesh-material-state.js';
import { blendFromPayload } from './blend-state.js';
import { attachBlendLayers } from './blend-layers.js';

export { detachTextureUser };
export * from './mesh-textures.js';
export { refreshMeshTexture, activateMeshTextures, setMeshTextureState } from './mesh-material-state.js';
export { syncMaterialFeatures } from './material-evidence.js';

/** Keep authored normals at the neutral shape and derive normals only for a
 * shape whose positions have actually changed. */
export function updateGeometryNormals(mesh, deformed) {
  const normal = mesh.geometry.attributes.normal;
  const baseNormals = mesh.userData.baseNormals;
  if (!deformed && baseNormals && normal && normal.array.length === baseNormals.length) {
    normal.array.set(baseNormals);
    normal.needsUpdate = true;
    return;
  }
  if (!computeIndexedVertexNormals(mesh.geometry)) mesh.geometry.computeVertexNormals();
}

/** Typed-array equivalent of three's indexed computeVertexNormals: the same
 * face order, float32 accumulation and normalization, without per-vertex
 * Vector3 traffic. Returns false when the geometry needs three's general path. */
function computeIndexedVertexNormals(geometry) {
  const position = geometry.attributes.position;
  const normal = geometry.attributes.normal;
  const index = geometry.index;
  const plain = (attribute) => attribute && !attribute.isInterleavedBufferAttribute && attribute.itemSize === 3;
  if (!index || !plain(position) || !plain(normal) || normal.array.length !== position.array.length) return false;
  const p = position.array;
  const n = normal.array;
  const faces = index.array;
  n.fill(0);
  for (let face = 0; face + 2 < faces.length; face += 3) {
    const a = faces[face] * 3;
    const b = faces[face + 1] * 3;
    const c = faces[face + 2] * 3;
    const bx = p[b];
    const by = p[b + 1];
    const bz = p[b + 2];
    const cbx = p[c] - bx;
    const cby = p[c + 1] - by;
    const cbz = p[c + 2] - bz;
    const abx = p[a] - bx;
    const aby = p[a + 1] - by;
    const abz = p[a + 2] - bz;
    const nx = cby * abz - cbz * aby;
    const ny = cbz * abx - cbx * abz;
    const nz = cbx * aby - cby * abx;
    n[a] += nx;
    n[a + 1] += ny;
    n[a + 2] += nz;
    n[b] += nx;
    n[b + 1] += ny;
    n[b + 2] += nz;
    n[c] += nx;
    n[c + 1] += ny;
    n[c + 2] += nz;
  }
  for (let offset = 0; offset < n.length; offset += 3) {
    const x = n[offset];
    const y = n[offset + 1];
    const z = n[offset + 2];
    const inverse = 1 / (Math.sqrt(x * x + y * y + z * z) || 1);
    n[offset] = x * inverse;
    n[offset + 1] = y * inverse;
    n[offset + 2] = z * inverse;
  }
  normal.needsUpdate = true;
  return true;
}

export function buildMesh(name, data, materialProfile = null, options = {}) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(decodeF32(data.pos), 3));
  if (data.uv) {
    const uv = new THREE.BufferAttribute(decodeF32(data.uv), 2);
    geo.setAttribute('uv', uv);
    for (const [index, reference] of Object.entries(data.extra_uvs || {})) {
      if (!/^[1-3]$/.test(index)) continue;
      const values = decodeF32(reference);
      if (values.length === uv.array.length) geo.setAttribute('uv' + index, new THREE.BufferAttribute(values, 2));
    }
  }
  geo.setIndex(new THREE.BufferAttribute(decodeU32(data.idx), 1));

  if (data.normal) {
    geo.setAttribute('normal', new THREE.BufferAttribute(decodeF32(data.normal), 3));
  } else {
    geo.computeVertexNormals();
  }
  if (['strand', 'hair_highlight', 'luster'].includes(data.material_features?.surface?.highlights?.kind)) {
    prepareStrandFrame(geo, THREE);
  }

  const fallback = 0xcccccc;
  // How the part is see-through (blend-state.js). A masked part's see-through mask is a channel of its own light
  // map or diffuse, so it has nothing of its own to load.
  const blend = blendFromPayload(data);
  const mat = createGameMaterial(
    materialProfile,
    fallback,
    materialConstruction(materialProfile, data.material_features, {
      hasUv: !!data.uv,
      blend,
      ramp: data.shading_ramp,
    }),
  );

  const mesh = new THREE.Mesh(geo, mat);
  mesh.userData.basePositions = new Float32Array(geo.attributes.position.array);
  // Keep immutable rest positions for the primary geometry-fitted humanoid
  // control rig and its binding diagnostics.
  mesh.userData.humanoidRestPositions = mesh.userData.basePositions;
  mesh.userData.baseNormals = data.normal ? new Float32Array(geo.attributes.normal.array) : null;
  mesh.userData.hasAuthoredNormals = !!data.normal;
  mesh.userData.skinningAvailable = data.skinning_available === true;
  mesh.userData.pendingAlpha =
    data.texture_pending === true && (data.blend_mode === 'masked' || data.blend_mode === 'translucent');
  // Weightless Asset parts join only when an extracted rig proves their native weights.
  mesh.userData.rigAttachmentAvailable = data.rig_attachment_available === true;
  mesh.userData.shapeTargets = (data.shape_targets || []).map((target) => ({
    var: target.var,
    mode: target.mode,
    positions: new Float32Array(decodeF32(target.pos)),
    lowPositions: target.low_pos ? new Float32Array(decodeF32(target.low_pos)) : null,
  }));
  mesh.userData.texKey = data.tex_key || null;
  // The draw's own resolved default (core/geometry/mesh_builder.py's per-draw
  // tex_key) -- what an unselected mesh falls back to once no toggle-driven
  // texture_variants condition matches (see visibility.js's
  // applyTextureVariant). Immutable; setMeshTextureState updates the stable
  // binding state without rebuilding the material.
  mesh.userData.defaultTexKey = data.tex_key || null;
  const authoredNormalMapKey = data.normal_map_key || null;
  mesh.userData.normalMapKey = usesPackedNormal(mat) ? null : authoredNormalMapKey;
  mesh.userData.selectedNormalMapKey = authoredNormalMapKey;
  mesh.userData.normalDataKey = data.normal_data_key || null;
  mesh.userData.lightMapKey = data.light_map_key || null;
  mesh.userData.materialMapKey = data.material_map_key || null;
  mesh.userData.emissionMapKey = data.emission_map_key || null;
  mesh.userData.opacityMapKey = data.opacity_map_key || null;
  mesh.userData.component = data.component || null;
  Object.assign(mesh.userData, materialState(data, materialProfile, options));
  mesh.userData.materialPending = options.materialPending === true;
  // The authored blend survives material replacement (profile swaps rebuild the material from it).
  mesh.userData.blend = blend;
  mesh.userData.shadingRamp = data.shading_ramp;
  mesh.userData.normalMapYSign = Number.isFinite(data.normal_map_y_sign) ? data.normal_map_y_sign : -1;
  // Keep the authored normal-map default even while a packed profile hides
  // it. A later profile swap may need to restore that role in place.
  mesh.userData.defaultNormalMapKey = authoredNormalMapKey;
  mesh.userData.defaultNormalDataKey = mesh.userData.normalDataKey;
  mesh.userData.defaultLightMapKey = mesh.userData.lightMapKey;
  mesh.userData.defaultMaterialMapKey = mesh.userData.materialMapKey;
  mesh.userData.defaultEmissionMapKey = mesh.userData.emissionMapKey;
  mesh.userData.defaultOpacityMapKey = mesh.userData.opacityMapKey;
  mesh.userData.fallbackColor = fallback;
  mesh.userData.textureRequestsDeferred = options.deferTextureRequests === true;
  // Model meshes with equal material inputs draw with one material (material-sharing.js).
  mesh.userData.sharesMaterial = true;
  mesh.castShadow = mesh.receiveShadow = true;
  attachBlendLayers(mesh);
  try {
    refreshMeshTexture(mesh);
    return mesh;
  } catch (error) {
    detachTextureUser(mesh);
    throw error;
  }
}

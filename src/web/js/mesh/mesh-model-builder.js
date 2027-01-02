// Build and register live model meshes from a backend payload. UI panels bind
// their rows to the returned meshes but do not own this model construction.

import { buildMesh, detachTextureUser } from './mesh-factory.js';
import { addMesh, refreshFaceSeams, removeMeshes } from './mesh-state.js';
import { normalizeColorAdjustment } from './color-adjustment.js';
import { syncMeshColorAdjustment } from './mesh-color-session.js';
import { registerAnimatedMesh } from './animation-runtime.js';
import { stageMaterialProfiles } from './material-profiles.js';

/** Build the registered live meshes represented by a payload. */
export function buildPayloadMeshes(entries = {}, modPath = null, meshNames = {}, materialProfiles = {}, options = {}) {
  const texturePools = options.texturePools || {};
  const colorAdjustments = options.colorAdjustments || {};
  const animationClocks = options.animations || {};
  const liveMeshes = new Map();
  const stagedProfiles = options.profileStage || stageMaterialProfiles(materialProfiles);
  const profiles = stagedProfiles.profiles;
  try {
    for (const [name, entry] of Object.entries(entries)) {
      if (entry?.error) continue;
      const metadataKey = entry.identity.key;
      const materialProfile = profiles[entry.material_profile_id] || null;
      const mesh = buildMesh(name, entry, materialProfile, {
        materialPending: options.deferTextureRequests,
        deferTextureRequests: options.deferTextureRequests,
        sourceProfile: profiles[entry.material_source_profile_id] || null,
        baseProfile: profiles[entry.material_base_profile_id] || materialProfile,
      });
      try {
        const texturePool = entry.texture_pool_id ? texturePools[entry.texture_pool_id] || [] : [];
        mesh.userData.semanticKey = name;
        mesh.userData.identity = entry.identity;
        mesh.userData.metadataKey = metadataKey;
        mesh.userData.colorAdjustment = normalizeColorAdjustment(colorAdjustments[metadataKey]);
        mesh.userData.texturePool = texturePool;
        mesh.userData.displayName = meshNames[metadataKey] || entry.display_name || null;
        mesh.userData.meshNames = meshNames;
        mesh.userData.modPath = modPath;
        mesh.userData.assetFill = entry.asset_fill === true;
        mesh.userData.animationSkinningToken = entry.animation_skinning_available ? options.animationRigToken : null;
        // Diagnostic-only projection. Operational identity remains the semantic
        // key and component grouping resolved by the panel.
        mesh.userData.assetEntry = entry;
        addMesh(mesh, entry.conditions, entry.sources, entry.texture_variants, {
          normal_map: entry.normal_map_variants,
          normal_data: entry.normal_data_variants,
          light_map: entry.light_map_variants,
          material_map: entry.material_map_variants,
          emission_map: entry.emission_map_variants,
          opacity_map: entry.opacity_map_variants,
        });
      } catch (error) {
        detachTextureUser(mesh);
        removeMeshes([mesh]);
        throw error;
      }
      liveMeshes.set(name, mesh);
      registerAnimatedMesh(mesh, entry.animation_id, entry.animation_geometry, animationClocks);
      if (!options.deferTextureRequests) syncMeshColorAdjustment(mesh, { render: false });
      // addMesh establishes automatic defaults; restore persisted viewer
      // choices only after that initialization has completed.
      if (Object.hasOwn(entry, 'saved_texture_override')) {
        mesh.userData.manualTexOverride = entry.saved_texture_override;
      }
    }
    if (!options.deferTextureRequests) refreshFaceSeams();
    if (!options.profileStage) stagedProfiles.commit();
  } catch (error) {
    removeMeshes([...liveMeshes.values()]);
    throw error;
  }
  return liveMeshes;
}

function matchesMaterialBindings(mesh, evidence = mesh.userData.materialEvidence) {
  const bindings = evidence?.bindings;
  return (
    bindings &&
    (bindings.tex_key ?? null) === (mesh.userData.texKey ?? null) &&
    (bindings.light_map_key ?? null) === (mesh.userData.lightMapKey ?? null) &&
    (!Object.hasOwn(bindings, 'material_map_key') || bindings.material_map_key === mesh.userData.materialMapKey) &&
    (!Object.hasOwn(bindings, 'normal_data_key') || bindings.normal_data_key === mesh.userData.normalDataKey) &&
    (!Object.hasOwn(bindings, 'emission_map_key') || bindings.emission_map_key === mesh.userData.emissionMapKey) &&
    (bindings.normal_map_key ?? null) === (mesh.userData.selectedNormalMapKey ?? mesh.userData.normalMapKey ?? null)
  );
}

function interpretation(kind, profile) {
  return {
    materialKind: kind?.kind || 'unknown',
    materialKindReliable: kind?.reliable === true,
    materialKindReason: kind?.reason || '',
    materialProfile: profile,
  };
}

export function materialState(entry, profile, { sourceProfile, baseProfile }) {
  const verified = entry.material_source_kind;
  return {
    ...interpretation(
      { kind: entry.material_kind, reliable: entry.material_kind_reliable, reason: entry.material_kind_reason },
      profile,
    ),
    materialKindOverride: entry.material_kind_override || null,
    materialEvidence: entry.material_features || null,
    materialChoices:
      verified && !entry.material_kind_override && sourceProfile && baseProfile
        ? {
            verified: interpretation(verified, sourceProfile),
            fallback: interpretation(entry.material_fallback_kind, baseProfile),
          }
        : null,
  };
}

export function liveMaterialSelection(mesh, state = mesh.userData) {
  const choices = state.materialChoices;
  if (!choices) return null;
  return matchesMaterialBindings(mesh, state.materialEvidence) ? choices.verified : choices.fallback;
}

export function syncMaterialFeatures(mesh) {
  const evidence = mesh.userData.materialEvidence;
  const bindings = evidence?.bindings;
  const matches = matchesMaterialBindings(mesh);
  if (matches) {
    mesh.userData.materialFeatures = evidence;
    return;
  }
  // A verified normal is independent of all other primary inputs.
  const normal = bindings?.normal_map_key;
  mesh.userData.materialFeatures =
    normal &&
    normal === mesh.userData.normalMapKey &&
    normal === evidence.renderTextures?.normal_map &&
    evidence.features?.includes('normal_strength')
      ? {
          features: ['normal_strength'],
          normal_strength: evidence.normal_strength,
          renderTextures: { normal_map: normal },
        }
      : null;
}

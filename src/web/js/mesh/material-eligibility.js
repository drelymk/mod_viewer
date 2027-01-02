// Shared construction descriptors and live binding eligibility for native techniques.
export function irisSlots(iris) {
  return ['eye_mask', ...(iris.embedded ? [] : ['eye_matcap']), ...iris.layers.map((layer) => layer.slot)];
}

export function techniqueDescriptors(proof, profile) {
  const textures = proof?.renderTextures || {};
  const faceTexture = proof?.portrait ? proof.textures?.face_sdf : textures.face_sdf;
  const faceSdf =
    (Boolean(proof?.portrait) || profile?.face_model === 'directional_sdf') &&
    proof?.features?.includes('face_sdf') === true &&
    faceTexture?.startsWith('light_map::') === true;
  const candidate = profile?.eye_model === 'layered_iris' ? proof?.iris : null;
  const iris =
    proof?.features?.includes('layered_iris') &&
    candidate?.layers?.length &&
    (!candidate.embedded || textures.diffuse?.startsWith('diffuse::')) &&
    irisSlots(candidate).every((slot) => textures[slot]?.startsWith(slot === 'eye_mask' ? 'light_map::' : 'diffuse::'))
      ? candidate
      : null;
  return { faceSdf, iris };
}

export function techniqueBindings(mesh) {
  const { materialFeatures: proof, materialKind, materialKindOverride } = mesh.userData;
  const { faceSdf, iris } = techniqueDescriptors(proof, mesh.userData.materialProfile);
  const allows = (kind) => materialKind === kind && (!materialKindOverride || materialKindOverride === kind);
  const faceKind = proof?.portrait?.layer === 'iris' ? 'eye' : 'face';
  const faceKey =
    faceSdf && allows(faceKind) ? (proof.portrait ? proof.textures.face_sdf : proof.renderTextures.face_sdf) : null;
  const irisKeys =
    iris && allows('eye')
      ? Object.fromEntries(irisSlots(iris).map((slot) => [slot, proof.renderTextures[slot]]))
      : null;
  return { faceKey, irisKeys };
}

export function supportsCharacterPacked(profile) {
  return profile?.packed_model === 'character_packed';
}

export function packedFeatures(mesh) {
  const { materialFeatures: proof, materialProfile, materialKind, materialKindOverride } = mesh.userData;
  if (!supportsCharacterPacked(materialProfile) || !proof?.features) return null;
  const has = (feature) => proof.features.includes(feature);
  const hair = has('hair_map') && materialKind === 'hair';
  if (
    materialKindOverride &&
    !(hair && materialKindOverride === 'hair') &&
    !(has('layered_iris') && materialKindOverride === 'eye') &&
    !(has('face_sdf') && materialKindOverride === 'face') &&
    !((has('shell') || has('crystal')) && materialKindOverride === 'special')
  )
    return null;
  const light = proof.renderTextures?.light_map;
  const normal = proof.renderTextures?.normal_map;
  const lightKey = hair && light?.startsWith('light_map::') ? light : null;
  const normalKey = has('normal_b_id') && normal?.startsWith('normal_map::') ? normal : null;
  return lightKey || normalKey ? { lightKey, normalKey, hair: !!lightKey } : null;
}

export function normalStrength(mesh) {
  const { materialFeatures: proof, materialProfile, normalMapKey } = mesh.userData;
  const scale = proof?.normal_strength;
  return materialProfile?.normal_strength_model === 'verified' &&
    materialProfile.normal_source === 'normal_map' &&
    normalMapKey?.startsWith('normal_map::') &&
    proof?.renderTextures?.normal_map === normalMapKey &&
    proof.features?.includes('normal_strength') &&
    Number.isFinite(scale) &&
    scale >= 0 &&
    scale <= 2
    ? scale
    : 1;
}

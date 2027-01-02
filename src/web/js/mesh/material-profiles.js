// One immutable interpretation per ID in the displayed model. Unsupported
// game/API pairs share rendering rules but retain their own diagnostic identity.
const profiles = new Map();
let fallback;

export function signature(value) {
  return JSON.stringify(value, (_, item) =>
    item && typeof item === 'object' && !Array.isArray(item)
      ? Object.fromEntries(
          Object.keys(item)
            .sort()
            .map((key) => [key, item[key]]),
        )
      : item,
  );
}

function freeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

export function stageMaterialProfiles(table = {}) {
  const staged = Object.entries(table).map(([id, profile]) => {
    if (!profile || profile.id !== id) throw new Error(`Invalid material profile: ${id}`);
    const { game, texture_api, ...rendering } = profile;
    const key = id === 'none' ? JSON.stringify([id, game, texture_api]) : id;
    const stamp = signature(id === 'none' ? rendering : profile);
    return { id, key, stamp, profile: freeze(profile) };
  });
  function validate() {
    for (const { key, id, stamp } of staged) {
      const existing = id === 'none' ? fallback : profiles.get(key)?.stamp;
      if (existing !== undefined && existing !== stamp) throw new Error(`Material profile ID collision: ${id}`);
    }
  }
  validate();
  return {
    profiles: Object.fromEntries(staged.map(({ key, id, profile }) => [id, profiles.get(key)?.profile || profile])),
    commit() {
      // Fill may yield between staging and publication. Validate all before writing any.
      validate();
      for (const item of staged) {
        if (item.id === 'none') fallback = item.stamp;
        if (!profiles.has(item.key)) profiles.set(item.key, item);
      }
    },
  };
}

export function clearMaterialProfiles() {
  profiles.clear();
  fallback = undefined;
}

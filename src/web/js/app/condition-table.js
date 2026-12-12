// Expand bridge payloads whose texture-variant conditions are sent once in
// `condition_table` (see app/bridge/condition_table.py). Variants that share a
// condition share one object; consumers treat conditions as read-only.

// Payload names of mesh-state.js TEXTURE_ROLE_FIELDS; kept local so this bridge
// helper does not load the scene modules.
const VARIANT_FIELDS = Object.freeze([
  'texture_variants',
  'normal_map_variants',
  'normal_data_variants',
  'light_map_variants',
  'material_map_variants',
  'emission_map_variants',
  'opacity_map_variants',
]);

/** Replace condition indices in place and drop the table; no-op without one. */
export function expandConditionTable(payload) {
  const table = payload?.condition_table;
  if (!Array.isArray(table)) return payload;
  for (const entry of Object.values(payload.meshes || {})) {
    for (const field of VARIANT_FIELDS) {
      for (const variant of entry?.[field] || []) {
        if (typeof variant?.conditions !== 'number') continue;
        if (!Object.hasOwn(table, variant.conditions)) {
          throw new Error(`Invalid condition reference: ${variant.conditions}`);
        }
        variant.conditions = table[variant.conditions];
      }
    }
  }
  delete payload.condition_table;
  return payload;
}

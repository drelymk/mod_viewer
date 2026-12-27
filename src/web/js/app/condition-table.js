// The bridge sends repeated texture conditions and Asset slot evidence once.
// Consumers treat expanded arrays as read-only (see app/bridge/condition_table.py).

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

/** Restore shared arrays in place and drop the transport tables. */
export function expandConditionTable(payload) {
  const table = payload?.condition_table;
  const slots = payload?.slot_evidence_table;
  if (!Array.isArray(table) && !Array.isArray(slots)) return payload;
  for (const entry of Object.values(payload.meshes || {})) {
    const index = entry?.asset_slot_evidence;
    if (typeof index === 'number') {
      if (!Array.isArray(slots) || !Object.hasOwn(slots, index)) {
        throw new Error(`Invalid slot evidence reference: ${index}`);
      }
      entry.asset_slot_evidence = slots[index];
    }
    if (!Array.isArray(table)) continue;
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
  delete payload.slot_evidence_table;
  return payload;
}

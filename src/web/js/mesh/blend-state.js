// One description of how a mesh part is see-through, and the one rule for how it renders.
//
// Four sources reach the viewer (core/geometry/blend.py): an Asset component's authored blend, its see-through
// mask, a mod's own constant blend factor, and an effects mask the mod binds. They all reduce to one alpha per
// pixel (material-profile.js) and one layering plan (blend-layers.js), both read from this state.

/** Spacing of authored blend ranks; thousands of ranks still stay under the lowest overlay render order (1). */
export const BLEND_RANK_STEP = 1e-4;

/** An alpha this close to 1 is solid: a split part draws it with its own depth pass. */
export const SOLID_ALPHA = 0.9985;

/** A material opacity scalar, defaulting to fully opaque when absent or out of range. */
function unitOpacity(value) {
  return Number.isFinite(value) && value >= 0 && value <= 1 ? value : 1;
}

/**
 * The see-through mask ``{source, offset, width}`` of a masked Asset component, or null when absent or invalid.
 * ``source`` is ``light_map`` or ``diffuse_alpha``. The mask is the red channel of the part's own light map (the game's TypeMask, so a mod's light map is its
 * mask) or, for a ``diffuse_alpha`` source, the diffuse alpha.
 */
export function seeThroughRemap(value) {
  return value &&
    ['light_map', 'diffuse_alpha'].includes(value.source) &&
    Number.isFinite(value.offset) &&
    Number.isFinite(value.width) &&
    value.width > 0
    ? { source: value.source, offset: value.offset, width: value.width }
    : null;
}

/**
 * The blend state of a part from its published mesh entry. ``hasUv`` gates every texture-driven source, as a part
 * without UVs has nothing to sample.
 */
export function blendFromPayload(data, hasUv = !!data.uv) {
  return normalizeBlend(
    {
      translucent: data.blend_mode === 'translucent',
      cutoff: data.blend_mode === 'masked' ? data.alpha_cutoff : null,
      opacity: data.opacity,
      constant: data.opacity_constant,
      depthWrite: data.depth_write,
      seeThrough: data.blend_mode === 'masked' ? data.translucent_mask : null,
      effectsMask: data.opacity_mask,
      rank: data.blend_rank,
      side: data.visible_side,
    },
    hasUv,
  );
}

/** The frozen, validated blend state (the shape every consumer reads). */
export function normalizeBlend(raw = {}, hasUv = true) {
  const translucent = raw.translucent === true;
  const seeThrough = hasUv && !translucent ? seeThroughRemap(raw.seeThrough) : null;
  return Object.freeze({
    translucent,
    cutoff:
      hasUv && !translucent && !seeThrough && Number.isFinite(raw.cutoff) && raw.cutoff > 0 && raw.cutoff <= 1
        ? raw.cutoff
        : null,
    opacity: unitOpacity(raw.opacity),
    // A mod's constant blend factor is the whole alpha: the diffuse alpha never reaches that blend.
    constant: raw.constant === true,
    depthWrite: translucent && raw.depthWrite === true,
    seeThrough,
    effectsMask: hasUv && raw.effectsMask === true,
    rank: Number.isInteger(raw.rank) ? raw.rank : null,
    side: raw.side,
  });
}

/**
 * How a blend state renders; the one place that rule lives.
 *
 * - `blended`: the part draws in the transparent pass.
 * - `split`: alpha varies per pixel by a mask, over a draw that may also hold solid geometry (a body under its
 *   sheer dress). The part itself draws only its solid pixels, with depth; its translucent pixels draw in a layer
 *   of their own. A single blended pass would hide what lies behind a translucent surface, or be overdrawn by it,
 *   depending on triangle order.
 * - `nearest`: a depth-only pass over the blended pixels keeps only the nearest blended surface, whatever the
 *   triangle order (else overlapping flaps show a triangle mosaic).
 * - `order`: the render order of the part's own pass. A mod's authored `rank` composites its blends in the order the
 *   mod draws them, never by view-dependent depth.
 */
export function blendPlan(blend) {
  const split = blend.seeThrough !== null || blend.effectsMask;
  const blended = blend.translucent || split;
  const ranked = blend.rank !== null;
  return Object.freeze({
    blended,
    split,
    nearest: split || ranked,
    // A translucent part blends over what is behind it and never hides it by depth, unless the game's material
    // writes depth too (its layers then sort by depth like opaque parts). A split part always writes depth.
    depthWrite: split || (blend.translucent && blend.depthWrite),
    alphaTest: split || blend.cutoff != null ? 0.001 : 0,
    order: ranked ? (blend.rank + 1) * BLEND_RANK_STEP : 0,
  });
}

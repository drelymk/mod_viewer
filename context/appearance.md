# Authored surface appearance

## Evidence and composition

Use the closed models in `asset.surface_effects.appearance`. Validate the named
switches, parent paths, channels, control mappings, bounds and UV indices at
profile load. Resolve native names on the backend. Pass only structural
settings through the existing surface previews, including previews with an
empty slot list. Require the unique section, material and buffer digests,
original labelled paint and unchanged live bindings. A recorded incomplete
parent chain suppresses these previews. Older records can use local values
and previously resolved controls. Re-extract to recover missing inherited
values. Never infer a proven section from a mod's matching name or slot.

1. Displace primary paint and packed UVs together for relief. Apply color
   edits, then `uv_gradient` and `vertex_gradient` on their own coordinates.
   Blend toward the saturated tint times intensity by the inverse clamped
   linear coordinate times strength. Saturation uses linear RGB luminance,
   bounded independently for gradients and shadows. Static `surface_decal`
   uses an in-bounds scaled and translated linear mask. These operations
   affect reflected albedo only. Leave opacity, emission and raw diagnostics
   on their original samples.
2. Resolve normals and key diffuse coverage. `shadow_response` multiplies
   coverage by a verified mask or paint alpha. `masked_band` shifts the
   boundary instead. `shadow_palette` tints the shaded portion of key diffuse
   including the face field where active. Existing fixed ramps contribute
   once. Preserve ambient, AO, cast visibility and packed highlight routing.
3. `material_regions` can select skin tint, gradient intensity and fabric
   using a separate linear map. `directional_specular` uses an anisotropic
   half-vector lobe in the deformed UV frame. Suppress singular UVs, filter
   the lobe by its screen footprint and keep it inside highlight compression.
   No tangent storage convention is assumed.
4. `projected_hair_shadow` modulates face key diffuse only. `depth_rim` adds
   to the existing environment rim. See [environment](environment.md).
   `material_outline` reads tint, intensity and width from the owner at draw
   time. Zero width suppresses extrusion. Never change the selection material.
   Respect global modes and blend exclusions.

These models are viewer approximations. Keep independent lazy bindings on
distinct placeholders and share only matching graphs and live inputs.

# Material interpretation and rendering

## Renderer and character lighting

- Use vendored Three.js WebGPURenderer/TSL Node Materials; verify the initialized
  backend and never silently fall back to WebGL2. Game, runtime, texture API and
  material kind are distinct. Resolve per-mesh profiles from structural evidence
  and `(game, texture_api, material_kind)` with validated base fallback; weak
  component names or filenames never activate specialized semantics.
- Character lighting is viewer-wide. Share uniforms across current and future
  materials. Keep defaults and slider limits in `mesh/character-lighting.js`.
  Shadow brightness scales diffuse shadow tones and reduces cast shadow strength as
  it rises. Softness widens transitions, light coverage shifts the lit boundary,
  and rim strength scales the environment rim.
  Neutral settings preserve their response.
  Warmth affects diffuse lighting only. Zero Studio shading restores the original
  lighting. Studio shading varies roughness by reliable or overridden kind (part of
  sharing), existing metalness and Glossy. Reuse the key shadow for indirect
  contact and keep verified AO indirect. Preserve authored highlight gates,
  emission, diagnostic views and the environment.
  Only emission bloom needs a viewport postprocessing pass.
  Camera fill enters indirect irradiance before contact shading. Studio shading
  also reflects it as a directional card in proportion to mapped metalness.
  Wrap direct diffuse and soften cast shadows on characters only.
  Keep floor projection independent and compress direct highlights after authored
  gates and sheen. Directional shadow filtering stays deterministic at close zoom.

## Geometry and shader graphs

- Initialize the oriented geometry normal before branching on a normal map (shared
  expressions in an inactive branch can leave the fallback at zero). Cache lit
  output before rim/debug paths reuse RGB and alpha so lighting constants are
  generated once.
- Deduplicate immutable `material_profile_id` metadata; conflicting IDs are
  programming errors. Keep packed RGBA and role bindings intact; never map channels
  to stock PBR inputs without evidence. Binding updates use stable texture/enabled
  nodes and valid placeholders, never material rebuilds or shader patches.
- three builds node graphs per material instance, so model meshes (`sharesMaterial`) with
  equal construction (profile object, UV, blend, fallback) and material inputs (texture
  keys, normal-map settings, color adjustment) share one material (`material-sharing.js`).
  Every per-mesh write first calls `claimMeshMaterial`, which moves the mesh to the group of
  its inputs (or a copy); a hidden sharer never writes. Release through
  `releaseMeshMaterial`; groups outlive their users until the model is cleared.

## Profile channels

- Lighting and decoder IDs in profile rules are structural (`packed_body_specular`,
  `five_region_scalar`). A game selects a model by ID, never by name.
- Genshin LightMap: R response, G strand visibility, B highlight width for verified
  hair, A regions. ZZZ: LightMap G gives conservative metalness, MaterialMap B
  specular response. MaterialMap R is ID data and G stays packed/unknown.
- Genshin and ZZZ reconstruct `normal_map` RG in TSL, WuWa `normal_data` RG.
  Zero-filled RG falls back to geometry normals; B/A stay diagnostic or
  profile-specific. RabbitFX exposes LightMap G for inspection.
  Normalmap B/A response needs reliable exact body-profile evidence.

## Transparency

- Every see-through part goes through one model, `mesh/blend-state.js` (state, from the entry keys that
  `core/geometry/blend.py` publishes) and `mesh/blend-layers.js` (passes); never add a fifth path. The state is
  on the mesh (`userData.blend`), so profile swaps keep it. Four sources feed one alpha per pixel
  (`blendAlphaNode`, material-profile.js):
  - an Asset component's `blend_mode: translucent`: diffuse alpha times `opacity` (both from `Materials.json`);
    opaque parts ignore alpha. `depth_write` keeps depth, so stacked layers a few millimetres apart (ZZZ face
    skin, eye whites, irises) sort by depth; without it the centre-distance sort decides (white eyes).
  - a masked component's `translucent_mask` (`light_map` red, the game's TypeMask, or `diffuse_alpha`; remapped by
    `offset`/`width`): the game's coverage `min(1, 1.2 * smoothstep(0, 1, clamp((R - offset) / width)))` times
    `opacity` (the game keeps a pixel by dither with that expected value; its highlight boost is omitted).
  - a mod's `mod_opacity` (CustomShader blend factor): replaces the Asset's blend with `constant` alpha (the diffuse
    alpha never scales it; Asset depth-write and mask are dropped). Its draws carry `blend_rank` (authored order)
    as `renderOrder`, so overlapping layers composite as the mod draws them, never by view depth, and keep one
    side (`visible_side`, `core.geometry.winding`: the winding that agrees with the draw's own normals, >= 90%
    of sampled triangles; otherwise double-sided, where a thin part's back faces fight its front in the depth
    pass). Never assume a game's winding.
  - an `opacity_map` (`opacity_mask`): `1 - red` (0 solid, 1 discarded; no mask bound = solid), the draw's own
    coverage, so a diffuse choice never replaces it; it loads whenever textures show. Only red is modelled.
  `blendPlan` decides the rendering. A mask sits on a draw that may also hold solid geometry (a body under its sheer
  dress), so mask-driven alpha is *split*: the mesh draws only its solid pixels (alpha ~ 1), with depth, and a
  child layer draws the rest, selected per object by `userData.blendLayer`. One blended pass, or alpha-to-coverage,
  either hides the body behind the cloth, depends on triangle order, or bands a faint mask. Split and ranked
  parts also get a depth-only child over the blended pixels (same geometry, just before the pass that draws them),
  so only the nearest blended surface stays whatever the triangle order (else overlapping flaps show a mosaic).
  Children follow the mesh's geometry and current material live; `syncBlendLayers` re-points the depth pass
  after a material swap. Blended parts get no global inverted-hull outline because their own surface cannot hide the hull's back faces, which paint them black.

## Diagnostics and shader cost

- Gate diagnostic modes by material capability; unsupported modes keep normal
  rendering. Diagnostic-only channels never trigger startup requests.
- Costly shader terms (background clouds, floor, night sky, mirrored sky) run in a TSL `If` only where
  their blend weight is nonzero, never computed everywhere and mixed away. three turns off WGSL derivative
  uniformity, so a derivative (`fwidth`, implicit-LOD sampling) in the branch is undefined where a quad
  splits: take cheap footprints before the `If`, and put its edge where the skipped term's weight is already
  about zero (never on a hard edge such as the reflected model).

Unity reflection previews and their packed channel requirements are documented in
[shared extraction](game-extract.md#unity-surface-previews).

## Native material controls

- NTE and Silver Palace character extraction verifies linear BC5 primary maps. Decode RG as
  tangent XY with the profile Y sign and reconstruct Z. Only the compiled shader families
  in `asset.surface_map` prove additional channels. Silver Palace uses linear MRA red for
  metalness and green for roughness with identity remaps. Its emissive variant multiplies
  diffuse RGB by BC3 alpha. NTE uses linear BC7 LightMap red for specular strength.
  Missing maps retain the normal lighting fallback. Never generalize by texture name.

- Archive masked sections publish `alpha_cutoff` separately from soft coverage. Test diffuse alpha
  in the depth-writing pass, keep holes out of the global hull, and drop the cutoff for a constant
  mod blend. Missing textures and UVs stay solid. NTE hair with proven dissolve-mask
  ancestry previews solid without a diffuse cutoff (game-extract-nte.md).
- GIMI and RabbitFX use proven native normal strength on both axes, retaining
  the Y sign. Include strength in sharing and reset it when the normal changes.
- WuWa fixed curves use a single sRGB row from the selected uniform band of a 512Ã—25 BGRA ramp.
  Require the explicit curve switch, normalized index and strength, and skip masked routes. Tint
  only the key diffuse at half-Lambert facing in full texture mode. Preserve indirect and specular.
- WuWa auxiliary surface effects use the shared material graph. Resolve labelled
  matcap, eye highlight, shadow and eye-mask maps from unique native section records
  with matching geometry and buffer digests. Require the corresponding switches
  and retain the original paint binding. Sample matcaps in view space and apply
  them to direct specular lighting. The eye
  mask uses its red and alpha channels for a secondary highlight, with the
  authored highlight widths. Keep missing or changed bindings inactive.
  WuWa masked_band uses verified MaskTex G for key shadow offset and R for painted
  highlights at half gain in shade and full gain in light, independent of HairRamp. Keep TypeMask separate.
- Profile opt-in surface previews approximate hair and directional relief in
  full material mode. Require proven section, paint, enabled switches, valid
  controls and every requested map. If any binding is unavailable, bypass
  that preview as a unit. Mix ramp layers on the key light only. Scale screen and add
  layers by the original lit diffuse color to preserve dark hair. Derive a UV
  frame from deformed positions for relief and keep the paint and packed
  lookups together. Bound the search to eight steps and the per-axis offset
  to 0.025. Coverage limits displacement and never establishes transparency.
  Share materials only with matching settings and texture keys.
- Content-addressed surface extras must pass their filename digest and size
  checks before registration. Captured maps retain the normal component path checks.

## Automatic GIMI features

Assets and Asset Fill share the same resolver. Match object, geometry hash, exact range,
metadata digest and a winding-independent multiset of position/UV triangles rounded to
five decimals. Replacements also require exact Asset/component/range bindings and may
use a triangle subset respecting multiplicity. Compare active primary DDS top mips to
native dimensions, format and content, retaining role-specific keys. Only inspect registered
sources, cache per load and never decode for matching. Skip conflicting or incomplete proof.
Semantic refresh can reuse a loaded proof only for the same draw identity, binding and inputs.
Invalidate on rebinding and restore evidence with mesh state on rollback.

`material_features` describes native switches, available property-to-texture keys and
unavailable inputs. A feature may exist without a broad kind. Explicit kind overrides retain
precedence and cannot supply missing inputs. Renderers must use live `userData.materialFeatures`,
check all required maps, and include any shader-affecting inputs in sharing keys before use.

Verified GIMI faces sample the red and alpha bands of `_FaceSdfMap` through a separate
linear `light_map` registration and a distinct placeholder. Never prime the ordinary light
map from this auxiliary request. Mirror U in head space before the DDS transform. Local
+Z is forward at rest. During posing, transform the rest spans with the final skin palette
without reading GPU positions. Split blend layers use their owning draw's posed frame.
The SDF shapes only the key light's diffuse contribution.
Preserve scene tint, ambient light and highlights. Missing diffuse, missing SDF and
incompatible kinds retain ordinary lighting.

Layered irises require the linear eye mask, every enabled sRGB layer and
either an sRGB base matcap (mask alpha coverage) or verified mode-1 embedded
reflection with MainTex and no native base slot. The latter uses mask RGB,
disc radius and feather, and approximates depth as bounded extra UV travel. Sample each layer in native order
with its bounded scale in posed head space. Leave zero-scale pupils fixed. Unsupported
blend settings or missing inputs preserve ordinary shading. The resolver projects
only validated settings. Include these graph inputs and all live keys in sharing.

GIMI hair uses verified LightMap G for strand visibility and B for highlight width.
Filter G over the pixel footprint only on hair. Keep the native color AO switch as
metadata only. Do not darken indirect lighting or request an extra map for it.
A proven Normal B ID replaces LightMap A in the material-ID view independently of hair. Normal reconstruction
still uses RG. Linear aliases of verified candidates never change primary choices.
Include live switches and auxiliary keys in sharing and rebind after semantic success.

## Face and eye previews

SVP neck and body use ordinary lighting. Skin evidence identifies the body only.
Require a unique section, matching material digest, skin parent, mask package,
geometry and buffer hashes. Changed bindings or disabled maps retain ordinary
lighting. The mask identifies the material; its channels are unknown.

Studio shading softens key light on reliable or explicitly selected faces and adds
eye reflections across games. Weak hints never enable either. Dedicated face SDF
and eye graphs take precedence. Sync studio weights with sharing and clones.
Fade face softening, roughness, SDF diffuse, highlights and occlusion to ordinary
lighting at neck seams. Link face sections sharing a rest edge and measure combined
height. Prefer open edges matching verified body triangles within 0.5% of height.
Otherwise require a continuous match to one unclassified open boundary (at least four
samples spanning 8% of height, touching the lower half, mesh extending 10% below
the face). Never infer material kind from contact. Join coincident UV splits only
in the distance graph. Restore full strength smoothly over 15% of face height.
Use the indexed rest ellipse without a match. Keep eye lighting independent and
the seam attribute in the sharing key.

Match exact `asset.portrait` parents and native eye blend modes. Register
auxiliary DDS under the Asset root as linear light maps or sRGB diffuse maps
only with original paint. Apply AO to indirect light and specular to key highlights.
Restore normal blending without proof or material maps. Keep lash premultiplication
fixed across modes to reuse shaders. Static blush replaces the expression sampler.

Archive key-light previews are approximations. NTE single reflections require UseMatcap0
and compiled Matcap1 without an ID or additional matcaps. Painted hair uses both
anisotropic switches and the LightMap palette. SVP clear coat uses the linear map's
RG as a normal perturbation and alpha as coverage for its sRGB reflection. Give each
lazy auxiliary sampler its own placeholder so the initial shader keeps distinct bindings.
Disable the response when any required map or the original paint is unavailable.

NTE face and eye sections use the red FaceLightMask threshold with the opposite
mirror direction to the WuWa red MaskTex field. For WuWa, stage auxiliary maps
with rig extraction only for the declared native switches and matching captured
diffuse DDS. Profile-declared texture labels identify the linear eye highlight and
packed mask channels. Keep missing or
ambiguous switches inactive. Both games use local +Y forward.

WuWa adds the blue highlight as a scalar. Rotate its UV around the authored
position using finite `RotateAngle` as a preview approximation. Sample EM
alpha at original UV and red at width-adjusted UV.
ZZZ uses the verified shared atlas, face shadow switch and renderer properties
to distinguish eye and face layers for studio shading. Its eye palette identifies
a layer only. Never sample the palette as a UV-aligned image or infer an SDF.

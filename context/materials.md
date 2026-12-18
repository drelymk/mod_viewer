# Material interpretation and rendering

- Use vendored Three.js WebGPURenderer/TSL Node Materials; verify the initialized
  backend and never silently fall back to WebGL2. Game, runtime, texture API and
  material kind are distinct. Resolve per-mesh profiles from structural evidence
  and `(game, texture_api, material_kind)` with validated base fallback; weak
  component names or filenames never activate specialized semantics.
- Character AO uses spatial filtering with no temporal settling. Keep
  character-only opaque depth/normals, ambient-only composition, independent
  emission bloom, and the direct path when disabled or suppressed by wireframe.
  Packed normal targets stay byte textures across pass setup and graph switches.
  Directional shadow filtering stays deterministic at close zoom.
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
- Lighting model and decoder ids in profile rules are structural (`toon_ndotl`,
  `toon_shadow_mask`, `classified_shadow`, `packed_body_specular`, `five_region_scalar`)
  and their tuning fields carry no game prefix; a game selects a model by id, never
  by name. Add a new structural id instead of reusing one named for another game.
- Genshin LightMap: R response, G toon shadow, B specular area, A regions; the B
  highlight threshold follows the Toon toggle, ordinary shading keeps the physical
  glossy response. ZZZ: LightMap G gives conservative metalness, MaterialMap B
  specular response; MaterialMap R is ID data and G stays packed/unknown.
- Genshin and ZZZ reconstruct `normal_map` RG in TSL, WuWa `normal_data` RG.
  Zero-filled RG falls back to geometry normals; B/A stay diagnostic or
  profile-specific. RabbitFX uses LightMap G for shadow; its base is shadow-only
  and Normalmap B/A response needs reliable exact body-profile evidence.
- Every see-through part goes through one model, `mesh/blend-state.js` (state, from the entry keys that
  `core/geometry/blend.py` publishes) and `mesh/blend-layers.js` (passes); never add a fifth path. The state is
  on the mesh (`userData.blend`), so profile swaps keep it. Four sources feed one alpha per pixel
  (`blendAlphaNode`, material-profile.js):
  - an Asset component's `blend_mode: translucent`: diffuse alpha times `opacity` (both from `Opacity.json`);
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
  after a material swap. Blended parts are not on the AO pre-pass layer (its packed normal target is opaque) and
  get no global inverted-hull outline: their own surface cannot hide the hull's back faces, which paint them black.
- Gate diagnostic modes by material capability; unsupported modes keep normal
  rendering. Diagnostic-only channels never trigger startup requests.
- Costly shader terms (background clouds, floor, night sky, mirrored sky) run in a TSL `If` only where
  their blend weight is nonzero, never computed everywhere and mixed away. three turns off WGSL derivative
  uniformity, so a derivative (`fwidth`, implicit-LOD sampling) in the branch is undefined where a quad
  splits: take cheap footprints before the `If`, and put its edge where the skipped term's weight is already
  about zero (never on a hard edge such as the reflected model).

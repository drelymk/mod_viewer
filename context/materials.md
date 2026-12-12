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
- Asset components with authored `blend_mode: translucent` get a transparent, depth-write-off
  material whose alpha is the active diffuse alpha times the component's `opacity` (default 1;
  both authored in `Opacity.json`). The flag lives on the mesh so profile swaps keep it. Opaque
  and masked parts without a mask ignore alpha. A translucent part with `depth_write` still writes depth, so
  stacked layers a few millimetres apart (ZZZ face skin, eye whites, irises) sort by depth; without it nothing
  protects an earlier-drawn layer and the centre-distance sort decides (white eyes, glassy mouth).
  Transparent parts are not on the AO pre-pass layer (its packed normal target is opaque).
- A mod's own `mod_opacity` (CustomShader blend factor) replaces the Asset's blend: the
  mesh is translucent with `opacity_constant`, so opacity is the whole alpha and the diffuse
  alpha never scales it; the Asset's depth-write and mask are dropped. Each blended draw is one layer: a
  depth-only child (`blend-depth-prepass.js`, same geometry, just before it) keeps only its nearest surface
  whatever its triangle order (else overlapping flaps show a triangle mosaic), and its depth hides a later
  blended layer behind it (a lining under its shell) instead of stacking it.
  Blended draws carry `blend_rank` (authored order) and take that as `renderOrder`, so overlapping
  layers composite as the mod draws them, never by the view-dependent bounding-sphere depth sort.
  They also keep one side (`visible_side`, `core.geometry.winding`): the one whose winding agrees with the draw's
  own normals (>= 90% of sampled triangles; otherwise double-sided), as the game culls back faces; double-sided,
  a thin part's back faces fight its front ones in the pre-pass (blotches). Never assume a game's winding.
- A masked component with a `translucent_mask` (`source` `light_map`: the active light map's red channel, the
  game's TypeMask; or `diffuse_alpha`; remapped by `offset`/`width`) gets the game's shader coverage
  `min(1, 1.2 * smoothstep(0, 1, clamp((R - mask_offset) / mask_width)))` times `opacity`. It
  alpha blends with depth writes on, so its solid areas sort like opaque ones. The game keeps a
  pixel by dither with that expected coverage; the diffuse alpha does not take part. The shader
  also raises opacity under bright highlights (max with highlight luminance); the viewer omits that.
- Gate diagnostic modes by material capability; unsupported modes keep normal
  rendering. Diagnostic-only channels never trigger startup requests.

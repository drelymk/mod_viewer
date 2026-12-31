# WuWa (WWMI) game extraction

See [WuWa props](wuwa-props.md).

Shared rules: [game-extract.md](game-extract.md). Playback contracts:
[animation-playback.md](animation-playback.md).

## Reader and index

- Uses the bundled direct CUE4Parse helper at its pinned revision, exposing only
  package search/folders, mesh/property and animation export, and one narrow
  prop-texture read: one Texture2D's stored top mip from a quality-tier folder
  (`HD`/`UHD` beside `Paks`), mounted lazily as its own provider so it never changes
  package resolution, with no image decoding.
- The game index (`game_extract/game_index.py`, `game-wwmi-<hash>.json` in the
  asset-index folder) caches only SkeletalMesh section shapes under `Role/*` and
  `Prop/RoleProp`. Missing, stale or invalid indexes fall back to native searches;
  a truncated direct-folder search or unreadable mesh metadata fails the build.
  Broad scans include direct packages before recursing. Recheck cancellation
  and the installation fingerprint after shared library work before publishing.
- Building is explicit (Settings confirm or index button) or automatic when
  extracting without a ready index; the Browse pick is saved to Settings; clearing
  the folder deletes the index.
- The build also writes shared animation libraries (`game_extract/shared_library.py`)
  into every enabled WWMI Asset Folder root before the index, so a failed or
  cancelled library build leaves the index stale for retry. Sets are
  `Role/<BodyType>/BaseAnim*`; complete non-additive clips group by declared source
  skeleton, whose BoneTree must use only Animation retargeting. A library is reused
  while its fingerprint (converter version, skeleton fingerprint, every package's
  metadata digest) holds, else rebuilt in staging and renamed in; libraries of
  vanished sets are retired and staging leftovers removed. Preserve the prior
  library until promotion succeeds. If restoration fails, report its
  `.recovery-*` path and leave it untouched on subsequent runs.

## Character proof

- Try the character name first (an unverifiable name search falls back to
  geometry). Geometry candidates are meshes whose section vertex/index counts cover
  the most captured components; require the unique best geometry/UV/positive-weight
  proof and report unproven components before adopting skeleton and palettes.
- Captured IB offsets may restart across geometry hashes: match each component
  against all native sections with the same index count and require one complete
  exact proof. Keep captured offsets in rig identities and the native offset only in
  extraction state; reject duplicate matching sections.
- Leftover components (props) come only from a companion mesh found by the verified
  character folder name across the full Character tree; never truncate candidates.
  Require unique bone names, the body's induced hierarchy and identical world
  reference transforms (within 1e-4); omitted ancestor chains may collapse to the
  nearest represented ancestor. Each component is proven uniquely by one mesh with
  its palette remapped to body bones.
- Different mesh/source reference transforms are admitted only after reading the
  mesh's declared Skeleton and proving the same ordered names, parents and scales
  with Animation retargeting. A short or empty BoneTree means no retargeting for
  trailing bones; a BoneTree longer than the reference skeleton (stale entries) is
  accepted while every entry is Animation; other modes are unsupported. Validate PSA reference bones against
  the source skeleton; keep authored absolute-local keys; omitted tracks use the
  mesh reference only when exported keys match the source reference.
- A mesh may list its bones in a different order than its Skeleton, whose order clip
  files and authored track maps (`BoneTreeIndex`) follow. Map them by name only when
  both lists hold the same unique names under the same parent names
  (`pipeline.skeleton_order`); the clip's own rows must still match that Skeleton, and
  track maps, keyed bones, layer masks and output rows are all in rig order. Any other
  difference stays incompatible. Prop sequences (`wuwa_blueprint_props.convert`, shared by NTE) use the
  same mapping against the prop mesh's bones.

## Secondary layers

- Conversion needs an explicit authored bone mask, a verified shared skeleton and
  reference-pose local additive metadata (CUE4Parse bakes layers to absolute local
  transforms). Complete zero-based companions with equal endpoint-inclusive spacing
  (within Float32 rounding) may be aligned by trimming a longer layer or holding a
  shorter one's last pose; body frames, duration and other tracks stay byte-exact.
  Companion paths match case-insensitively like Unreal packages (`Rib_X_loop` for
  `X_Loop`); paths differing only in case are rejected as ambiguous.
  Never stretch time or pair by timing alone; copy only into unchanged
  reference-pose tracks and refuse existing base motion. A track the body table lists
  still counts as unchanged when its converted rows hold the rig's reference pose in
  every frame; the table alone never excludes a layer bone. Character names and numeric
  bone thresholds are never proof. Record timing, held/trimmed counts and rejected
  companions with reasons (each counted once in the skipped total).

## Sequences

- Authored sequences are single AnimMontage timelines: one slot, contiguous
  segments at rate 1, loop counts expanded, explicit section links only, a link back
  to the first section repeats (hard cuts). Combo order between montages is not
  inferred. Report in `sequences`, `skipped_sequences`, `sequence_error`.
- Preview-only name exception: `X_Start`/`X_Loop`/`X_End[n]` clips in one folder
  form name-ordered sequences (one per end, hard cuts, each clip once), flagged
  `by_name` (shown with a link icon and hint; an older name ending ` (by name)`
  reads as flagged), listed after authored timelines and counted as
  `name_sequences`. Names never pair, identify or admit clips; stems with several
  starts or loops are skipped.

## Component materials

- Rig extraction reads each proven component's section material (the body mesh, or its adopted
  companion mesh) and records blend family and the `OpacityIntensity` scalar in `Materials.json`
  (game-extract.md). See materials.md for fixed ramps.
- A `BLEND_Masked` section whose material (through its parents) turns the static switch
  `UseTranslucent` on stays masked and records its `TypeMask` texture's red channel as its
  see-through mask (`light_map_mask`, offset 0, width 1): WWMI captures TypeMask in its light-map slot. The character shader keeps
  a pixel by dither with coverage `min(1, 1.2 * smoothstep(0, 1, R))`; the diffuse (MainTex) alpha
  does not take part. The mask alone sets that section's intensity, so its `OpacityIntensity` scalar
  is not recorded (the viewer's opacity defaults to 1). Resolve `TypeMask` through the parent
  chain, with the nearest override winning. A switched section whose chain sets no `TypeMask` (the base default is black,
  which would hide it) records `diffuse_alpha_mask` instead: its MainTex alpha is the mask (the base
  chain turns `UseMainTexA` on). The viewer blends at that coverage with depth writes on (materials.md).
  Its shader also raises opacity under bright highlights, which the viewer omits.
- A translucent section's `MainTex` is its authored base color: read from HD then UHD, it fills a
  missing Diffuse role (game-extract.md; at most 32 textures, 64 MiB).
- Masked V2 body sections with UseTypeMask, UseEffectMaterial and UseSecond
  enabled use TypeMask red even without UseTranslucent. Approximate static
  coverage with the light-map remap. The game also combines effect brightness
  before discard. Missing TypeMask does not imply diffuse-alpha coverage here.
- For a masked section with the configured XinHen parent and bound D, preserve
  existing paint or fill missing Diffuse from D. Record the clip as alpha_cutoff
  for static coverage. Garment masks take precedence. Never treat red as a color key.
  Keep D local to this material family. Animated noise is not simulated.
- Stage the enabled iris SDF from the game when no unique capture matches.
  Fixed ramps accept sRGB BGRA and normalized RGBA with the same RGB ordering.
- Rig extraction reads the section's inherited `Normal_Roughness_Metallic` texture as a packed normal.
  Match decoded pixels against that component's captured slots and move `NormalMap` to the unique
  matching row, retaining its hash. If no unique match exists, stage the game texture as an extra.
  The WuWa texture profile transports this role as `normal_data`; packed channels remain intact.
  Missing or unreadable textures leave existing roles untouched. Coverage and base colors take priority
  under the shared texture budget.
- Fixed ramp controls and texture bindings resolve through the material parent chain together.
  Explicit child switches and null texture overrides still win. Region-masked ramps remain unsupported.
- Rig extraction writes matching section material parameter names directly onto captured
  `texture_hashes` rows. `asset.texture_slot_labels` maps names to roles, with other names
  retained unchanged. Compare decoded RGBA at equal dimensions, preferring exact matches over the
  eight-level maximum-channel tolerance. BC7 also accepts bounded re-encoding differences
  after full-image verification. MaskTex maps to ShadowMask even on hair materials.
  After the initial comparisons retry unmatched HD bindings against UHD within the
  remaining budgets. For PNG compare all stored channels, including transparency.
  For JPG/JPEG reproduce the capture's quantization tables, subsampling and color
  mode and require identical decoded pixels. Missing alpha cannot disambiguate names.
  A unique matching capture takes precedence over its generated extra. Retire only the corresponding generated
  metadata row, preserving captured rows and files. Leave ambiguous names unchanged. Bound game reads and
  report incomplete matching when the budget is reached.
- Read textures from HD, UHD, then the main archives. For an enabled matcap, stage
  the resolved game texture even when slot matching cannot identify it. Reuse a
  uniquely matching captured file when possible, preserving its hash. Otherwise
  store a content-addressed surface map and bind it as a texture extra.
- Auxiliary staging prefers a unique exact capture, then a unique match within
  eight levels in every RGBA channel at equal size and compatible color space.
  Reserve the chosen label against later slot assignments. For legacy duplicates
  accept one digest-verified staged map and one valid capture only after the
  same pixel and color checks. Never rewrite metadata during preview.
  Report per-component auxiliary status and staging comparison in the extraction
  report. Share bounded tier reads between staging and slot discovery.
- The viewer resolves optional profile-declared surface effects from these labels and the
  matching `Materials.json` section and buffer proofs. It can use previously
  extracted assets without rewriting their files. Auxiliary maps remain separate
  from selectable paint. Missing labels or switches leave the effect disabled.
  Native parameter names, channel routing and preview defaults belong to the game
  profile. Older assets with native labels remain readable.
- Cooked master materials retain cached parameter defaults, referenced textures
  and material-function references. The reader's cooked function exports may
  contain only a StateId, with no expression graph. Do not infer shader math
  from parameter names or cached defaults alone.
- Surface profiles select scalar, vector, texture and switch parameters for `Materials.json`.
  Resolve instance overrides before cooked master defaults. Save selected
  values under `surface_parameters` alongside the original instance evidence.
  Keep local texture and switch bindings in the native record and save inherited
  bindings separately. Preserve cleared overrides and suppress ambiguous names.
  Reject misaligned or ambiguous cached parameter tables. Older Assets can use
  their recorded instance values without re-extraction.
- Preserve typed DDS color space for auxiliary maps. The shared texture
  transport uses the diffuse role for sRGB sampling and the light-map role for
  linear sampling. Legacy untagged DDS retains the slot's existing convention.
  Texture color-space tags do not establish which channels the shader uses.
- Hair research: observed linear HairRamp (four rows), HairUVMap (RG and
  sometimes varying alpha) and grayscale HairNoise. A same-size captured
  candidate can be opaque where the native texture has varying alpha. Keep
  full RGBA proof and prefer native staging when capture is lossy. Check
  inherited bindings and per-layer noise controls independently of the
  highlight switch. Native scalar names can start with a digit (e.g.
  `0_Width`), distinct from internal semantic identifiers.
- Fur research: the cooked master references ParallaxOcclusionMapping_Fur.
  Its inspected export has no expression graph. FlowmapMap can be BC5 or BC7,
  HeightMap and Fur_Tex can be separate grayscale textures. An enabled
  UseFurryParallax can coexist with zero Height and zero parallax bounds.
  Do not infer displacement, shell count, region IDs or opacity from bound
  maps alone. The profile opts into approximate UV0 previews using authored
  controls. Require both fur switches, positive height and a positive maximum
  before previewing relief. UV choice, masks, ramp blends and displacement
  scale are preview assumptions pending a matching shader draw. No shells.
- Normalize uncompressed Unreal BGRA8 top mips to RGBA8 for DDS delivery,
  preserving alpha and sRGB mode. A staged texture must be decodable.

## Appearance evidence

[HoyoToon common](https://github.com/Hoyotoon/HoyoToon/blob/main/Shaders/Wuthering%20Waves/Include/HoyoToonWutheringWaves-common.hlsl)
and its [caller](https://github.com/Hoyotoon/HoyoToon/blob/main/Shaders/Wuthering%20Waves/Include/HoyoToonWutheringWaves-program.hlsl)
are reconstruction references. See [composition](appearance.md).

- coord1.zw carries UV3. Restore authored V from canonical coordinates.
  Require UseUVGradient, its dynamic flag, process, positive UVGradientIn
  and saturation. White tint and unit scale are reference defaults. Apply
  bounded albedo variation instead of grading lit output after the LUT.
- Use SubsurfaceColor for body or hair, SkinSubsurfaceColor for faces and
  proven skin. ExtraShadowColor and SkinShadowColor1 have no proven slot
  here. Keep the existing ramp layout. Hair MaskTex G offset can use the
  complete solid process, strength, power and offset tuple. Body UseToonMask
  needs explicit UseMainTexA to choose alpha versus MaskTex G. Skip ID widths.
- Legacy TypeMask R requires both mask switches and the declared parent.
  UseStocking and intensity gate the fabric interval. Avoid mapping V2
  RegionID or anisotropy bounds onto this encoding. OutlineWidth is a
  multiplier approximation. Screen coverage replaces stencil projection.
- UseXingHen alone cannot prove a decal. Limit D blue to enabled static,
  unrotated transforms with SDFColor. No animated noise or emission proof.
  The sphere coordinate frame and hair vertex mask semantics remain unknown.
  Keep both inactive. Never substitute packed tangent or normal bytes.

# Profile-driven Unreal archive extraction

## Profile and helper protocol

- A profile's `asset.unreal_archive` block is the whole game definition: `unreal_archive.Adapter(extraction)` serves
  it, and `backends.backend_for` returns one for every such profile. Every game-specific value (engine version,
  archive folders, content root, character roots and mesh folder, excluded and rig mesh patterns, animation root,
  material parameters, companion rest rule) is read from the profile at each use; adapter code names no game and
  holds no game value. Add a game by adding a profile; add code only for a structural rule a profile cannot express.
- Helper protocol: `--game archive --root <install>`; the first request is `layout` (engine, contentRoot, folders,
  recursive boolean or one boolean per folder, optional mappings), then `key`; both are accepted once, before mounting. The helper validates the
  engine (`GAME_*`, a defined CUE4Parse value), relative folders and the mappings file itself; it maps the profile's
  `content_root` to the virtual `Client/Content/` that every package path, root and template uses. The key never
  appears on the command line. Prefer an engine value that matches the archives' actual cipher: a game-named
  CUE4Parse profile can apply a custom decryption that does not match a given release.

## Install folder and mappings

- Install folder: the picked folder or exactly one child holding archives in the first `archive_folders` entry;
  two candidates are refused, never guessed. Archives in every listed folder must resolve inside the installation
  directory. Recursive discovery rejects linked subdirectories. Entries in
  `non_recursive_archive_folders` stay top-level only for discovery, full mounts and selective mounts so nested
  mods cannot override game packages. Other roots follow `recursive_archives`.
- Mappings: optional per profile. The bridge requires one only when the profile's `folder_fields` lists
  `mappings` and `optional_fields` does not; an optional file is passed only once saved. Versioned
  (unversioned-property-free) game packages need none, but a mod package cooked unversioned does.

## Character discovery

- Characters: folder names under `character_roots` whose `character_meshes` folder (direct children only) holds
  skeletal meshes not matching `exclude_meshes`. A name holding meshes under two roots is ambiguous and left out.
  The Asset build reads materials' `base_color_parameter` (and optional `opacity_scalar`) texture/scalar, and
  declares only the UV channels a mesh carries (the matcher compares declared channels). Shared Unreal
  extraction records each componentâ€™s `unreal.material` and `unreal.textures` parameter map in Metadata.json
  even if the corresponding DDS could not be exported. Use canonical Client/Content/ package paths.
  For archive Diffuse extraction retain the material's Texture2D name and zero-based package export index
  through selection, caching and DDS grouping. A package alone must resolve to exactly one texture.
  With `inherit_material_parameters`, Metadata.json uses effective bindings while Materials.json preserves
  instance-local evidence. Match inherited parameter names case-insensitively while retaining their original
  spelling. Record a non-primary diffuse choice in `unreal.diffuse_parameter` so texture-only overlays
  replace the selected binding. Nulls and ambiguous case variants shadow ancestors. Prefer the configured base parameter. Resolve alternative diffuse aliases only
  from a unique compatible sRGB export. A translucent section without base color may bake a static UV
  gradient from a complete mapped texture, colors and opacity set, or use a unique sRGB effect texture
  with varying alpha when `effect_alpha` is enabled. Never choose by texture order or character identity.

## Material maps

- Archive and NTE component metadata may retain compact shader evidence for package previews.
  Join only equally sized cached texture parameter and value arrays (runtime group 3), by
  global association and index -1. Reject ambiguous names, subobjects and mismatched exports.
  An instance texture entry, including a null, shadows the corresponding default. Keep these
  hints out of native overrides and the authored texture map. Never cache whole shader resources.
- For supported cooked layouts the helper reads global 2D parameter names from the inline
  material export only. Use the nearest static permutation, never its parent's shader if the
  local maps are unreadable. Persist only unanimous configured-role presence or absence.
  Empty, malformed and mixed evidence is unknown. Compiled names do not identify texture files.

- Only the profile's `normal_parameter` may bind a primary tangent map. Require a unique matching
  Texture2D with `TC_Normalmap` compression and a linear BC5 top mip. Share identical exports
  across sections and keep the original bytes in a NormalMap extra row. Missing evidence leaves
  geometry normals. Never substitute a detail, effect or second normal.
- Resolve `scalar_mask` across the material ancestry before BC3 culling and preview cutoffs.
  Use the profile's `default` for missing values and `solid_threshold` for solid coverage. Additional
  vertex effects do not justify cutting by diffuse alpha. Preserve native masked evidence.
  Only incomplete chains may fall back to the full typed instance signature. Ambiguous
  scalars cannot prove defaults. New exports mark `coverage_resolved` to preserve that decision.
- Bind the named `surface_map` across parent materials with matching scalar defaults and
  linear export formats. Preserve distinct MaterialMap and EmissionMap roles for a shared
  export. Emission still requires the exact `emissive_parent`. Channel interpretation
  for additional parents is a preview assumption.

## Optional archive effects

- A profile may declare a strand atlas curve pattern with a named row group,
  a mask channel, and mappings for the strand row and anisotropic power. Require the compiled mask
  and atlas, an integral row, and a matching authored curve at that index.
  Stage the linear atlas and mask together. Preserve the verified curve name
  with the material evidence and reject mismatches on load.

- The optional portrait `static_blush` model uses profile UV coefficients and
  native color and scalar values. Require a unique face section with matching
  material digest, texture bindings and geometry hashes. Older Assets may use
  complete local overrides from Materials.json. The mirrored UV model multiplies
  viewer-adjusted base color by the blush tint. Its lighting modulation remains unmodeled.

- Read cooked StaticParametersRuntime switches (legacy StaticParameters when absent).
  Resolve explicit child values before inherited settings and global, aligned master defaults.
  Keep optional controls, export identities and unanimous compiled roles in the native record's
  archive field. Never promote defaults to instance texture overrides. Unknown local permutations
  block parent shader fallback. Keep the nearest compiled evidence separate from package hints.
- Stage authored `glitter` masks and `glitter_map` patterns independently of parent,
  switch and compiled-role evidence. Preserve their color spaces and export identities.
  Other auxiliary surface DDS files require matching parent, switch and compiled-role evidence.
  Require the material digest, original geometry, paint digest when present and auxiliary
  digests on load. Missing evidence can disable the preview.
- SVP pupil and cornea glow requires a compiled binding on new extracts. Preserve older portrait
  data. Apply the cornea's authored additive gain where available.

- NTE regional previews use the base curve rows only. Require a unique CurveLinearColorAtlas,
  128-square half-float samples and exact RampID2/3/4 row references to curves labeled
  50/100/150. Encode linear RGB divided by four in a linear DDS. Compensate for DDS vertical
  orientation at row centers. Match ID_Tex red within four byte levels, leaving other codes alone.
  Each reflection needs its own switch and compiled slot. Do not infer time-of-day blends.
- SVP highlights and crystal sparkle require matching shader evidence. Exclude constant
  anisotropy fallbacks. Expand G8 masks without gamma conversion. Modulate glitter patterns
  with authored tiling, color, the mask and view response. Approximate the known star
  texture analytically with a pixel footprint filter. Hue, motion, red mask channels
  and directional lobes remain preview approximations.

## Registration and selective mounts

- Registration and Settings share a persistent character catalog per extraction adapter and canonical install.
  Its fingerprint includes the index version (`runtime.INDEX_VERSION`, not the helper `VERSION`) and profile,
  every archive's relative path, size and mtime, and the selected key and mappings inputs. The
  `game-{type}-{path hash}.json` cache feeds the picker and extraction.
  Registration ensures it, Settings forces a character scan, and Asset rebuilds never touch it.
  Publish a new catalog atomically only after a complete, stable scan.
  Take the build lock before the cross-process config transaction. Serialize
  removal and final reread, comparison, merge and publication across processes.
  Keep native scans outside the config transaction. Upgrade a helper-version catalog only
  for a known compatible version pair with a matching full fingerprint. Per-input stamps explain rebuilds
  (`changed_inputs`); they never authorize reuse. Nested mod changes under flat roots must leave the cache intact.
- Profiles with `selective_mount_base_folders` scan only character meshes. A null plan means untraced.
  First Add or Update builds just that Asset with full archive tracing. Merge its archive set and staged
  digest into the unchanged catalog atomically and install the same output. Later builds mount only the
  traced archives and profile base folders. Verify the staged digest before installation. Missing paths or
  mismatches fail without a full retry. Bump `archive_index.SELECTIVE_FORMAT` for staged byte or dependency
  changes. The helper accepts only paths in the authorized archive inventory and profile roots.

## Rig and animation

- Rig: the one character mesh matching `rig_mesh` is the sole rig candidate (a face or accessory mesh can match more captured
  parts and would otherwise win with a smaller skeleton); zero or several are an error. Clips come from
  `animation_root`; spawn props, physics layers, shared layers and structural fallback are off.
- Optional `facial_folders` are relative to that same indexed animation root. Only accept additive sequences with
  a verified Skeleton and a character-local animation-frame reference. Read raw ACL deltas before reference
  baking, remap authored rows through the Skeleton, and bind curves to proven companion mesh targets.
  Keep `facial_layers` separate from absolute clips, including their catalog budget and blob lifetime.
  Apply translation and scale locally and rotation in its declared local or mesh space after body crossfades.
- Only profiles setting `allow_extra_chains: true` may omit entire Skeleton branches from playback only when every rig bone has a unique
  name match and the same parent name. Remap both file rows and authored tracks. The default keeps the leaf-only rule.
- Only Extract Rig/Animation traces sequence and montage discovery for the selected character. Follow IoStore
  imports during tracing because export types alone miss external Skeleton containers. Merge the combined
  rig subset and package digest atomically into the unchanged character plan. Verify sorted package identities
  by type on the selective rig mount before conversion. Without an Asset plan, use the full rig session.

### Separate animated props

- Profiles may opt into `prop_animation_folder` and map relative folders to sockets with
  `prop_animation_sockets`. Require a unique mesh per Skeleton. Pair by longest name prefix and matching
  frame count and duration. Related weapon names may share a `_C_` action suffix if one stem extends
  the other. Reject ambiguous pairs. Multiple props can pair with one body clip. Pairing is heuristic.
- Silver Palace `PropAnim` tracks use character space. Bake them at the character origin without a socket.
  `Battle/Weapon` uses the configured `soc_wp_hand_r` socket and socket-relative tracks. Resolve it against
  the character Skeleton and use its rest transform. Show props for paired clips. Runtime visibility and
  other attachment states remain unproven. Verify track space to avoid applying body motion twice.
- Trace prop mesh, animation, Skeleton and material texture dependencies on the full mount before using
  the selective rig mount. Include resolved mesh identities in the rig discovery digest.
  If optional prop tracing fails, keep the full mount for that build and leave the subset unpublished
  so a later build can retry.

## Companions and container access

- Extraction stores optional version 1 local material rows in `Materials.json.unreal.packages`.
  Preserve null overrides and parent identities separately from resolved component parameters.
  Store native section offsets, slots and role-specific export identities in `Metadata.json`
  under `unreal_section`. Keep DDS files in the existing object folders.

- Companions (`pipeline.Layout.companions`, `companion_rest`): leftover components are proven against the other
  eligible meshes from the same filtered character list. With `companion_rest: skinned` a companion's rest pose must equal the rig's only on
  the bones it skins (hair and hats can differ on an unskinned dynamic chain); `all` keeps WuWa's full comparison.
- Profiles listing `key_manifest` use a native JSON file picker in their declared dialogs. The bridge grants a token for the chosen
  file and saves its canonical path with the game source. The backend reads its `mainKey` and `dynamicKeys`
  for the helper's `key` request over stdin. Rebuild and rig extraction use the saved path.
  A container for which no valid key is available stays unmounted.
- A profile may set `read_container_soft_references` to false for IoStore containers with an incompatible
  trailing soft-reference table. Extraction reads the signature, package store and redirects before
  skipping that unused metadata.

## Silver Palace hair evidence

- Hair instances can reference `SpecularMask`, `Lighting Blend Mask`, `OffsetShadowMask`,
  `Wet Mask`, `PromotionMask` and `Lines_Map` alongside `BaseMap` and `NormalMap`.
  Preserve parameter identities even when only the base and normal are staged. The scalar-mask
  signature helps identify hair and its opacity behavior; it does not stage these maps.
- Cooked shader permutations can differ in their texture bindings. A parameter override or
  compiled binding alone does not establish a channel's lighting formula. Verify the relevant
  permutation and channel usage before adding a preview response. Keep unavailable maps and
  unproven channels inactive.

- The optional archive hair preview identifies the hair master through the complete material
  ancestry, resolves the linear `specular_mask` and stages it with the original paint.
  Use the enabled Kajiya scalar layers in the shared strand frame. Red-channel masking and
  lobe shapes are preview approximations pending a shader trace. Preserve ordinary shading
  when the mask, ancestry or required controls are missing.
- Tint each hair lobe with its corresponding authored color when valid. For older exports
  without a color, scale the lobe by the paint. Neutral additive lobes wash out dark hair
  under direct lighting.
- Archive strand highlights use a UV frame accumulated at indexed vertices and
  interpolated across triangles. Rotate the rest frame with the posed vertex
  normal before interpolation. Preserve authored normals and UV seams.

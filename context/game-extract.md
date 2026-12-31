# Game-folder extraction (shared rules)

For adapter-specific proof, use the [extraction index](../context.md).

## Runtime and trust

- Extraction is an explicit action on an indexed Asset, kept off ordinary load and
  index paths. Native game-picker grants are opaque tokens independent of
  Mod/Asset folder access, carry the game kind and never cross games.
- Try profile install candidates in order, then the selected directory itself for Unreal. Keep Unity block prefixes and NTE base/patch directory order in sync with the pinned native readers. Search roots only select candidates. Archive rules and object proofs stay in the adapters.
- Pin and verify the native runtime and run it with argument arrays and hidden
  consoles. Helpers are built from pinned parser revisions with locked build
  dependencies and verified runtime file hashes; never download executable code,
  keys or updates at runtime or silently pick a newer parser. WuWa AES keys are
  checksum-pinned at build time and verified with the runtime manifest; a game
  update may need a new viewer build.
- Expose only the narrow commands each backend needs. One mounted provider per job;
  export only into private staging and terminate the helper before staging cleanup
  on completion, failure or cancellation. Monitor the work directory before
  commands, while waiting and on completion; exceeding per-file or cumulative
  output budgets terminates through the failure path (polling may overshoot; it is
  not a quota). Retire consumed index exports inside private staging before
  subsequent batches or animation searches. Keep checking the whole remaining
  work tree on every poll, including previously checked files.
- A package imported by another (a clip's Skeleton) must resolve to the same copy as a path lookup:
  the helper points every IoStore package id at the copy its path resolves to (the archive read
  last, so live patches win). Otherwise a clip decodes against a base copy of a since-extended
  Skeleton and its tracks land on the wrong bones (NTE `PatchPaks`). Reconcile IDs using the
  first entry per path in provider enumeration order with its path comparer. Rebuild this map
  after overlays. Per-ID provider lookups repeatedly sort all containers.
- Never publish private configuration, keys or native logs.
- NTE and profile-driven archive games are the exceptions to pinned keys: their AES key is
  user-supplied, stored only in local config and sent to the helper over stdin, never argv (see
  [game-extract-nte.md](game-extract-nte.md), [game-extract-archive.md](game-extract-archive.md)).

## Settings and backends

### Folder settings and adapters

- Settings > Game directory stores native-picker folders per tool (`gameFolders` in
  config.json); Settings and extraction share one UI for every registered game,
  driven by `game_extract/backends.py` capabilities. Unregistered games keep folder
  selection but cannot start jobs. Extraction prefills only its Asset's game
  folder, re-validated and re-granted by the backend.
- `gameFolders[kind]` is `{"path", "Settings": {"DefaultAni"}}` (a bare path string is legacy).
  Default animation is independent of the folder; its `;`-separated, case-insensitive names
  (priority left to right) pick the first auto-played clip/sequence (auto Weight/Rig load, first
  Play); no match keeps the first clip.
- Adapters own validation, native clients, indexing and package building; the
  shared bridge owns authorization, jobs and atomic installation.
- Genshin and ZZZ share the Unity pipeline (`unity_*` modules); `zzz_*`/`gi_*` hold only game-specific layout, index rules and proofs.
- Unreal games (WuWa, NTE) share `pipeline.build`; each game's `Layout` (`wuwa_layout`, `nte_layout`) holds its package roots,
  flags and stage hooks (`physics_bones`, `extract_props`). The shared pipeline imports no game's stage module and has
  no default layout. `backends._ADAPTERS` must equal core `ASSET_EXTRACTION_BACKENDS` (checked at import).

### Clip pairing and Unreal reuse

- Local clip pairing and priority require layout hooks. A staging job owns clip names,
  file references and byte accounting, with a final independent size check.
- Unreal games (WuWa, NTE) reuse an original's clips for a skin whose mesh declares the original's Skeleton: its folder
  differs from the mesh's (`skin_reuse.borrows`). Such a skin installs its rig, morph targets and a pointer to the
  extracted original of the same Asset Folder (`skin_reuse.indexed_assets`), as in [game-extract-nte.md](game-extract-nte.md);
  the original must be extracted first and its own clips, ribbon layers and props are not converted: the catalog plays them in place,
  its animated props included (tracks re-keyed to the shared clip ids, sockets through the bone mapping; a prop whose socket does not
  map or moved, and every rigid prop, is left out), read from the original's folder (`animations._original_props`).
- A WuWa outfit with a Skeleton of its own keeps its own clips, and when none of the character-level `CommonAnim` clips is
  on its Skeleton (all sit on one other Skeleton) it also shares the extracted original's (`original` pointer, report
  `shared_from`; the original must exist, else the build refuses). Bones map by proof (`bone_mapping`: name, parent, rest),
  never the bones a clip's `reference_layer` names (the original's chain motion): they hold the rig's rest, and the skin's
  own `Rib_<clip>` layers are baked against the original's clips (`shared_layers.extract(original=...)`) and keyed by the
  library `fingerprint`. A skin that lacks the original's whole body is refused.

## Reading game files for analysis

- Probing a game's files (finding packages or objects, reading a clip, controller or export) uses the
  built helpers through the local, gitignored `mod-analysis/` folder when it exists: read its `README.md`
  first, then run `gf.py` (bounded `ls`/`find`/`props` for WuWa and NTE, `idx`/`scan`/`read` for Genshin and ZZZ).
  Do not write a scratch helper or dump a whole export into context; start from outlines and greps.
- When a probe needs something `gf.py` lacks, extend it and its README there instead of working around it.
  Keys, folders and mappings come from the local app config at run time and never go into the folder's files.
- The folder is a local aid: a fresh checkout lacks it. Findings that outlast a probe belong in these
  area files or memory, not in `mod-analysis/`.

## Proof principles

- Names only discover candidates; proof comes from captured geometry, UVs, positive
  weights, inverse binds, hierarchies and reference transforms. Ambiguity is
  reported, never guessed. The few intentional name-based exceptions are called
  out in each game's file and are preview-only.
- Captured and native values computed separately may differ by float rounding
  noise, never by bit-exact equality: compare positions and reference-pose
  translations within `native.float_noise_bound` (256 float32 steps at the
  compared magnitude, wide enough for measured noise yet far below a real edit)
  and rotation/scale blocks within a small fixed bound. Texture coordinates stay
  exact per channel, but a capture may re-encode packed per-vertex channels, so
  identity needs one exactly matching channel (a channel the native mesh lacks
  still fails). Weights, topology, hierarchy, names and uniqueness stay strict.
- Prove whole native submesh triangle multisets (repeated triangles included).
  Equal positive weights may leave single bones ambiguous: propagate uniquely
  proven targets through the full one-to-one palette, require every mapping forced
  and recheck all influence pairs; never choose between alternatives or
  conflicting aliases.
- Bound intermediate Float64 curve sampling before allocating, independent of clip
  size. Unknown transform paths reject a clip; omitted non-transform channels stay
  explicit in metadata/reports.
- Report skipped items with reasons (`skipped_props`, `skipped_sequences`,
  `*_error` fields); a failed optional stage (props, sequences, facial curves,
  layers) never blocks clips.

## Component materials (`Materials.json`)

### Binding and evidence

- The Asset folder's `Materials.json` (`app/assets/opacity.py`) holds each component's authored
  `blend_mode` and optional `opacity`, plus for a masked component `light_map_mask: true` (its light
  map's red channel is the see-through mask) or `diffuse_alpha_mask: true` (the diffuse alpha is), or for a translucent one `depth_write: true` (the game writes depth while blending), with `mask_offset` ([-1, 1]) and `mask_width` ((0, 4]) remapping it. Keyed by object folder (relative to the Asset folder) plus
  `index_offset`/`index_count`, never by name. Version 2 shares the `objects` table across games. Read legacy
  `Opacity.json` only if Materials is absent or v1 (evidence only), never for a broken v2. `Metadata.json`
  component fields are ignored, and an unusable file (a legacy mask file path too) warns (`opacity_invalid`) and draws opaque.
- A mod draw whose binding is exact on component and index range takes that Asset component's
  blend, `opacity` and see-through mask (`app.assets.opacity.for_draw`, set on the draw by
  `mods.enrichment.apply_asset_opacity`); partial or unbound draws stay opaque. The mask is a channel of
  the draw's own resolved texture, so a mod's light map (hash, `ps-tN` or RabbitFX) is its mask.
- Material facts require one material export per package. Resolve blend and masked cutoff independently
  through enabled parent overrides. Native evidence stays local to the selected export. Only profiles
  opting into inheritance merge preview parameters from parents (nearest override wins, including null
  textures). Bound traversal, stop on cycles and never merge sibling instances.
  NTE writes the file with its Asset; WuWa, ZZZ and Genshin rig extraction
  write it as an optional sidecar installed with the others and kept when a run writes none. A failed
  read is reported (`opacity_error`, `unread_opacity`) and never blocks clips.

### Genshin opacity

- Genshin (`gi_opacity.py`) reads each proven component's section material through every renderer drawing
  its native mesh; copies and renderers must agree. Shader blend factors `_SrcBlendMode`/`_DstBlendMode` One/Zero
  record `opaque`; SrcAlpha/OneMinusSrcAlpha record `translucent` with `_MainAlpha` as opacity. Other factors
  or absent floats are reported unread, as is disagreement; `_MainTexAlphaUse` is not read. A renderer's materials
  beyond its mesh's sections redraw the last section: a Zero/SrcColor pass is skipped and the one remaining pass
  decides (several are unread), so the viewer omits that shadow pass. The captured Diffuse stays the base color.
  The renderer/extra-pass rules are shared (`unity_opacity.py`) with ZZZ (`zzz_opacity.py`), whose materials
  record `opaque` for `_SrcBlend`/`_DstBlend` One/Zero and `translucent` for One/OneMinusSrcAlpha (no scalar; the
  viewer's diffuse alpha is the coverage) with `depth_write` from `_ZWrite` (1 or 0; anything else unread). Every
  prefab variant's renderer must agree and a material's block copies only on those factors and `_ZWrite`;
  disagreeing variants stay unread (opaque).

### ZZZ properties

- ZZZ intersects float properties and texture fingerprints over every material copy, section and renderer
  after blend proof. Drop differing or missing properties and leave a disagreeing name empty. GIMI
  requires complete agreement. Resolve all componentsâ€™ blends before optional image reads use the shared budget. Unreal exports (`unreal_materials.py`) link each drawn component range and buffer hashes
  to the mesh package and native section offset. Preserve the instance's scalar, vector, switch and
  texture overrides (including package export identity) separately from resolved blend facts. These are
  descriptive only. Never use package strings as filesystem paths or infer roles from extra parameters.
  A WuWa skin still exports its own materials when it borrows clips. Oversized evidence yields empty
  material/component tables without losing blend settings.

### Unity surface previews

- Unity material descriptions include finite reflection colors and texture scale/offset vectors.
  Keep per-property agreement for ZZZ and whole-material agreement for GIMI. After section proof,
  reuse a unique captured auxiliary top mip (dimensions, Unity format and SHA-256).
  Stage missing or ambiguous enabled metallic maps, matcap layers and eye palettes as
  content-addressed DDS under AssetFiles, at most 64 MiB total. Never use these filenames to
  discover paint. Validate the complete staged file and native top mip before registration.
  The extraction report records each attempted slot. The eye palette is evidence only.
  Compare copies and hash native top mips before conversion. RGB24 expands to opaque
  RGBA8 only for DDS delivery. Verify the added alpha and original RGB at registration.
  RGBAHalf retains all eight bytes per pixel (DXGI 10). Failed material image reads
  stay null with per-source slot reasons in `texture_failures`.
- The Unity key-light previews require original paint and live packed bindings. GIMI uses
  LightMap red above 0.89 for the linear metallic sphere, excluding leather and stockings.
  ZZZ requires matching _OtherDataTex and _OtherDataTex2. Descending fifths of the first
  red channel select static default-routed sRGB layers, with coverage from the second blue
  channel. GIMI's `_PackedShadowRampTex` is sampled only for an enabled, finite static ramp;
  `_StockingsDetailTex` is a component-local fabric detail and never changes opacity or
  neighboring components. Skip refraction, scrolling and unsupported blends. These are
  bounded approximations. The ZZZ eye palette remains evidence-only because its native
  vertex-color lookup coordinate is not present in the viewer geometry contract.
  Reuse older evidence only with matching registered captures. Never infer a missing map.

### Authored game textures

- Game textures become authored `Metadata.json` roles (`game_extract/component_textures.py`): the mask
  is the `light_map` (replacing a light map with other pixels), a translucent base color fills only a
  missing Diffuse (not read when one exists). Game textures are compared in memory. A captured texture
  with a unique exact or bounded decoded-pixel match takes the role (keeping its hash for mods),
  else the game file goes into the object folder as a `TextureExtra` row (staged under `AssetFiles/`,
  installed and rolled back with the sidecars); only such a new file's role is authored. The Metadata
  must still match the capture's digest. A
  new `Materials.json` transactionally retires legacy `Opacity.json` and `GameTextures`.

## Installation

- Stage all sidecars, then revalidate registry, geometry and sidecar revisions
  under the config transaction. Install Rig.json, Animation and the report
  together with rollback, keeping recovery data if rollback fails. Support
  cancellation before installation. Preserve compatible libraries, explicit rig
  semantics, clip identities and user files.
- Clip filenames reserve case-folded IDs before adding source hashes so distinct
  native names cannot collide on Windows.
- Request game index status for configured, index-capable rows when Settings
  opens. Keep startup free of these scans and validate freshness independently
  when consuming an index.
- Game indexes are accelerators keyed by runtime/index version plus every archive's
  name, size and mtime; native reads still prove each object. Building never
  publishes partial data. Unity scans consume the validated inventory used for
  the opening fingerprint. Independently enumerate and validate again before
  publication to catch added, removed, replaced or redirected blocks.

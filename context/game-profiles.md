# Game profiles

## Geometry and registry

- `geometry.packed_half_uvs` selects consecutive half2 UVs (one to four
  channels). WWMI capture maps ATTRIBUTE5 to TEXCOORD0 at byte zero.
- `geometry.uv_layouts` lists verified per-stride UV pairs using byte offsets
  and `<ee` or `<ff` formats. Layouts are unique by stride and take precedence
  when credible. Carry them through stream caches, draw rebinds and texture saves.

- Per-game values live only in `src/core/games/profiles/*.json`, loaded and strictly
  validated by `core.games.registry` (unknown keys, evidence codes, fields, kinds and
  channels are errors naming the file). Code never branches on a game ID or Asset type for a
  value a profile owns: game-axis detection weights, texture profile, geometry convention,
  material rules, Asset type mapping and Asset texture API.
- The file stem is the profile id; ids and Asset types are unique; `unknown`/`none` are
  reserved. Game ids and Asset types are persisted contracts (config, metadata, packages):
  never rename a shipped one.
- Texture profiles select normal orientation and transport role. Normal-map
  binding has no per-game enable setting.
- Formats live in `src/core/games/format_profiles/*.json`, validated by
  `core.games.formats`. A format id is the value on the detection runtime and texture-API
  axes. Every detection weight on all three axes (game, runtime, texture API) is profile
  data; game profiles name their `formats`.

## Detection and material rules

- Detection is one engine for every game (`core.materials.game_profile`); what it looks for
  is profile data. Composite rules (ZZMI draw-type route with its SRMI suppression, GIMI
  classic Position/Blend/Texcoord routing) are format `detection.rules`
  (`core.games.detection_rules`): named `require`/`optional`/`unless` conditions and the
  codes they `emit` at a named condition's line. Condition kinds are code (`CONDITION_KINDS`
  with a matching `CONDITION_EVALUATORS` entry); a new kind is a new entry, never a change
  to an existing one. Engine order is behavior: runtime markers, rules (format order, then
  file order), SetTextures, resource namespaces, direct bindings, the
  `direct_ps_texture_binding` fallback. Rule codes join the evidence vocabulary; rules may
  only name loaded marker formats and declared namespaces. Changing a rule must keep
  detection identical on a real-mod corpus unless the change is intended. Filenames and
  folder names never identify a game.
- Scanner vocabulary (texture namespaces, entry-point texture checks, helper sections,
  bone-offset and shape-key variables) is the union over all formats and is always active.
  Format order reproduces namespace precedence and axis order.
- Profiles iterate in `(order, id)` order; that order is behavior (Asset type search order).
- Material rules: matching kind-`unknown` rules merge in file order into the base
  (`<game>:<api>` unless a rule sets `id`); a reliable exact kind layers its rules over the
  base; no base means profile `none`.

## Asset schemas and extraction

- The registry delegates Asset validation to `asset_profiles` and adapter schemas to
  `extraction`. Each code adapter requires `asset.extraction_materials` (shader parameter
  names only, with blend and proof rules in code) and `asset.extraction_paths`. Install
  paths are relative to the picker root (NTE archive directories are relative to the
  selected content candidate). WuWa body folders are ordered, single-segment children of the
  role root for unindexed fallback only. Unreal search roots omit the shared
  `Client/Content/` prefix and are independent of `package_mods.content_root`.

### Asset layout and capabilities

- Optional `asset` stores the Asset Folder id in `type`. Its `layout` selects the loader,
  index and enrichment family (`hash_components` or `component_metadata`). Hash layouts
  always capture skinning. Only they require `index_dialect` (`gimi`/`zzmi`).
- Preview and Fill use `texture_api` (legacy fallback lowercase type). Proven
  shader features require `native_material_evidence`.
- Hash layouts support `face_alignment`, `weightless_attachment`, `merged_skeleton_layout`.
  Both layouts support `rig_rest_positions`. Query `core.games.registry` via
  `is_hash_components`, `is_component_metadata`, `asset_capability`, `asset_spec`. Never
  branch on literal types.
- Use `extraction_profile(...).label` for game names in adapter and extraction messages.
  Shared code and layout loaders use structural names.

### Dialog allowlists

Only show fields listed by `get_game_profiles`. Missing lists show nothing.
Never gate rows by capability or type. Adding fields leaves existing profiles
unchanged. `set_game_settings` rejects unlisted settings.

- Add/Update Asset `add_fields` — `dump_folder`, `character`
- Add Asset Folder `folder_fields` — `game_folder`, `aes_key`, `mappings`, `key_manifest`
- Game settings `settings_fields` — `default_animation`, `aes_key`, `mappings`,
  `key_manifest`
- Only listed folder field `mappings` can appear in `optional_fields` (shown but optional).

### Clip labels

- Optional `clip_label_pattern` has exactly one group. Display group 1 on full match of
  stored name (ZZZ strips `<family>_Ani_`, NTE `char_<character>_`, SVP strips the
  `AN_<family>_` wrapper when present and the next two underscore-delimited components),
  otherwise display the stored name. Never change stored names or ids.
- Shared clips display `<library> / <label>`. Catalog `clip` holds the label alone, also
  matched by the default-animation list.

### Adapter selection

- Optional `asset.extraction` selects a code adapter (`ASSET_EXTRACTION_BACKENDS`) or
  archive adapter and persists as report `game`. Only this field drives
  `game_extract.backends`. Adapters use `extraction_asset_type`.
- Optional `capture` selects the Add/Update frame-dump family (`ASSET_CAPTURE_FAMILIES`).
  Classifiers and adapter internals stay in code.
- Archive extraction (`asset.unreal_archive`, optional;
  [game-extract-archive.md](game-extract-archive.md)): a game whose Assets are built
  straight from Unreal archives needs only a profile. The block requires the
  `component_metadata` layout and its own `extraction` id (not a code adapter's, not
  reserved), which `ASSET_EXTRACTION_BACKENDS` does not list.

## Blend layout and evidence

- Blend layout (format `skinning.unformatted_blend`, optional): maps a Blend stride to a
  `core.geometry.skinning.BLEND_ENCODING_LAYOUTS` encoding for a Blend buffer declaring no
  `format`; the key must equal the encoding's stride. The detected game's formats plus the
  detected runtime format merge (a stride two formats map differently, and nothing detected,
  keep the stride-derived default, WWMI packed u8 for stride 8/16).
  `enabled_unformatted_blend(detection)` feeds
  `analyze_ini`/`build_draw_groups`/`resolve_skinning_source`; a declared `format` on the
  buffer always wins. Record the evidence for a layout in `skinning.notes`.
- JSON has no comments: record the evidence behind a value in the documentation-only `notes`
  field when moving or adding it.

## Handler registration

- Handlers: `core.games.handlers.HANDLER_IDS` is the set of handler ids. Format vocabulary
  scopes `skeleton_pixel_helpers` to skeleton and palette proofs, and `skin_pass_helpers` to
  the skin pass alone. Formats select handlers; a mod runs the handlers of its detected
  game's formats plus its detected runtime format, and every handler when nothing is
  detected. Detection runs once before per-INI analysis.
- Handler modules are named by structure (`skeleton_programs`, `skin_pass_palette`,
  `binding_history_palette`, `concat_palette`, `animation_sparse`). Wire strings such as
  skinning encodings and resolution sources are persisted and keep their names.

## Load Mod pipeline

- Optional `modules` maps pipeline → slot → module id. `core.games.modules` defines
  pipelines, slot order and allowed ids. `parse_modules` validates and defaults missing
  slots, including absent profiles. Defaults preserve shared stages.
- Load Mod runs in order. The INI game selects `toggle_discovery` (per-INI analysis),
  `mesh_build` (same builder both passes), `asset_enrichment`. After Asset override, the
  resulting game selects `material_profiles`, then `controls`.
- Genshin, HSR, WuWa and ZZZ select `xxmi_simulation`. Omission restores `static_patterns`.
- Register `app.mods.load_modules` implementations by `(slot, id)` per module docstring.
  Resolve only via `load_modules.resolve(game, slot)`. For new behavior add an id in
  `PIPELINES`, implement a new module and select it in the profile. Never change existing
  modules or branch on game ids for a new game.

## Package mods and view

- Package mods (optional `asset.package_mods`, keys `content_root`, `engine` and `notes`;
  needs `extraction` and the `component_metadata` layout): the container path prefix and
  reader version. Archive profiles inherit both and the soft-reference setting from
  `unreal_archive` and may only specify `notes` here. It is declared together with the
  `load_package_mod` pipeline (slots `package_index`, `asset_link`, `model_build`; every
  default is `none`, so other profiles are unchanged); implementations live in
  `app.mods.package_modules`, reached only through `resolve(game, slot)`, and
  `package_mod_profiles()` lists the games that open them. Detection asks every such profile
  and never names a game; several accepting profiles is an error. See
  [game-extract-nte-package-mods.md](game-extract-nte-package-mods.md).
- View (optional `view` object): `upright_rotation` rotates Z-up source geometry upright on
  first frame; `initial_rotation_y_deg` sets the initial model yaw. The frontend reads
  profiles only through `get_game_profiles`; Game Folder rows and Asset types come from
  profiles.

- Optional asset.archive_effects selects exact parent packages, texture names, scalar controls,
  switch names and the cooked master switch table (runtime entry 7 or 8). For paired_floats,
  declare the exact second-layer name ending in 2. The first layer uses its unsuffixed name.
  Both values must be resolved independently. This is independent
  of the capture-oriented surface_effects profile.
- Component-metadata profiles map native texture parameters to shared labels in
  `asset.texture_slot_labels` during extraction. Optional `asset.surface_effects`
  declares matcap and eye map parameters, switches, scalar bounds, preview
  defaults and channel routing. Portrait parents and switches live in
  `asset.portrait`; additional face parents live in `surface_effects.face_parents`.
  Optional `scalars` and `vectors` map semantic names to native parameters
  saved with resolved values during extraction. Effect texture and switch names
  also select inherited bindings for the material record.
  `surface_effects.auxiliary_textures` maps semantic slots to native parameters
  and switches. Opt into fallback staging with `stage_if_missing` and untagged
  sRGB transport with `legacy_srgb`. An `observe_only` declaration reports a bound
  parameter as unsupported without enabling a shader or requesting staging.
  Optional `limits` bound metal strength, eye scale, position magnitude and RGB.
  `surface_effects.previews` opts into shared `hair` or `relief` shader paths.
  Specify control bounds, channels, UV set, and ramp rows and blends or bounded
  depth settings. A null relief mask permits an unmasked profile. Native scalar
  names may begin with digits. Only decode requested secondary TEXCOORD sets
  in compacted vertex order and send them as binary blob references. Drop the
  affected preview if the requested stream is absent or invalid.
  The viewer consumes these declarations and verified section evidence without
  branching on game identifiers.

## Shared model rendering

- Asset, Mod, Fill and package adapters supply the same mesh fields and binary
  geometry references. They retain source identity, permissions and evidence.
  `core.materials.resolution.MaterialResolver` selects and registers profiles
  after evidence and viewer overrides are applied, including on refresh.
- Material rules declare `native_bindings` and `native_parameters` as semantic
  names mapped to unique native identifiers. Ordered rules replace each mapping
  as a whole. Declare both mappings and ordered `surface_models` on base
  rules because discovery precedes classification. Validate dependencies with
  the same ordered composition used during rendering. Region caps require a
  distinct packed layout from metal, shadow and stockings.
- The source Asset's game and native texture API select its native mappings.
  The effective Mod game and API select rendering capabilities independently.
  Python retains source names for diagnostics and Fill, projects verified
  texture roles into `renderTextures` and filters surface descriptors before
  publication. The browser consumes semantic slots, including iris layers.
  Native parameter and binding tables stay out of browser profile metadata.
  Missing switches, content matches or required maps leave features inactive.
- `face_model`, `eye_model` and `normal_strength_model` independently select
  shared rendering behavior. Native names alone never enable these models.
  GIMI selects directional SDF and layered iris alongside character packing.
  RabbitFX shares verified normal strength and channel interpretation without
  selecting those specialized graphs.
- The effective game selects the `material_profiles` loading module after Asset
  enrichment. Prepare published saved selections before its single assignment
  pass. The bridge commits publication without reclassifying meshes. Retain the
  base profile and any verified source profile alongside active interpretations.
- Native normal strength requires a verified matching normal binding and a
  finite value in [0, 2]. The shared GIMI/RabbitFX binding does not enable the
  GIMI packed shader model. Unsupported bindings use strength 1.
- Changing another primary texture disables dependent techniques while retaining
  independently verified normal strength. A changed normal binding resets it.
- The layered iris model supports standard and embedded reflection. Validate
  both modes' shared controls and bindings after rule composition. Require at
  least one complete layer with its own texture and controls, including depth.
  Unselected models may retain native names for source discovery. Runtime
  values, switches and texture proof still determine whether a graph can run.
  Material classification also requires a valid runtime iris descriptor.
- To add a game, declare its existing techniques, bindings and channel rules in
  its validated profile. Supply an adapter when its source needs one. To enable
  a technique elsewhere, declare its model and provide the required evidence
  and textures. A new technique needs a shared shader implementation, schema
  validation and focused rendering tests.

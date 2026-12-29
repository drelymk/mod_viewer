# Unreal package mods (view-only)

Shared NTE rules are in [game-extract-nte.md](game-extract-nte.md). A package mod is a folder of IoStore containers
(`<name>.pak` stub + `.utoc` + `.ucas`) that replace packages of the game's own archives; `<name>.pak.disabled` means the
game's mod manager switched it off. Keep containers, game resources and Asset Folders read-only. Explicit texture choices may
write viewer metadata in the selected mod directory. Profile data is `asset.package_mods` plus `modules.load_package_mod`; the pipeline
(`package_index` -> `asset_link` -> `model_build`, defaults `none`) is in `app.mods.package_modules`, orchestrated by
`bridge/package_mod_preview.py`, and the container reader is GUI-free `core.package_mods`.

## Detection and index

- Preview may read the local character catalog as a hint without inspecting the installation.
  Resolve unchanged material parents and textures from the linked Asset. Mounted replacements
  take precedence, including parent-only changes without shader metadata.

### Containers and mount paths

- For authorized ZIP, 7z and RAR sources, any INI takes precedence. Stage only bounded container members
  in private numbered sibling groups through ModSource. Keep staging alive through worker shutdown.
- A directory source must have no `.ini` in its first four levels (symlinks skipped). A profile
  accepts it only when a container parses (unencrypted, version 2-12, `Indexed`, mount rooted at `../../../`, no unsafe or case-duplicate
  path) and supplies a package under the profile content mount or a verified identity under its
  character roots. Two accepting profiles are an error.
- Validate nested mount segments like directory names and prepend them to every virtual path.
  Standalone IoStore probes UE4.26 and latest UE4 as well as UE5. Validate mesh decoding before publication. Auto-selection skips unreadable meshes, while an explicit choice never falls back to a different mesh.
- For INI-free folders with only invalid or incomplete IoStore pairs, report the package failure before INI fallback.
  Skip seed tables from v4, overflow tables from v5 and per-entry patch flags on patch containers from v11.
- `read_toc` walks the fixed layout (header, chunk tables, directory index); it never searches bytes and is bounded (16 MiB,
  1,000,000 entries, 1,024-byte names). The `.pak.disabled` suffix records manager status only.
  Preview every discovered IoStore pair through the same pipeline regardless of the INI action.
- Two previewed containers replacing one package are an error naming both. Legacy `.pak` content beyond a stub is ignored
  (`pak_content_ignored`), as are files outside the content root.

### Directory index and overlays

- A directory label is a candidate. Resolve each package before linking or detecting duplicate
  replacements. Verify /Game names against IoStore IDs (CityHash64 of lowercase UTF-16).
  Try the direct label, bounded removal of wrapper folders and suffixes under profile character
  roots. Only an explicit content mount may supply a label without an ID.
- For unresolved IDs, a cancellable native probe reads only the selected pair, up to 4,096
  requested UE5 headers per container and 1 MiB each. Verify the Zen name in both readers.
  Cache results within the discovery snapshot. Never use a contradictory label as fallback.
  The helper hashes resolved targets again and remaps each matching entry and its payloads
  within its own container. Keep virtual identities separate from native output paths.

- Package previews mount only discovered mod files, never game archives. Only profiles with
  `mappings` in `asset.folder_fields` use the configured .usmap (required for NTE, optional for Silver Palace) and include its digest in cache keys.
  Never pass game keys or installation paths to the standalone reader. The standalone provider supplies standard Unreal script
  imports from their normalized engine identifiers, without a game global container.

### Linked Asset fallback

- A linked Asset can supply unchanged meshes by recorded package identity, captured weights and rig,
  and material bindings from each component's `unreal.material` and `unreal.textures` (parameter to full
  virtual package path). Verify IoStore package and export identity for new metadata. Only legacy Assets
  may use a unique export or section range. Prefer a mounted material override, then a mod replacement
  of the original base color package, then the Asset DDS. Match packages by full path only.
  Keep replacements authoritative, leave missing dependencies absent and keep readable geometry visible.
  Optional `unreal.shader` records a complete child-to-master package chain, the nearest nonzero
  unsigned 64-bit property mask and unshadowed global texture defaults. Discard linked hints on
  replacement of any chain member. Slot labels alone cannot transfer shader evidence.
  Base Color (bit 5) and Normal (bit 10) can veto reversible suggestions only. A zero or missing
  mask is unknown. Only suggest a master default for an exact compatible mounted candidate.
  Never let shader hints override proven bindings or explicit choices.
  A configured texture parameter absent across all decoded variants can veto its role's
  suggestion. A mounted material may supply its own compiled hints when its parent is missing.
  Do not persist incomplete chains or transfer stale permutations from replaced Assets.
  The extraction report's mesh and companion list can nominate a skeleton for named-joint library proof.
  Compare the mesh package with the Asset's recorded one case-insensitively. A mod section with no material
  import and an empty slot takes the one original material its `MaterialSlotName` names.
- Without a matching profile, try only discovered standalone pak files and validated IoStore pairs.
  For a standalone .pak.disabled file, stage the mount privately under the worker root with native extensions.
  Mount an explicit file list without game keys, require one project Content root, and offer proven mesh package
  paths as choices. Never accept a browser-supplied path as a package or guess a game or animation library.

## Link and build

- A character is a first path segment below a player root (`package_view.player_roots`); the game catalog's `characters`
  list drops folders it does not list (shared folders sit there too). An Asset links only by recorded `Metadata.json.source`
  (a replaced mesh package or the character); none or several is a visible warning, never a guess. Mesh-replacing characters
  come first and the viewer shows one at a time.
- With `model_build: extraction_overlay`, `build_asset` runs on the mod alone, then
  `pipeline.build(always_reuse=True, originals_root=...)` takes the extracted original's
  clips and physics even though the mesh sits on its own Skeleton. The pointer carries `by_name`: the mod's rig maps by
  bone name, parent and scale (`named_joints`, scale drift within `REST_SCALE_NOISE`), whatever the order, with extra sockets and moved rest poses allowed (a clip that
  does not key a moved bone leaves it at the mod's rest); the original's whole core body must still map. Other rigs map only by
  proof (`bone_mapping`), never by bone order. The linked Asset Folder is tried first, then every enabled one of the type (an
  outfit finds its Skeleton
  owner). No original, or a mapping that fails, leaves a static model with a `rig_error` warning.
- Converted builds live in a process-lifetime temp folder (`package_view_cache`, four entries, the displayed one pinned). The key covers
  container identity and `.utoc` digest, the original's `Rig.json` and clip manifest, each Asset Folder index stamp, the reader
  configuration and the helper manifest. Direct hits also recheck the selected Asset component files. A new load, Asset load or model clear cancels a running build.
- The payload is the read-only Asset payload with `source_kind: game_package`; `animations.catalog(original_root=...)` reads
  the original in its registered Asset Folder. Mod variant/toggle systems (post-process AnimBP, variant packages) are ignored.

## Direct preview

- Profile-driven Unreal games and NTE select `model_build: direct_overlay` by default. The conversion module remains available
  with the same authorization, index and link slots.
  One cancellable worker mounts the provider, verifies meshes under the profileâ€™s character roots and calls
  `previewMesh` for a bounded descriptor and binary buffer. Never run UEFormat export, Asset
  conversion, indexing of a generated Asset, or captured-geometry matching for this path.
- Direct skeletal preview uses asset.package_mods.preview_limits per mesh in both writer and reader.
  Omitted vertices, indices, uv_values (all channels) and buffer_mib (including morphs) default to
  500,000, 3,000,000, 1,000,000 and 64. Protocol ceilings are 2,000,000, 12,000,000, 8,000,000 and 256.
  UEFormat extraction has separate limits.
  Report unreadable meshes in partial previews so these scenes cannot be cached as complete. A replaced
  mesh package the linked Asset records but the reader's search omits counts as unreadable, not absent.
- Resolve section visibility (including masked mip evidence) before publication. Apply winding
  before first-use remapping. Carry masked cutoffs with the selected material, including mounted overrides. Recover fully clipped materials from the linked extraction report only
  for a verified mesh and material import, unless the material or recorded BaseColor is replaced.
  Legacy reports omit the BaseColor path. Preserve each rendered vertex's exact native index for weights
  and sparse morph deltas. Section identity includes package, object, source level of detail and ordinal.
- Keep selected archive exports distinct by package, index and name. Bake profile gradients
  per material after geometry publication, sharing the source mip.
  Publish confirmed normal maps separately in `normal_bindings` under the normal_map role.
  A late normal must preserve the diffuse choice and never enter its texture pool.
- All direct sections with UVs share the package picker. Reuse published diffuse and normal DDS keys
  and URLs, including linked Asset components, then offer unbound mod textures and replaced Asset DDS
  within the read and output limits. The candidate RAM budget chooses storage only. Spill excess DDS
  to temporary read-only mappings and count their full size against the scene cache. Preserve canonical
  Asset keys and distinct export and bake identities.
  Material and emission maps stay separate. Proven bindings are the defaults. Later rig updates must
  leave manual selections and clears intact.
  Standalone previews resolve unique case-insensitive BaseColor and a single BaseNormal,
  NormalMap or Baked NormalMap parameter by full package and export identity. Require linear
  BC5 and normal compression before publishing normals. Ignore layer-specific inputs.
  Reconstruct normal Z from RG for standalone previews, including when the normal
  arrives after geometry. BC5 does not contain an RGB normal's blue channel.
  Keep bounded, unambiguous DDS candidates separate from bindings. Compression settings, texture group,
  format, sRGB and filenames suggest roles only. For complete inventories, offer reversible automatic
  defaults using compatible slot names and absolute or relative detail concentration in non-tiled UVs.
  For missing roles, compare part names separately from shared identity tokens and require matching
  numeric IDs. Score part (40), identity (20), role (15), same-size companion (10) and UV support (15).
  Require a 12-point lead within the role before sampling. Unknown sRGB suffixes are weak color
  evidence only. Require spatial support and 80 points for adaptive defaults. Within 55-85% coverage,
  compare detail against four translated footprints. Above 85%, keep suggestions manual except
  for a unique sRGB texture with an exact ordered slot stem when another part on the same mesh,
  in the same folder and with the same identity prefix, independently verifies the same color
  suffix through spatially supported diffuse and normal defaults of equal dimensions. Never
  propagate this evidence from one suggestion to another. Picker scores
  (65 or higher) rank alternatives without changing bindings or saved choices.
  A character-level match requires part evidence and a unique same-size diffuse/normal atlas pair.
  Share with smooth sibling sections only for distinct footprints with local contrast on both maps.
  Sample bounded blocks on the worker. Explicit choices including None override these defaults.
  Offer linear BC5 normals separately. Remember explicit
  choices in the mod's .mod_viewer.json under package_textures per character, geometry and section,
  independent of the folder path. Archive choices last only for the current preview. Revalidate against the active
  publication on restore and save. Never persist URLs or mutate cached scenes.
- Publish the geometry blob once. The UI opts in to cumulative session/revision snapshots for
  lazy in-memory DDS bindings, skinning and then physics and clips. Synchronous clients wait
  for the same job. Reject stale updates even for a reload of the same folder and character.
- Manual posing needs no original. Share a rig only for the same declared Skeleton, ordered names
  and parents, and matching rest transforms within export noise. Prefer the affine reference.
  Borrow clips through the validated original mapping above and
  bind only the mod mesh's own morph targets. Keep poses when the catalog arrives.
- Cache completed scenes separately in memory, bounded by entry count and bytes. A missing
  optional animation library still allows caching. Recheck missing libraries on each hit
  because adding a rig need not rewrite the Asset index. Revalidate original dependencies
  and mint new session tokens and URLs on every hit. No live helper,
  private staging path or browser publication belongs in a cache entry.

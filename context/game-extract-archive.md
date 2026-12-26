# Profile-driven Unreal archive extraction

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
- Install folder: the picked folder or exactly one child holding archives in the first `archive_folders` entry;
  two candidates are refused, never guessed. Archives in every listed folder must resolve inside the installation
  directory. Recursive discovery rejects linked subdirectories. Entries in
  `non_recursive_archive_folders` stay top-level only for discovery, full mounts and selective mounts so nested
  mods cannot override game packages. Other roots follow `recursive_archives`.
- Mappings: optional per profile. The bridge requires one only when the profile's `folder_fields` lists
  `mappings` and `optional_fields` does not; an optional file is passed only once saved. Versioned
  (unversioned-property-free) game packages need none, but a mod package cooked unversioned does.
- Characters: folder names under `character_roots` whose `character_meshes` folder (direct children only) holds
  skeletal meshes not matching `exclude_meshes`. A name holding meshes under two roots is ambiguous and left out.
  The Asset build reads materials' `base_color_parameter` (and optional `opacity_scalar`) texture/scalar, and
  declares only the UV channels a mesh carries (the matcher compares declared channels). Shared Unreal
  extraction records each component’s `unreal.material` and `unreal.textures` parameter map in Metadata.json
  even if the corresponding DDS could not be exported. Use canonical Client/Content/ package paths.
  For archive Diffuse extraction retain the material's Texture2D name and zero-based package export index
  through selection, caching and DDS grouping. A package alone must resolve to exactly one texture.
- Registration and rebuild share a persistent character catalog per extraction adapter and canonical install.
  Its fingerprint includes the index version (`runtime.INDEX_VERSION`, not the helper `VERSION`) and profile,
  every archive's relative path, size and mtime, and the selected key and mappings inputs. The
  `game-{type}-{path hash}.json` cache stores discovery and the Asset Folder index carries its picker snapshot.
  Publish a new catalog atomically only after a complete, stable scan. Upgrade a helper-version catalog only
  for a known compatible version pair with a matching full fingerprint. Per-input stamps explain rebuilds
  (`changed_inputs`); they never authorize reuse. Nested mod changes under flat roots must leave the cache intact.
- Profiles with `selective_mount_base_folders` trace each character's package and payload archive use in one full
  index session and record the digest of the staged Asset. Bump `archive_index.SELECTIVE_FORMAT` when extraction
  changes staged bytes or traced dependencies even if discovery is unchanged. Unbuildable characters have no archive plan. Add and
  Update first ensure the index, then mount only the character's traced archives and profile base folders. Verify
  the resulting staged Asset against the index before installation. Missing paths or a digest mismatch fail without
  falling back to a full mount. The helper accepts only paths in the authorized archive inventory and profile roots.
- Rig: the one character mesh matching `rig_mesh` is the sole rig candidate (a face or accessory mesh can match more captured
  parts and would otherwise win with a smaller skeleton); zero or several are an error. Clips come from
  `animation_root`; props, spawn props, physics layers, shared layers and structural fallback are off.
- Optional `facial_folders` are relative to that same indexed animation root. Only accept additive sequences with
  a verified Skeleton and a character-local animation-frame reference. Read raw ACL deltas before reference
  baking, remap authored rows through the Skeleton, and bind curves to proven companion mesh targets.
  Keep `facial_layers` separate from absolute clips, including their catalog budget and blob lifetime.
  Apply translation and scale locally and rotation in its declared local or mesh space after body crossfades.
- Only profiles setting `allow_extra_chains: true` may omit entire Skeleton branches from playback only when every rig bone has a unique
  name match and the same parent name. Remap both file rows and authored tracks. The default keeps the leaf-only rule.
- The same catalog scan traces sequence and montage discovery for every buildable character. The helper must
  follow IoStore imports during tracing because export types alone miss external Skeleton containers. Each plan in
  the game index holds the Asset subset and the combined rig subset. Verify the sorted package identities by
  type on the selective rig mount before conversion. No separate rig cache or first-run training extraction.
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

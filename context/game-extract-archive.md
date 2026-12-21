# Profile-driven Unreal archive extraction

- A profile's `asset.unreal_archive` block is the whole game definition: `unreal_archive.Adapter(extraction)` serves
  it, and `backends.backend_for` returns one for every such profile. Every game-specific value (engine version,
  archive folders, content root, character roots and mesh folder, excluded and rig mesh patterns, animation root,
  material parameters, companion rest rule) is read from the profile at each use; adapter code names no game and
  holds no game value. Add a game by adding a profile; add code only for a structural rule a profile cannot express.
- Helper protocol: `--game archive --root <install>`; the first request is `layout` (engine, contentRoot, folders,
  recursive, optional mappings), then `key`; both are accepted once, before mounting. The helper validates the
  engine (`GAME_*`, a defined CUE4Parse value), relative folders and the mappings file itself; it maps the profile's
  `content_root` to the virtual `Client/Content/` that every package path, root and template uses. The key never
  appears on the command line. Prefer an engine value that matches the archives' actual cipher: a game-named
  CUE4Parse profile can apply a custom decryption that does not match a given release.
- Install folder: the picked folder or exactly one child holding archives in the first `archive_folders` entry;
  two candidates are refused, never guessed. Archives in every listed folder must resolve inside the installation
  directory. Recursive discovery rejects linked subdirectories.
- Mappings: optional per profile. The bridge requires one only when the profile's `folder_fields` lists
  `mappings`; versioned (unversioned-property-free) packages need none.
- Characters: folder names under `character_roots` whose `character_meshes` folder (direct children only) holds
  skeletal meshes not matching `exclude_meshes`. A name holding meshes under two roots is ambiguous and left out.
  The Asset build reads materials' `base_color_parameter` (and optional `opacity_scalar`) texture/scalar, and
  declares only the UV channels a mesh carries (the matcher compares declared channels).
- Rig: the one character mesh matching `rig_mesh` is the rig query (a face or accessory mesh can match more captured
  parts and would otherwise win with a smaller skeleton); zero or several are an error. Clips come from
  `animation_root`; props, spawn props, physics layers, shared layers and structural fallback are off.
- Companions (`pipeline.Layout.companions`, `companion_rest`): leftover components are proven against the other
  meshes of the rig mesh's folder. With `companion_rest: skinned` a companion's rest pose must equal the rig's only on
  the bones it skins (hair and hats can differ on an unskinned dynamic chain); `all` keeps WuWa's full comparison.
- Containers with per-container GUID keys stay locked with only the main key; their packages are invisible, so a
  missing clip set may live in a locked container rather than at another path.

# Mod Viewer context

Start with the shared rules below. Pick a task, then read only the relevant
sections in each affected file. For a known symbol, search directly with
`rg -n -F 'symbol' context/`. To see section boundaries, run
`rg -n '^##' context/frontend.md` with the chosen path.

## Shared rules

- Only native picks and registered-root descendants authorize loads, metadata
  writes or export. Browser paths grant nothing. Keep root checks,
  `core.resource_paths.safe_resource_path()` and static serving separate.
  Keep the privileged UI on localhost without third-party runtime scripts.
- Archives are read-only. Hold the config transaction from read through replacement.
- `core.ini.parser` only reads. Stage edits through `IniDocument` and the shared
  session (begin/commit/rollback). Write edited files only at Export.
- Discover resources per INI. Use mod-relative paths, textures keyed by
  `role::mod-relative-path`, and toggles keyed by `[Key...]` section and full tuple.
- Names, slots, numeric ranges and file order suggest candidates. Require proof
  and surface ambiguity.

## Load, interpret and edit mods

- [Trust and state](context/trust-and-state.md) — pywebview bridge, server, load order, settings, Mod Folders, archives
- [Game profiles](context/game-profiles.md) — JSON, format registry, detection, Asset types, handlers, module dispatch
- [Unreal package mods](context/game-extract-nte-package-mods.md) — container detection, overlays, Asset links, rig reuse, cache
- [INI execution](context/parsing.md) — guards/DNF, draws, menus, simulated toggles, slot bindings
- [Staged edits](context/editing.md) — Export, GLB snapshot, toggle/menu changes, Record, mesh edits, Import Mod

## Display and save

- [Frontend](context/frontend.md) — panels, selection, mesh tools, UV inspection, layout, i18n
- [Environment](context/environment.md) — presets, lawn, model fit, lights, floor, shadows
- [Geometry and textures](context/geometry-textures.md) — decode, draw merging, shapes, texture roles, candidates, DDS delivery
- [Materials](context/materials.md) — Three.js/WebGPU, TSL, lighting, channel interpretation
- [Authored appearance](context/appearance.md) — verified gradients, shadows, highlights and outlines
- [Save to Texture](context/texture-save.md) — color preview, UV coverage, BC7 writes
- [Assets](context/assets.md) — index, preview, saved texture choices, Asset Fill, legacy face alignment
- [Frame capture](context/asset-capture.md) — Add/Update Asset, texture roles, GIMI face placement, Manager

## Rig and animate

- [Weights and rig](context/weight-rig.md) — Rig.json, palette proof
- [Model rig](context/model-rig.md) — joint assembly, pose, humanoid controls, Physics
- [INI animation](context/mod-animation.md) — baked, compute and sparse tracks, playback controls
- [Game clip playback](context/animation-playback.md) — catalog, binding, UI, sequences, root and secondary motion, libraries
- [Prop playback](context/prop-playback.md) — runtime rules across games

## Extract from game folders

Read [shared extraction](context/game-extract.md) for trust, settings, readers,
proof, Materials.json and installation. Add the relevant adapter.

- [WuWa](context/game-extract-wuwa.md) — shared library, montages, [blueprint and effect props](context/wuwa-props.md)
- [NTE](context/game-extract-nte.md) — mappings, textures, sections, UE5 clips, physics, [spawned props](context/nte-props.md)
- [Profile-driven Unreal](context/game-extract-archive.md) — `asset.unreal_archive`, helper archive mode, companions
- [ZZZ](context/game-extract-zzz.md) — Avatar, facial curves, controllers, prop visibility
- [Genshin](context/game-extract-gimi.md) — attachments, Mecanim, controller sequences shared with ZZZ, [skill objects](context/gimi-skill-objects.md)

## Build and maintain

[Builds and tests](context/builds-tests.md) covers portable builds, helper SDKs,
features.ini and test infrastructure. Keep durable rules and failure modes here,
usage in README and implementation details in code and tests. Use portable
fixtures. Omit secrets, private paths, environment details and local results.
`tools/quality_audit.py` checks links and byte limits (6,000 index, 16,000 per area).

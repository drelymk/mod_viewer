# Trust boundaries and shared state

## Bridge, localhost and updates

- Keep core analysis GUI-free. The bridge authorizes native-picker paths and
  canonical descendants of registered Mod Folder roots before loading, metadata
  writes or export; browser-invented paths are never authorization. Promoted
  exact session paths survive registry edits/removal; adding or changing a root
  needs the native picker. Keep the native window private at `_window`.
- Keep three separate boundaries and never merge or duplicate their rules:
  picker/root authorization, `core.resource_paths.safe_resource_path()` for mod
  resources (rejects absolute/drive paths and excessive traversal), and the
  server's static-root join. `core.realpath_cache` may memoize `realpath` only
  within one load scope; never cache resolutions across operations.
- Serve the privileged UI from ephemeral `127.0.0.1`: no `NavigateToString`,
  runtime CDN or third-party scripts. Publish geometry through one shared
  localhost blob, with no base64 round trip or internal builder keys in payloads.
  MCP inspection uses the viewer's lazy texture publications with absolute
  localhost URLs and its own lifetime.
- The startup update check is one backend request for the latest GitHub release,
  off the load path and silent on any failure. The UI shows the localized dialog
  but never supplies a URL or version: Python opens only this project's own
  release pages and skips only the release it offered. A skipped version is
  stored as top-level `skippedUpdateVersion` via the config transaction; only a
  newer release prompts again.

## Load order and diagnostics

- One canonical analysis per INI feeds controls, draws, shapes and resources.
  Never share discovery state across sibling INIs or repeat semantic stages on
  the normal load path.
- Mod loading packs geometry before reading the Asset registry or resolving
  Asset/material textures, reuses those bytes for material-dependent grouping and
  returns one ordinary editable payload. If Asset materials change baked frame
  families, discard the provisional ranges before rebuilding; keep earlier blob data.
- Diagnostics are lazy, read-only, detached reports cached by edit-session
  identity, revision and metadata epoch. Drop late results even after same-path reopen.
  Reuse draw findings from the matching load analysis when available. Automatic
  health refresh waits for fill, rig branches, the first pose and reveal to settle.
  An explicit diagnostics request may still run immediately.
  Diagnostics discovery must never replace another mod's staged session.

## Config and viewer preferences

- App config is versioned and atomically replaced. Every mutation, including
  Asset registry/index commit and rollback, holds the shared Python config
  transaction from first read to replacement: bridge calls run on separate
  threads, so frontend save ordering cannot prevent lost updates. Missing config
  uses defaults; malformed or unsupported files stay untouched.
- Language, panel opacity, environment and tool preferences live under
  `viewerPreferences` (ignore and preserve old top-level values). They are
  omitted until changed, then persist explicitly even when reset to defaults.
  Save them globally, including gizmo visibility, never camera/model orientation
  or capability suppression. Panel opacity fades surfaces and fills only, never
  text, content previews, active/selected states, editor selections or viewport
  annotations.
- Resolve relative CLI paths before forwarding or starting a window. The receiving
  viewer still requires an absolute path and the usual native checks.
- The first viewer to take the per-user `Local\` mutex hosts a default-DACL
  named pipe; `--reuse-window` forwards `{path, disabled_ini}` only while that
  mutex exists and exits after the ack, else opens a normal window. The host
  authorizes via `remember_mod_launch_selection`, replaces the unconsumed
  startup request or pushes `mod-viewer-launch-request` into `switchMod`.

## Mod Folders and archives

- Mod Folder browsing lists immediate children deterministically and skips
  symlink escapes. Navigation never loads/validates mods, discovers INIs or shows
  root Edit/Delete on ordinary children.
- Read-only package mods come from authorized directories or private staging of authorized archives. The helper receives Python-validated absolute container paths, the build lives in an app-owned cache and the original's Asset Folder is chosen from the registry, never by the browser. Reauthorize the original directory for manual package texture metadata. Never write to containers, archive staging, game resources or Asset folders.
- ZIP, 7z and RAR mods are virtual, read-only `ModSource`s: normalize member
  paths, reject traversal and case-ambiguous members, keep resource lookup inside
  the archive. ZIP reads share a lazy reader across overlapping load and committed
  texture publication scopes. Close it when the last scope ends. 7z/RAR readers retain a private extraction for lazy size-checked reads.
  Preview and diagnostics may read them; Export, metadata mutation,
  mesh editing and texture saving stay unavailable.

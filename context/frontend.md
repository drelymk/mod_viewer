# Frontend ownership

## Panels and selection

- MESHES navigates, Inspector owns mesh/material/texture/color editing, Controls
  owns Present/Toggle/Menu. Group Meshes/Toggles by subfolder, root INI stem or None
  for a single INI; keep source INI rows.
- Selection is an event-driven set with one primary Inspector target: click
  replaces, Shift-click selects a range of expanded MESHES rows, Ctrl+Shift-click
  adds the range, Ctrl-click toggles, Ctrl-drag additively selects visible geometry
  crossing the rectangle by drawn triangles (never sampled bounds). Rig
  picking/dragging owns its gestures and blocks view selection.
- Mesh names are keyboard-operable selection buttons with pressed state.
  Visibility remains a separate, named control. Both use the same selection
  and visibility handlers as pointer gestures.
- Ctrl+A selects all mesh rows (hidden/collapsed included) in MESHES, or only rows
  passing an active filter, and only visible targets in the viewport; text editing,
  dialogs and rig gestures keep priority. H hides the selection. A selected mesh's
  eye applies its new state to the whole selection; an unselected eye affects only
  its mesh.
- Shared visibility, reset, refresh and texture events synchronize rendering and Inspector.
  Control changes replace manual visibility only for affected variables (including
  derived state). Forced refreshes may rebaseline all.
- MESHES filtering limits rows, ranges and drag. It preserves selection, visibility,
  collapse and staged edits. Replacing the model resets the filter.
- Mod INI-header Remove persists a mod-relative `removed_inis` entry in
  `.mod_viewer.json` and reloads without that INI's meshes/controls, keeping source
  files and staged documents. Exclusions apply to discovery and editor targets;
  same-basename siblings stay independent. Compressed mods cannot persist them.
- Detach obsolete texture subscriptions on rebind, rollback and disposal. Keep shared textures.
- Manual textures persist as viewer metadata: undefined = automatic, null = none, a
  key is sticky. Clearing restores the immutable draw default; automatic
  highlighting follows the live resolved key.
- Automatic texture runs follow ordered authored binding identities, not first
  occurrence of a key: a repeated key starts a new run when its default/conditional
  binding differs, and in-place semantic refresh recomputes boundaries first.

## Mesh editing UI

- Loose-part separation defaults to shared vertex indices, like Blender. An
  optional position mode joins exact or tolerance-close positions. Separation
  is transient, keeping triangle ordinals and sharing the source's
  attributes/material/state, with no authored draw or metadata identity. Merge only
  selected siblings of one source in stable order. Clearing/disposal restores the
  source range and selection; only explicit Apply enters the staged mesh-edit path.
- Inspector and context menus share edit-action availability. Preview history keeps
  bounded triangle partitions, face selections and the selection mode, shares
  authored vertex buffers and ends on apply/cancel/reload. New edit controls follow
  the `edit_mesh` gate; hiding a feature never replaces backend validation or Export.
- Component MESHES headers place Apply/Cancel Mesh Changes between Edited and
  Undo/Redo; Ctrl+Z/Y use the same history and defer to text editors, dialogs and
  rig gestures. Apply/Cancel live on component headers, inspection and context
  menus, never individual mesh inspection. During face selection the active row
  exposes Apply/Cancel Selection via the shared handlers. Inspector edit actions are
  header icons before the visibility eye.
- Isolation is viewer visibility, independent of `edit_mesh`: it filters effective
  visibility through the selection, keeping manual/control choices; exit, reset and
  topology replacement clear it. Isolate Selected stays in the shared context menu,
  also while isolated.
- Face rectangles project each drawn triangle once and select through (no
  per-triangle raycast); click picking selects nearest or through all faces, keeping
  IB ordinals across nonzero ranges. During Separate by Selection, Ctrl+A selects
  every face of the active mesh/part via the shared history path. Face modes
  (Set/Extend/Subtract/Difference/Intersect, default Set) are icon buttons right of
  the left-panel tabs, shown only in Separate by Selection; Ctrl-click keeps toggle.
- Viewport picking never scans every triangle: `scene/mesh-bvh.js` keeps a lazy,
  time-sliced per-geometry BVH behind the same hit shape and side/draw-range semantics
  as `Mesh.raycast`. After three's sphere/box rejection, candidates run in box-entry
  order, so meshes behind a hit never refit or mirror. Idle prewarm reads
  `peekArray` and never forces a GPU pose mirror; a query refits when the version or
  `poseEpoch` moved past the epoch its boxes measured (`mirroredEpoch` for peeks). A
  swapped position attribute with the same triangles keeps the tree; refits walk
  per-leaf distinct vertex lists. Skinned, morphed, multi-material and
  own-`raycast` meshes keep `Mesh.raycast`.

## UV inspection

- Read-only and independent of `edit_mesh`: reads live geometry/draw range and part
  ordinals only when expanded. Keep one current mesh wireframe and resolve
  highlights from selected face IDs; texture changes never rebuild it. The section
  follows Color; expansion reparents the same canvases into an image-sized panel,
  preserves aspect, fits the space between open docks and follows selection. Its X
  button or a second zoom click closes it; it does not intercept Escape. Model
  teardown releases it.
- Reuse the current diffuse publication and DDS preview across rebuilds. UV previews
  show RGB independently of alpha; menu previews keep transparency; both policies
  stay distinct in the cache. Size previews for the panel and upgrade only when more
  pixels are needed (up to 2048 longest edge in viewport mode), rendering from the
  ready model texture and keeping the larger result; never reload a ready DDS.

## Viewer state and layout

See [Viewer environment](environment.md).

### Tabs and persistence

- Confirmation dialogs contain keyboard focus, make background controls inert
  and return focus to the invoking control. Concurrent confirmations wait for
  the active one to close.
- Environment tabs stay clear of both dock footprints. When the full strip
  cannot fit between them, docks start below it. The strip scrolls if it exceeds
  the viewport width.
  Dock sizing never changes viewport framing.

- A failed preference write retains its pending values without overwriting newer
  choices. Drain again only on another change or an explicit retry.

- Tabs and library expansion live only in localStorage; the left dock, right dock,
  viewport toolbar and top environment tabs (one text tab per preset; the selected tab
  is `aria-busy` until shown) are docked open by default. The "Hide panels" toggle (left
  of the animation-controls toggle, saved as the `panelAutoHide` viewer preference, off
  by default) makes them
  auto-hide on hover (`dock-autohide.js`); there is no collapse button,
  tab-click close, shortcut or focus mode, and panel visibility itself is never persisted.
  Fullscreen always auto-hides regardless of the toggle.
  None of it affects mod state, geometry, materials or Export. A hidden panel stays
  keyboard-reachable (focus reveals it) and stays up while a button is held, a menu or
  popover it owns is open, or keyboard focus is inside. Never transform an ancestor of
  a fixed panel that holds fixed descendants; size/clearance code reads layout boxes
  (`offset*`), not transformed rects. The navigation gizmo stays beside the right
  dock's footprint, shown or hidden, so it never moves. Fullscreen (header button or
  F11, native `set_fullscreen`) is the same transient state: the header and footer
  auto-hide from edge strips, the header pairs with the environment tabs and the footer with the toolbar
  (touching one shows both; they hide once neither is held), the dock handles vanish, and `--toolbar-height`/
  `--footer-height` drop to 0 while `--toolbar-size`/`--footer-size` keep the bars' size.

### Localization and viewport controls

- Localize UI text with catalog placeholders and English fallback. Language is
  app config; preserve resource, mesh, section and metadata IDs.
- Use `data-tip` and `data-i18n-tip` for shared `.ui-tooltip` hints. Use `.ui-button`
  for standard buttons.
- Clear restores the empty viewer after confirming unsaved edits. App config persists.
- Reset/Turn/Tilt stay in the viewport toolbar. Apply auto-upright, game/base facing
  and manual rotation in that order, late-adopted meshes included. Reset keeps the
  base transform; removed meshes leave the baseline. Direct Assets use the backend's
  game metadata for orientation without transforming stored geometry.

### Docks

- Docks overlay the viewport. Framing and projection use the whole canvas;
  dock changes never shift, re-centre or refit the view.

## Game profiles

- `app/game-profiles.js` loads `get_game_profiles` at startup for Game Folder rows,
  Asset types, upright orientation and facing. No frontend game id or Asset type literals.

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
- Ctrl+A selects all mesh rows (hidden/collapsed included) in MESHES, or only rows
  passing an active filter, and only visible targets in the viewport; text editing,
  dialogs and rig gestures keep priority. H hides the selection. A selected mesh's
  eye applies its new state to the whole selection; an unselected eye affects only
  its mesh.
- Visibility, reset, refresh and texture mutations publish shared notifications so
  Inspector and rendering stay synchronized. Control refreshes replace manual
  visibility only for meshes wired to changed visibility variables (derived state
  included); explicit forced refreshes may rebaseline all.
- The MESHES filter is view-only: it hides rows (ranges and drag see only displayed
  rows), never changes selection, visibility, collapse or staged state, and resets
  when a new mod or Asset replaces the panel.
- Mod INI-header Remove persists a mod-relative `removed_inis` entry in
  `.mod_viewer.json` and reloads without that INI's meshes/controls, keeping source
  files and staged documents. Exclusions apply to discovery and editor targets;
  same-basename siblings stay independent. Compressed mods cannot persist them.
- Manual textures persist as viewer metadata: undefined = automatic, null = none, a
  key is sticky. Clearing restores the immutable draw default; automatic
  highlighting follows the live resolved key.
- Automatic texture runs follow ordered authored binding identities, not first
  occurrence of a key: a repeated key starts a new run when its default/conditional
  binding differs, and in-place semantic refresh recomputes boundaries first.

## Mesh editing UI

- Loose-part separation is transient: connected islands from exact positions or a
  bounded tolerance, keeping triangle ordinals and sharing the source's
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
  follows Color; viewport expansion reparents the same canvases, keeps aspect, fills
  the whole viewport (auto-hiding docks float over it) and follows selection. Its X
  button or a second zoom click closes it; it does not intercept Escape. Model
  teardown releases it.
- Reuse the current diffuse publication and DDS preview across rebuilds. UV previews
  show RGB independently of alpha; menu previews keep transparency; both policies
  stay distinct in the cache. Size previews for the panel and upgrade only when more
  pixels are needed (up to 2048 longest edge in viewport mode), rendering from the
  ready model texture and keeping the larger result; never reload a ready DDS.

## Viewer state and layout

- Environment, outlines and render modes are viewer state, never staged INI or
  material reinterpretation. Preset floors composite in the background node (not
  geometry); cached IBL captures the floorless sky; ambient/hemisphere tints share
  the backdrop palette. Procedural floors only modulate that palette around its mean
  and fade detail by pixel footprint, as do sky clouds and stars (Night's moon and Milky Way
  band sit behind and above the model, inside the default home view). Displayed backdrops (Default's vignette
  included) are dithered; IBL captures never are. Presets tint/scale/aim the shared
  material viewer rim through uniforms, never extra directional lights: it wraps the
  preset's light direction (backlit edges strongest, a floor on the rest of the
  outline) and stays off geometry whose normal turns inside a pixel. Displayed
  atmosphere skies draw a soft sun after tone mapping; their IBL captures have no
  sun. The backdrop draws after the opaque depth writers, depth-tested at the far
  plane (`background-order.js`), and before any opaque item that writes no depth
  (outline hulls, overlays), which it would otherwise paint over. The one
  shared mirror is the only reflector: one no-bounce pass per frame, composited into
  the backdrop (masked by reflected depth), never geometry. Default and Night use it
  (Night has no procedural floor; it also reflects its direction-only sky about the
  ground plane, with the same fade, in the backdrop shader rather than a pass; the
  model's reflection occludes that sky reflection, so stars and moon never show through it).
  Precompiles warm the mirror pass too, at the nesting depth of the last frame that drew
  its backdrop, held or not (three keys render contexts by depth), and the mirror never
  draws while three precompiles.
- Selecting a preset (or restoring the saved one at startup) only requests it: the shown
  preset stays whole until the request's sky capture, staged backdrop pipeline
  (`backdrop-precompile.js`) and lawn are ready, then backdrop, lights and IBL swap in one
  frame; a prepared preset swaps at once and a superseded request stops at its next step.
  Meanwhile the shown backdrop and lawn fade to a dim grey through one uniform already
  in their shaders (never in captures or the model), so the fade changes no shader.
  Presets never re-key model shaders: the accent light is always visible (dark in Default)
  and the IBL is one `scene.environmentNode` whose value swaps (a neutral black target and
  intensity 0 for none). three caches a layout function's code from the first shader that
  uses it, in another declaration order, so a backdrop gets a throwaway node build before
  its staged compile, or the shown one misses the pipeline cache. Staging covers the direct
  main pass only; AO and bloom build their backdrop on first draw.
- The outdoor presets' lawn is the one environment geometry: a static blade mesh
  (`grass-field.js`) in model-size units on the locked ground frame, added hidden at
  startup so presets never change scene children, shown only once its shaders
  precompile, never raycast (`isViewerGround`), never casting shadows, and collapsed
  when seen from under the floor. It takes the model's shadow only from the shadow
  controller's `receiverShade` (the receiver's maps, shade and opacity, its floor
  projection at a low key), never through lighting too, so blades darken exactly as the
  turf between them. The controller owns the key's one `ShadowNode`
  (`light.shadow.shadowNode`); the floor-projection map redraws only while the floor
  uses it. The blades cast no shadows of their own (flattened blade shadows read as hard
  stripes): they are lit as translucent ribbons, every term continuous in sway and camera
  (no per-blade sign flips or sharp highlights) and none below a pixel's width, so they
  never flicker; under them the turf dims by a baked
  map of where they stand (`stand`), each blade's foot darker still at close range,
  and shows earth near the camera (`lawnTurf`). A blade's root takes the floor's own
  colour there (`lawnGround`: the backdrop's turf, pool, glow, `lawnTurf` and coast
  before haze, from the shown preset's floor uniforms, shadowed like the blade), so it
  stands in its contact shade rather than floating; on soil and sand, scaled by how
  bare of turf it is (`coastGround`'s formula, shared with the floor), the floor's
  colour reaches well up the blade. In full turf only the root takes it: longer
  floor-coloured parts in front of the model merge into a raised slab of ground its
  feet seem to sink into. Lawn, water, clouds, Night's stars and neon share one
  wind clock (`createWindClock`) that advances only on drawn frames (one step at
  most after a pause), so none schedules frames; Ambient motion's `keepRendering` lease
  (preset `ambientMotion`) adds 30/s only where no other frame drew. Captures stay still: Night's
  neon hum is gentle, water shows captured clouds.
  The turf floor matches the blades' colour and starts its haze where they end. The lawn
  is an island: blades and floor (`water.js`) share one shore and beach-width formula
  (JS and TSL forms in `grass-field.js`), so blades thin exactly where the turf gives way
  to sand and none stands in the water. The water samples the preset's own sky capture
  (also in nodes built after it is set; a palette stand-in until it exists), never a
  mirror pass, so it never shows the model; its ripples are one baked, mipmapped slope
  texture whose lost slope becomes roughness. Ripples, streaks, glints and beach foam
  move on the wind clock.
- A displayed model's visible parts precompile their main pass concurrently while viewport
  frames are held (`holdRendering`, bounded) and the loading overlay stays up; the load
  itself continues. Its mirror pass is held (`holdReflection`: no draw, no reflected model,
  never a stale one) until it is warmed after that first frame.
  Warm-ups that run while frames draw (Asset Fill, props) stay serial, so builds never pack
  between two frames.
- The movable key light's default (set at each model fit from the home camera) sits in front of the model,
  above the top of the frame and left of the view axis by the same amount, at a 45 degree elevation
  (a standing model's shadow is as long as it is tall, thrown 45 degrees back to the right), so its handle starts hidden; it
  lights every preset from the same place at the same brightness, and presets only turn its hue toward their own light
  (luminance kept). Tests that need a specific light place it explicitly.
- Floor, grid and shadow receiver share one ground frame locked from the visible
  rest-pose base (never padded animation bounds) at fit/load, re-anchored only by
  quarter turns or Reset View. The camera near plane never clips the visible
  floor; the home view leaves room under the model for floor and mirror. The shadow
  receiver multiplies the floor toward the preset's shade (sky / (sky + key) per
  channel), never paints over it, and keeps other render targets darkening by its
  darkest channel, as a black shadow did. It is double-sided and stays shown from below the floor until the camera is
  more than 45 degrees under the ground centre; the mirror stays floor-only. Selecting a game-rig clip seats its height once on
  the Avatar ground (y = 0 through the `mesh-space` root); stopping restores the
  rest base. Shadow frustums grow in model-scaled steps and snap to texels.
- Outlines are child inverted hulls sharing geometry; wireframe/debug suppression
  keeps the user's preference. Normal and selection hulls need slope-aware raster
  depth bias scaled to display pixel density.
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
- Runtime UI text goes through the locale catalog with placeholder-compatible
  translations and English fallback. Language is app config, never mod state; never
  localize resource, mesh, section or metadata identities.
- Reset/Turn/Tilt stay in the viewport toolbar. Apply auto-upright, game/base facing
  and manual rotation in that order, late-adopted meshes included. Reset keeps the
  base transform; removed meshes leave the baseline. Direct Assets use the backend's
  game metadata for orientation without transforming stored geometry.
- Docks float over the viewport; framing and projection use the whole canvas, and
  dock changes never shift, re-centre or refit the view.

## Game profiles

- Game Folder rows, Asset type lists, upright orientation and initial facing come from `get_game_profiles` (loaded once by `app/game-profiles.js` before startup uses them); the frontend holds no game id or Asset type literal.

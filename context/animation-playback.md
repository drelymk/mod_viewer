# Game-clip animation playback

Asset animation catalogs, clips, sequences, secondary motion, shared libraries
and props as the viewer plays them. How each game produces them is in the
`game-extract-*.md` files.

## Catalog and clip format

- Optional Asset `Animation/manifest.json` is version 1; clips support v1 TQ and
  v2 TQS sidecars bound to the normalized skeleton fingerprint. Binary clips are
  bounded, checksummed, frame-major local float32 tracks in Asset coordinates.
  Timing is endpoint-inclusive with normalized quaternion interpolation, the
  original hierarchy and animated-world x inverse-rest-world deltas. A v2 clip
  with `storage: "keyed"` stores one full-skeleton rest frame plus per-frame rows
  of its `keyed_bones` only (unkeyed bones hold that rest row); the shared reader
  expands it to the full table, so consumers never see the compact form. Writers
  use it only when the unkeyed rows are provably constant (`compact_clip`).
- Optional native morphs append named frame-major weights to the clip binary with
  a contained, checksummed sparse-target sidecar. Extraction and library
  preservation validate checksums and finite samples/deltas. Playback does fresh
  bounded reads with format, skeleton, length and container/range checks; no
  repeated full scans, library-wide cache or file watcher.
- Catalogs and clips use opaque loaded-session IDs, contained paths and lazy blob
  transport; clear publications on replacement and reject stale loads. Only exact
  compatible authored rigs (matching mods included) expose the library.

## Mesh binding

- Keep captured VB/IB fingerprint checks during Weight access. Original Assets use
  their compact mapping. Compatible mods are assumed to have original faces: match
  by complete topology/UV identity, unique UV triangles or unambiguous rest
  positions within 1e-4, independent of bone count; keep the mod's rest shape,
  winding/V conversions and verified palette; reject ambiguous UV assignments
  (new UVs stay unmapped). One bounded reference decode per component; morph inputs
  only for WWMI/ZZMI. No matching during playback.
- Apply morphs before skinning, upload only weights and restore the baseline on
  release. Skinning is TSL with each mesh's exact palette and all influences,
  uploading bone transforms (not vertices) each frame. Affine normals use each
  delta's inverse transpose on GPU and in lazy CPU deformation; manual quaternion
  rotation stays supported. CPU geometry stays lazy; finalize bounds on
  pause/seek/release.
- Playback may use one uniquely identified verified skeleton's compatible mesh
  subset while the manual ModelRig keeps all-source admission. Apply transforms
  through each mesh's exact game-bone palette, never inferred aliases. Unsupported
  meshes (and their loose parts) are filtered during playback/pause/seek, keeping
  eyes, controls and isolation; Stop, failure, manual posing, topology changes and
  disposal release the filter and restore geometry. Competing skeletons stay
  unavailable. Discover the binding once per loaded weight/model revision,
  independently of surface graphs, reconciliation and humanoid fitting. Prepare
  visible meshes lazily and reuse transform maps/normal matrices; pause/seek may
  finalize hidden compatible meshes without changing visibility.
- Restored Asset Fill parts keep opaque captured-weight sessions and join
  compatible playback lazily, but stay out of editable Weight, Rig, Physics and
  persisted selections; fill removal revokes their sessions and publications.

## Lifecycle and UI

- Playback owns the pose and suspends Weight physics; manual posing/editing stops
  it. Stop restores baseline geometry; disposal cancels pending loads/frames.
  Switching clips freezes the displayed pose until the replacement is ready, then
  starts at zero, keeping only active and incoming clips; failures still release
  ownership and restore the baseline.
- Clip GPU skinning compiles its compute pipeline (and warms the main- and mirror-pass render
  shaders on an undrawn stand-in) asynchronously; meshes keep their own buffers
  until every pending pipeline is ready, then all bind and dispatch together. A
  selected clip's clock starts only after that first pose (`animationComputeSettled`).
  Shadow-pass shaders are still built by the first animated frame. A clip switch that
  rebuilds a mesh's session (a new facial morph set) holds every mesh and the props on the
  previously shown pose until all pipelines are ready; the rebuilt session first materializes
  its last pose, never exposing rest buffers.
- GPU deformation lands a dispatched pose on the CPU lazily, per output buffer when the
  session allows (`splitMirror`: reading positions does not pay for normals). Buffers
  publish `poseEpoch` (dispatches) and `mirroredEpoch` (pose the CPU array holds);
  `peekArray` reads without landing.
- The Weight/Rig tab's Weight, Rig and Animation sections start collapsed on every
  model, are never persisted and load only when expanded (a replaced model collapses
  them again). With auto-load on, a mod's skin decode is requested once its load
  returns and taken once for that path (`model-skinning-prefetch.js`); a new load drops it.
  Expanding one decodes the shared weights (then one ready paint) and
  runs only its branch: Weight (saved selection, then Physics), Rig (model rig
  build) or Animation (clip library). Requests add work without cancelling earlier
  ones; running and successful branches are shared per generation, only failed ones
  retry. Clips exist for the viewer only once Animation published its library
  (Asset Fill refreshes a published one, never publishes). Clips play while the Rig
  builds: an installed rig or newly attached Physics rebinds the shown clip instead
  of stopping it. Stale loads never activate a replacement model. The opt-in Auto
  load Weight, Rig and Animation preferences (legacy `autoLoadWeightRig` migrates
  to all three) expand and load their sections after automatic Asset Fill and
  requested textures settle; Animation also plays the default clip once the library
  is ready, detached from the model transition and cancelled on every source
  replacement.
- Rig clips share the viewport playback bar (clip selector, previous/next, Play/
  Pause, seeking) synchronized with the Weight/Rig panel; models without clips keep
  ordinary mod playback controls.
- Clips without facial curves may borrow the library's eye-closing shape for a
  deterministic idle blink: the backend alone names it (whole-face, else a
  left/right pair, never one eye) from the manifest's `idle_face` (`morphs`),
  else the first clip with one, else the sole eye-closing group
  (numbered ok) moved 0.2+ by every `_Blink` facial layer moving one;
  playback time drives it; paused playback and self-blinking clips stay
  unaltered; failure leaves the clip playable. Genshin: captured `rest_weights`;
  the blink crossfades one renderer's channels to its closed `Eye_WinkB` pair via
  per-shape `scales`.
- A facial clip that holds its expression (no eye-closing shape in its own sparse
  targets moves by 0.2 or more, no `rest_weights`) blinks with its own eye-closing
  shape: the backend appends the missing shape as zero weight columns and names the
  blink channels in `morphs.blink`; playback lifts them to the blink weight, never
  lowers a weight, and keeps paused eyes open. Clips that key their own blink are
  never altered.

## Secondary motion

- Game clips leave runtime spring chains at rest. Extraction records each clip's
  `keyed_bones` and the manifest's `runtime_bones` (bones keyed by at most 5% of
  the clips keying their nearest authored ancestor, kept only where they or runtime
  descendants are skinned). A clip's `secondary_bones` = runtime minus its keys;
  `secondary-motion.js` simulates exactly those, rewriting only their local
  rotations. Never select by name; libraries without this evidence get none.
- A manifest's `physics_bones` (the game's own chains, see game-extract-nte.md) replaces runtime
  bones for its clips and an original's clips on a skin, and they simulate even where a clip keys them.
  Valid `physics_settings` reach clips as `secondary_chains`; a particle (aimed child or leaf `tip`)
  with settings runs the game's chain update in the rig top bone's frame: Verlet motion kept by
  (1 - damping) per game frame, the frame's travel/turn felt by (1 - world damping), half gravity,
  soft leg contact, pull to the pose tail by stiffness per game frame, limit angle from the pose
  direction, bone length. Other bones keep the spring; any invalid entry drops all settings.
- A bone aims at the child with the most simulated descendants; chain ends follow
  rigidly. Tails spring toward their clip pose under the simulated parent, damped
  relative to that moving target, feel only part of the anchor's travel and keep
  link length plus per-joint and whole-chain bend cones. Gravity and leg capsules
  come only from authored humanoid controls.
- A held pose never moves by itself: gravity acts only as the anchor turns from its
  (re)start orientation, restarted chains settle before display, leg contact is a
  soft force against capsules no larger than each tail's bind-pose distance.
  Anchor jumps faster than a body can move reseed chains. Seeking, selecting and
  stopping reset; paused poses never step.

## Sequences and root motion

- Catalog `sequences` (2-64 steps of catalog clips with in-clip start/leave/fade
  seconds, `cyclic`, `restart`) validate all-or-nothing; an invalid sequence never
  hides clips. A crossfade never outlasts its incoming step and a cyclic restart
  precedes the head's leave (both validated and enforced). Sequences are not
  seekable.
- Selecting a sequence downloads its distinct clips sequentially and keeps them
  within a fixed byte budget until the selection changes (step changes must not
  wait on downloads); steps beyond the budget load one handoff ahead and hold the
  leaving pose. Stop, failure and reselection release the cache.
- Crossfades blend local transforms (shortest-path rotations). A fully cached
  sequence binds one merged facial source for its lifetime (targets merged by
  component and name, byte-identical) and crossfades facial weights; otherwise
  facial weights switch at the fade midpoint. A frame crossing a step's leave plays
  its remainder in the entering step.
- Root motion: an optional frames x 7 track after the morph weights, declared by
  `root_motion.bone` (the Avatar root whose local space holds it). Each step change
  carries travel so the entering clip starts at the leaving one's rigid transform,
  applied as an offset on that bone; crossfades blend each side with its own
  offset; steps without a shared space keep the offset. A single clip, and a first
  step whenever entered, starts at the origin facing forward. Seeking replays the
  carry from the origin through resident steps only, else starts the seeked step
  at the origin. Clips without a track keep their placement.

## Shared animation libraries (WWMI)

- Stored once per WWMI Asset Folder root in
  `SharedAnimation/<BodyType>-<Set>-<skeleton-package-hash>/`
  (`app/assets/shared_animations.py`), never inside an Asset; indexing ignores it.
  Each holds one `Role/<BodyType>/BaseAnim*` set on one source skeleton: manifest
  (skeleton, fingerprint, label, per-clip keyed bones) and v1 TQ clips in
  source-skeleton space, never duplicated per character.
- Listed after the Asset's own clips as `<label> / <clip>` for every rig that proves
  them, mapped onto the rig in memory. A source bone maps only when the rig has its
  name, its parent maps to the rig bone's parent (roots to roots) and reference
  rotation, translation and scale agree; name-only matches and everything below
  stay unmapped. Structural bones are the root plus keyed bones with a keyed child.
  A library applies only when the structural chain keyed by more than half its
  clips maps; a clip only when its own chain maps. Unmapped bones hold rest.
- Shared clips carry no morphs or root motion (source morph weights are skipped, a root-motion
  clip is refused; a skin's original clips instead apply the skin's own extracted morph targets),
  may use the library blink and report only mapped keyed bones. Invalid libraries are skipped independently; discovery
  validates manifests without per-clip checks; loads keep bounded contained reads.
- A package-mod view (built in the app's cache) passes the registered Asset Folder holding the original as
  `catalog(original_root=)`; the pointer resolves there, never in the cache or from the browser.
- Every compatible set is listed (which one a character uses is unreadable gameplay
  configuration); overlapping clip names stay distinct per set. Entries carry
  `shared: true` and appear in their own Shared group (playback picker also has a
  Shared filter); Previous/Next stay within it.
- Character extraction bakes the character's ribbon layers for shared clips:
  `<skin>/RibbonAnim*/Rib_<sequence>` pairs with every proven shared clip of that
  sequence name with identical frame count and duration (two matching layers pair
  with none). Store only tracks outside the clip's mapped joints under
  `Animation/SharedLayers/` (content-addressed TQ rows), listed as `shared_layers`
  with deduplicated `shared_layer_masks` and the library fingerprint; a layer
  applies only to that exact library build. The shared-clip secondary pool is
  `layer_bones` plus `runtime_bones` minus mapped joints; a clip's
  `secondary_bones` are that pool minus its mapped keys and baked layer. Asset clips
  keep `runtime_bones` minus keys.

## Props (all games)

- Props are listed in manifest `props` (`Animation/Props/`, content-addressed
  `prop-v1` blocks: f32 position/normal/UV, u16x4 joints, f32x4 weights, u32
  triangles); catalogs expose `animation_props`. The viewer loads props per clip: a
  load names the clips about to play and the props it already holds, and the backend
  publishes only props that show in those clips (geometry and textures only for props
  not yet held, otherwise just the clip's track/windows) after checksum/range checks.
  Loads are serialized, so releasing the previous call's URLs never cuts a fetch;
  textures go through one publication per animation session. Prop failures never
  block clips. Texture checksum results are memoized per file identity
  (`app.assets.verified_files`), so later sessions of the Asset skip rereading them.
- Playback skins props with each clip's bone deltas outside the editable rig and
  shows them only while a clip is applied (never at rest, in manual posing or after
  Stop), following the body mesh's model transform. Textured props use the body's
  game material profile and the shared registry under prop-scoped keys released on
  disposal. Held props stay loaded across clips and rig objects of the same
  animation session; a prop that fails to pose is dropped, never thrown into the
  playback frame. Windowed props (`visible` or track `start`/`end`) show only inside a
  window of the playing clip; props without windows (older libraries) show whenever
  a clip is applied. An abandoned or failed prop load disposes what it built.
- The Show props toggle (on by default; beside Stop in the playback dock, mirrored
  in the Weight/Rig animation section, shown only when the rig has props) shows or
  hides all props at once.
- Hide still characters (on by default; dock button and Weight/Rig checkbox, shown only for
  rigs with characters): a prefab's characters are the subtrees under the bone after the
  trunk all mesh bones share, valid only with two or more and no mesh skinned across them.
  A clip's `keyed_bones` (both clips during a crossfade) decide which characters move;
  the others' meshes are filtered from playback visibility, trunk-only meshes stay, and a
  clip without keyed bones or moving no character hides nothing. Never changes manual visibility.

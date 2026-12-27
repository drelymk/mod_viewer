# ZZZ (ZZMI) game extraction

Shared rules: [game-extract.md](game-extract.md). ZZMI mod palette proof is in
[weight-rig.md](weight-rig.md); playback in
[animation-playback.md](animation-playback.md).

## Reader and index

- A separate minimal native reader built from pinned original AnimeStudio source,
  its rebuilt ZZZ V2 ACL decoder and WuWa's pinned Oodle decoder; no GUI, forks,
  media exporters or updater.
- Index complete local block metadata keyed by runtime plus archive names, sizes
  and mtimes. Keep block path, bundle offset, internal CAB, file ordinal and PathID
  together; never collapse duplicate CAB names. External resource streams stay in
  their bundle. Reuse a valid index across extractions and client lifetimes; index
  compatibility has its own reader version (clip-only runtime changes do not
  invalidate it). A schema/runtime change needs one successful rebuild; index
  failures stay visible and abort extraction, never retried as an index-free scan.
- Pool repeated renderer bone-path strings losslessly, restoring exact ordered
  paths with bounded tables.
- The file table lists every serialized file holding a Material or Texture2D (block,
  bundle offset, ordinal) so prop material/texture pointers resolve; a CAB in
  several bundles is read from each copy and must agree. The scan covers every block
  (any invalid row fails the build) but `zzz_index.limit` keeps only what extraction
  reads: `Avatar_â€¦` family Avatars, meshes a family name hint discovers, the
  families' `<family>_Ani_` clips, renderers whose Avatar pointer (case-insensitive
  CAB + PathID) names a kept Avatar, and every AnimatorController. The file table
  stays complete; kept rows keep every copy, so ambiguity is unchanged.

## Avatar and mesh proof

### Mesh and palette evidence

- Only shape-plausible character families need Avatar reads; shapeless families
  cannot block another verified model, but a shape-compatible unreadable candidate
  fails closed. Read skeleton, reference pose and exact path-hash table without
  needing HumanDescription; accept constants with or without the root-motion flag
  only through a unique object-bounded path table (valid UTF-8, unique CRCs,
  complete hash coverage).
- Prove captured positions, UV triangles and positive float weights before adopting
  a sparse palette. Path hashes and all used inverse binds establish one common
  mesh-to-Avatar basis: bones carrying at least 99% of positive weight agree within
  tolerance (2e-4) and fix it; the rest may drift only within a small bound, or as
  one posed limb: at least two bones forming one Avatar subtree that share one rigid
  offset (up to 10% of weight, drift 0.1); the report lists them as `posed_bones`
  (the viewer skins them against Avatar rest, so that limb is off by the offset
  during playback); non-finite binds never agree. Keep the basis as an extra root rather than
  rewriting geometry. Resolve symmetric coordinate hypotheses model-wide. Bind-pose
  arrays keep ZZZ's serialized row-major order; never transpose by field names.
- Palette slots no captured weight tells apart (bones always weighted equally together)
  skin the capture identically under every assignment: they keep their own slot only when
  every slot the weights do prove is the mesh's own slot; otherwise the component stays unmatched.
- Equally supported incompatible placements stay ambiguous. A larger animation
  Avatar may replace the model Avatar only with identical names, ancestry and
  remapped palettes and identical reference worlds for proven palette bones and
  ancestors (unskinned helpers may differ). Two model or two animation Avatars need
  identical worlds for every bone. Versions of one Avatar object (same CAB/PathID)
  in different blocks: the most recently written block wins; unreadable or tied
  times stay ambiguous.

### Legacy names, fingerprints and decoding

- Legacy and short Unity mesh names are discovery hints only; include legacy meshes
  named for child prop/variant families when scoring a body Avatar. Equivalent
  copies in one family are chosen deterministically by hierarchy/world/palette proof
  (float noise included); different families or skeletons stay ambiguous. Reuse a
  reference pose only when the proof keeps every bone index.
- Captured Blend fingerprints become reusable skin profiles only when every component
  of identical Blend bytes agrees on one palette (rigid streams can share bytes while
  skinning different joints); disagreeing digests get no profile, never an error.
- Decode ACL, dense, streamed Hermite and constant tracks into endpoint-inclusive
  TQS samples.

## Facial curves

- Need captured-geometry correspondence, native shape hashes and a renderer path
  under the proven Animator Avatar. Resolve mesh pointers through complete locators;
  a streamed null-mesh renderer may prove its mesh through its complete ordered bone
  paths (and exact default-weight count when serialized). Several proven copies form
  one route only when their channels, hashes, weights and vertex sets match on every
  captured part and deltas lie within 1e-6 of one fixed representative (never
  chained). Ambiguous references or incompatible targets stay omitted.
- Single-frame shapes keep their full-weight scale and axis reflection; in-between
  shapes are never flattened. Read `legacyClampBlendShapeWeights` lazily from
  contained `globalgamemanagers`: clamp to 0..1 only when true, keep signed weights
  when false, refuse unknown policy; engines before Unity 2018.3 (by serialized
  version) always clamp. Record the policy in clips; it applies equally to runtime
  data and facial GLB.
- Each facial clip carries a contained, checksummed playable GLB with an embedded
  sparse runtime view, checked lazily, using the shared morph-before-skinning
  lifecycle.

## Controllers and sequences

### Controller index

- AnimatorControllers are indexed (`zzz-4`) and read with the Genshin controller
  graph; sequences follow the controller rules in
  [game-extract-gimi.md](game-extract-gimi.md) with `FrameCount` windows (60 Hz
  frames since step start). Sequences come only from the family's controllers
  (`<family>â€¦_Controllerâ€¦`, compared without the family's internal underscores and
  ending on a token boundary); names only pick candidates. Copies of one object are
  one controller; different objects sharing a name are skipped. Leaves bind by
  pointer to converted clips sharing one clip key; sequence names carry the
  controller suffix.

### Skin layers

- Skin layers: a controller's Base Layer (motion set 0) plays body clips, often a
  parent outfit family's, and one full-weight synced override layer on the base
  state machine (motion set above 0, with a skeleton mask) plays the outfit's own
  bones. A state's body and skin leaves, bound by pointer, are one converted clip:
  the body, then the skin clip at the body's normalized time writing only masked
  bones and the facial curves it animates. Additive, other-state-machine, ambiguous
  or part-weight layers pair nothing. A controller-paired body clip may leave half
  its transform tracks unresolved (the parent outfit's bones; another skeleton
  resolves almost none); an unpaired family clip keeps the 10% limit. A skin clip a
  controller overlays is never exported alone; remaining block copies (see Block copies)
  converting differently stay separate clips. A clip replaces its
  earlier skin-only clip by the skin clip's source. A clip keying no bone a captured
  mesh is skinned to (a companion's own bones; its controller's states cannot be
  paired with body clips) is skipped and reported, and an earlier extraction's clip
  of that source is dropped from the preserved library.

### Sibling outfits, copies and root motion

- Sibling outfits: one Avatar can draw several outfits (renderers named for another
  character, skinned to their own skeleton) whose clips key only that skeleton. A
  family clip gains a sibling's clip (`zzz_siblings`, metadata `companions`) only when
  the sibling's family is the base family of a renderer name skinned to captured bones
  the family's own renderers never use, the clip has the same suffix and exactly one
  clip object, lasts as long as the body clip, mostly drives bones the body clip leaves
  unkeyed, and drives a captured-skinned one. It writes only those bones; overlapping
  siblings are ambiguous and add nothing. Outfits share the Avatar origin, so a sibling
  whose character root never stands above the ground at least 0.2 m (along it) from the
  body character's root is an alternative form, not drawn with it, and adds nothing.
- Block copies: copies of one clip object (case-folded CAB + PathID) in several blocks
  are versions; only the copy in the uniquely most recently written block converts and an
  earlier extraction's clips of outdated copies are dropped. Unreadable or tied times keep
  every copy (separate clips, their states out of sequences).
- Root motion: keep a clip's complete Animator `MotionT`/`MotionQ` muscle set (an
  incomplete set stays an omitted channel) as the optional root-motion track.

## Props

### Models and name matching

- A prop is a skinned native model mesh of the verified family that no captured
  component came from, whose inverse binds prove placement against the verified
  Avatar, and whose positive weight lies only on bones no captured palette uses.
  Names only discover; hair shadows, outfit variants and meshes driven by captured
  bones never qualify; static effect meshes are ignored. Geometry goes to asset
  space through the rig root and placement, with UVs and triangle order following
  captured conventions. Different native copies under one name are skipped; copies of the
  same bones whose proven placements agree within the placement tolerance (bind poses can
  differ beyond float noise) are one prop when encoding one at the other's placement agrees.
- Name exception: candidates compete only when they route (by complete bone-path
  tuples) to the same verified-Avatar renderers; then, per renderer GameObject name,
  the best match stays (exact name over a legacy `..._Model_<name>` copy; ties all
  stay) and competitors matching none of their renderers best are skipped. A
  candidate no verified-Avatar renderer routes to is skipped without names.

### Material textures

- Textures come from materials of renderers proven to draw the prop (complete
  ordered bone paths plus an Animator Avatar among verified copies). A slot takes a
  role (diffuse, light_map, material_map) only when its top mip is byte-identical
  to a captured texture of that role on a proven body part (compare the captured
  DDS's top mip too), with no competing slot or role; routed materials must agree.
  Write the top mip unchanged as a single-mip DX10 DDS (`Props/<digest>.dds`, sRGB
  only for diffuse) under the prop's `textures`. Normal maps stay unproven, so props
  keep mesh normals. Multi-material meshes become one prop per section
  (`<mesh> <n>`, keeping only that section's vertices), each textured from its own material.
  Renderers of a prefab (Animator name and controller) are skipped, before the renderer
  limit, when fewer than half of the learned-slot textures its proven body renderers read
  are captured textures of the slot's role (another outfit's or form's re-skin); a few
  stray misses (other meshes sharing the bone paths) decide nothing. A renderer's Avatar
  pointer naming several versions of one Avatar object accepts the verified copy in the
  uniquely most recently written block. Distinct texture reads stay bounded (192 per
  extraction), enough for a character of many parts.
  Untextured props report `texture_error`.

### Visibility and prefab context

- Visibility windows (clips have no visibility curves): manifest `visible` maps clip
  id to ordered disjoint `[start, end]` seconds (at most 64 per clip). A frame shows
  the prop only when the clip moves the prop's own bones (skin bones and ancestors
  outside the captured body chain) beyond 1e-3 from rest (skipped for parts without
  own bones) and the posed bounding-box centre is at least 1 mm above the Avatar ground (a
  centre within 1 mm of it is parked there, so float noise cannot flicker the prop); runs
  widen by half a frame. No window hides the prop; a prop no clip shows is not
  exported. Shared-library clips hide windowed props.
- Prefab context: the renderer read returns each prefab's default visibility and
  its Animator's controller. A controller draws props when a renderer routed to an
  exported prop is drawn by default in a prefab using it. A clip played only by
  contexts drawing no props hides every prop; clips no known context plays keep
  their windows; older readers without this data change nothing.

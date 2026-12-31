# Geometry and texture loading

## Geometry

### Decoding, cache and UVs

- Decode conservatively by supported format; reject malformed, unknown or tiny
  buffers safely. New recognition must not erase previously supported geometry
  when it fails; unexplained geometry loss is a regression, so validate against
  representative compatibility cases.
- Static geometry may use bounded NumPy batches that keep exact packed bytes,
  source vertex IDs, triangle order and winding; prepared animations, sparse
  shapes, unsupported layouts and malformed data take the scalar path. Read
  through the shared ModSource/BufferStore and resolver; never weld by position or
  let array views outlive their load-owned bytes.
- UV detection tries Float16/Float32 pairs at offsets 0 and 4, except strides with
  a known layout (`_STRIDE_UV_LAYOUTS`): 48-byte shape-key Texcoord records keep
  the Float32 UV at offset 16 after a varying vec4 that would otherwise win.
  A known layout applies only when its pair is a credible UV; add layouts only
  with evidence from real buffers.
- Game-profile layouts take precedence for their declared strides. ZZMI
  36-byte Texcoord records can carry Float16 UVs at byte 16, after data that
  generic detection can mistake for UVs. Preserve profile layouts on rebinds.
  For packed half2 channels, prefer credible TEXCOORD0 over wider auxiliary UVs.
  Preserve that preference through draw rebinds, animation frames, cached streams
  and texture-save coverage.

### Normals and draw merging

- Initialize OpenBLAS with one worker before lazy NumPy imports (decoders use no
  BLAS; idle worker stacks inflate memory commitment).
- Keep authored normals; reconstruct only as fallback and never weld for
  smoothing. Normalize winding independently of normal direction. Every consumer
  uses `decode_normals`; all but tiny inputs use bounded batches with scalar-equivalent
  Float64 math, canonical Float32 bytes and unchanged whole-stream validity checks.
  Missing animation elements read as zero. Shared strided views validate layout
  only; attribute validation stays in each decoder.
- Deduplicate normalized effective buffer/material state. Classify each new draw
  field explicitly as render identity, visibility or provenance, never
  reflectively. Keep numeric VB slots and the untouched-vs-explicit-null
  distinction; VB changes need no IB change.
  Pair a depth-target draw (o0 null, od bound) only with a unique sibling
  color pass covering its visibility and matching its indexed position stream
  and skinning. Keep color bindings and both ordered sources with their own
  conditions. Preserve unmatched, ambiguous and animated draws.
  Keep mutually exclusive skinning variants of one render identity separate.
  Overlapping conflicting sources stay ambiguous. Reuse packed geometry across
  variants and apply the same split during semantic refresh.
  Texture fields compare as the viewer resolves them: the last unconditional rule
  replaces the default and every earlier rule (a lone unconditional diffuse
  variant is unpublished, so its default decides); authored rules stay unchanged.
- One `DrawCall` representation (with its external mapping contract).
  `build_mesh_result` always owns a binary blob and transport uses offset/length
  references only. Direct `load_mod` publishes geometry; callers passing a blob
  own publication.

### Mesh sources and shapes

- Every generated mesh (direct Assets and Asset Fill included) carries a canonical
  `MeshIdentity` keeping root, type and part provenance. Legacy mesh keys are read
  only at the metadata compatibility boundary and only when ownership is
  unambiguous.
- Geometry comes only from authored `drawindexed`. Literal and immutable-variable
  ranges resolve directly; `drawindexed = auto` uses the full replacement IB of the
  geometry-hash family. An IB binding alone creates no draw.
- Apply shapes only with complete recognized layouts; other slider-like variables
  stay controls and shape targets never leak between position buffers.
- A WWMI sparse key whose value variable has no slider and is written only by
  literal TextureOverride assignments is a derived shape: its writes become
  ordered state rules (runtime-only guards are draw evidence; their else branches
  and mixed guards are skipped) and never a menu, Present or animation control.
  Without `cs-t6` the sparse base is the INI's single file-backed `vb0`. Draws omit
  sparse targets that move none of their vertices.

### Conditional buffers and bridge routes

- Retain fileless resource layouts during extraction. A copied Position uses
  its declared vertex stride over the compute input's scalar view.

- Select conditional component buffers only when the draw guard proves the
  binding. Resolve supported IB branches at the authored draw, keeping an
  untouched fallback, direct/null bindings and baked animation. Runtime guards are
  matching evidence, not visibility controls. IB branches carry matching direct VB
  snapshots; an unproven IB stays unresolved. A Blend the guard cannot prove
  follows the guards that bound the draw's rendered Position, then IB, never the
  binder's last-listed alternative.
- Bridge mesh routes (`load_mod`, `import_mod`, `get_mesh_semantics`,
  `get_semantic_state`) send each texture-variant condition once in
  `condition_table` and each ordered Asset slot evidence list once in
  `slot_evidence_table`. The UI expands both at the bridge boundary and treats
  shared entries as read-only. Loader callers keep expanded payloads.

## Texture identity and roles

- Resource identity is mod-relative, never basename-only. Texture keys are
  `role::mod-relative-path` for `diffuse`, `normal_map`, `normal_data`,
  `light_map`, `material_map`, `emission_map`. Diffuse is sRGB, other roles are
  data. Legacy path-only keys normalize with the caller's known role.
- Candidate discovery offers choices without inferring semantic bindings; texture
  processing is independent of game/material interpretation. Mod loading and
  semantic refresh never decode pixels to infer roles; use explicit mod semantics
  or labelled Asset metadata and leave unknown roles unresolved. Pixel fallback
  belongs only to Asset extraction.
- Original Asset defaults apply where no mod binding applies. An active mod
  diffuse suppresses original Asset maps but keeps mod-authored maps. Authored
  nulls clear the mod assignment, letting labelled Asset defaults through the
  role-rule path, identically for semantic resources and native slots.
  A mod texture whose file is not in the mod counts as an authored null for an exact
  Asset binding (the game falls back to the original), so the Asset's original applies.

## Candidate pools

### Inventory and hash evidence

- One lightweight inventory of all DDS/PNG/JPG/JPEG images through `ModSource`
  (undeclared files, subfolders, compressed mods). Asset images come only from
  exact matched Asset directories, never the whole library.
- Hash evidence, component-local `ps-tN` resources and filenames form one
  canonical source-identity pool per component. Resolve each INI's references and
  replacement index independently before aggregating. Generic filenames use the
  original component name and prefer a unique most-specific match.
- WWMI: `Components-N t=...` and WWMI Tools `c=N f=... t=... d=...` names
  (DDS/PNG/JPEG, multi-ordinal) are the only membership evidence; hash substrings and explicit references cannot add another
  component's candidates, and ordinals/hash evidence belong to each exact draw's
  metadata object (siblings never share). Asset Export may assign an owned image
  to a role in that component/range's metadata; only those authored records bypass
  filename membership. Native TextureUsage slots stay candidate evidence; a
  labelled diffuse hash may establish its component's slot for unambiguous
  bindings. Determine slot provenance after draw-guard filtering. Preserve
  explicit assignments across replay, clipping slot rules to uncovered states.
  Replay numeric writes before role promotion, preserving manual
  candidates even when no runtime branch is proven.

### Map associations and filters

- A texture-map (non-diffuse) hash that several of the mod's exact Asset components
  carry (native hashes can collapse across components) cannot attribute a hash
  replacement alone: it then applies only to the component its file name proves
  (existing filename association); a file naming no component keeps plain hash
  behavior. Diffuse hashes keep plain hash behavior.
- Component filenames only build candidate pools. Automatic assignment (authored
  `ps-tN`/semantic bindings, slot-proven diffuse) never checks them: a binding
  authored in the draw's own override applies even to a file named for another
  component, and that file also joins the pool. Asset-side default selection from
  the group-shared pool still filters by the draw's ordinal.
- WWMI `ps-t[Filter]` bindings resolve only on an exact component binding, by
  replaying the XXMI runtime (`core.textures.dhash`): dHash of each primary-pass
  Metadata row's DDS (smallest embedded mip with both sides at least 256,
  otherwise mip 0, SRV sRGB decoded), `match_format`
  equal to the file format, Hamming <= `floor((1-confidence)*64)`, best distance
  wins and ties bind every tied slot. The winner becomes ordinary slot evidence
  carrying that row's hash; no qualifying row leaves the binding unresolved.
  Share selector results (including misses) only within one exact component
  per load. Replay every write in order with its own conditions and resource.
  Captured Assets keep only mip 0, so hashes are close, not exact; never widen
  the runtime limit to accept a near miss. Approximate the preferred mip by box reduction.

- Custom resource references and shader slots hold separate state. Resolve an
  alias when bound, retaining guarded alternatives and the slot's value after
  the alias is cleared or reassigned. Explicit slot writes replace or clear it.
  Indirect role evidence comes from the resolved file-backed resource.

### Asset candidates and picker

- For every Asset format, a primary-pass row (`TextureSlotNN`) carrying the
  Diffuse role proves the slot when the exact draw's metadata gives one unique
  diffuse slot. Variant and extra rows never prove a slot. TextureUsage mixes
  every pass and never proves roles. For GPU guards, intersect its shader
  pairs across matching primary slot/hash rows of that exact component.
  If no primary shader matches an INI filter and the diffuse is untouched,
  follow its unique labelled hash across separately replayed, shader-matched
  passes only when they agree on the replacement. An unchanged numeric write
  cannot establish a role. Read DDS headers only when a format guard needs them.
- Compare numeric and symbolic DXGI guards by format ID. For one numeric layout
  guarding all slot writes, tolerate missing formats on uniquely captured slots
  only when at least one format matches and none conflict. Interleave resolved
  filters and numeric slots in execution order. Shader-only controls may show
  matching assignments without inferring a material role.
- Filename associations give choices, never roles. Selection (semantic, slot,
  conditional) runs once per draw in authored order, keeping no-mod-diffuse Asset
  eligibility and game-specific normal transport. Asset defaults pick unique files
  from the same pool by metadata-proven roles and ranges, cached per pool.
- Viewer-generated packages use their explicit metadata-relative files and
  geometry hash; invalid explicit references never fall back to filename guesses.
- The picker consumes the pool; saved/manual choices belong to metadata
  hydration. Published pools omit rejected sources and unavailable auxiliary maps
  without decoding; detached analysis keeps identities when no publisher exists.
  Native manual picks validate before changing pools or selections.

## Texture publication and DDS

- Bounded CPU texture previews filter RGB and alpha independently. Packed
  masks can be zero over visible paint. Keep original DDS levels for WebGPU.
- Never eagerly decode/render in pools or backend loading. Publish supported files
  as lazy URLs serving original bytes; never encode PNG copies or embed converted
  data. Detached analysis needs a publisher for image URLs.
- Native DDS uses validated eligibility: BC formats, DX10 RGBA8/BGRA8/BGRX8 UNORM
  and sRGB, legacy 32-bit RGBA/BGRA/RGBX/BGRX; X channels are opaque alpha.
  Model and menu DDS must be structurally valid and at most 8192 per side;
  compressed base dimensions must be multiples of four (smaller mips may be
  partial blocks). No file-byte cap.
- All DDS use one vertical UV transform with upload `flipY` off (r185's
  uncompressed upload flip mishandles mips); keep it stable across lazy load and
  reload. Model samplers repeat authored UV tiles; UV inspection repeats the image
  without changing coordinates.
- Menu DDS previews load only when visible and render through the shared WebGPU
  renderer into canvases; dispose temporary GPU resources and ignore stale work on
  rebuild. Share at most eight completed previews and 16 MiB of RGBA by URL,
  resolution and aspect policy; invalidate changed sources, clear on model
  replacement, and compare replacement identity so same-URL republications never
  show stale images. Preserve WebGPU readback row alignment.
- Borrow ready model textures without disposing them. Release parsed DDS levels
  once Three.js reports upload; a later upload refetches (never reuses released
  levels) and must not override a newer reload. Evict disposed DDS textures.
- 3DMigoto text dump readers take a single-match fast path only for canonical
  rows (`vb0[i]+off NAME: a, b, c`, unsigned `i j k`); every other spelling falls
  back to the tolerant reader, and both must yield identical results and errors.

### Optional authored attributes

Decode secondary UVs only for active surface settings and publish used
channels on the shared blob. Canonical UVs already invert V. Gradient
coordinates have no texture matrix. The optional vertex gradient accepts
only explicit COLOR0 R8G8B8A8_UNORM, stride-checked and remapped by the
same first-use list as positions. Transport four bytes per used vertex and
bind a normalized custom attribute without enabling Three vertex colors.
Missing data drops only the dependent preview.

# Parsing, execution order and identity

## Variables, provenance and guards

- Partition buffer writes into disjoint guarded paths before batching. Keep
  derived draw flags out of key tuples. Replay ordered writes from current
  controls, including conditional command columns left unchanged by a press.

- `canonical_var_names()` governs case-insensitive spelling in toggles, defaults,
  menu state and DNF; partial normalization can make gates fail open.
- Preserve `SrcLine` provenance through `line_source()` and every merged draw's
  full `sources` list; edits fan out to all authored sources. Draw labels are
  unique across active INIs and distinct from UI display names.
- Recognize `elif` and `else if`. Draw DNF keeps contradictions and treats empty
  DNF as true; only state-rule DNF may drop contradictory groups. Branch frames
  extend the earlier branches' negation (`next_branch`) and must stay exactly
  equal to re-negating them; never re-negate per `elif`. Later branches negate
  each guard's `parse_branch_dnf` proven DNF (untraceable atoms false), never its
  draw DNF: negating `@ps-t3` as true yields empty DNF that drops nested toggles.
- Guards on untracked variables do not hide draws, except where the root's own
  execution already assigned finite values (`core.ini.path_values`): branches no
  combination of them reaches execute nothing, guards narrow values inside their
  branch, and branches join. Each root starts unknown; unscanned or recursive calls
  forget values, callee locals never leak, and viewer controls stay symbolic.

## Draw discovery and resource copies

- Without TextureOverrides, skip draw scanning but keep control analysis.
  Select pre/post phases before bindings or draws. Plain CommandList calls
  follow the caller's phase. Explicit phase and CustomShader calls run both.
  Keep authored draw/call ordinals. Resolve full trimmed `run` targets including
  internal spaces and Unicode. Never fall back to a first-token section.
  Local command-list references redirect subsequent calls within their branch,
  including nested calls. Respect resets, call order and recursion.
- Follow explicit `Resource = copy ...` and compute UAV copy/ref chains for
  geometry and animation sources, keeping ordered alternatives and stopping
  cycles; never infer a source through an unsupported shader operation.
  A skinning dispatch may also fill a scratch `cs-u0 = copy X` copied back by
  `Y = copy cs-u0`; guarded `cs-t1` inputs stay ordered alternatives.
  With the `compute_copy_skin` handler, a draw rendering such a `Y` without its own
  Blend is skinned by the dispatch's one file-backed 32-byte `cs-t2` Blend; several
  distinct Blends writing `Y` prove nothing.
- Resolve `ref vb0` only for a unique saving IB component Position and
  explicit draw binding, never group defaults. Reject conflicting saves.
  Without vb2, prefer its proven Blend over the drawing component's weights.
  Adjacent unique vb0/vb3 refs keep that Position and Blend when a draw
  binds the pair in reverse. Never infer Position from vb3 alone.

## Shape keys and compute writes

- At the external WWMIv1 ShapeKeyApplier dispatch, the bound cs-t6 supplies
  rest positions for the referenced cs-u6 output. The shader unbinds cs-u6.
  Follow subsequent copies in execution order, require one proven base and
  resolve that chain before considering the global position fallback.
- A compute-written `RWByteAddressBuffer` pool bound as `vb0` gets geometry only from
  the `compute_pool_skin` proof (`core.ini.pool_skin`): the exact reference skinning
  kernel with file-backed `cs-t1` Position and `cs-t2` Blend, one unconditional `cs-u0`
  output, a dispatched shader and no other writer. The pool then stands for its Position
  file at rest; the runtime palette is never evaluated. Its merged `(native Blend hash,
  first bone, count)` layout is proven only when the import, gather, palette and clear
  stages are also exact reference kernels with sole writers and a static component table,
  and each hash's Blend pass (`DRAW_TYPE == 1`) alone writes the import input and table
  index; otherwise the draw keeps its geometry without a merged palette.

## Index buffer resolution

- A draw section that no name, hash or global pairing resolves takes a stream set only
  from data (`core.ini.stream_sets`): non-drawing overrides' file-backed Position and
  Texcoord (`vb1`; a non-Blend `vb2` only without one) grouped by exact vertex count,
  one file per role, and the section's highest index must be that count minus one.
  Merely fitting proves nothing; the Position's co-bound Blend feeds skinning.
- The latest `ib` binding in the draw's own or an enclosing branch (same phase) is the
  draw's IB even when guards on internal variables defeat DNF proof. A declared IB
  without a file (runtime-built or saved native `ib`) leaves its draw unresolved; the
  group's file never stands in.
  Reuse buffer selections only within an unchanged section history and matching
  binding guards. Keep each draw's visibility, source and texture replay boundary.
- A draw whose path requires `ib == M` (top-level `&&` conjuncts only, tested before
  the path rebinds `ib`) is the component of the one TextureOverride declaring
  `filter_index = M` with one hash; `FIRST_INDEX`/`INDEX_COUNT ==` guards give its
  range. This refines only the per-draw identity; the section's own hash keeps
  feeding stream, palette and merged-layout proofs. Ambiguity keeps the section hash.

## External runs and root scope

- An external `run` (defined in no parsed INI) draws only through `core.ini.helper_draws`:
  exactly three explicitly qualified `$\ns\name` variables of one namespace, written in
  authored order since the previous such call and each holding one known whole value,
  are `(count, start, base)` and must be a triangle-list range. The call consumes them
  and its line (never a `drawindexed`) is the draw's source. Three writes that fail the
  proof keep the section unresolved; other shapes draw nothing. Never match by name.
- A draw issued through a `[CustomShader...]` carries that section's blend state
  (`core.ini.blend_state`, XXMI semantics): only `ADD BLEND_FACTOR INV_BLEND_FACTOR` (or
  its mirror) with equal RGB factors, unset factors 0, no merge/per-target/partial mask
  keys is a constant opacity (`DrawCall.mod_opacity`); a section without blend keys
  inherits its caller's; anything else stays opaque, never guessed.
- A direct root INI anchors bounded depth/count discovery; never merge unrelated
  library/category folders. Resolve resources relative to the declaring INI but
  publish identities relative to the selected mod root.

## Menus and control data flow

- Menu recognition needs nested self-assignment structure and outer guards;
  never guess structure. Increment/modulo cycles expose all `0..N-1` positions.
  Unsupported `&&` forms may weaken a guard rather than hide geometry.
- A `[Key...]` without `type = cycle` (absent/`activate` type only) is a read-only
  toggle when its inline or bounded-helper commands resolve to finite, side-effect-free,
  equal-length cycles via the shared menu action resolver, never by section name.
  Single-branch guards on only namespaced globals are opened; hold/toggle types stay out.
  A literal if/elif/else chain assigning the same variables in every branch is one
  aligned tuple cycle (single loop required). Unconditional constant assignments to
  variables no TextureOverride/ShaderOverride-reachable section reads (UI highlight
  state such as a last-clicked slot or time) are ignored; conditional writes never are.
- A slot branch may split click action and artwork across flag blocks; blocks that
  only bind shader slots never change controls and are skipped. Artwork nested in
  the branch is that slot's own: use it only if unique, else leave it unresolved.
- Slot and mouse menus share action resolution and artwork matching. Local helper
  calls are bounded and need proven finite cycles; latched buttons need matching
  press/release hit regions; keep paired button actions. Hit testing and drawing
  may be separate passes.
- Control data flow is per INI and bounded: join unknown branches, keep caller
  inputs through local helpers, reject unknown writes, recursion and conflicting
  wrap ranges. Match artwork by selector identity and image binding, never file
  order. A failed call tree discards its own artwork evidence and budget only.
- Lazy diagnostics explain unresolved menu cycles and clamped compute controls
  without inventing shader deformations. Same-count Position/Texcoord files are
  guarded variants only when each is bound solely under a variable guard and no
  two guards can hold together; the draws then repeat per file under that guard
  (any variable name). Otherwise the section is dropped and reported as
  `ambiguous_vertex_streams` (`draw_diagnostics`); never guess a pairing.

## Simulated toggle discovery

### Helpers and inherited bindings

- Slot/mouse helpers use preview globals and variant guards. Simulate unresolved
  clicks as bounded, self-contained loops with complete tuples including resets.
  Derived XY regions need a held-button edge and draw cycles or distinct choices.
- Explicit namespace peers may share control execution with one geometry owner.
  Reject collisions. Keep shared controls read-only and resources per INI.

- Inherited conditional vertex streams use ordered per-slot histories and the
  same guard partition as direct writes. Split shared draws only on visible,
  simulated cycle variables. When IB stems differ, corroborate the override
  family with both selected Position and Texcoord resources. Direct writes
  (including null) win. Reuse discovery outcomes within one INI.

### XXMI simulation

- `toggle_discovery: xxmi_simulation` (`core.ini.simulation`) presses each key in
  a simulated XXMI frame: firing draws (pre, post), `[Present]` pre, the key, then
  `[Present]` post. Draws fire only for TextureOverrides sharing a hash with the
  mod's own geometry. The first condition in each override can supply a
  namespaced variant value when the recognized guards agree.
  Missing namespaced globals read in preview conditions default to enabled;
  retain resolved values and keep unknown runtime operands unknown.
  Probe declared dHashes per slot for HammingDistance. Keep conflicting cycles
  unresolved and copied preview values separate from editable tuples.
  An external WWMIv1 RegisterMod call publishes its result at execution time.
  Preview a compatible host for missing versions; respect supplied inputs and
  local definitions. Preview CB filter indices from unique metadata-only hash
  markers. Execute gates and resets in order. Publish settled CB-dependent draw
  values only when keys and draws cannot write them. Seed preview defaults with
  those values and omit their Present writes from replay. Compare float32 literals.
  A helper countdown with a verified complete 0..N cycle preserves its finite
  domain for ordered comparisons. Other unproven writers invalidate it.
  Keep editable key tuples separate from visibility rules. A draw helper
  resetting and conditionally writing a flag can depend on multiple controls;
  replay its complete literal rules, even for combinations dormant at rest.
  XXMI parse rules decide which commands exist (dropped unterminated `if`, ignored
  stray `endif`, undeclared reads fail to parse, `sscanf` values, last list entry
  repeats). Draw variables are conditions enclosing a draw/geometry/texture
  command in firing draws.

### Cycle proof and performance

- A toggle is a proven loop of at least two draw-variable tuples; single-preset
  keys only set fixed values and are dropped; anything undecided (UNKNOWN draw
  value, hold/toggle type, budget, other INI's state) keeps the static entry; a
  loop equal to the static entry keeps that (editable) entry. Retain constant
  reset columns in aligned cycles. Reserved PRESENT bypasses simulation and
  remains available to its own editor.
- Speedups must stay exact: section memo on read/write values, slicing to the
  closure of draw variables and key inputs, frame counters made UNKNOWN, branch
  joins over the write set, and pruning by dependency reach. Tests disable them
  and compare outcomes. No disk reads: sections and sibling globals come from
  the analysis snapshot.

## Texture bindings and slots

### Hash probes and draw bindings

- Unique hash-only variable probes run synchronously at pre checks against the
  current binding. Defer pruning probe branches until slot replay.
  Ambiguous hashes never select a probe.

- Texture bindings are per-draw execution-order state: keep the latest applicable
  assignment, conditional alternatives and no-map fallbacks for every role. Never
  collapse to component textures.
- Texture checks stay separate from resource hashes and slot writes. Supported
  pixel-slot checks and the external SkinTexture adapter gate hash replacement in
  that INI's explicit draw scopes; unknown external execution and implicit-only
  INIs keep compatibility; unused helpers never create a checking scope. An unknown
  native slot may match Asset hashes; an explicitly assigned resource without a
  verified hash cannot activate unrelated replacements.

### Named slots and snapshots

- A named slot `ps-t[FilterName]` binds by a declared `[Filter...]` section, not a slot
  number. Only a declared section ending in a role marker (`Diffuse`,
  `NormalMap`, `LightMap`, `MaterialMap`) assigns that role, at legacy-slot
  precedence; it never creates numeric slot evidence. Undeclared or marker-less
  names stay unresolved. Every declared Filter binding also keeps its selector
  (`match_format`, `match_dhash`, `match_confidence`) as slot `-1` evidence for
  Asset dHash replay; a later write through the same Filter replaces the earlier
  and `run = RestoreInitialTextures` drops all of them for later draws.
- XXMI `run = SnapshotInitialTextures`/`RestoreInitialTextures` are built-ins that
  only save/restore `ps-t` bindings: pixel-only for skeleton/palette proofs, and
  they never forget tracked variables. Other unknown calls keep their old meaning.

### Effect slots and ordered writes

- `ps-t69` is the effects-mask slot (`core.ini.effects_mask`). A file-backed bind
  becomes `opacity_map` only if an unparsed CommandList/CustomShader call follows
  the latest write on every path to the draw. Accept own/enclosing branches or
  traceable DNF guards covering the draw across sibling arms. Later writes void
  only their paths, including nulls. Untraceable guards prove nothing; otherwise
  stay solid. A shared `drawindexed = auto` uses end state. Slot number alone
  proves nothing.
- Ordered, conditional slot writes are kept separately from material roles. Only
  semantic or unambiguous component hash evidence promotes them to role rules; an
  ambiguous numeric slot stays a manual choice. For exact Asset draws, replay
  guarded writes at draws. Join all live write offsets, including saved slots,
  outside numeric limits. Resolve filters per INI and fold known guards before
  deriving toggle DNFs. Assume the first reachable arm of any unresolved guard
  is true; traceable controls stay symbolic. Preserve prior bindings for missing
  unless_null writes and snapshot restores. Resume only for identical inputs,
  slots and unchanged write prefixes. Slot equality
  ignores replay offsets. Outside replay the exception is the
  metadata-proven diffuse slot with several unconditional files (untracked runtime
  routes): keep the route naming the labelled hash, else the first, never the Asset
  fallback. Exported slot declarations need
  matching component geometry, an independently labelled Asset hash/role and the
  bound mod-relative filename; once established for a draw the role applies to
  its conditional writes, including null. Keep declarations per INI and never
  infer roles from slot numbers.

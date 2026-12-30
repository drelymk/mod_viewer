# Model rig, posing and Physics

See [Weight, palettes and rigs](weight-rig.md).

## Joint assembly

- Publish the optional feature only after initialization succeeds. Concurrent
  callers share an attempt and may retry after failure. Queued humanoid writes,
  errors and refresh completions belong to the originating model generation.

- Model Rig assembly is a viewer-owned graph over source rigs. Keep
  `SourceBoneRef {sourceKey,boneId}` and `${sourceKey}#bone=${boneId}`. Equal
  numeric IDs group directly only when every source declares validated model-wide
  IDs in one domain (R16 Blend, active VertexVG remap or one verified shared WWMI
  layout); different layouts never share numeric identity, and R16 IDs never get
  offsets added again. Otherwise joints and hierarchy stay source-local, each
  source binding independently to the same humanoid controls.
- Each source joint picks its nearest eligible control before local inheritance;
  partial sources never fill unrelated controls to reserve anchors. Explicit
  mappings claim their exact joint (the control stays eligible elsewhere in that
  source). Never infer bone equivalence or cross-source
  attachments from vertex proximity; missing references never prove equivalence.
  Build deterministic spanning forests and never rewrite authored indices/weights.
- `ModelJoint` signatures sort canonical source-bone keys; deterministic `joint_id`s
  bind Main Rig mappings. Assemble lazily, in memory only (no model-rig cache);
  builder provenance versions saved mappings. Keep one source-to-joint Map plus
  diagnostic counts, no per-mesh correspondence. Collection and assembly share one
  cancellation checkpoint; only the public build boundary turns stale work into
  `null`. Root editing keeps synchronous orientation.

## Presets and pose rotation

- Rig presets: `rig.version = 1` in `.mod_viewer.json` with stable IDs, bounded
  names, explicit root signatures and normalized non-identity local quaternions.
  Keep unrelated metadata and IDs on rename; resolve by exact signature and skip
  malformed/ambiguous entries without failing load. Never auto-apply; applying is
  one restore/cache/deformation/bounds/notification transaction.
- `ModelSkinningRig.poseRotationByJointId` is authoritative; source pose maps are
  aliases. Compose manual transforms with source-scoped Physics offsets in one
  authored-baseline pass for positions and normals. Never skin deformed geometry,
  renormalize weights, move unselected influence, add depth-derived mobility or let
  Physics replace manual pose. Solver vectors stay in model space, conjugated only
  by accumulated parent Physics delta. Nonempty Weight selection enables Physics,
  empty disables it; state changes wake rather than restart. Reset Physics affects
  only motion, Reset Pose/Joint only manual state; presets never store Physics.

## Humanoid controls

- `HumanoidControlRig` is the primary automatic skeleton: 16 controls from verified
  Asset semantics, else fitted from immutable A-pose geometry/orientation,
  independent of `ModelJoint` topology. Authored controls reserve exact joints
  before inheritance; saved edits win. Edit Rig starts at rest; overrides and
  presets stay separate. Binding uses ordered direct ownership, nearest normalized
  anchors and boundary-aware inheritance with
  `inverse(restDriverWorld) * restJointWorld`; convert posed targets to rest deltas
  before source aliasing. IK depends on accepted controls, uses virtual two-bone
  controls with immutable rest lengths and a transported rest bend pole (full
  extension keeps the bend plane); authored limb drivers keep rest roll across
  axis singularities; IK composes before manual pose/Physics. Metadata save/reset
  refreshes mappings and pose without reconciliation. Drop joint IDs from older
  builders but keep semantic positions; mappings with malformed IDs or
  missing/unknown provenance stay unbound.

## Snapshots and shape changes

- Rig snapshots expose only panel/overlay view models. Joint selection is
  independent of pose, Weight selection, Physics and overlay; Reset Joint/Pose keeps
  selection and presets. O(1) overlay objects; reuse the in-memory rig until
  invalidated. Step each source rig at fixed 1/120 s with bounded catch-up; deform
  visible selected-weight vertices and baseline normals, defer exact bounds until
  settled, keep conservative culling and update character shadows every frame.
- Shape changes rebaseline positions/normals and lazily rebuild affected rigs and
  evidence; material, texture, visibility, pose and animation-frame changes never
  redefine rigs. Release participants before disposing member geometry.

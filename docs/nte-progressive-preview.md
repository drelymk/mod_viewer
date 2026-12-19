# Direct NTE package preview

## Decision and scope

The shipped NTE profile uses `direct_overlay` for package previews. Both implementations of `load_package_mod.model_build` remain registered and independently testable.

| Profile selection | Result | Purpose |
| --- | --- | --- |
| `extraction_overlay` | `BuiltView` with a private Asset root and index record | Optional conversion for a future explicit extraction action |
| `direct_overlay` | `DirectView` with packed geometry and session-owned updates | Default interactive preview without generating an Asset |

### Profile switch

The following selection lives in `src/core/games/profiles/nte.json`.

```json
{
  "load_package_mod": {
    "package_index": "unreal_iostore",
    "asset_link": "extraction_source",
    "model_build": "direct_overlay"
  }
}
```

Set `"model_build": "extraction_overlay"` to restore the conversion path. Neither choice changes discovery, Asset linking, the persisted game ID, or the default `none` for other profiles. No UI preference, browser-supplied module ID or automatic fallback selects a builder.

### Direct preview contract

Open a read-only NTE package mod through the mounted game provider and send decoded sections to the viewport. Build texture bindings and skinning from the same provider and mesh data. Show the model once, let the user orbit, zoom and hide parts, then enrich those meshes in place. Keep the synchronous bridge API for existing callers by waiting on the same direct job.

**The direct module never generates a preview Asset.** Cold opens, cache hits, background work and error recovery must never call `build_asset`, build a preview Asset index, construct a dummy Asset record, invoke the component-file loader or run capture and candidate matching. Generate no WWMI streams, component files, metadata, opacity sidecars, DDS files, rig files, animation manifests or morph sidecars. Do not silently retry through the conversion module. Keep explicit persistent Asset extraction and other games unchanged.

The final adapter also skips UEFormat serialization. Private, bounded helper responses and binary transport buffers are allowed. The native provider still needs the base game for imports, inherited materials and unchanged packages. Geometry, textures, weights and manual posing must work with no registered Asset Folder. Existing original animation libraries remain optional read-only inputs for compatible clips. Reading native game clips directly would be a separate project.

## Evidence and open questions

- The current helper already mounts the validated IoStore overlay. The delay includes mounting and resolving packages, which this change retains. Measure that time separately.
- A comparison on one representative mod used the existing UEFormat decoder as the native data source. After winding correction and first-use remapping, all 17 sections matched the current viewport positions, UVs and indices byte for byte. All 17 sorted positive-weight bone palettes matched. Wrapping the 12 stored mips in memory reproduced the complete set of DDS bytes.
- The sample had 319 bones and 170 morph targets. Matching palettes does not prove animated deformation, facial expressions, physics, normals or multi-mesh compatibility. Verify those separately. The proposed new helper operation has yet to be built and measured.
- Visibility checks requested 10 of the 12 mips before geometry was ready. Prioritize eliminating the blocking rig build and the conversion round trip. Do not promise a texture-free first frame or count native archive mounting as saved time.

## 1. Route package opens and define ownership

- Add `direct_overlay` to the allowed `model_build` IDs in `src/core/games/modules.py`. Register its implementation in a new `src/app/mods/package_modules/direct_overlay.py` and import it in `_import_module_files` for frozen builds. Keep the existing slot order and the `build(plan, character, *, cancel, progress)` signature.
- Extend the slot result contract in `package_modules/models.py` and the package docstring to `BuiltView | DirectView`. Resolve the configured module once through `package_modules.resolve(profile.id, "model_build")`. In the bridge dispatch by result type. Preserve `AssetPreview.load_built_asset` for `BuiltView` and use a separate direct publisher for `DirectView`. Share the read-only package metadata envelope, character list and warning handling. Avoid game-ID checks in shared code.
- Preserve `ExtractionOverlayBuild`, its private staging, Asset writer, rig reuse, folder cache and presentation path. Share only common validated inputs, signatures and provider setup where useful. Keep the conversion routine callable independently of the preview selection so a future extraction command can reuse it with an authorized destination and explicit installation step. Opening a package never installs an Asset. Persistent extraction and its UI are outside this change.
- Keep `PackageModPreview` authorization, detection, disabled-container rules, character selection and profile dispatch. Add the direct preview capability alongside the existing NTE backend build method. Preserve optional original linking in `extraction_source` and the existing character filter when a list is available. Without an index, verify candidates under both player roots against mounted top-level skeletal meshes before selecting a character. Exclude shared folders, reject ambiguous roots and prefer proven mesh replacements. Cover texture-only replacements that draw the underlying game mesh.
- Cover initial open, character changes and same-folder reloads. Introduce an opt-in progressive bridge call for the UI. Bind one opaque session ID to the preview generation, selected character and validated inputs. One cancellable worker owns the mounted helper and serializes its commands. Keep cancellation, publication and cleanup separate from long-running work.
- Return the initial read-only `game_package` payload once all drawable sections are known. Expose a session-and-revision-only status call returning cumulative texture bindings, rig readiness, clip availability, warnings and terminal status. Poll with at most one pending request. Fetch no filesystem paths from the browser. A synchronous consumer waits for terminal status and receives the same final data.
- Define a package-specific immutable representation. Each part carries the full virtual mesh package, object and level of detail, native section ordinal and index range, material reference, packed viewport attributes and the final vertex-to-native index map. Store skeletons, influence data, texture references and morph deltas by exact source identity. Never substitute a basename, component display name or short hash for that identity.

## 2. Read native data without an interchange export

- Add a narrow NTE-only mesh preview operation in `native/game-extract/Program.cs` and `game_extract/nte_runtime.py`. Reuse the pinned provider, key via stdin, validated overlay order and import-ID precedence. Require one top-level skeletal mesh and verify the resolved virtual package. Reject ambiguous exports. Keep the existing export operations for explicit extraction.
- Use the pinned conversion library at the point before `SkinnedAssetExporter` serializes UEFormat. Populate morph vertices and use the disposable `SkeletalMeshDto` with the same quality and Nanite settings. Select the same highest-detail level of detail, resolve the matching source level of detail for morphs, normalize normals, preserve rotation and scale, and apply parent scales to bone translations exactly once. Confirm whether each stream is already transformed before applying any conversion. The DTO resolves section-local influence IDs to skeleton indices. Never apply that map twice.
- Send a versioned descriptor plus bounded binary spans for positions, normals, UVs, triangle indices, sections, global influences, reference bones and sparse morph deltas. Include the resolved skeleton reference and material slot linkage or obtain them from the existing bounded metadata operation. Use a helper-owned output in private work storage and the existing atomic response mechanism. No base64 or arbitrary output paths. Copy or take ownership of validated bytes before work cleanup.
- Validate counts, offsets, strides, ranges, total lengths, finite values, parent order, section coverage, influence limits, bone IDs and morph indices on receipt. Retain the current per-file, cumulative and response budgets, cancellation during polling and close-before-cleanup. Update the helper version in both the build script and runtime, rebuild the pinned bundle and verify its manifest. Keep the discovery index version only if discovery semantics are unchanged.
- For development, feed the same internal interface from `native.read_mesh` in comparison tests. This isolates adapter errors from helper conversion errors. The production direct path must not depend on this test reader.

## 3. Display geometry once

- Extract shared material and section decisions from `nte_assets._sections` without invoking its writer. Reuse the material parent traversal, base-tier mip cache and opacity rules. Reject empty slots and proven fully clipped masked sections. Preserve translucent sections, per-section opacity and existing unreadable-texture warnings. Fail clearly when no drawable section survives.
- Transform triangles with the profile winding rule **before** first-use vertex compaction. Preserve duplicates, seams, native indices, section boundaries and triangle order. Pack float positions, canonical UVs, compatible normals and indices straight into `GeometryBlob`. Reproduce the current normal normalization and fallback behavior. Test any intentional precision change separately. Do not generate stride-68 data, even in memory.
- Build package mesh entries with the common renderer fields, stable source and draw identities, game material profile, blend and depth settings, texture placeholders and disabled skinning flags. Factor reusable field packing from `assets/loader/models.py` without introducing a synthetic Asset root or Asset binding. Keep package warnings and character choices. Publish once through `server.publish_payload_geometry` using offset/length references.
- In `web/js/app/model-flow.js`, call `displayMeshPayload` once. Warm shaders and release the overlay on the first usable model frame. Start detached updates against the installed source object and session. Keep the camera, selections, visibility and user overrides intact. Use neutral material placeholders, with a safe pending treatment for alpha-dependent parts to avoid opaque sheets. Do not wait for animation or texture completion to allow interaction.

## 4. Publish textures directly

- Reuse the existing base-tier `Client.texture` result with exact virtual package, pixel format, dimensions, sRGB flag and stored top mip. Read required mask evidence once. Fetch remaining BaseColor mips in the worker, prioritizing visible parts where known. Deduplicate native reads by full package within this mount and bindings by role and logical path. Do not add guessed map roles.
- Reuse the validated block-size and format logic in `wuwa_props._dds`. Wrap the stored mip with a DDS header in memory for the existing renderer. No image transcoding, persistent DDS or browser file access. Add an internal byte registration method to the server texture publication using `TextureSource.data`, the existing DDS header and size validation, publication ownership and opaque localhost URLs. Ensure additions after initial publication are atomic, revocable and generation-checked.
- Send part-keyed binding updates with role keys, URLs, variants and pool changes. In `mesh-factory.js` use incremental registration and refresh affected meshes only. Preserve manual overrides, update the panel and keep hidden meshes lazy. Keep DDS orientation, color space and the two-request render limit. Failed textures retain the fallback and report a warning independently of the rig.

## 5. Construct the rig from the displayed mesh

- Keep native influence rows and the final vertex map from step 3. For each section gather positive influences in deterministic order, validate the supported influence count and quantization, build the exact local-slot-to-global-bone map and emit skin rows in final vertex order. Use the existing unsigned 32-bit index and float32 weight transport. Check actual consumer limits for large skeletons. Never silently truncate out-of-range IDs or guess missing weights.
- Extract pure hierarchy, reference transform, skeleton identity and humanoid-control validation from `native.make_rig` and the rig validator. Use a session-owned skeleton and per-part maps. Avoid dummy VB/IB fingerprints, merged WWMI palettes, `AssetComponentBinding`, `decode_captured_skinning` and `resolve_game_rig`. Direct evidence comes from the same mesh, level of detail, section and vertex indices used for drawing.
- For multiple meshes, retain independent skeletons unless verified hierarchy, reference transforms and influence mappings prove a shared rig. A shared name or skeleton path alone is insufficient. Keep unproven parts static with a warning. Invalid skinning must not discard otherwise valid geometry.
- Factor the common output packing from `AssetPreview.get_skinning_preview` and `ModPreview._skin_entry`. Provide a package session branch returning the existing skin blob, mesh entries, `game_rig_id`, `game_bone_map`, controls and rig table. Use non-replacing blob publication. Publish the token and per-mesh availability together. Enable manual Weight and posing as soon as the rig validates, including when no clips exist.
- Resolve the declared skeleton from the same mesh metadata. Run `nte_layout` physics selection with the native deformed-bone set, preserving layer ambiguity rules, settings, scale and humanoid controls. Publish physics only when proven. Isolate physics failures from skeletal controls.
- For optional playback, try the linked original and then enabled registered roots under existing rules. Use `skin_reuse.find_original(by_name=True)` and its validated library directly. Factor a catalog entry point from `AnimationSessions` that accepts this library, native rig, physics and morph data without writing a pointer or reading a preview manifest. Retain original clip checks, moved-rest handling, sequences, props, lazy reads and opaque IDs. Missing or incompatible originals disable borrowed playback only.
- Map this mesh's sparse morph deltas by source level of detail and native vertex index to every affected rendered vertex, including duplicates across sections. Retain the current coordinate and normal-delta conventions. Bind only compatible original weight columns. Never apply another mesh's targets. Provide a bounded in-memory target source through the existing lazy animation session. A missing target set permits skeletal-only playback.
- Update the Weight context and controls in place. Handle late catalog and physics availability even if the user already opened Weight. Gate automatic loading on actual readiness and preferences, with at most one automatic start. Do not override a manual pose or reset playback when a late update arrives.

## 6. Cache, cancellation and recovery

- Give `direct_overlay` its own process-local cache of immutable packed buffers, rig data and descriptors. Never look up direct results in the conversion folder cache or release the other module's pin. Keep the current input signatures, add the adapter schema version and revalidate optional library dependencies. Bound both total retained bytes and entry count, keep the four-entry maximum and pin the displayed entry. Measure memory before choosing the byte budget. Oversized previews may display without cache admission.
- Cache no live client, session token, browser URL or mutable user state. Mint fresh publications on every hit. Release decoded DTOs, duplicate mip bytes and source arrays after packing. Do not retain staging paths. Atomically admit only completed results. Do not cache cancellation or transient failures as successful builds.
- On replacement, clear, failed display or shutdown, invalidate ownership first. Stop polling, cancel the worker, close the helper before deleting work files and revoke geometry, texture, skin and clip publications. Check generation under lock before every publication and check source identity and session after each browser await. Never block on helper work under the publication lock. A stale completion must not affect a new character from the same folder.
- Keep package preview read-only. Do not enable Asset editing, metadata saves or writable-mod export. A failure before the first frame reports the failed stage. Later failures leave usable features active and show a scoped warning.

## Delivery and acceptance

1. **Profile routing, native contract and geometry.** Test both module selections with temporary profile fixtures differing only in `model_build`. Verify registry completeness, unknown-ID rejection, unchanged defaults, and identical routing for initial and character opens. Build synthetic contract fixtures and a comparison harness. Implement the new helper and package serializer behind opt-in dispatch. Prove geometry parity before enabling background work.
2. **Textures and lifecycle.** Add byte-backed delivery, revision updates and cancellation. Block nonessential texture and rig work in tests and demonstrate a drawn, interactive first frame. Verify individual texture failure, duplicate reads, visibility changes, stale responses, shutdown and cache hits.
3. **Rig and playback.** Compare bind pose, per-vertex weighted deformation, duplicate vertices, moved bones, nonuniform scales, multiple meshes, facial deltas, physics and representative clip frames. Include an installation without an Asset Folder, an incompatible library and a valid original. Test manual posing before the catalog arrives.
4. **Enforce the boundary.** Make forbidden writer, index, capture, candidate search and UEFormat calls fail in direct-path tests. Inspect helper requests and work outputs as well as the cache. Prove the mod, game and original folders are unchanged and no generated preview Asset exists on success, cancellation or failure. Run independent conversion regressions for `extraction_overlay` covering generated components, index, rig reuse, cache hits and cancellation. Prove it still works with the direct capability disabled. A direct error must never invoke conversion.
5. **Measure and roll out.** Compare repeated fresh-process and warm opens under identical settings. Record mount, native decode, first drawn frame with overlay down, visible textures settled, manual rig ready, playback ready, peak memory and temporary bytes. Report medians and ranges. Require earlier interaction, no material warm-load regression, final visual and deformation parity and bounded memory before proposing a separate one-line NTE profile switch. Keep both modules and their tests after that switch. Run focused backend and frontend checks, with browser and WebGPU rendering tests local only. Update the matching context contracts when implementation lands.

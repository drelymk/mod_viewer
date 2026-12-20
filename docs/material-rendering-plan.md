# Material rendering plan for phases 3–7

## Resume here

Phases 1 and 2 establish evidence and automatic resolution for GIMI. The remaining goal is a brighter, cleaner character preview that preserves the game’s painted facial features, highlights and fabric detail. Keep the existing compact lighting controls. No per-mesh assignments are needed.

1. Read the relevant sections in `context/materials.md` and `context/assets.md`. Check extraction in `src/app/assets/game_extract/gi_materials.py` and classification in `src/app/assets/material_evidence.py`.
2. Reopen a verified Asset with a current `Materials.json`, then its replacement mod with Asset Fill. Use the same front portrait, three-quarter view, full body, camera, background and lighting for baseline and candidate captures. Keep local references outside the repository. Include one older Asset with no sidecar, one changed replacement and a non-GIMI model as controls.
3. Inspect each draw's `material_features` and its current `userData.materialFeatures` in `src/web/js/mesh/mesh-factory.js`. Record feature counts, missing inputs and frame cost. Verify direct Asset and filled copies agree. Separate mismatches in pose, mirroring and camera from shading differences.
4. Begin in `src/web/js/mesh/material-profile.js` and the material sharing code. Bind only registered texture keys, lazily, with the correct color space. Include feature flags, keys and consumed parameters in sharing and invalidation. Exercise hidden meshes, toggles, skinning, semantic refresh, replacement rollback and disposal. Avoid increasing texture render concurrency.

Native floats remain in the sidecar. When a shader needs them, project a small validated allowlist with finite bounds. Some native layers have only a fingerprint or no readable texture. If needed, extend extraction to stage verified auxiliary maps transactionally, register them through the Asset texture pipeline and prove their association before use on a replacement. Never let the browser supply paths. Keep the existing fallback for unavailable inputs, conflicting evidence, or an incompatible explicit kind. No character names, hardcoded draw numbers or filename heuristics.

## Phase 3 — Face lighting

- Gate on `face_sdf` and a verified `_FaceSdfMap`. Inspect channels and UV orientation first. Derive head forward and right from the posed rig when available. Establish a tested fallback for a static head.
- Transform the key light into head space, mirror the lookup for the opposing side and smooth the threshold. Limit ordinary normal shading, contact darkening and cast shadows over the face. Preserve painted eyes, mouth and skin color.
- Check both face parts while rotating the light left to right and turning the head. Accept when there is no central seam, dark nose wedge or abrupt flip, and the neck and clothing retain depth. Compare missing-map behavior with baseline.

## Phase 4 — Layered eyes

- For `layered_iris`, verify the eye mask, base matcap and each enabled parallax layer. Inspect alpha, blend order and UV scale before adding bounded view-dependent offsets. Keep sclera, lashes and brows outside the iris mask.
- Preserve highlights under bangs and avoid multiplying face occlusion twice. Compare both eyes at front and oblique angles, including animation and a missing layer. Require stable pupils, readable highlights and no leakage beyond the mask.

## Phase 5 — Hair and authored shadows

- Trace light-map channels and any authored ramp against the capture. Use `hair_map` for hair highlights. Apply `light_map_ao` and `normal_b_id` independently only where proven. Keep ID channels out of normal reconstruction.
- Combine the authored shadow band with restrained contact shading. Check strands, bangs, pale hair and saturated cloth across several light angles. Require clear strand separation without gray faces, doubled shadows or crawling bands. Verify changed replacements retain generic shading.

## Phase 6 — Crystal, shell and sparkle

- Implement and measure each effect independently. Start with `crystal` matcap and internal highlights, then masked `shell` height and coverage, then `shining_v2` sparkle. Validate `stockings` detail separately where present. A crystal flag alone cannot supply a missing matcap.
- Bound extra geometry, overdraw and shader variants. Test depth ordering, alpha edges, camera motion, zoom and animated poses. Accept clean silhouettes, stable highlights and readable diffuse patterns. Disable expensive paths when resources or device support are missing.

## Phase 7 — Calibration and release checks

- Compare the original game reference, baseline and candidate at matched scale. Review aligned crops of face, eyes, hair, collar, dress, fur and gems. Record luminance and color differences on matching regions and separate background and pose changes. Tune exposure, fill, shadow tint, outlines and bloom last.
- Repeat on other verified characters and the fallback controls. Keep one coherent default and the existing control group. Record load latency, steady frame time, texture memory, draw calls and shader variants against baseline on the same device. Investigate regressions before enabling each path by default.
- Extend synthetic coverage in `src/tests/app/assets/test_material_evidence.py` and local browser checks in `src/tests/web/test_modules.py` and `test_rendering.py`. Keep browser and WebGPU runs local. For each phase save matched before/after captures, focused test outcomes, unresolved inputs and the next decision. Run the repository quality audit before committing.

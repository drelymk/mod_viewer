# Test suite compaction review

The baseline is PR #380. Counts include fixture expansion and parametrization.
The default collection remains self-contained. Real corpus checks stay opt-in.

| Area | Baseline | Revised |
| --- | ---: | ---: |
| App | 2,951 | 2,882 |
| Core | 2,021 | 1,958 |
| Integration | 130 | 130 |
| Tools and top-level | 68 | 67 |
| Browser | 528 | 512 |
| Total | 5,698 | 5,549 |

## Reduced scenarios

| Original test | Retained evidence |
| --- | --- |
| `test_partial_normal_proof_requires_all_inputs` | Every scale boundary with intact proof; all five faults at both zero and one. Kind evidence remains checked. Invalid scales cannot make a failed proof valid. |
| `test_batch_matches_scalar_bytes_with_order_duplicates_and_chunk_boundaries` | Each encoding, sequence type and layout remains represented. Exact scalar parity and batch-only checks remain. |
| `test_invalid_and_missing_records_keep_whole_stream_semantics` | Both zero-read modes remain for missing records. Zero and late-zero records have no out-of-bounds reads. |
| `test_batch_preserves_layout_ranges_and_exact_bytes` | Pairwise index width, UV width, base and winding, with all base values. Scalar and public packing comparisons remain. |
| `test_menu_drivers_share_inline_and_helper_action_semantics` | All actions on every driver, both dispatch paths for paired actions. Stable IDs identify driver, dispatch and action. Separate rejection and guard tests remain. |
| `test_uncompressed_dds_mips_keep_orientation_across_roles_and_reload` | All ten formats through terminal mip, every role, upload and reload. Shorter mip chains use representative DXGI and legacy formats. |
| `test_invalid_preference_patch_never_partially_writes` | Each Boolean and legacy key in the matrix retains a public rejection case. Lighting bounds and types are checked for every key by `test_lighting_controls_match_preference_limits`. Keep numeric nonfinite/overflow, enum and mixed-patch atomicity cases. |
| `test_legacy_byte_dds_uses_native_decode_with_identical_pixels` | Every raw layout uses file and memory paths. All three memory types remain represented. Pixel parity, native decoder use and source immutability remain. Memory cases avoid creating a file. |
| `test_unity_row_bounds` | Shared validator tests every fault directly. Each adapter still checks valid and invalid rows through its public validator. |
| `test_geometry_object_metadata_reads_once_per_build_and_recovers_siblings` | Each game checks every failure, both discovery groups, read counts, update and repair. Group traversal precedes the shared metadata validation. |
| `test_only_metadata_proves_the_diffuse_slot` | Each asset type checks labelled and unlabelled slots. Other label failures run through both metadata layouts, as `_texture_records` dispatches on layout. |
| `test_parse_args_reuse_window_is_opt_in` | The main launch test checks default, failed handoff and successful handoff with the real argument parser. |
| `test_wuwa_profile_uses_intact_normal_data_for_normal_transport` | The integration test `test_games_publish_one_intact_normal_source` checks the resulting role and published source for WuWa and three fallback games. |

## Retained checks

- `test_exporter_variants_keep_the_exact_layout_proof` changes authored
  commands and bindings individually. Equal rejection results can hide different
  proof failures. Keep both remapped layouts.
- `test_baked_detection_compares_only_published_attributes` covers draw branches
  and command lists, which reach frame detection through different execution
  paths. `test_draw_range_animation_preserves_frame_topology` checks index
  widths and nonzero bases against malformed and changed frames.
- `test_nested_run_phases_preserve_order_guards_and_authored_sources` covers
  command lists and custom shaders, pre/post ordering and exact section names,
  including non-ASCII suffixes. Order and source identity are observable.
- Native material-family and extraction matrices retain field-specific proof
  failures. Registry and animation cases retain schema and timing boundaries.
- The condition evaluator key check protects registry dispatch completeness.
  Material profile metadata tests protect renderer channel contracts, while the
  publication integration tests check the actual texture transport.
- Build security tests distinguish a tampered cache from a failed refresh
  preserving the previous file. The prepare-web test checks that helper builds
  never run in that mode.
- Browser locale switching checks DOM identity and interpolation. The catalog
  test checks placeholders across all entries. Browser rendering and bridge
  tests retain their actual UI and GPU boundaries.
- The two color-adjustment tests with identical assertion bodies use different
  inputs. Both remain. CI selection, markers and production code are unchanged.

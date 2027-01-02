# Test suite compaction review

The first pass used PR #380. The follow-up compares against PR #381 at
5606959a. Counts include fixture expansion and parametrization. The default
collection remains self-contained and real corpus checks stay opt-in.

| Area | PR #380 | First pass |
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
| `test_invalid_preference_patch_never_partially_writes` | Public rejection and mixed-patch atomicity remain. The lighting control contract checks every key at both bounds and invalid types. Non-lighting limits and Boolean key wiring have direct validation checks. |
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
  including representative non-ASCII suffixes. Order and source identity are observable.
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

## Collection comparison

| Area | 5606959a | Follow-up |
| --- | ---: | ---: |
| App | 2,882 | 2,824 |
| Core | 1,958 | 1,918 |
| Integration | 130 | 130 |
| Tools and top-level | 67 | 67 |
| Browser | 512 | 510 |
| Total | 5,549 | 5,449 |

Both collections contain 213 modules. Test Python source grew from 81,716 to
81,864 lines, including the shared in-memory Unity reader and explicit boundary
vectors. The follow-up reduces repeated disk and server setup while retaining
individual failure cases. The line count remains a maintenance cost.

## Follow-up review

The follow-up separates repeated workflow setup from checks of the evidence that
actually determines the result. Each row below identifies the old scenarios and
the retained check. Cases with different proof requirements remain independent.

| Previous scenarios | Retained evidence and reason |
| --- | --- |
| DDS DXGI layout and truncation for every format | All 20 IDs still go through header eligibility and canonical mapping. Real file, mip truncation and layout checks cover 8-byte and 16-byte blocks, RGBA, BGRA, unused alpha and sRGB. The standalone typeless rejection duplicated the header mutation already covered by the unsupported-header test. |
| BC7 mode × edge and fixed-index codec × weight | Every mode still has a full-block check. Width, height and corner edges cover different mode families. Each codec and weight is represented against the reference fitter, with separate degenerate and rotation/index tests. |
| Skinning encoding × namespace × offset | All encodings and offset classes remain, including merged namespace and scalar byte parity. Separate tests retain zero-read, invalid-record and chunk boundaries. |
| Nested menu phase × suffix and action × dispatch | Each phase and target remains, with whitespace and non-ASCII examples. Paired actions exercise both dispatch paths on every driver. Literal and arithmetic actions also exercise both paths on selected drivers. IDs identify driver, dispatch and action. Guard and rejection cases remain. |
| Unity row faults repeated per adapter | `test_shared_unity_row_bounds` checks every fault, and both public adapters reject invalid rows. The native C# block-directory contract also checks each runtime alias, replacing hardcoded path mirrors. |
| Saved map role × clear × order | Override, clear and mixed selections run in both draw orders. Every role has distinct authored and picked filenames. Session and published pool values and kind evidence are checked. |
| Preference patch repeated for each key and invalid value | Public write rejection, malformed config and mixed-patch atomicity remain. Lighting bounds are checked for each key against the UI controls. Direct checks cover non-lighting bounds, integer/nonfinite values and Boolean key wiring. |
| Clip labels and invalid sequences with full catalog setup | Label patterns and sequence validation retain the distinct inputs directly. Catalog round trips cover each profile, including NTE, plus representative invalid sequences that leave valid clips available. Cases exercised by the catalog are excluded from the direct matrix. |
| GI and ZZZ material pass cases with full extraction | All original native facts and pass cases remain at the shared component boundary. Representative extraction runs retain agreement, disagreement, shadow/extra-pass, native-copy and unread behavior. |
| WWMI family export and competing-pass rankings | Every additional family has a positive expected-slot check and a missing-neighbor rejection. Dimension, identity and binding mutations remain. Export/load covers representative layouts, and ranking covers unrecognized and competing recognized families. |
| Equal-stride declarations and secondary UV recovery | Both declared strides and invalid weights remain. Unlabelled, wrong-slot and ambiguous declarations remain. Nonfinite primary and secondary UVs, multiple secondary channels and conflicting/missing declarations remain; repeated NaN/Inf cases share the same finite check. |
| Texture choice lifecycle across game, configuration and archive | Each game still uses both directory and ZIP sources and both configured and unconfigured assets. WuWa retains all four combinations. The shared load/hydration assertions and sibling-file ownership checks remain. |
| Texture HTTP publication fixtures | A module-scoped server serves independent publications. Each test releases its publication, preserving transport, archive and failure assertions while avoiding repeated server shutdown. |
| Viewer DDS reference colors | Actual GPU upload and pixel checks retain compressed, RGBA, BGRA, unused-alpha and legacy paths. The parser and GPU mip tests retain their separate format coverage. |

## Checks retained after review

- Registry path cases cover distinct traversal, drive, UNC and reserved-name
  contracts. Invalid profile fields and native material-family mutations remain
  individually observable even where they follow the same production branch.
- `test_exporter_variants_keep_the_exact_layout_proof` changes different authored
  commands and bindings. `test_iris_requires_shared_and_layer_controls_after_composition`
  removes each required field. A common error result does not make these cases
  equivalent.
- Integration tests retain staged edits, archive identity, cross-file control
  ownership and published payloads. Build tests retain failed refresh and
  tampered-cache behavior. Browser tests retain real rendering, rollback and
  asynchronous races. The two color-adjustment matrices have different inputs
  and expected values, so both remain.
- Sampled line and branch footprints can suggest repetition. They cannot prove
  assertion equivalence. The remaining binary, security, native evidence and
  renderer matrices retain their distinct inputs and expected results.

Production behavior, pytest selection and CI configuration are unchanged.

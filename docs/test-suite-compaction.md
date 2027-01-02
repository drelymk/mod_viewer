# Test suite compaction review

Collection counts include parametrization and fixture expansion. The baseline is
PR #380. Counts after the change use the same default collection.

| Area | Before | After |
| --- | ---: | ---: |
| App | 2,951 | 2,901 |
| Core | 2,021 | 1,957 |
| Integration | 130 | 130 |
| Tools and top-level | 68 | 68 |
| Browser | 528 | 512 |
| Total | 5,698 | 5,568 |

## Changed scenarios

| Original test | Reason and retained evidence |
| --- | --- |
| `test_partial_normal_proof_requires_all_inputs` | Check each scale boundary with intact proof, and each independent proof fault at a valid scale. Kind evidence remains checked for every row. |
| `test_batch_matches_scalar_bytes_with_order_duplicates_and_chunk_boundaries` | Both encodings cover all sequence types and all layouts without multiplying independent sequence and padding choices. Byte parity and batch-only checks remain. |
| `test_invalid_and_missing_records_keep_whole_stream_semantics` | Keep both encodings and both zero-read modes for missing records. Zero and late-zero records have no out-of-bounds reads, so one mode suffices. |
| `test_batch_preserves_layout_ranges_and_exact_bytes` | Pair index widths, UV widths and winding across negative, zero and positive bases. Scalar byte parity and the public packing path remain checked. |
| `test_menu_drivers_share_inline_and_helper_action_semantics` | Every action still runs on every driver. Alternate inline and helper dispatch across actions and drivers. Separate rejection and guarded-helper tests remain. |
| `test_uncompressed_dds_mips_keep_orientation_across_roles_and_reload` | Every format runs through terminal mip, all roles, stable binding, upload and reload. Representative DXGI and legacy formats also exercise both shorter mip chains. |

## Retained coverage

- Native extraction and material-family mutations retain their distinct evidence
  cases, including ZZZ, Genshin and WuWa. Similar expected failures can arise
  from different native fields and must remain independently testable.
- Exporter layout, skeleton proof, animation topology and timing, registry
  validation, draw execution and texture assignment cases retain their distinct
  schema, identity and ordering boundaries.
- Preference patches retain per-key validation, numeric and enum boundaries,
  legacy migrations and atomic writes. Browser reference images, bridge contracts,
  security, transactions, archive identity and concurrency remain separate.
- Real corpus tests remain opt-in. CI selections and markers are unchanged.

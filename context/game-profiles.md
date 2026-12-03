# Game profiles

- Per-game values live only in `src/core/games/profiles/*.json`, loaded and strictly validated by `core.games.registry` (unknown keys, evidence codes, fields, kinds and channels are errors naming the file). Code never branches on a game ID or Asset type for a value a profile owns: game-axis detection weights, texture profile, geometry convention, material rules, Asset type mapping and Asset texture API.
- The file stem is the profile id; ids and Asset types are unique; `unknown`/`none` are reserved. Game ids and Asset types are persisted contracts (config, metadata, packages): never rename a shipped one.
- Profiles weight only the structural evidence codes in `core.games.evidence`; filenames and folder names never identify a game. Resolution thresholds and the runtime/texture-API axes stay in code.
- Profiles iterate in `(order, id)` order; that order is behavior (Asset type search order).
- Material rules: matching kind-`unknown` rules merge in file order into the base (`<game>:<api>` unless a rule sets `id`); a reliable exact kind layers its rules over the base; no base means profile `none`.
- Until Asset layouts become handlers, `asset_type` is limited to the layouts code implements (GIMI, ZZMI, WWMI).
- JSON has no comments: record the evidence behind a value in the documentation-only `notes` field (profile, `texture` or material rule) when moving or adding it.

# Builds and test discipline

## Portable builds and features

- Source installs use `python src/build.py --prepare-web` to fetch and verify pinned
  local web dependencies independently of packaging and native helper builds.
- Backend corpus signatures exclude tests and browser assets. Browser signatures
  include the UI, vendor modules and addons alongside the backend signature.

- Runtime checksum verification must work on Python 3.10.1. Use the streaming
  `app.assets.verified_files.file_sha256` for uncached whole-file hashes.

- Portable builds store native helpers in one content-addressed compressed
  `assets/extractors.zip` (all runtime dependencies and licenses, no debug symbols,
  identical files stored once). Materialize only the requested helper into a
  private process-lifetime temp directory during explicit extraction, with
  cancellation, containment, size and digest checks, then run the pinned runtime
  validation. Never unpack on startup/model-load paths. Source builds keep ordinary
  publish folders. Helper bundles carry every non-Windows DLL their binaries import
  (an app-local, pin-verified VC++ runtime for prebuilt decoders); the build's PE
  import scan fails otherwise, so users never install runtimes.
- Native helper builds check the SDK selected by each `global.json` via PATH or an
  explicit `--dotnet`; never assume a machine-specific SDK cache. Let .NET resolve
  stable roll-forward in the project directory; never reject a newer selected SDK.
  The app build checks this before installing dependencies or downloading assets; a
  missing SDK prints guidance and stops without a traceback.
- `features.ini` is build-time only: bake a temporary module and remove it after
  building. Source enables all features; frozen UI gates never replace backend
  authorization; missing/malformed values default to enabled.

## Test suites and benchmarks

- The Windows development wrapper uses a separate Python 3.12 environment and
  Node 24 for audits, matching CI major versions. Setup owns dependency changes.
  Doctor reports optional native and browser gaps separately. GPU probing is opt-in.
- Keep pytest's numbered, lock-protected temporary roots and retention cleanup.
  A shared explicit basetemp is cleared on first use and races concurrent runs.
  Shards split the same ordered collection. Use identical selections and counts.
- Affected-test suggestions are advisory. Include both sides of renames and
  untracked files, flag unknown paths and keep browser execution explicit.
- Incremental checks share the full audit's rules and disposable hygiene copies.
  Skip empty tool selections to avoid implicit repository scans. Keep reports
  separate and retain the complete context budget and link checks.

- The default pytest suite is self-contained; real-mod corpus checks are opt-in via
  `MOD_VIEWER_TEST_CORPUS`. Test environment and test design rules are in AGENTS.md.
  Avoid tests that merely mirror constants; add regressions to the nearest existing
  module.
- Browser UI/rendering tests use the real local server, vendored assets and a
  compatible Edge, with generic skips when unavailable. Pure JS contracts use the
  lightweight module fixture. Bypass ambient proxies for loopback; prefer observable
  readiness over sleeps. Mock `window.pywebview.api` instead of importing GUI-bound
  `app.bridge.api` into browser fixtures.
- Readiness probes use the fixture's Edge flags. Required browser validation
  fails on missing prerequisites. Required WebGPU validation also rejects skips.
  Tracing is opt-in, per test even on reused module contexts. Save failures
  locally before pages close and discard successful traces.
- Benchmark texture concurrency, lazy loading or transport changes with
  `tools/benchmark_texture_pipeline.py`. Its `--native` mode uses the real
  pywebview bridge. Require a rendered model with the overlay dismissed,
  report requested texture settlement separately and never use a CPU fallback.
- The context files have a size budget enforced by `tools/quality_audit.py`. When a
  file nears it, tighten or split it rather than raising the limit.

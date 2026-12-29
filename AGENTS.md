# AGENTS.md

## Project context

Before substantial implementation or review, read `context.md` and the relevant
sections of each affected area under `context/`. These invariants are authoritative.
Record new or intentionally changed invariants in the matching area within its
size budget.

## Working tree

- Check Git status before editing. Preserve unrelated work. Never discard
  existing changes without authorization.
- Use targeted reads and searches, batch independent operations when practical,
  and limit output. Use repository-relative or absolute paths. Review diff
  statistics before scoped diffs.
- Before finishing, remove disposable scratch files and directories you created
  for the task. Leave tool-managed cleanup to the tool and preserve pre-existing
  files, shared caches, requested outputs and diagnostics for unresolved failures.

## Implementation

Verify changes against the request and relevant invariants with focused checks.
If the user supplies a plan, reread it before implementing and treat it as the
scope and acceptance criteria. Do not silently substitute another approach.

For a supplied plan, complete two explicit passes covering every item:

1. Verify acceptance criteria with focused checks. Fix failures before proceeding.
2. Independently review the final diff for regressions, edge cases and violations
   of project invariants. Run relevant regression checks and repeat checks
   affected by fixes.

Report unresolved blockers instead of claiming completion.

## Testing

- Check `python tools/dev.py doctor` first. For missing development dependencies
  run `py -3.12 tools/dev.py setup` once outside concurrent work. See README.
- Use `python tools/dev.py affected` for suggestions. Review unmapped files and
  cross-area behavior. Run `python tools/dev.py test <paths-or-node-ids>`
  locally. Put pytest options after the first path. Leave temporary directories
  to pytest, including when running separate shards concurrently.
  Run the full suite only on explicit request.
- Keep GitHub CI test coverage to unit, core, app and integration tests. Reserve
  browser UI and WebGPU/rendering tests for explicit local or dedicated runs.
  For those runs, probe with `python tools/dev.py doctor --browser` or
  `--webgpu`. Append `--require-browser` or `--require-webgpu` after the
  selected test paths when coverage is required. Report skips separately.
  Use `--browser-artifacts` for failure diagnosis. Keep traces and screenshots
  local because they can contain page data.
- Use one scenario for consecutive lifecycle states and parametrization for
  input/output matrices. Avoid redundant setup and assertions. Keep distinct
  security, atomicity, race, public-contract, corpus and rendering regressions
  independently testable.
- Use neutral generated fixtures, temporary directories and generic skip messages.
  Avoid real mod, creator, resource, character or corpus identifiers unless the
  exact production identifier is the contract under test. Keep personal and
  machine-specific details out of comments, docstrings and tests. Use generic
  absolute paths or loopback literals only to exercise security or transport contracts.

## Quality checks

Use `python tools/dev.py check --changed` for quick feedback during edits.
Inspect `.quality-reports/changed/` for details. Run the full audit after
changing shared rules or dependencies and before every commit.

Before every commit, install any missing development dependencies and run
`python tools/dev.py audit` (the full `tools/quality_audit.py` in the project
environment). All checks must pass locally on the final contents.
Rerun after any change. Keep mechanical checks enforced in CI. Never skip or
weaken checks. The audit includes unrelated working-tree files. Report failures
from unrelated changes as blockers and leave that work intact.

## Git and pull requests

- Never commit or push directly to `main`. Use a feature branch. When starting
  on `main`, branch from its current tip without rewriting history.
- Stage only intended changes and review the staged diff before committing.
  Commit, push and open PRs only as authorized by the task.
- For a PR, push the feature branch first and check for an existing open PR
  targeting `main` before creating one against `main`. If `gh` is unavailable,
  use the Git credential helper and GitHub REST API via an approved elevated
  command. Keep credentials in memory and never print them.
- Limit PR titles and descriptions to facts reproducible from the branch or CI.
  Omit private environment details and local-only results.

## Review checklist

Focus on consequential regressions. Apply the detailed rules in `context/`:

- **Editing** (`editing.md`): Preserve lossless, atomic staging across INIs.
  Check reloads against staged state, Export-only writes and retry of failed documents.
- **Trust** (`trust-and-state.md`): Check native root authorization, shared resource
  checks, separate static serving and a localhost UI without third-party runtime scripts.
- **Performance** (`geometry-textures.md`): Keep normal geometry on the binary blob path
  and texture rendering lazy and role-aware. Require controlled benchmarks before
  raising production texture-render concurrency above two.
- **Identity and order** (`parsing.md`, `geometry-textures.md`): Verify per-INI
  discovery, mod-relative paths, role-specific textures, full section-and-tuple
  toggles, ordered assignments and every merged draw source in execution order.

# Change-focused confidence checks

Mutation testing belongs in the implementation loop for changed executable behavior. Its question is whether the tests notice a deliberate behavior error. A survivor is a test weakness, an equivalent change, or an unsettled contract; establish which before editing. Run the meaningful missing assertion against the mutant and restored source. Report selected sites and runtime, not a whole-project assurance claim.

## Pinned runner

The scripts beside this reference run with Bun. Install the pinned upstream tools with `uv` and Git available:

```sh
bun <so-dev>/scripts/mutation-check.ts setup
```

Tool revisions and parser versions live in `scripts/quality-tools.json`. The environment lives in `~/.cache/sflo-quality`; `--tools DIR` selects another location. Setup is explicit, not a network update on every check. Changing the pin requires the regression tests and real baseline/mutant probes below before promotion. Keep upstream changes separate from project adapters; a fork is warranted when an upstream implementation change is actually needed.

Run a selected source file with the project's normal test command as a JSON argument array:

```sh
bun <so-dev>/scripts/mutation-check.ts run --root <project> \
  --file src/operation.ts --test-json '["bun","test","operation.test.ts"]' \
  --base HEAD --seconds 120 --workers 2 --out <outside-project-evidence-dir>
```

Repeat `--file` for impacted sources. This intentionally requires explicit impact selection for a test-only diff. The runner snapshots tracked and nonignored working files, excluding environment files/build outputs, and links installed dependencies. Test commands remain trusted project code, not a security sandbox. Generated inputs ignored by Git must be supplied through the project's own command; a missing input fails the baseline.

Every run records source/test hashes, elapsed time, raw upstream results and individual test invocations. Cached upstream kills are disabled. With no coverage command, all generated sites run; this avoids silently dropping unmeasured code. Add `--coverage-json '[...]' --lcov coverage/lcov.info` for a fresh LCOV-producing command; failed acquisition or absent selected files invalidates the run. A deadline applies to each command stage; it is not a whole-pipeline latency guarantee.

Exit 0 means assertion-sensitive selected sites; exit 3 means survivors, uncovered sites, ambiguous failures, unsupported-site absence, deadline or stale-candidate review; exit 2 is setup/acquisition error. Read `run.json` and receipts. Assertion classification recognizes explicit Bun/Python assertion diagnostic lines on stderr and conservatively retains other failures for review. It is evidence triage, not a replacement for inspecting a witness.

## CRAP for a diff, PR or commit

CRAP belongs to functions; the change report selects affected functions and reports their risk. Use a commit parent for a commit, a merge base for a PR, or HEAD versus WORKTREE for local edits. Keep the base hash fixed across review.

The report carries changed-function scores, valid before/after deltas, new/worsened hotspots, measured/unmeasured counts, removed functions, uncovered changed ranges and elapsed time. It does not average away unknowns. A hotspot cutoff is descriptive and configurable, not an automatic product acceptance threshold. Baseline and candidate measurements must use the same convention and match the actual source hashes. Without a valid baseline, current scores are still useful but the delta is unknown.

For Bun TS/JS projects, `measure` snapshots the project and validates fresh coverage before invoking pinned Crapper:

```sh
bun <so-dev>/scripts/mutation-check.ts measure --root <project> --file src/operation.ts \
  --test-json '["bun","test"]' \
  --coverage-json '["bun","test","--coverage","--coverage-reporter=lcov"]' \
  --out <outside-project-evidence-dir>
bun <so-dev>/scripts/quality-diff.ts --root <git-root> --base <base-commit> \
  --after <evidence-dir>/snapshot.json --out <diff-report.json>
```

Add `--before <base-snapshot.json>` when available. For test-only changes, select affected sources using repeated `--impact <repo-relative-source>`. Use `--head <commit>` for two committed revisions. TS/JS normalization selects every discovered function in an affected file because upstream EDN omits source spans. Its inventory is partial: notably, object-literal request handlers can be omitted. Missing file coverage is unknown, and ambiguous function identities reject the snapshot. The source hashes refer to the Git root even when measurement runs in a subproject.

## Swift

Bob's tools do not support Swift. `swift-crap.ts` preserves the native adapter: SwiftLint decisions + 1, joined conservatively to LLVM executable-region coverage. It rejects ambiguous mappings and keeps unmeasured functions null. This convention is labeled separately from Bob's line-coverage metric. SwiftLint's positive-decision output is a partial function inventory; omitted declarations remain unmeasured.

For a SwiftPM project with SwiftLint installed, collect fresh source-bound evidence and export every discovered test bundle:

```sh
bun <so-dev>/scripts/swift-collect.ts --root <swiftpm-project> --out <new-evidence-dir>
bun <so-dev>/scripts/quality-diff.ts --root <git-root> --base <base-commit> \
  --after <new-evidence-dir>/snapshot.json --out <diff-report.json>
```

The collector binds source/test hashes before and after collection, rejects stale raw profiles, and retains commands and timing. Use `--scope` to restrict complexity inventory or `--object` to select explicit test binaries; inspect `--help` before adapting a nonstandard build. Saved SwiftLint and LLVM exports can also feed `swift-crap.ts` with a producer manifest and tool versions. Collect native Apple-platform coverage on macOS; processing saved measurements does not establish native Windows execution.

Swift mutation needs a project-owned runner, such as an evaluated Swift tool or explicit bounded edits in an isolated copy. Apply the same fresh-baseline, assertion-failure and restoration evidence contract. The six-site experiment that motivated this integration is not a generic Swift mutation engine.

## Platform and maintenance boundaries

The pinned Bob Mutator is exercised on macOS. Native Windows mutation is rejected: upstream timeout handling uses POSIX process groups and workers require symlink overlays. A Windows support claim needs native timeout, path-with-spaces, dependency and worker-isolation tests; WSL requires its own validated Linux toolchain and is not silently treated as native Windows. The pure snapshot/diff code is portable TypeScript but cross-platform support is only verified on hosts actually exercised.

For a pin or adapter change, run the script tests plus a real passing baseline, weakened-test survivor, repaired-test rejection, failed coverage acquisition, missing coverage, test-only cache invalidation and source-preservation probe. Preserve tool versions and candidate identity with the result. Private project confidence infrastructure may own these commands; SFLO uses the available project contract without requiring private setup or discovery.

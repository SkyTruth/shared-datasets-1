# Test Rules

These rules govern adding, changing, and removing tests. The root
[AGENTS.md](../AGENTS.md) carries the short form under **Tests**.

## Commit a test only for a defect no other test catches

A check run while working is not a test to commit. Run whatever the change
needs, and put one-off evidence in the PR body: the command, its result, and
the defect it reproduced.

Commit a test only when it fails on a named product defect and no existing
test fails on that defect. A product defect is a concrete wrong edit to
`scripts/`, `ingestion/`, `services/`, or `api/python/src/`, or a concrete
input the code mishandles.

To find out, keep the new test, undo the fix (or introduce the defect), and
run the test files that import the changed module:

- An existing test fails: commit no new test.
- Only the new test fails: commit it, and name the defect in the PR body.

For new behavior, commit the fewest tests that fail when the behavior is
removed or inverted, usually one accepted path and one refusal per boundary.

## Extend before adding

1. Add an assertion to an existing test that already builds the state.
2. Add a parametrize case when the setup is shared and the case reaches a new
   branch.
3. Add a test function only when neither fits.

Test files follow product modules, as `tests/test_<module>.py`. A new file for
an incident, a PR, or a review finding is not allowed.

## Parametrize cases

Each case must reach a product branch that no other case reaches, or check a
row of production configuration (a Terraform target, a deploy target, a
registry entry) that no other case checks. Cases that differ only in fixture
values on the same branch add time and no detection.

## Do not commit

PR #435 removed 886 tests. 150 of them fall in these categories:

| Category | Removed | Instead |
|---|---|---|
| Tests of CI or test tooling: preflight drivers, interpreter bootstraps, coordination locks, the test budget check | 71 | Run the tool; hosted CI runs it on every PR. |
| Substring or regex assertions on workflow YAML, docs, or source text | 45 | Run the workflow step's shell, or evaluate the value the step uses. |
| Slow end-to-end repeats of paths that faster tests reach | 8 | Keep the fast test. |
| Replays of closed incidents or retired schemas | 7 | Test the behavior the incident broke, named for that behavior. |
| Argparse exit codes, constant equality, class hierarchy | 6 | Nothing. |
| Assertions on the test's own stub | 5 | Assert on what the product code did with the stub's output. |
| Duplicates of a check CI runs directly | 4 | Nothing; CI already fails. |
| Tests that depend on wall-clock time or signals | 4 | Inject the clock or the deadline. |

The other 736 were redundant: kept tests execute every product line they
executed, or two reviews found them duplicates of a kept test.

## Isolation

- A test writes only under its `tmp_path`. Shared temp roots persist between
  runs, and parallel workers share them: on 2026-12-08, leftover checkpoint
  directories under `$TMPDIR/shared-datasets-1/_scratch/publication-checkpoints/`
  made 48 e-AMLIS tests fail or error on unmodified `main` on one machine.
  `tests/conftest.py` gives every test its own checkpoint store, including
  tests that replace `os.environ`.
- A test never calls a real cloud, Slack, or GitHub endpoint. Local runs carry
  the developer's credentials, which can be owner-level. `tests/conftest.py`
  fails any test in which `google.auth.default` is called, and points
  `GOOGLE_APPLICATION_CREDENTIALS` and `CLOUDSDK_CONFIG` at empty paths under
  `tmp_path` for child processes. Replace the service client, not the
  serialization or command entrypoint under test.
- Hosted suites run `pytest -n 4 --max-worker-restart 0`, so tests run in
  parallel and in any order.

## Test budget

`.github/test-budget.json` caps the number of test functions. The count covers
functions named `test*` at module or class level in `tests/**/test_*.py`; a
parametrized function counts once. `scripts/repo_guardrails.py check-static`
fails when the count exceeds the cap, and every hosted `tests` job runs it.

- Adding a test function: raise `max_test_functions` in the same PR, and add
  one line per added function to the PR body with the test id and the defect
  only it fails on.
- Removing tests: lower `max_test_functions` to the new count in the same PR.

## Removing tests

- A test can go when every defect it fails on also fails a kept test. PR #435
  measured this per test function and PR #436 per parametrize case, with
  coverage and mutation runs; their bodies describe the method.
- Mutated code runs only in a sandbox with outbound network blocked and
  credentials unreadable.
- Removing a test from an authorization, credential, IAM, signed-evidence, or
  publication-approval path needs explicit approval from `jonaraphael` in the
  PR.
- The [test-suite-audit skill](../.claude/skills/test-suite-audit/SKILL.md)
  runs these measurements and the sandbox; follow it for any removal PR.
- `tests/fixtures/ci-selection-replay.json` records CI selections that depend
  on which test files exist. After deleting or renaming a test file, run
  `tests/test_declared_deployment_contracts.py::test_complete_historical_replay_preserves_selection`.

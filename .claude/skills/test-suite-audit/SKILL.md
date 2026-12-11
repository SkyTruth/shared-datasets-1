---
name: test-suite-audit
description: Use when auditing the Python test suite for removable tests or parametrize cases, measuring which tests detect which product defects with coverage and sandboxed mutation runs, or preparing a test-removal PR. macOS only.
---

# Test-Suite Audit

## Intent

Find tests, at function or parametrize-case granularity, whose removal loses
no measured detection, and prove the reduced suite still detects every mutant
the removed tests detected. The harness is `scripts/test_audit/`; run
`uv run python -m scripts.test_audit --help` for its interface.

All paths below are repository-relative.

## When To Use

- A PR would raise `max_test_functions` in `.github/test-budget.json`.
- A test file or parametrize list grew by many cases since the last audit.
- The hosted `tests` job takes longer than at the last audit.
- Someone asks for a test audit or a test-removal PR.

Read [tests/AGENTS.md](../../../tests/AGENTS.md) first. This skill measures
the rule in its "Removing tests" section; it does not replace that file's
other rules.

## When Not To Use

- Deciding whether to add a test: follow `tests/AGENTS.md`.
- Removing tests of CI or test tooling, text pins, or other categories that
  `tests/AGENTS.md` excludes outright: no mutation run is needed.
- On Linux or Windows: the harness exits before doing any work.

## Isolation

Mutated code never runs with network access or credentials; local
credentials can be owner-level. The harness enforces this and refuses to run
otherwise. Do not run mutated code any other way.

- Every test run, mutated or not, runs under `sandbox-exec` with the profile
  from `scripts/test_audit/sandbox.py`: outbound network denied except
  loopback; DNS, the Docker socket and the SSH agent unreachable; the
  credential stores (`~/.config/gcloud`, `~/.config/gh`, `~/.ssh`, `~/.aws`,
  `~/.docker`, Keychains, `.netrc`, `.npmrc`, `.pypirc` and others) unreadable;
  `security`, `ssh`, `open` and `osascript` not executable; writes confined to
  the work directory's `rw/` tree.
- The launcher removes secret-named variables (`GOOGLE_*`, `CLOUDSDK_*`,
  `GH_*`, `GITHUB_*`, `SHARED_DATASETS_*`, `SSH_*`, `*TOKEN*`, `*SECRET*`,
  `*KEY` and the rest of `SECRET_NAME`). The worker sets `CLOUDSDK_CONFIG` to
  an empty directory, `GOOGLE_APPLICATION_CREDENTIALS` to a missing path, and
  puts refusing shims for `gh`, `gcloud`, `gsutil`, `bq`, `curl`, `docker`
  and others first on `PATH`.
- Every worker runs the isolation proof before its first test, in the exact
  environment its tests get, and exits without running anything when a check
  fails. The proof has three gated stages: environment and credential-store
  reads; writes to the home directory, `/tmp`, the user temp directory, the
  developer worktree, its Git directory, the harness code, the virtualenv and
  the sandbox files; then network, `google.auth.default()`, `curl`,
  `git push`, real `gh`, `gcloud` and `docker` with a bare environment, the
  Keychain, the sockets and loopback. A proof started outside the sandbox or
  with a credential variable fails in the first stage and contacts nothing.
- Mutants run only in clones under `rw/clones/`, never in the developer
  worktree. Each mutant is a commit in the clone, reset after its run.
- No `gcloud`, `gsutil`, `bq`, Slack, Pub/Sub or GCS call is part of an
  audit, and an audit never runs Terraform against real state.

## Procedure

1. `uv run python -m scripts.test_audit setup --workers 6 --tool <terraform-1.8.5>`
   creates `${SHARED_DATASETS_WORKDIR:-${TMPDIR:-/tmp}/shared-datasets-1}/_scratch/test-audit-<UTC>/`
   with a virtualenv built from `uv.lock` plus `coverage`, the sandbox files,
   one clone per worker at `--base` (default `HEAD`), and runs the proof in
   every worker. Use at most 8 workers. `--tool` copies an executable onto the
   sandbox `PATH`; the suite needs Terraform 1.8.5 (`scripts/ci_toolchain.py`).
2. `inventory --work-dir DIR` runs the whole suite once with hosted flags for
   durations and unmutated failures, then each test file in its own process
   under coverage of `scripts/`, `ingestion/`, `services/` and
   `api/python/src`, children included. `DIR/inventory.json` lists every test
   function with case count, seconds, product lines, lines no other test
   executes, and Python children whose lines went unmeasured.
3. `mutants --work-dir DIR --targets <files, functions or case ids> [--granularity case|function]`
   writes the mutants of the seven operators (swap comparison, swap `and`/`or`,
   negate condition, `raise` to `pass`, `return None`, flip boolean, integer
   plus one) on function-body statements the targets execute. Cases that fail
   unmutated are held and never removed. The command lists target units that
   cover no mutant.
4. `run --work-dir DIR` runs three sandboxed rounds. `quick`: non-target tests
   that execute the mutant, cheapest first within 25 seconds, stopping at the
   first failure. `targets`: every covering target unit of the mutants still
   undetected, no early stop. `rest`: the remaining non-target tests, and the
   tests of files whose import executes the mutant, for mutants a target
   detects. A run that times out, or a target run with a collection error,
   is rerun one test at a time.
5. `select --work-dir DIR [--keep ID ...]` keeps the lowest-total-time set of
   target units that detects every mutant detected by targets and by no other
   test. Units that time out alone stay. `--keep` holds units by judgment.
   `DIR/selection.json` lists kept and removed units, the kept unit that now
   detects each removed unit's mutants, and `"exact": false` when the branch
   and bound stopped at its node limit.
6. Remove the selected units in a branch, lower `max_test_functions`, and
   write `git diff <base> > DIR/reduced.patch`. Give parametrize cases explicit
   ids first if the remaining ids would shift.
7. `confirm --work-dir DIR --patch DIR/reduced.patch` applies the patch to
   every clone, checks that kept units are collected and removed ones are not,
   and reruns every detected mutant against its retained detector. It exits
   non-zero when any mutant is detected only by removed tests.
8. `timing --work-dir DIR --patch DIR/reduced.patch --runs 2` alternates
   full-suite runs of the base and the reduced tree (`-n 4`) and reports wall
   time per run and the mean difference.

## Removal Rule

Remove a unit only when `select` lists it and `confirm` reports zero lost
mutants. Review by hand every removed unit that covers no mutant
(`removed_covering_no_mutant`): the harness measured nothing for it, so the
categories in `tests/AGENTS.md` decide. Removing a test from an
authorization, credential, IAM, signed-evidence or publication-approval path
needs explicit approval from `jonaraphael` in the PR, whatever the
measurement says.

## Limits

- Mutants change Python code only. Cases that differ only in configuration
  data (Terraform target rows, deploy targets, workflow YAML, registry
  entries) detect no mutant and need a judgment call the harness cannot make.
- The operators make no string or collection literal changes, no boundary
  shifts such as `<` to `<=`, and no statement removals. A defect of those
  kinds may be caught only by a removed test.
- Mutants sit only on function-body statements that coverage saw a target
  execute. Module-level code, class bodies, Python children started with an
  explicit environment that drops `TEST_AUDIT_COV_DIR`, and children started
  with `-S` produce no mutants; `inventory.json` counts the unmeasured
  children per test.
- A collection error in a non-target test counts as detection. Changed
  parametrize ids are rerun at function level.
- Durations come from one sandboxed baseline run, so the selection's costs
  vary with machine load; `timing` measures the result.

## Evidence For The PR

Load `plain-claims` before writing the body. Give the work directory's
numbers, not prose about them: proof check count per worker, targets and
units, mutants by class, kept and removed units with seconds,
`exact`, confirmation counts (rerun, detected, lost, ambiguous), and timing
runs. Lower `max_test_functions` in `.github/test-budget.json` to the new
count. After deleting or renaming a test file, run
`tests/test_declared_deployment_contracts.py::test_complete_historical_replay_preserves_selection`.
Describe the mutation runs as sandboxed without network or credentials.

## Work Directory

`setup` prints the directory. It holds a virtualenv, a uv cache and one clone
per worker: about 1.3 GB with 6 workers after a full audit. Report it as retained at the end of the task.
Delete it only with action-time confirmation, as
`docs/standards/local-temp-workspaces.md` requires.

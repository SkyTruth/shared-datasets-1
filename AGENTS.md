# AGENTS.md - shared-datasets-1 operating guide

This file is the canonical routing and safety contract for AI agents and
maintainers working in the `shared-datasets-1` repository or its shared Cloud
Storage bucket. `CLAUDE.md` is a thin Claude Code shim that imports this file.

Read this file before changing repo structure, infrastructure, ingestion jobs,
access protocols, bucket organization, dataset documentation, or remote GCS
objects. Load the focused skill or document named here before doing task-specific
work.

## Mission

`shared-datasets-1` makes shared SkyTruth datasets easy to find, understand,
refresh, and safely consume from multiple projects.

The repo is the control plane:

- Infrastructure as code for GCP resources.
- Scheduled ingestion jobs.
- Access protocols and API helpers.
- Dataset documentation templates.
- Catalog and taxonomy files.
- Agent instructions.

The bucket is the data plane:

- Canonical shared dataset files.
- `latest/` convenience copies.
- Optional dated `releases/`.
- Per-asset README files.
- Lightweight run records for scheduled jobs.

Do not confuse the two.

## Authority Order

When instructions conflict, follow this order:

1. Explicit user, issue, or PR instruction.
2. This `AGENTS.md`.
3. Relevant repo-local skills in `.claude/skills/`.
4. Repo templates and docs.
5. Existing local style.
6. Your own judgment.

If a requested change would violate a safety rule, explain the conflict and
propose the smallest safe alternative.

## Repo-Local Skills

`.claude/skills/` is the canonical checked-in repo-local skill catalog.
`.agents/skills` must be a symlink mirror to `../.claude/skills` for
Codex-native discovery. Do not keep a second live copy under a bare repo-root
`skills/` directory.

Before substantial work, inspect `.claude/skills/*/SKILL.md` frontmatter and
load any matching skill body. Repo-local skills override generic habits when
they apply, after explicit user instructions and this file.

| Skill | Trigger from SKILL.md frontmatter |
|---|---|
| [align-virtual-environment](.claude/skills/align-virtual-environment/SKILL.md) | Align, repair, update, or document a repository's Python environment using project-declared tooling. |
| [ci-incident-recovery](.claude/skills/ci-incident-recovery/SKILL.md) | Investigate failed GitHub Actions runs, recover deployments/publications, or reconcile workflow incidents and repeated recovery failures. |
| [deploy-scheduled-ingestion](.claude/skills/deploy-scheduled-ingestion/SKILL.md) | Deploy or update Cloud Run and Cloud Scheduler ingestion jobs, images, alert coverage, and post-deploy verification. |
| [feature-preview](.claude/skills/feature-preview/SKILL.md) | Deploy, destroy, upload test data to, or load data into the feature preview environment and refresh its catalog. |
| [gcp-shared-datasets](.claude/skills/gcp-shared-datasets/SKILL.md) | Inspect, download, upload, edit, replace, delete, publish, or validate objects in the shared SkyTruth GCS bucket. |
| [invariant-first-engineering](.claude/skills/invariant-first-engineering/SKILL.md) | Implement, review, refactor, or simplify code depending on invariants, persisted formats, schemas, state machines, infrastructure, or shared domain logic. |
| [protected-terraform-apply](.claude/skills/protected-terraform-apply/SKILL.md) | Suggest, plan, run, approve, or document production Terraform, terraform_prod_apply.py, GCP infrastructure mutations, or PMTiles CDN sync. |
| [publish-shared-dataset](.claude/skills/publish-shared-dataset/SKILL.md) | Manually add, update, publish, or document a shared dataset, including under-specified uploads, artifact builds, catalog generation, and schema alerts. |
| [repo-alert-commit-messages](.claude/skills/repo-alert-commit-messages/SKILL.md) | Commit staged changes or prepare repo-alert copy while keeping staged scope isolated from unrelated work. |
| [shared-datasets-compliance-audit](.claude/skills/shared-datasets-compliance-audit/SKILL.md) | Perform a read-only repo/bucket compliance walkthrough of layout, READMEs, formats, releases, and catalog freshness. |
| [static-catalog-web-preview](.claude/skills/static-catalog-web-preview/SKILL.md) | Build, update, QA, or deploy the static catalog web preview under _catalog/web, including PMTiles, caching, and docs rendering. |
| [sync-docs-with-code](.claude/skills/sync-docs-with-code/SKILL.md) | Align repository documentation with implementation, tests, CLIs, workflows, Terraform, schemas, and generated outputs. |
| [test-suite-audit](.claude/skills/test-suite-audit/SKILL.md) | Audit the Python test suite for removable tests or cases with coverage and sandboxed mutation runs, or prepare a test-removal PR. |
| [tidy-local-development](.claude/skills/tidy-local-development/SKILL.md) | Clean merged local and remote Git branches, finished worktrees and stale worktree registrations, synchronize main within cleanup scope, and remove obsolete repository-owned Docker artifacts while protecting active work. |
| [update-feature-metadata-translations](.claude/skills/update-feature-metadata-translations/SKILL.md) | Add, edit, review, regenerate, or publish release feature metadata translation sources and locale sidecars. |

Keep skill examples repo-relative and maintainer-neutral. Avoid usernames,
home-directory paths, shell-profile assumptions, and machine-local environment
names.

## Default Environment

Expected GCP project:

```text
shared-datasets-1
```

Expected shared bucket:

```text
gs://skytruth-shared-datasets-1/
```

Use environment variables in scripts where possible:

```bash
export GOOGLE_CLOUD_PROJECT=shared-datasets-1
export SHARED_DATASETS_BUCKET=skytruth-shared-datasets-1
```

Use `uv` for repo-owned Python tools. Follow `align-virtual-environment` before
creating, repairing, or changing Python environments. Do not create ad hoc pip
virtualenvs or mamba environments for routine repo tooling.

If the actual bucket name differs, update `README.md`, this file, the relevant
skills/docs, scripts, and templates that mention the bucket.

## Temporary Local Workspaces

Temporary local file hygiene is a repo-wide rule, not a standalone skill. Follow
`docs/standards/local-temp-workspaces.md` before creating downloads, generated
artifacts, scratch scripts, exported READMEs, catalog builds, or audit outputs.

Use the repo temp root by default:

```text
${SHARED_DATASETS_WORKDIR:-${TMPDIR:-/tmp}/shared-datasets-1}
```

Keep task files in a named child directory such as `vector-assets/{asset-slug}/`,
`catalog-web/`, `readmes/`, `downloads/{asset-slug}/`, or
`_scratch/{task-slug}-{YYYYMMDDTHHMMSSZ}/`. Do not scatter files directly under
`/tmp`, the repo root, `Downloads`, or `Desktop`.

At the end of work, report any retained local work directories that may matter.
Do not delete stale directories from prior tasks without explicit action-time
confirmation; when cleanup is appropriate, identify exact paths, size/age, and
why they are safe to remove. Never broad-delete the shared temp root.

## Source Map

| Concern | Source |
|---|---|
| Agent routing and non-negotiable safety rules | [this operating guide](AGENTS.md) |
| Repo purpose and human quick start | [README.md](README.md) |
| Claude Code shim | [CLAUDE.md](CLAUDE.md) |
| Operational workflow and skill catalog | [Repo-Local Skills](#repo-local-skills) |
| Skill portability and discovery | [.claude/skills/README.md](.claude/skills/README.md) |
| Dataset category data | [catalog/categories.yaml](catalog/categories.yaml) |
| Dataset taxonomy guidance | [dataset taxonomy](docs/standards/dataset-taxonomy.md) |
| Asset layout, formats, naming, README requirements | [asset standard](docs/standards/asset-layout-and-formats.md) |
| Temporary local file/workspace hygiene | [local workspace standard](docs/standards/local-temp-workspaces.md) |
| Reviewed canonical publish/delete plan contract | [dataset plans](.github/dataset-plans/README.md) |
| Operational alert routing and notification configuration | [alert routing](docs/alert-routing.md) |
| Slack incident recovery, setup, and reconciliation | [Slack incidents](docs/slack-incidents.md) |
| Change or add an ingestion deployment | [deployment procedure](docs/ci-deployment.md) |
| Change Terraform/IAM targets | [Deployment procedure](docs/ci-deployment.md) |
| Reconcile Terraform state | [State reconciliation](docs/terraform-reconciliation.md#manual-state-only-reconciliation) |
| Recover a failed deployment or incident | [recovery procedure](docs/ci-recovery.md) |
| Complete validation before pushing | [CI preflight](docs/ci-preflight.md) |
| Add, change, or remove a test; the test budget | [test rules](tests/AGENTS.md) |
| Complete decision discovery before expensive builds or CI | [publication readiness](docs/publication-readiness.md) |
| Concurrent agent ownership, prerequisites, and final integration | [agent integration](docs/agent-integration.md) |
| Dataset README templates | [templates/](templates/) |
| Artifact builds and catalog generation commands | [scripts/README.md](scripts/README.md) |
| Consumer integration guide | [consumer guide](docs/consumer-guide.md) |
| Feature identity conflicts, decision authority and heuristics | [SkyTruth's identity-resolution process](docs/standards/feature-identity-resolution.md) |
| Feature metadata lookup contract | [feature metadata API](docs/feature-metadata-api.md) |
| Feature preview architecture | [feature preview](docs/feature-preview.md) |
| Static catalog architecture | [catalog web preview](docs/catalog-web-preview.md) |
| Python SDK usage | [Python SDK](api/python/README.md) |
| TypeScript SDK usage, package contents, and release procedure | [TypeScript SDK](api/typescript/README.md) |
| TypeScript SDK npm release workflow | [publish-typescript-sdk.yml](.github/workflows/publish-typescript-sdk.yml) |
| Tiered PMTiles browser access | [PMTiles CDN](docs/pmtiles-cdn.md) |
| Infrastructure | [terraform/](terraform/) |
| Ingestion job structure and shared runtime behavior | [ingestion/README.md](ingestion/README.md) |
| Passive dataset usage visibility and collection health | [usage collector](ingestion/dataset_usage/README.md), [usage configuration](catalog/dataset-usage.json) |

## Non-Negotiable Rules

Remote GCS objects:

- Publication input checkpoints under `publications/inputs/` are executor
  operational state. Only `publication-input-retention.yml` authenticated as
  `shared-datasets-retention` may delete superseded inputs. Keep adoption
  evidence, inputs of the current or newer release, inputs of active or
  incomplete receipts, referenced reusable staged inputs, orphans, and all
  objects outside `publications/inputs/`.

- Canonical writes to shared dataset prefixes must go through the approved
  publisher identity, normally the GitHub Actions
  `shared-datasets-production` environment. Humans and general-purpose agents
  may stage reviewed bytes under `_scratch/pending-publishes/`, but must not
  mutate canonical `latest/`, `releases/`, `_catalog/`, or dataset README
  objects directly from a local terminal.
- For manual dataset add/update/upload/publish requests, scratch staging is an
  intermediate review step, not the deliverable. Plain-language requests such
  as "add this" or "upload this file" count as manual dataset intake unless the
  human explicitly limits them to scratch-only or diagnostic staging. Unless
  the human explicitly asks for scratch-only staging, the workflow must continue
  through approved
  canonical artifact preparation, asset documentation, catalog regeneration,
  staging of all promotion candidates, and a PR with a reviewed publish plan.
- If the supplied source file is not an approved canonical format, do not stop
  after uploading the original file to `_scratch/`. Treat it as source material:
  infer or build approved canonical artifacts such as FGB/PMTiles for geographic
  data, COG/Zarr for raster or array data, or CSV for non-geometry tables. Stage
  the original source file only as reviewed scratch evidence when useful, or as
  a canonical `source/` or `archive/` object only when the format standards and
  path validation allow it.
- Never overwrite a canonical remote object unless you know the current
  generation or the operation is explicitly marked as an unsafe overwrite.
- Prefer generation-preconditioned replacements and no-clobber uploads through
  `scripts/gcs_asset.py`.
- Never delete old `releases/` during a refresh unless explicitly instructed.
- For cron jobs, write a dated release first, validate it, then update
  `latest/`. If the source or generated output is unchanged, write a skipped
  run record and do not write new release or `latest/` dataset artifacts.
- Do not use Cloud Storage FUSE for canonical writes.
- Record remote paths changed in the PR description or final response.
- `_scratch/` is noncanonical staging space. Do not cite `_scratch/` objects as
  shared dataset contracts, and do not treat their existence as approval to
  publish.
- Preview test data for the feature preview does not use production
  `_scratch/pending-publishes/`, `shared-datasets-publish-plan`, or the
  `Data / Approved mutation` workflow. Use `feature-preview`: upload
  disposable preview release bundles directly to
  `gs://skytruth-shared-datasets-1-preview/` with safe preconditions, record
  exact preview-bucket URIs and generations in concierge upload evidence, and
  refresh the preview catalog with `preview_data_mode=preserve`. Current
  preview lookups read GCS sidecars; Firestore index loaders and the standalone
  metadata service are retired. Keep the sidecar and localization contracts intact.

Dataset metadata and local files:

- `docs/assets/{asset-slug}.md` is the local metadata source for asset catalog
  rows and bucket README content, including the required citation for the
  original source publication or authoritative dataset release.
- Every active asset must name an accountable person with a GitHub handle or
  email in `admission.steward`. Assets outside daily/monthly automated freshness
  checks require an explicit `review_by: YYYY-MM-DD`. Manual assets are reviewed
  annually by default. The date is a stewardship deadline, not a claim of source
  freshness; advance it only after an explicit review. Catalog regeneration must
  never extend it. The daily safety report flags missing or overdue stewardship.
- New canonical datasets and new ingestion pipelines require admission evidence
  in the PR. A single-consumer asset is allowed, but multi-project reuse is
  preferred. The PR must identify source/license/citation status, a named
  steward, update expectations, intended consumers, shared-datasets rationale,
  alternatives considered, and deprecation or exit policy.
- For every new vector/table asset or new ingestion pipeline that publishes
  vector/table data, present the standard feature identity decision table before
  publish. The table must report row/column counts and candidate source field
  datatype, distinction, emptiness, domination, skew ratio, top-value examples,
  and concerns. Prefer a verified unique non-null source field whose values
  already satisfy the `feature_id` rules. If no source field is suitable, use a
  generated monotonic decimal `feature_id` assigned from an approved assignment
  key or from the pair of stored geometry and properties hashes. Do not infer
  and publish any generated ID from guessed fields or without that decision
  point.
- Before recommending or recording a release identity resolution, read
  [SkyTruth's feature identity process](docs/standards/feature-identity-resolution.md).
  It separates implemented automatic rules, exact accepted decisions and
  human-reviewed heuristics. A similar precedent does not approve a new case.
- Preserve the original Slack **Decision needed** request when recording an
  identity decision. Keep its request text, case summaries, context and source
  or review links intact. Put the accepted action, decision maker, rationale
  and reviewed PR in a reply to that same thread, without a channel broadcast.
  A status marker may be added only while retaining the original content;
  never replace the request body with a **Decision recorded** summary. This
  also applies when decision and failure reports share an execution parent.
- Asset `status` must be one of `active`, `deprecated`, `superseded`, or
  `retired`. These are consumer-guidance states, not deletion states. Deprecated,
  superseded, and retired assets remain readable and citable, keep their README,
  catalog row, and releases, and must document `lifecycle_reason`,
  `lifecycle_date`, and `consumer_guidance`. Superseded assets must also name a
  `successor_asset_slug`.
- Proposed published footprints of 10 GB or more require an explicit large-data
  exception in the PR explaining why shared-datasets is a better home than
  project storage, scratch storage, or direct upstream access.
- Do not edit `catalog/shared-datasets-catalog.csv` directly for normal asset
  metadata changes; update the asset doc and regenerate catalog outputs.
- Dataset upload announcements are operational notifications, not Git commit
  gates. Do not infer announcement state solely from commit history, and do not
  block a requested commit to send or verify an announcement. If the publish
  workflow sent an upload summary, record that in the final response. If
  announcement state is uncertain, report the uncertainty instead of attempting
  duplicate Slack notifications unless the human explicitly asks for one.
- Keep generated publishable data artifacts outside the repo tree unless they
  are tiny intentional fixtures.
- Do not commit downloaded data files to this repo unless they are tiny
  examples/templates.
- Do not add new canonical file formats without updating the standards docs,
  templates, catalog schema/validation, and review checklist.
- For publishable bytes that depend on native geospatial CLIs such as GDAL,
  Tippecanoe, or PMTiles, record resolved tool paths and versions. Use a pinned
  repo-owned toolchain when reproducibility matters.
- For any generated PMTiles artifact, validate the archive format and contents
  before upload or success reporting. A `.pmtiles` filename is not sufficient:
  confirm PMTiles magic bytes, run `pmtiles verify`, inspect `pmtiles show`
  metadata, and decode at least one representative tile to verify expected
  layers and compact feature properties. If Tippecanoe writes MBTiles/SQLite,
  convert it with the PMTiles CLI before treating it as PMTiles.

Infrastructure and security:

- Use Terraform for buckets, IAM, service accounts, Cloud Scheduler, Cloud Run,
  Pub/Sub, monitoring, APIs, and similar infrastructure.
- Production Terraform mutations must go through a reviewed PR approved by
  `jonaraphael`, merge to `main`, and a protected GitHub Actions workflow in the
  `shared-datasets-production` environment. Agents may run local `terraform fmt`,
  `terraform validate`, `terraform plan`, and `terraform show -json` for review,
  but must not suggest or run local production `terraform apply`, targeted
  apply, or `scripts/terraform_prod_apply.py` except for an explicitly named
  break-glass emergency.
- If no protected workflow exists for a Terraform resource class, add or extend
  a constrained workflow by PR instead of applying locally.
- Do not use Terraform or Pulumi for frequently changing dataset files under
  `latest/`, `releases/`, or `runs/`.
- Do not commit credentials, tokens, service account keys, `.env` files, private
  certs, or signed URLs unless explicitly temporary and non-sensitive.
- Prefer Application Default Credentials locally and managed identities in
  CI/runtime.
- Do not make data public without explicit approval.
- Do not add object ACL-based workflows.
- Break-glass canonical object mutation is reserved for
  `shared-datasets-breakglass@skytruth.org` or an explicitly approved emergency
  identity. Any break-glass use must be called out with changed remote paths,
  generations, and rationale.

Tests:

- Read [tests/AGENTS.md](tests/AGENTS.md) before adding, changing, or removing
  a test.
- A check run to validate a change is not a test to commit. Put one-off
  evidence in the PR body.
- Commit a test only when you can name a product defect it fails on that no
  existing test fails on. Extend an existing test before adding a function.
- Each parametrize case must reach a product branch, or check a row of
  production configuration, that no other case reaches or checks.
- Do not commit tests of CI or test tooling, substring or regex assertions on
  workflow, doc, or source text, replays of closed incidents, assertions on a
  test's own stub, or tests that depend on wall-clock time, signals, or state
  outside `tmp_path`.
- Test files follow product modules. Do not add a test file for an incident, a
  PR, or a review finding.
- `.github/test-budget.json` caps the test-function count, and
  `scripts/repo_guardrails.py check-static` enforces it in every hosted `tests`
  job. Raising the cap needs one line per added test in the same PR body,
  naming the defect only that test fails on.

Git and history:

- Before expensive artifact builds, full preflight, CI pushes, or merge/recovery
  cycles for **any dataset publication flow**, follow
  `docs/publication-readiness.md`. This includes manual intake, existing-asset
  refreshes, scheduled ingestion, preview data and publication recovery, for
  vector, table, raster and array data. Declare the complete asset/partition
  scope, gather independently discoverable blockers and semantic choices in one
  batch, and retain source/baseline/version-bound analysis. Use the shared
  `scripts/publication_readiness.py` command or the producer's shared discovery
  adapter; do not use a deployment or a CI rerun to discover the next question.
  A sample, partial scan, missing input or failed evidence capture is not a
  complete decision inventory. Resolve `NEEDS_DECISION`, `BLOCKED` and
  `INCOMPLETE` before starting expensive validation for that publication.
- Check the full build plan's tools, source pins, stage dependencies and
  contracts before starting its first expensive stage. Use the producer's
  preflight or `scripts/publication_checkpoint.py --check-only --plan ...`.
  Preserve verified completed stages when a later stage fails. Treat a corrupt
  checkpoint as a validation failure and investigate the affected boundary
  before restarting a build.
- For publication-code changes without a pending real release, exercise complete
  synthetic batches and the changed runtime/serialization boundaries first;
  do not download every production dataset just to validate source changes.
  Run `uv run python scripts/publication_runtime_check.py` before pushing.
  Finish focused positive/negative checks before freezing the final head, then
  push that revision once when authorized. These checks are runs; commit a test
  from one only under the Tests rules above. Read-only evidence
  updates do not need new commits or GHA runs. Existing production ownership,
  required checks and protected publication authority remain in force.
- Treat the Git index and commit history as user-owned state.
- `.github/CODEOWNERS` routes all repository changes to `@jonaraphael` as the
  sole owner. This is only enforceable when GitHub branch protection or rulesets
  require CODEOWNER review before merge.
- Never stage, unstage, commit, amend, reset, restore, or otherwise mutate the
  Git index/history unless the user explicitly asks for that exact Git
  operation.
- For manual dataset add/update/upload/publish/delete requests, the requested
  reviewed mutation workflow includes creating a focused branch, staging only
  related repo metadata and workflow files, committing, pushing, and opening a
  PR that requests review from `jonaraphael`, unless `jonaraphael` is also the
  PR author or the user asks to stop before PR. Every canonical object
  promotion or deletion must be represented in an explicit PR with a checked-in
  immutable document under `.github/dataset-plans/` and matching readable publish
  or delete fences. Use `publishing_concierge.py render-pr` or
  `reviewed_dataset_plan.py prepare`; see `.github/dataset-plans/README.md`.
  Approval must target the exact head containing the document; merged body edits
  cannot change authority. The automatic canonical mutation path runs only after
  that PR merges to `main`; a merged PR must have an approved review from
  `jonaraphael`, except self-authored `jonaraphael` PRs are treated as
  restricted self-acceptance after merge. Do not promote or delete canonical
  objects through standalone workflow dispatch, single-object fallback inputs,
  or any other path that is not tied to an explicit PR. If GitHub blocks the
  reviewer request because `jonaraphael` authored the PR, record that in the PR.
  This exception does not permit staging unrelated files, amending history,
  applying Terraform, or mutating canonical GCS objects from a local terminal.
- Run `uv run ruff check .` before every commit. When committing is explicitly
  requested, use `repo-alert-commit-messages` before creating the commit.
- For concurrent PR work, follow [agent integration](docs/agent-integration.md):
  declare one final integration/recovery owner, related PR dependencies, and
  overlapping files. Finish prerequisites, merge current main when required,
  and freeze the committed head before full preflight. Use focused checks while
  editing. The local preflight slot is exclusive; use `--wait` to queue
  on a busy slot, never treat waiting as a passing check. Do not edit or commit
  in a validating checkout.
  Follow-ups must refresh live PR/run identity and stop acting on completed or
  superseded work. Do not take over another chat without human authorization.
- Before pushing, run `uv run ruff check .` and focused positive/negative checks
  for the changed boundaries. Fix failures, empty collection and unexpected
  relevant skips. Commit a test from these checks only under the Tests rules. Commit and push only when authorized. GitHub `ci-ready`
  independently validates the prospective merge and remains authoritative;
  full local preflight is an optional diagnostic, not a first-push gate.
- To reproduce hosted validation locally, use
  `uv run python scripts/ci_preflight.py --wait --base <current-main-sha> --head <head-sha>`
  from a clean checkout with full history. `--since <validated-sha>` reuses
  compatible local coverage; contract/toolchain changes select the full run.
  Read `docs/ci-preflight.md` for pinned tools and evidence. Preflight remains
  isolated and must not modify unrelated working-tree or index state. Local
  evidence never grants hosted validation or production authority.

## When To Ask For Human Input

Ask before:

- Creating a new top-level category.
- Making a dataset public.
- Deleting or moving existing releases.
- Changing canonical format standards.
- Granting broad write permissions.
- Introducing a second IaC framework.
- Renaming an existing asset slug.
- Making an incompatible schema change to a widely used asset.
- Using unsafe overwrite behavior outside `_scratch/`.

Do not ask before making routine template/docs corrections that clearly follow
this file and the relevant focused docs.

## Completion Criteria

A task is complete when:

- Files are in the correct repo or bucket location.
- Remote writes were done with safe preconditions or explicitly documented as
  unsafe.
- README/catalog/templates are updated when relevant.
- For manual dataset uploads, approved canonical artifacts have been built or a
  specific blocker to building them has been reported. A lone `_scratch/`
  upload of the provided source file is not complete unless the user explicitly
  requested only scratch staging.
- For a new asset slug or meaningful dataset release, any dataset upload
  announcement that was sent, skipped, or uncertain is reported without blocking
  otherwise complete commit or publish work.
- If a requested commit adds exceptional, broad-use new repository
  functionality, the committing agent generated and appended any warranted
  fenced `repo-alert` block without asking the human to decide. Default to no
  repo-alert block for routine fixes, maintenance, alert tuning, or docs.
- The PR or final response lists changed files and remote paths.
- Any opened dataset publish PR requests review from `jonaraphael`, or records
  the GitHub self-review block when `jonaraphael` is the author, and includes the
  staged `_scratch/pending-publishes/` source URIs, source generations, intended
  canonical destination URIs, destination-generation expectations, and validation
  performed. If the PR is expected to promote data after merge, it must include a
  checked-in immutable plan document and a matching fenced
  `shared-datasets-publish-plan` JSON block matching the staged objects
  and generation preconditions.
- Any opened dataset deletion PR requests review from `jonaraphael`, or records
  the GitHub self-review block when `jonaraphael` is the author, and includes
  exact target object URIs, current generations, rationale, consumer impact,
  replacement/deprecation state, a checked-in immutable plan document, and a
  matching fenced `shared-datasets-delete-plan` JSON
  block. Prefix, wildcard, and generation-less deletes are not valid.
- Commands run or validation performed are stated.
- Any uncertainty is explicitly called out.

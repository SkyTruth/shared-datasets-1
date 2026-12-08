import json
import re
import shutil
import subprocess
from graphlib import TopologicalSorter
from functools import cache
from pathlib import Path

import pytest

from scripts.ci_contract import ALWAYS, DEPLOYMENTS, rollout_holds, select_deployments, resolve_selection
from scripts.ci_preflight import suite_commands
from workflow_helpers import load_workflow, workflow_triggers, workflow_steps_by_name

ROOT = Path(__file__).resolve().parents[1]


def test_usage_hold_does_not_allow_unrelated_deployment_targets():
    hold = dict(owner='jonaraphael', reason='review', expires_at='2099-01-01T00:00:00Z')
    assert rollout_holds({'dataset_usage': hold}) == ('dataset_usage',)
    with pytest.raises(ValueError, match='rollout holds must map'):
        rollout_holds({'scratch_cleanup_iam': hold})


def test_representative_executor_override_still_discovers_new_content_producers(tmp_path):
    root = tmp_path / 'source'
    for name in ('.github', 'scripts', 'terraform', 'ingestion', 'services', 'catalog', 'api'):
        shutil.copytree(ROOT / name, root / name,
                        ignore=shutil.ignore_patterns('.terraform', '__pycache__', 'node_modules'))
    workflow = root / '.github/workflows/ingestion-deploy.yml'
    with workflow.open('a') as stream:
        stream.write('\n  fixture-content:\n    steps:\n    - run: python scripts/new_content.py\n')
    (root / 'scripts/new_content.py').write_text('CONTENT = True\n')
    assert set(select_deployments(['scripts/new_content.py'], root=root)) == {
        'mpatlas', 'eamlis', 'wdpa', 'sea_ice', 'dataset_usage'}


def test_every_tracked_path_validates_all_images_consumed_by_selected_deployments():
    # Enumerate the repository, rather than maintaining examples of IaC paths.
    # This independent map is the actual tested-image deployment contract.
    images = {
        "mpatlas": "mpatlas-monthly", "eamlis": "eamlis-monthly", "wdpa": "wdpa-monthly",
        "sea_ice": "sea-ice-daily", "catalog_viewer": "catalog-viewer",
        "dataset_usage": "dataset-usage", "cron_alert_policy": "monitoring-slack",
    }
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0")
    for path in filter(None, paths):
        required = {images[target] for target in select_deployments([path]) if target in images}
        if required:
            plan = resolve_selection([path])
            assert "production-images" in plan["suites"], path
            assert required <= set(plan["production_image_targets"]), path


def test_sdk_packaged_readme_runs_release_policy_before_merge(tmp_path):
    paths = ["api/typescript/README.md"]
    suites = resolve_selection(paths)["suites"]
    assert {"sdk-node22", "sdk-node24"} <= set(suites)
    # Exercise the selected SDK command against real Git snapshots. An unchanged
    # package version must reject changed packaged documentation.
    from test_ci_preflight import fixture_repo

    source, git = fixture_repo(tmp_path)
    package = source / "api/typescript"
    package.mkdir(parents=True, exist_ok=True)
    for filename in ("package.json", "package-lock.json", "scripts/release-policy.mjs"):
        destination = package / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT / "api/typescript" / filename).read_bytes())
    (package / "README.md").write_text("Original documentation\n")
    git("add", ".")
    git("commit", "-m", "SDK package")
    base = git("rev-parse", "HEAD")
    (package / "README.md").write_text("Changed package contents\n")
    git("add", ".")
    git("commit", "-m", "Change README without bump")
    command, cwd = suite_commands("sdk-node22", source, {"base": base, "tested_sha": "HEAD"}, tmp_path)[0]
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    assert result.returncode != 0
    assert "SDK package content changed" in result.stderr


@pytest.mark.parametrize("paths", [None, ["unknown/component"], ["docs/ci-reliability.md"], ["tests/test_publication.py"], [".github/workflows/ci.yml"]])
def test_broad_validation_never_authorizes_unrelated_deployments(paths):
    assert select_deployments(paths) == []
    assert ALWAYS <= set(resolve_selection(paths)["suites"])


@pytest.mark.parametrize("job", ["mpatlas_monthly", "eamlis_monthly", "sea_ice_daily", "wdpa_monthly", "dataset_usage"])
def test_ingestion_readme_changes_do_not_launch_production_jobs(job):
    path = f"ingestion/{job}/README.md"
    assert select_deployments([path]) == []
    assert set(resolve_selection([path])["suites"]) == ALWAYS


@pytest.mark.parametrize("path,target", [("ingestion/eamlis_monthly/run.py", "eamlis"), ("ingestion/sea_ice_daily/run.py", "sea_ice"), ("ingestion/wdpa_monthly/Dockerfile", "wdpa")])
def test_runtime_release_does_not_select_iam_syncs(path, target):
    assert set(select_deployments([path])) == {target}


@pytest.mark.parametrize("path", ["services/catalog_viewer/run.py", "services/feature_preview_service/run.py",
    "services/http_base.py", "services/__init__.py", "api/python/src/skytruth_shared_datasets/client.py", "scripts/compare_releases.py"])
def test_viewer_runtime_does_not_redeploy_usage_collector(path):
    selected = select_deployments([path, "terraform/README.md"])
    assert "dataset_usage" not in selected
    assert set(selected) == ({"eamlis", "wdpa", "catalog_viewer"} if path == "scripts/compare_releases.py" else {"catalog_viewer"})


@pytest.mark.parametrize("path,targets", [
    ("scripts/pmtiles_zoom.py", {"mpatlas", "eamlis", "wdpa", "sea_ice"}),
    ("scripts/slack_notify.py", {"mpatlas", "eamlis", "wdpa", "sea_ice"}),
    ("scripts/catalog_csv.py", {"eamlis", "wdpa", "dataset_usage"}),
    ("scripts/feature_metadata_translation_reuse.py", {"eamlis", "wdpa"}),
    ("catalog/feature-identity-resolutions/wdpa.json", {"wdpa", "sea_ice"}),
    ("docs/assets/ims-sea-ice-extent.md", {"sea_ice"}),
])
def test_image_copies_are_release_and_native_validation_dependencies(path, targets):
    assert set(select_deployments([path])) == targets
    assert {"geospatial-integration", "production-images"} <= set(resolve_selection([path])["suites"])


def test_catalog_metadata_updates_do_not_redeploy_consumers_but_contract_changes_do():
    before = "asset_slug,title,canonical_path,translation_locales,translation_fields,access_tier,status,has_pmtiles,available_formats\neamlis-abandoned-mine-land-inventory,Original,gs://skytruth-shared-datasets-1/example/latest/a.fgb,es,PA_NAME,public,active,true,fgb;pmtiles\n"
    path = ["catalog/shared-datasets-catalog.csv"]
    assert select_deployments(path, catalog_snapshots=(before, before.replace("Original", "Updated"))) == []
    assert set(select_deployments(path, catalog_snapshots=(before, before.replace(",es,", ",es;fr,")))) == {"eamlis"}
    assert select_deployments(path, catalog_snapshots=(before, before.replace("/example/", "/new-prefix/"))) == ["pmtiles_cdn", "dataset_usage"]
    assert "catalog_viewer" not in select_deployments(path, catalog_snapshots=(before, before.replace("/example/", "/new-prefix/")))
    assert "catalog_viewer" in select_deployments(path + ["scripts/compare_releases.py"], catalog_snapshots=(before, before))


def test_catalog_snapshot_uncertainty_and_duplicate_slugs_cannot_suppress_validation():
    path = ["catalog/shared-datasets-catalog.csv"]
    assert set(select_deployments(path)) == {"eamlis", "wdpa", "pmtiles_cdn", "dataset_usage"}
    duplicate = "asset_slug,title\nwdpa-marine,One\nwdpa-marine,Two\n"
    with pytest.raises(ValueError, match="unique nonempty"):
        select_deployments(path, catalog_snapshots=(duplicate, duplicate))


@pytest.mark.parametrize("paths", [["terraform/envs/prod/preview_terraform_iam.tf"],
    [".github/workflows/prod-terraform-target-apply.yml"], ["scripts/deployment_permissions.py"]])
def test_pr_validation_checks_all_offline_deployment_contracts_without_credentials(paths):
    plan = {"base": "base", "tested_sha": "head", "changed_paths": paths, "deployments": []}
    commands = [args for args, _ in suite_commands("tests-control-plane", ROOT, plan, ROOT)]
    gate = next(args for args in commands if "scripts/release_contracts.py" in args)
    assert gate[-2:] == ["--target", "all"]
    assert sum(args[-1:] == ["validate"] for args in commands) == 2
    assert any("scripts/terraform_target_contracts.py" in args for args in commands)
    assert not any("gcloud" in args or "apply" in args for args in commands)


def test_all_automatic_deployment_callers_require_ci_ready_and_pass_the_exact_tested_sha():
    workflow = load_workflow(ROOT / ".github/workflows/ci.yml")
    jobs = workflow["jobs"]
    assert "production-images" in jobs["ci-ready"]["needs"]
    for target in DEPLOYMENTS:
        job = jobs[target.replace("_", "-")]
        assert "ci-ready" in job["needs"]
        assert "!failure()" in job["if"]
        assert "fromJSON(needs.ci-ready.outputs.delivery || '{}')." in job["if"]
        assert job["with"]["executor_sha"] == "${{ needs.ci-ready.outputs.tested_sha }}"
        assert "concurrency" not in job  # Mutating leaf owns the one production state lock.
        callee = load_workflow(ROOT / job["uses"].removeprefix("./"))
        assert "push" not in workflow_triggers(callee)
        assert {"executor_sha", "source_run_id", "source_run_attempt"} <= set(workflow_triggers(callee)["workflow_call"]["inputs"])
    for target in ("eamlis", "wdpa", "sea-ice"):
        assert "ingestion-iam" in jobs[target]["needs"]
    for target in ("eamlis", "wdpa", "sea-ice", "catalog-viewer"):
        assert "artifact-registry-iam" in jobs[target]["needs"]
    publisher = jobs["publish-reviewed-dataset"]
    assert "pmtiles-cdn" in publisher["needs"]
    assert "fromJSON(needs.ci-ready.outputs.delivery || '{}').publish-reviewed-dataset" in publisher["if"]
    assert "!failure()" in publisher["if"]


@pytest.mark.parametrize("sdk_selected", [False, True])
def test_sdk_caller_consumes_emitted_plan_selection_after_the_gate(tmp_path, sdk_selected):
    from test_ci_preflight import fixture_repo, emit_plan

    root, git = fixture_repo(tmp_path)
    base = git("rev-parse", "HEAD")
    source = root / ("api/typescript/src/index.ts" if sdk_selected else "docs/example.md")
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text((source.read_text() if source.exists() else "") + "\n// fixture change\n")
    git("add", ".")
    git("commit", "-m", "SDK selection")
    plan, outputs = emit_plan(root, base, tmp_path)
    workflow = load_workflow(ROOT / ".github/workflows/ci.yml")
    selector = workflow["jobs"]["geospatial-changes"]["outputs"]["sdk"]
    suite = re.fullmatch(r"\$\{\{ steps.plan.outputs.([\w-]+) }}", selector)[1]
    assert (outputs[suite] == "true") is ("sdk-node24" in plan["suites"]) is sdk_selected
    caller = workflow["jobs"]["typescript-sdk"]
    assert caller["needs"] == "ci-ready"
    assert "uses" not in caller and "id-token" not in caller["permissions"]
    assert caller["permissions"]["actions"] == "write"
    step = caller["steps"][0]
    assert "gh workflow run publish-typescript-sdk.yml --ref main" in step["run"]
    assert step["env"]["EXECUTOR_SHA"] == "${{ needs.ci-ready.outputs.tested_sha }}"
    values = {"github.event_name": "push", "github.ref": "refs/heads/main",
              "needs.ci-ready.result": "success", "needs.geospatial-changes.outputs.sdk": outputs[suite]}
    assert condition_result(caller, values) is sdk_selected
    for key, value in [("github.event_name", "pull_request"), ("github.ref", "refs/heads/feature"),
                       ("needs.ci-ready.result", "failure"), ("needs.ci-ready.result", "skipped")]:
        assert condition_result(caller, values | {key: value}) is False


def test_bucket_cors_owner_precedes_logging_without_a_deployment_cycle():
    jobs = load_workflow(ROOT / '.github/workflows/ci.yml')['jobs']
    order = list(TopologicalSorter({
        name: [needs] if isinstance(needs := job.get('needs', []), str) else needs
        for name, job in jobs.items()
    }).static_order())
    assert order.index('pmtiles-cdn') < order.index('dataset-usage')
    assert 'needs.dataset-usage' not in jobs['pmtiles-cdn']['if']


@cache
def delivery_jobs():
    return load_workflow(ROOT / ".github/workflows/ci.yml")["jobs"]


def condition_result(job, values, *, cancelled=False):
    """Evaluate the fixed three-part scheduling contract, with no expression parser.

    Exact expression equality below binds the truth table to the checked-in job.
    GitHub failure() covers transitive ancestors; skipped jobs are not failures.
    """
    from scripts.ci_contract import delivery_outputs, delivery_condition, DELIVERY_FILTERS
    jobs = delivery_jobs()
    caller, = [name for name, row in jobs.items() if row == job]
    assert job["if"] == delivery_condition(caller)
    plan = {'deployments': [target for target in DEPLOYMENTS if values.get(f'needs.geospatial-changes.outputs.{target}') == 'true'],
            'readiness_targets': ['sea_ice'] if values.get('needs.geospatial-changes.outputs.deployment_readiness') == 'true' else [],
            'suites': ['sdk-node22'] if values.get('needs.geospatial-changes.outputs.sdk') == 'true' else [],
            'sdk_release_needed': values.get('needs.geospatial-changes.outputs.sdk') == 'true'}
    delivery = json.loads(json.dumps(delivery_outputs(plan, values['github.event_name'], values['github.ref'])))
    ancestors = set()
    pending = [caller]
    while pending:
        needs = jobs[pending.pop()].get('needs', [])
        for parent in ([needs] if isinstance(needs, str) else needs):
            if parent not in ancestors:
                ancestors.add(parent)
                pending.append(parent)
    results = {values.get(f'needs.{parent}.result', 'success') for parent in ancestors}
    direct = jobs[caller].get('needs', [])
    direct_results = {values.get(f'needs.{parent}.result', 'success') for parent in ([direct] if isinstance(direct, str) else direct)}
    selected = caller not in DELIVERY_FILTERS or values.get('needs.dataset-mutation-selection.outputs.' + DELIVERY_FILTERS[caller]) == 'true'
    # failure() sees every ancestor; contains(needs.*.result, 'cancelled') sees direct needs.
    return bool(not cancelled and 'failure' not in results and 'cancelled' not in direct_results
                and values['needs.ci-ready.result'] == 'success' and delivery[caller] and selected)


@pytest.mark.parametrize("paths,expected", [
    ([], set()),
    (["docs/ci-preflight.md"], set()),
    ([".github/workflows/ci.yml", "tests/test_ci_deployments.py"], set()),
    (["ingestion/mpatlas_monthly/run.py"], {"mpatlas"}),
    (["ingestion/wdpa_monthly/run.py"], {"wdpa"}),
    (["ingestion/wdpa_monthly/run.py", "terraform/README.md"], {"wdpa"}),
    (["ingestion/wdpa_monthly/run.py", "ingestion/eamlis_monthly/run.py"],
     {"wdpa", "eamlis"}),
    (["ingestion/wdpa_monthly/run.py", "terraform/envs/prod/wdpa_monthly.tf"],
     {"wdpa"}),
    (["terraform/envs/prod/mpatlas_monthly.tf"],
     {"mpatlas", "ingestion_iam"}),
])
def test_plan_outputs_drive_only_selected_callers_with_optional_ancestors_skipped(tmp_path, monkeypatch, paths, expected):
    from test_ci_preflight import fixture_repo, emit_plan

    jobs = load_workflow(ROOT / ".github/workflows/ci.yml")["jobs"]
    root, git = fixture_repo(tmp_path)
    base = git("rev-parse", "HEAD")
    for path in paths:
        destination = root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text((destination.read_text() if destination.exists() else "") + "\n# fixture change\n")
    git("add", ".")
    git("commit", "--allow-empty", "-m", "selected changes")
    plan, outputs = emit_plan(root, base, tmp_path)
    assert set(plan["deployments"]) == expected
    values = {
        "github.event_name": "push", "github.ref": "refs/heads/main",
        **{f"needs.geospatial-changes.outputs.{key}": value for key, value in outputs.items()},
        **{f"needs.{name}.result": "success" if name.replace("-", "_") in expected else "skipped"
           for name in jobs},
        "needs.ci-ready.result": "success", "needs.geospatial-changes.result": "success",
    }
    # Selected runtime jobs must run while unrelated and unselected IAM jobs skip.
    assert values["needs.dataset-usage.result"] == ("success" if "dataset_usage" in expected else "skipped")
    for target in DEPLOYMENTS:
        assert condition_result(jobs[target.replace("_", "-")], values) is (target in expected)


@pytest.mark.parametrize("target", ["catalog-viewer", "dataset-usage", "cron-alert-policy"])
def test_nested_iam_bootstraps_use_the_same_infrastructure_selection(target):
    caller = load_workflow(ROOT / ".github/workflows/ci.yml")["jobs"][target]
    assert caller["with"]["sync_iam"] == "${{ contains(fromJSON(needs.ci-ready.outputs.bootstrap || '[]'), '" + target.replace('-', '_') + "') }}"
    workflow = load_workflow(ROOT / caller["uses"].removeprefix("./"))
    assert workflow_triggers(workflow)["workflow_call"]["inputs"]["sync_iam"] == {"required": True, "type": "boolean"}
    if target == "catalog-viewer":
        steps = workflow["jobs"]["bootstrap"]["steps"]
        start = next(i for i, step in enumerate(steps) if step.get("name") == "Verify existing project IAM bootstrap authority")
        end = next(i for i, step in enumerate(steps) if step.get("name") == "Terraform apply Secret Manager IAM bootstrap") + 1
        assert workflow["jobs"]["ready"]["needs"] == ["prepare", "bootstrap"]
        assert "Verify catalog-viewer live dependencies" in workflow_steps_by_name(workflow, "ready")
        assert "(github.event_name == 'workflow_dispatch' || inputs.sync_iam)" in workflow['jobs']['bootstrap']['if']
        assert all('if' not in step for step in steps[start:end])
        return
    from scripts import deployment_receipt_contracts
    assert deployment_receipt_contracts.boundaries(ROOT) == []


@pytest.mark.parametrize("declared", [True, False])
def test_plan_rejects_an_iam_prerequisite_without_its_declaration(tmp_path, monkeypatch, declared):
    from scripts import ci_contract as contract
    prod = tmp_path / "terraform/envs/prod"
    prod.mkdir(parents=True)
    (prod / "iam.tf").write_text('resource "google_project_iam_custom_role" "reader" {}' if declared else '')
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github/terraform-targets.json").write_text(json.dumps({"schema_version": 1, "workflows": {}, "targets": {
        "sync/prepare": {"workflow": "fixture.yml", "resources": [], "prerequisites": ["google_project_iam_custom_role.reader"]}}}))
    monkeypatch.setattr(contract, "ROOT", tmp_path)
    contract.deployment_paths.cache_clear()
    try:
        if declared:
            contract.deployment_paths()
        else:
            with pytest.raises(ValueError, match="IAM prerequisite has no Terraform declaration"):
                contract.deployment_paths()
    finally:
        contract.deployment_paths.cache_clear()

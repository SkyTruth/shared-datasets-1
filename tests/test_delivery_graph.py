"""A single registry and uniform status conditions preserve deployment admission."""
import json
from pathlib import Path

import pytest
import yaml

from scripts import deployment_receipt_contracts as receipts
from scripts import deployment_revision as revisions, workflow_failure_alert as alerts
from scripts.terraform_target_contracts import registry
from workflow_helpers import terraform_environment

ROOT = Path(__file__).resolve().parents[1]


def test_identity_sync_exports_a_bounded_propagation_barrier(tmp_path):
    # Exercise the registry CLI/environment transport consumed by the apply job.
    environment = terraform_environment(tmp_path, {
        'sync_name': 'Artifact Registry writer binding sync', 'caller_workflow': 'artifact-registry-iam-sync.yml',
    })
    seconds = int(environment['POST_APPLY_WAIT_SECONDS'])
    assert seconds == 120
    workflow = yaml.safe_load((ROOT / '.github/workflows/prod-terraform-target-apply.yml').read_text())
    sync, propagation = workflow['jobs']['sync'], workflow['jobs']['propagation']
    # The claim computes the wait: full after a changing plan, else the rest of the previous attempt's window.
    assert sync['outputs']['wait_seconds'] == "${{ steps.revision.outputs.propagation_seconds || '0' }}"
    claim = next(step for step in sync['steps'] if step.get('id') == 'revision')
    assert '--propagation-window "$POST_APPLY_WAIT_SECONDS"' in claim['run']
    assert '--plan-json "$RUNNER_TEMP/target-apply.tfplan.json"' in claim['run']
    apply_index = next(index for index, step in enumerate(sync['steps']) if step['name'] == 'Terraform apply')
    assert sync['steps'].index(claim) < apply_index
    assert propagation['needs'] == 'sync'
    assert propagation['if'] == "${{ !cancelled() && !failure() && needs.sync.result == 'success' && needs.sync.outputs.applied == 'true' && fromJSON(needs.sync.outputs.wait_seconds) > 0 }}"
    assert propagation['steps'][0]['env']['WAIT_SECONDS'] == '${{ needs.sync.outputs.wait_seconds }}'
    assert propagation['steps'][0]['run'] == 'sleep "$WAIT_SECONDS"'
    assert 0 < seconds < propagation['timeout-minutes'] * 60
    assert propagation['permissions'] == {}
    assert not {'environment', 'concurrency'} & propagation.keys()


@pytest.mark.parametrize('prepare,result,applied,seconds,cancelled,expected', [
    ('skipped', 'success', 'true', 120, False, True),
    ('success', 'success', 'true', 30, False, True),
    ('skipped', 'success', 'true', 0, False, False),
    ('skipped', 'success', 'false', 120, False, False),
    ('skipped', 'failure', 'true', 120, False, False),
    ('skipped', 'cancelled', 'true', 120, False, False),
    ('skipped', 'skipped', 'true', 120, False, False),
    ('failure', 'success', 'true', 120, False, False),
    ('skipped', 'success', 'true', 120, True, False),
])
def test_propagation_admission_preserves_the_wait_after_skipped_preparation(prepare, result, applied, seconds, cancelled, expected):
    job = yaml.safe_load((ROOT / '.github/workflows/prod-terraform-target-apply.yml').read_text())['jobs']['propagation']
    expression = job['if'].removeprefix('${{').removesuffix('}}').strip()
    # GitHub applies success() across the dependency chain unless a status
    # function overrides it. A deliberately skipped prepare must not skip wait.
    default_success = prepare == result == 'success'
    explicit_status = any(function in expression for function in ('cancelled()', 'failure()', 'always()', 'success()'))
    values = {'!cancelled()': not cancelled, '!failure()': prepare != 'failure' and result != 'failure',
              'needs.sync.result': result, 'needs.sync.outputs.applied': applied,
              'fromJSON(needs.sync.outputs.wait_seconds)': seconds}
    for key, value in values.items():
        expression = expression.replace(key, repr(value))
    actual = (explicit_status or default_success) and eval(expression.replace('&&', ' and '), {'__builtins__': {}})
    assert bool(actual) == expected


@pytest.mark.parametrize('target,expected_signer', [
    ('catalog-viewer', 'catalog-viewer-deploy.yml'),
    ('pmtiles-cdn', 'pmtiles-cdn-sync.yml'),
    ('dataset-usage', 'ingestion-deploy.yml'),
])
def test_merge_receipt_signers_after_plain_revert_window(target, expected_signer):
    from unittest.mock import Mock
    api = Mock()
    api.get.return_value = {'id': 13, 'run_attempt': 1, 'head_sha': 'a' * 40, 'referenced_workflows': [{
        'path': 'SkyTruth/shared-datasets-1/.github/workflows/ingestion-deploy.yml@refs/heads/main',
        'sha': 'a' * 40, 'ref': 'refs/heads/main',
    }]}
    assert revisions.receipt_signer(api, 'SkyTruth/shared-datasets-1', target, 13, 1) == '.github/workflows/' + expected_signer


def test_registry_migration_preserves_all_signed_and_historical_routing_facts():
    expected = json.loads((ROOT / 'tests/fixtures/deployment-registry-contract.json').read_text())
    assert revisions.TARGET_WORKFLOWS == expected['records']
    assert {key: sorted(value) for key, value in alerts.WORKFLOW_EVENTS.items()} == {
        **expected['events'], 'python-sdk.yml': ['workflow_run'], 'resolve-workflow-alert.yml': ['workflow_dispatch']}
    assert sorted(alerts.PUBLICATION_JOBS) == expected['publication_jobs']
    assert {name: row['prerequisites'] for name, row in registry().items()} == expected['prerequisites']
    # Preserve the historical retirements and recognize the rejected reader's
    # absent address, retained by the writer solely for static ownership.
    expected_retired = {**expected['retired_resources'], 'Artifact Registry writer binding sync': [
        'google_storage_bucket_iam_member.github_readonly_object_viewer_scoped']}
    assert {name: row['retired_resources'] for name, row in registry().items() if 'retired_resources' in row} == expected_retired
    assert registry()['Artifact Registry writer binding sync']['block_deletes'] is True
    assert not (ROOT / 'terraform/iam-plan-prerequisites.json').exists()
    assert 'record_workflows' not in json.loads((ROOT / '.github/terraform-targets.json').read_text())
    exceptions = registry(section='selection_exceptions')
    assert not any(name.endswith(('/approval.py', '/restore.py')) for name in exceptions)


@pytest.mark.parametrize('defect', ['producer-event', 'producer-ref', 'producer-success', 'failure', 'cancelled', 'cancelled-needs', 'lookup', 'needs'])
def test_delivery_write_tokens_require_exact_main_output_and_caller_guards(tmp_path, defect):
    document = yaml.safe_load((ROOT / '.github/workflows/ci.yml').read_text())
    directory = tmp_path / '.github/workflows'
    directory.mkdir(parents=True)
    path = directory / 'ci.yml'
    path.write_text(yaml.safe_dump(document))
    assert receipts.permissions(tmp_path) == []
    jobs = document['jobs']
    if defect.startswith('producer-'):
        clause = {'producer-event': "github.event_name == 'push' && ", 'producer-ref': "github.ref == 'refs/heads/main' && ",
                  'producer-success': "job.status == 'success' && "}[defect]
        jobs['ci-ready']['outputs']['delivery'] = jobs['ci-ready']['outputs']['delivery'].replace(clause, '')
    elif defect == 'needs':
        jobs['mpatlas']['needs'] = ['geospatial-changes']
    else:
        clause = {'failure': '!failure() && ', 'cancelled': '!cancelled() && ', 'cancelled-needs': "!contains(needs.*.result, 'cancelled') && ",
                  'lookup': '.mpatlas'}[defect]
        jobs['mpatlas']['if'] = jobs['mpatlas']['if'].replace(clause, '.wdpa' if defect == 'lookup' else '')
    path.write_text(yaml.safe_dump(document))
    assert any('PR-capable validation' in error for error in receipts.permissions(tmp_path))

"""Round-seven deploy regressions at the workflow and HTTP boundaries."""
from __future__ import annotations

import copy
import io
import os
from pathlib import Path
import subprocess
import urllib.error
from unittest.mock import Mock

import pytest

from scripts import deployment_permissions as permissions
from scripts import terraform_plan_allowlist as allowlist
from workflow_helpers import load_workflow

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://cloudresourcemanager.googleapis.com/v1/projects/shared-datasets-1:testIamPermissions'


def test_usage_two_runs_keep_target_ownership_until_exact_image_verification(tmp_path):
    ci = load_workflow(ROOT / '.github/workflows/ci.yml')['jobs']
    wrapper = load_workflow(ROOT / '.github/workflows/dataset-usage-deploy.yml')
    shared = load_workflow(ROOT / '.github/workflows/ingestion-deploy.yml')['jobs']
    # Schedule B at every A job boundary, including the apply/verify boundary.
    # A split caller releases the wrapper queue there and admits B's apply.
    call = ci['dataset-usage']
    phases = ['apply'] if call.get('with', {}).get('stage') == 'apply' else ['apply', 'verify']
    assert wrapper['concurrency'] == {'group': 'deployment-dataset-usage', 'queue': 'max', 'cancel-in-progress': False}
    trace, live = [], ''
    images = {run: 'image@sha256:' + run.lower() * 64 for run in ('A', 'B')}
    fake = tmp_path / 'gcloud'
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$LIVE_IMAGE"\n')
    fake.chmod(0o755)
    guard = next(s['run'] for s in shared['verify']['steps'] if s.get('name') == 'Confirm deployed digest')
    schedule = [(run, phase) for run in ('A', 'B') for phase in phases]
    if phases == ['apply']:
        schedule += [('A', 'verify'), ('B', 'verify')]
    for run, phase in schedule:
        trace.append(f'{run}.{phase}')
        if phase == 'apply':
            live = images[run]
        else:
            result = subprocess.run(['bash', '-euo', 'pipefail', '-c', guard], cwd=ROOT,
                                    env={**os.environ, 'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'],
                                         'LIVE_IMAGE': live, 'IMAGE': images[run], 'TARGET': 'dataset-usage',
                                         'REGION': 'us-central1', 'GOOGLE_CLOUD_PROJECT': 'shared-datasets-1'},
                                    capture_output=True, text=True)
            assert result.returncode == 0, (trace, result.stderr)
    assert trace == ['A.apply', 'A.verify', 'B.apply', 'B.verify']
    # IAM reads the existing bucket independently; the rollout keeps its queue.
    assert call['uses'] == './.github/workflows/dataset-usage-deploy.yml'
    assert 'dataset-usage-rollout' not in ci
    assert 'concurrency' not in call and 'runs-on' not in call
    for name in ('ingestion-iam', 'scratch-cleanup-iam'):
        assert 'dataset-usage' not in ci[name]['needs']
        assert 'needs.dataset-usage.result' not in ci[name]['if']
    # A foreign live image still fails: serialization must not weaken the guard.
    rejected = subprocess.run(['bash', '-euo', 'pipefail', '-c', guard], cwd=ROOT,
                              env={**os.environ, 'PATH': str(tmp_path) + os.pathsep + os.environ['PATH'],
                                   'LIVE_IMAGE': images['B'], 'IMAGE': images['A'], 'TARGET': 'dataset-usage',
                                   'REGION': 'us-central1', 'GOOGLE_CLOUD_PROJECT': 'shared-datasets-1'}, capture_output=True)
    assert rejected.returncode != 0


def test_shared_rollout_uses_signed_claim_then_exact_canary_without_an_intermediate_phase():
    document = load_workflow(ROOT / '.github/workflows/ingestion-deploy.yml')
    inputs = document['on']['workflow_call']['inputs']
    assert not {'stage', 'deployment_id', 'image'} & set(inputs)
    verify = document['jobs']['verify']
    assert verify['needs'] == ['prepare', 'apply']
    assert verify['env']['IMAGE'] == '${{ needs.prepare.outputs.image }}'
    barrier = next(s for s in verify['steps'] if s.get('name') == 'Require successful signed apply')
    assert barrier['run'].strip() == 'test "$APPLY_RESULT" = success && test "$CLAIM_SIGNED" = success'
    apply = document['jobs']['apply']['steps']
    assert apply[-1]['name'] == 'Terraform apply'
    assert "steps.claim-receipt.outcome == 'success'" in apply[-1]['if']
    assert not any('--phase applied' in step.get('run', '') for step in apply)


@pytest.mark.parametrize('code', [400, 401, 403, 404, 408, 429])
def test_http_probe_never_retries_client_or_authorization_errors(monkeypatch, code):
    error = urllib.error.HTTPError(URL, code, 'denied', {}, io.BytesIO(b'{"error":{"message":"private-token"}}'))
    transport, pause = Mock(side_effect=error), Mock()
    monkeypatch.setattr(permissions.urllib.request, 'urlopen', transport)
    monkeypatch.setattr(permissions.time, 'sleep', pause)
    with pytest.raises(RuntimeError, match=f'HTTP {code}') as raised:
        permissions.request(URL, ('read',), 'private-token')
    assert 'private-token' not in str(raised.value)
    assert '[REDACTED]' in str(raised.value)
    assert transport.call_count == 1
    pause.assert_not_called()


@pytest.mark.parametrize('field,value', [('cpu', '6'), ('memory', '16Gi'), ('timeout', '50400s')])
def test_wdpa_processing_limits_follow_the_single_terraform_source(tmp_path, monkeypatch, field, value):
    source = (ROOT / 'terraform/envs/prod/wdpa_monthly.tf').read_text()
    old = {'cpu': '4', 'memory': '8Gi', 'timeout': '46800s'}
    source = source.replace(f'"{old[field]}"', f'"{value}"')
    module = tmp_path / 'terraform/envs/prod/wdpa_monthly.tf'
    module.parent.mkdir(parents=True)
    module.write_text(source)
    monkeypatch.setattr(allowlist, 'ROOT', tmp_path)
    values = old | {field: value}
    task = {'timeout': values['timeout'], 'containers': [{'resources': [{'limits': {k: values[k] for k in ('cpu', 'memory')}}]}]}
    after = {'template': [{'template': [task]}]}
    assert 'unexpected WDPA processing limits' not in allowlist.wdpa_errors(after, 'image', 'config')
    broken = copy.deepcopy(after)
    if field == 'timeout':
        broken['template'][0]['template'][0]['timeout'] = old[field]
    else:
        broken['template'][0]['template'][0]['containers'][0]['resources'][0]['limits'][field] = old[field]
    assert 'unexpected WDPA processing limits' in allowlist.wdpa_errors(broken, 'image', 'config')


def test_wdpa_nonliteral_processing_limits_fail_closed(tmp_path, monkeypatch):
    module = tmp_path / 'terraform/envs/prod/wdpa_monthly.tf'
    module.parent.mkdir(parents=True)
    module.write_text((ROOT / 'terraform/envs/prod/wdpa_monthly.tf').read_text().replace('"46800s"', 'var.timeout'))
    monkeypatch.setattr(allowlist, 'ROOT', tmp_path)
    with pytest.raises(ValueError, match='WDPA.*literal'):
        allowlist.wdpa_errors({}, 'image', 'config')


@pytest.mark.parametrize('actions', [['create'], ['delete'], ['delete', 'create']])
def test_wdpa_companion_policy_stays_update_only(actions):
    address = 'google_iam_deny_policy.canonical_destructive_actions[0]'
    blocked = allowlist.blocked_changes(
        {'resource_changes': [{'address': address, 'change': {'actions': actions}}]},
        allowed_exact={address}, allowed_patterns=[], block_deletes=False,
        job_image=(allowlist.JOB_IMAGE_TARGETS['wdpa-monthly'], 'image'),
    )
    assert blocked == [f'{"/".join(actions)} {address}']

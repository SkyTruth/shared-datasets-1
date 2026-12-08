"""Reclassify a real candidate-only episode without replacing its Slack parent."""
import copy
from pathlib import Path
from unittest import mock

import pytest
import yaml

from scripts import deployment_emission as emissions
from scripts import deployment_receipt_contracts as contracts
from scripts import slack_incidents as incidents
from test_slack_incidents import FakeSlack, IDENTITY, SHA, observation, signed_record

OLD_SCOPE = 'deployment:typescript-sdk'
SCOPE = incidents.scope_for_job('candidate', {}, 'publish-typescript-sdk.yml')[0]
RUNS = (38496427534, 38497808852, 38504179673)


@pytest.fixture(params=incidents.alerts.WORKFLOW_NAMES['publish-typescript-sdk.yml'])
def history(tmp_path, monkeypatch, request):
    failures = [observation(scope=OLD_SCOPE, label='typescript-sdk', job_name='candidate',
                            run_id=run_id, job_id=100 + index, time=f'2026-10-14T0{index + 1}:00:00Z')
                for index, run_id in enumerate(RUNS)]
    value = None
    for failure in failures:
        value = incidents.fold(value, failure, IDENTITY)
    value['incident']['id'] = 'SD-DA144B216BD5'
    value['incident']['posts'] = {key: {'state': 'delivered', 'ts': f'1791942827.{index:06d}'}
                                  for index, key in enumerate(incidents.failure_posts(value), 1)}
    parent = value['incident']['posts']['parent']['ts']
    value['incident']['permalink'] = f"https://example.slack.com/archives/{IDENTITY['channel']}/p{parent.replace('.', '')}"
    value['incident']['parent_view_sha256'] = incidents.parent_view_sha256(value)
    record = signed_record()
    record['payload']['state'] = value
    records = [record]
    repo = {'id': 9, 'full_name': incidents.REPOSITORY}
    workflow = {'id': 7, 'path': '.github/workflows/publish-typescript-sdk.yml'}
    runs = {item['run_id']: {'id': item['run_id'], 'name': request.param, 'path': workflow['path'],
                            'workflow_id': 7, 'head_sha': SHA, 'head_branch': 'main', 'event': 'workflow_run',
                            'run_attempt': 1, 'status': 'completed', 'conclusion': 'failure', 'updated_at': item['time'],
                            'repository': repo, 'head_repository': repo} for item in failures}
    jobs = {item['run_id']: [
        {'name': 'candidate', 'id': item['job_id'], 'status': 'completed', 'conclusion': item['conclusion'], 'completed_at': item['time']},
        {'name': 'publish', 'id': item['job_id'] + 1000, 'status': 'completed', 'conclusion': 'skipped'}] for item in failures}
    api = mock.Mock()
    def get(path):
        if path == f'repos/{incidents.REPOSITORY}':
            return repo
        if '/workflows/' in path:
            return workflow
        return runs[int(path.split('/runs/')[1].split('/')[0])]
    api.get.side_effect = get
    def pages(path, field=None):
        if '/runs/' in path:
            return jobs[int(path.split('/runs/')[1].split('/')[0])]
        if path.endswith('/statuses?per_page=100'):
            return [{'id': 12, 'state': 'success', 'description': 'applied'}]
        return records
    api.pages.side_effect = pages
    def post(path, payload):
        if path.endswith('/deployments'):
            created = {**copy.deepcopy(payload), 'id': max(item['id'] for item in records) + 1,
                       'sha': payload['ref'], 'creator': {'login': 'github-actions[bot]'}}
            records.append(created)
            return created
        return {**payload, 'id': 12}
    api.post.side_effect = post
    verifier = mock.Mock()
    monkeypatch.setattr(emissions, 'verify', verifier)
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'outputs'))
    ledger = incidents.Ledger(api, {'id': 500, 'run_attempt': 1, 'head_sha': 'b' * 40}, tmp_path)
    return ledger, record, records, jobs, runs, verifier


def healthy(run_id=RUNS[-1] + 1, **changes):
    value = observation(scope=SCOPE, kind='job', label='candidate', job_name='candidate',
                        run_id=run_id, job_id=300, conclusion='success', sha='b' * 40, time='2026-10-14T04:00:00Z')
    value.update(changes)
    return value


def test_signed_resolved_migration_does_not_resurrect_during_a_later_episode(history):
    ledger, _, _, _, _, _ = history
    prepared = incidents.prepare(ledger, IDENTITY, [healthy()], ancestor=lambda *_: True, success=lambda *_: (None, None))
    incidents.deliver(ledger, prepared, FakeSlack())
    later = healthy(run_id=999, conclusion='failure', time='2026-10-14T05:00:00Z')
    incidents.prepare(ledger, IDENTITY, [later], ancestor=lambda *_: True, success=lambda *_: (None, None))
    states = ledger.load()
    assert list(states) == [SCOPE]
    assert states[SCOPE]['incident']['id'] != 'SD-DA144B216BD5'


def test_migration_accepts_later_confirmed_delivery_metadata_without_changing_known_identity(history):
    ledger, original, records, _, _, _ = history
    state = original['payload']['state']
    state['incident'].update(permalink='', parent_view_sha256=None,
                             posts={'parent': {'state': 'claimed', 'ts': None}})
    migrated = ledger.load()[SCOPE]
    migrated['incident']['posts']['parent'] = {'state': 'delivered', 'ts': '1791942827.000001'}
    migrated['incident']['permalink'] = f"https://example.slack.com/archives/{IDENTITY['channel']}/p1791942827000001"
    ledger.save(migrated, 'claims')
    assert ledger.load()[SCOPE] == migrated
    assert len(records) == 2


@pytest.mark.parametrize('defect', [None, 'write-token', 'oidc', 'publish-command', 'missing-verification', 'extra-writer'])
def test_candidate_read_only_workflow_boundary(defect):
    path = Path(__file__).resolve().parents[1] / '.github/workflows/publish-typescript-sdk.yml'
    workflow = yaml.safe_load(path.read_text())
    candidate = workflow['jobs']['candidate']
    if defect == 'write-token':
        candidate['permissions'] = {'contents': 'write'}
    elif defect == 'oidc':
        candidate['permissions'] = {'id-token': 'write'}
    elif defect == 'publish-command':
        candidate['steps'].append({'run': 'npm publish exact.tgz'})
    elif defect == 'missing-verification':
        candidate['steps'] = [step for step in candidate['steps'] if step.get('id') != 'candidate']
    elif defect == 'extra-writer':
        workflow['jobs']['other'] = {'steps': [{'run': 'npm publish exact.tgz'}]}
    assert bool(contracts.sdk_candidate_read_only(workflow)) == (defect is not None)

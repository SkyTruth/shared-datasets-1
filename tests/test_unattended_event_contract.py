"""Declared producers/events cover every automatic workflow dispatch."""

import pytest

from scripts import slack_incidents as incidents, workflow_failure_alert as alerts
from test_failure_alert_routing import event, source_api


@pytest.mark.parametrize('name', alerts.WORKFLOW_NAMES['publish-typescript-sdk.yml'])
@pytest.mark.parametrize('defect', [None, 'fork', 'branch', 'path', 'obsolete', 'pull_request'])
def test_sdk_dispatch_reaches_exact_job_scope_and_rejects_untrusted_sources(name, defect):
    payload = event(name=name, event='workflow_dispatch', run_attempt=1, head_sha='a' * 40)
    updates = {'path': '.github/workflows/ci.yml'} if defect == 'path' else {'run_attempt': 2} if defect == 'obsolete' else {}
    if defect == 'fork':
        updates['head_repository'] = {'id': 42, 'full_name': 'other/fork'}
    if defect == 'branch':
        updates['head_branch'] = 'feature'
    if defect == 'pull_request':
        payload['workflow_run']['event'] = 'pull_request'
    api = source_api(payload['workflow_run'], **updates)
    api.pages.return_value = [{'id': 456, 'name': 'candidate', 'status': 'completed', 'conclusion': 'failure',
                              'completed_at': '2026-11-05T01:00:00Z'}]
    if defect in {'fork', 'branch', 'path'}:
        with pytest.raises(ValueError, match='trusted main source'):
            incidents.source_observations(api, payload, {})
    else:
        observed = incidents.source_observations(api, payload, {})
        assert bool(observed) is (defect is None)
        if observed:
            assert observed[0]['kind'] == 'job' and observed[0]['job_id'] == 456
            assert observed[0]['scope'] != 'deployment:typescript-sdk'

"""Hosted runner boundaries that must also be reproducible on developer hosts."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from workflow_helpers import load_workflow, workflow_triggers

ROOT = Path(__file__).resolve().parents[1]


def test_premerge_acceptance_is_in_gate_and_binds_real_head():
    jobs = load_workflow(ROOT / '.github/workflows/ci.yml')['jobs']
    job = jobs['ci-ready']
    step = next(s for s in job['steps'] if s.get('name') == 'Owner approval of this exact head required before merge')
    assert job['permissions']['pull-requests'] == 'read'
    assert job['timeout-minutes'] <= 10
    assert 'owner-acceptance' not in jobs
    assert workflow_triggers(load_workflow(ROOT / '.github/workflows/ci.yml'))['pull_request']['types'] == [
        'opened', 'synchronize', 'reopened', 'ready_for_review']
    assert jobs['pr-terraform-plan']['needs'] == 'geospatial-changes'
    assert 'draft' not in step['if']
    for clause in ("github.event_name == 'pull_request'", 'github.event.pull_request.head.repo.full_name == github.repository',
                   "github.event.pull_request.user.login != 'jonaraphael'"):
        assert clause in step['if']
    assert step['env']['EXECUTOR_SHA'] == '${{ github.event.pull_request.head.sha }}'
    assert step['env']['PR_NUMBER'] == '${{ github.event.pull_request.number }}'
    assert 'python -I -S scripts/deployment_revision.py accept --pr-number "$PR_NUMBER"' in step['run']


# download-artifact extracts a single pattern match directly into its path and
# nests multiple matches by artifact name.
PLAN_LAYOUTS = {'single-attempt': ['plan.json'],
                'retried': ['ci-validation-plan-attempt1/plan.json', 'ci-validation-plan-attempt2/plan.json']}


@pytest.mark.parametrize('layout', PLAN_LAYOUTS)
@pytest.mark.parametrize('selection,approval,expected', [([], 9, 0), (['sea_ice'], 0, 0),
    (['sea_ice'], 1, 1), (['sea_ice'], 2, 2), ('malformed', 0, None), (None, 0, None)])
def test_premerge_acceptance_shell_rejects_missing_plan_or_approval(tmp_path, selection, approval, expected, layout):
    step = next(s for s in load_workflow(ROOT / '.github/workflows/ci.yml')['jobs']['ci-ready']['steps']
                if s.get('name') == 'Owner approval of this exact head required before merge')
    if selection is not None:
        *earlier, latest = PLAN_LAYOUTS[layout]
        for relative in earlier:
            (tmp_path / 'ci-plans' / relative).parent.mkdir(parents=True)
            (tmp_path / 'ci-plans' / relative).write_text(json.dumps({'deployments': []}))
        plan = tmp_path / 'ci-plans' / latest
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text('{' if selection == 'malformed' else json.dumps({'deployments': selection}))
    binary = tmp_path / 'bin'
    binary.mkdir()
    fake = binary / 'python'
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$*" > "$RUNNER_TEMP/approval-args"\nexit "$APPROVAL_RESULT"\n')
    fake.chmod(0o755)
    done = subprocess.run(['bash', '-euo', 'pipefail', '-c', step['run']], capture_output=True, text=True,
        env={**os.environ, 'PATH': str(binary) + os.pathsep + os.environ['PATH'], 'RUNNER_TEMP': str(tmp_path),
             'PR_NUMBER': '387', 'APPROVAL_RESULT': str(approval)})
    assert (done.returncode != 0 if expected is None else done.returncode == expected), done.stderr
    called = tmp_path / 'approval-args'
    assert called.exists() is (isinstance(selection, list) and bool(selection))
    if called.exists():
        assert called.read_text().strip() == '-I -S scripts/deployment_revision.py accept --pr-number 387'

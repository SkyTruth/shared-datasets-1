"""Selection and read-only planning follow producer boundaries, never duplicate lists."""
from pathlib import Path
import shutil
import json
import subprocess
from unittest.mock import patch

import pytest
import yaml

from scripts import ci_contract as ci, pr_terraform_plan as planner
from scripts.terraform_target_contracts import registry

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('path', ['terraform/envs/preview/main.tf', 'terraform/envs/prod/.terraform.lock.hcl', 'terraform/new/unowned.tf', None])
def test_unregistered_terraform_skips_with_notice(path, capsys):
    plan = {'changed_paths': [path] if path else None, 'deployments': []}
    assert planner.scopes(plan) == []
    assert planner.selected(plan) is False
    assert 'no registered production scope' in capsys.readouterr().out


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'repo'
    for name in ('.github', 'scripts', 'terraform', 'ingestion', 'services', 'catalog', 'api/python/src'):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns('.terraform', '__pycache__', 'node_modules'))
    return root


@pytest.mark.parametrize('job,suites', [('production-images', {'production-images'}), ('browser', {'browser'}),
    ('geospatial-integration', {'geospatial-integration'}), ('sdk-validation', {'sdk-node22', 'sdk-node24'}), ('tests', {'tests'})])
def test_ci_job_diff_selects_its_suite_only(source, job, suites):
    before = (source / '.github/workflows/ci.yml').read_bytes()
    document = yaml.safe_load(before)
    document['jobs'][job]['timeout-minutes'] = 99
    (source / '.github/workflows/ci.yml').write_text(yaml.safe_dump(document))
    files = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob('*') if p.is_file()}
    files['.github/workflows/ci.yml'] = before
    with patch.object(ci, 'repository_files', return_value=files):
        plan = ci.resolve_selection(['.github/workflows/ci.yml'], base='base', root=source)
    assert set(plan['suites']) == ci.ALWAYS | suites | {'tests-control-plane'}
    assert bool(plan['production_image_targets']) == ('production-images' in suites)


def test_shared_ci_scheduling_changes_select_all(source):
    before = (source / '.github/workflows/ci.yml').read_bytes()
    document = yaml.safe_load(before)
    document['permissions']['actions'] = 'read'
    (source / '.github/workflows/ci.yml').write_text(yaml.safe_dump(document))
    with patch.object(ci, 'repository_files', return_value={'.github/workflows/ci.yml': before}):
        assert ci.changed_ci_suites('base', source) == set(ci.SUITES)


def test_cross_file_local_policy_has_explicit_reasoned_inputs():
    exceptions = registry(section='selection_exceptions')
    for path in ('terraform/envs/prod/canonical_mutation_iam.tf', 'catalog/categories.yaml'):
        assert exceptions[path]['deployments']['catalog_viewer']
        assert 'catalog_viewer' in ci.select_deployments([path])
    assert ci.select_deployments(['catalog/unrelated-policy.yaml']) == []


def test_cli_reports_failed_stage_without_provider_values(tmp_path, monkeypatch, capsys):
    plan = tmp_path / 'plan.json'
    plan.write_text(json.dumps({'changed_paths': ['terraform/envs/prod/terraform_state_read_iam.tf'], 'deployments': []}))
    event = tmp_path / 'event.json'
    event.write_text(json.dumps({'pull_request': {side: {'repo': {'full_name': planner.REPOSITORY}} for side in ('head', 'base')}}))
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'pull_request')
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(event))
    monkeypatch.setenv('PRODUCTION_TERRAFORM_SERVICE_ACCOUNT', 'deployer@shared-datasets-1.iam.gserviceaccount.com')
    monkeypatch.setattr(planner.subprocess, 'check_output', lambda *args, **kwargs: 'token')
    monkeypatch.setattr(planner.PolicyReader, 'read', lambda *args: {'projectNumber': '123'})
    monkeypatch.setattr('sys.argv', ['pr_terraform_plan.py', 'run', '--plan', str(plan)])
    def run(command, **kwargs):
        if command[2] == 'version':
            return subprocess.CompletedProcess(command, 0, '{"terraform_version":"1.8.5"}', '')
        assert command[2] == 'init'
        return subprocess.CompletedProcess(command, 1, 'secret-provider-value', 'secret-provider-value')
    monkeypatch.setattr(planner.subprocess, 'run', run)
    with pytest.raises(SystemExit) as error:
        planner.main()
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert 'Terraform init failed' in captured.err
    assert 'secret-provider-value' not in captured.out + captured.err

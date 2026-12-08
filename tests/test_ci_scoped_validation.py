"""Narrow work at producer boundaries without weakening selected evidence."""
import copy
import json
from pathlib import Path

import pytest

from scripts import ci_contract as ci

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('section,key,expected', [
    ('workflows', 'mpatlas-monthly-deploy.yml', {'mpatlas'}),
    ('targets', 'Cron alert policy sync', {'cron_alert_policy'}),
    ('plan_scopes', 'dataset-usage-deploy.yml', {'dataset_usage'}),
    ('image_checks', 'monitoring-slack', {'cron_alert_policy'}),
])
def test_registry_changes_select_only_the_owning_workflow(section, key, expected):
    before = json.loads((ROOT / '.github/terraform-targets.json').read_text())
    after = copy.deepcopy(before)
    after[section][key]['fixture_change'] = True
    assert ci.registry_deployment_targets(json.dumps(before), json.dumps(after)) == expected


def test_registry_formatting_does_not_select_delivery_but_shared_policy_stays_broad():
    before = json.loads((ROOT / '.github/terraform-targets.json').read_text())
    raw = json.dumps(before)
    assert ci.registry_deployment_targets(raw, json.dumps(before, indent=3)) == set()
    after = copy.deepcopy(before)
    after['permission_probes']['fixture'] = [['https://example.test/probe', ['read']]]
    assert ci.registry_deployment_targets(raw, json.dumps(after)) == set(ci.DEPLOYMENTS)
    assert set(ci.select_deployments(['.github/terraform-targets.json'])) == set(ci.DEPLOYMENTS)


def test_real_plan_uses_registry_snapshots_without_unrelated_infrastructure(tmp_path):
    from scripts import ci_preflight as preflight
    from test_ci_preflight import fixture_repo
    root, git = fixture_repo(tmp_path)
    base = git('rev-parse', 'HEAD')
    path = root / '.github/terraform-targets.json'
    registry = json.loads(path.read_text())
    registry['targets']['Preview Terraform IAM bootstrap']['post_apply_wait_seconds'] = 1
    path.write_text(json.dumps(registry))
    git('add', '.')
    git('commit', '-m', 'one reviewed scope')
    plan = preflight.make_plan(root, base, 'HEAD')
    assert plan['deployments'] == ['preview_terraform_iam']
    assert plan['production_image_targets'] == []
    assert plan['production_image_limits'] == {}


def test_provider_setup_has_one_owner_and_partitions_cover_every_test(tmp_path):
    import shlex
    from workflow_helpers import load_workflow
    from scripts.ci_preflight import suite_commands
    plan = {'base': 'a' * 40, 'tested_sha': 'b' * 40, 'changed_paths': ['scripts/ci_contract.py']}
    partitions = []
    for suite in ('lint', 'tests', 'tests-control-plane'):
        commands = [args for args, _ in suite_commands(suite, ROOT, plan, tmp_path)]
        initializations = [args for args in commands if args[0] == 'terraform' and 'init' in args]
        assert len(initializations) == (2 if suite == 'tests-control-plane' else 0)
        if suite != 'lint':
            pytest_command, = [args for args in commands if 'pytest' in args]
            assert all(commands.index(args) < commands.index(pytest_command) for args in initializations)
            partitions.append({arg for arg in pytest_command if arg.startswith('tests/')})
        assert not any('init' in shlex.split(step.get('run', '')) and shlex.split(step.get('run', ''))[:1] == ['terraform']
                       for step in load_workflow(ROOT / '.github/workflows/ci.yml')['jobs'][suite]['steps'])
    assert not partitions[0] & partitions[1]
    expected = {p.relative_to(ROOT).as_posix() for pattern in ('test_*.py', '*_test.py') for p in (ROOT / 'tests').rglob(pattern)}
    assert partitions[0] | partitions[1] == expected
    assert ci.PROVIDER_TESTS <= partitions[1]
    provider_consumers = {name for name in expected if any(marker in (ROOT / name).read_text()
                          for marker in ('contracts.prepare(', 'contracts.graph('))}
    assert provider_consumers <= partitions[1]


@pytest.mark.parametrize('result,proceed,expected', [
    ('success', 'true', True), ('success', 'false', False),
    ('skipped', 'true', True), ('skipped', '', True),
    ('failure', 'true', False), ('failure', '', False),
    ('cancelled', 'true', False), ('cancelled', '', False),
])
def test_terraform_apply_admission_checks_dependency_result(result, proceed, expected):
    import subprocess
    import yaml
    workflow = yaml.safe_load((ROOT / '.github/workflows/prod-terraform-target-apply.yml').read_text())
    expression = workflow['jobs']['sync']['if'].removeprefix('${{').removesuffix('}}').strip()
    cases = [{'needs': {'prepare': {'result': result, 'outputs': {'proceed': proceed}}},
              'cancelled': cancelled, 'failed': failed}
             for cancelled, failed in ((False, False), (True, False), (False, True))]
    program = """const expression = process.argv[1], cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map(c => Function('needs', 'cancelled', 'failure', 'return '+expression)
    (c.needs, () => c.cancelled, () => c.failed))));"""
    actual = json.loads(subprocess.check_output(['node', '-e', program, expression, json.dumps(cases)], text=True))
    assert actual == [expected, False, False]

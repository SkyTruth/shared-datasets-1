"""Exercise workflow imports with isolated Python and only declared locked deps.

Import probes never execute production CLIs. The selectors also run end to end,
including their lazy YAML/HCL imports and GitHub-output serialization.
"""
from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess

import pytest

from scripts.ci_toolchain import TOOLCHAIN

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def isolated_python(tmp_path_factory):
    directory = tmp_path_factory.mktemp("hosted-python")

    @lru_cache(maxsize=None)
    def interpreter(flags):
        destination = directory / str(len(list(directory.iterdir())))
        environment = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(destination), "UV_PYTHON": TOOLCHAIN["python"],
                       "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR", str(ROOT / ".uv-cache")), "UV_LINK_MODE": "copy"}
        environment.pop("VIRTUAL_ENV", None)
        command = (["uv", "venv", "--no-project", "--python", TOOLCHAIN["python"], str(destination)] if flags is None else
                   ["uv", "sync", "--frozen", "--project", str(ROOT), *flags])
        result = subprocess.run(command, env=environment, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        assert "VIRTUAL_ENV" not in result.stderr, result.stderr
        return destination / "bin/python"
    return interpreter


def test_every_production_image_command_executes_in_empty_hosted_interpreter(isolated_python, tmp_path):
    from scripts.terraform_target_contracts import production_image_limits
    limits = tmp_path / 'limits.json'
    limits.write_text(json.dumps(production_image_limits()))
    program = '''
import sys, json
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.production_image_contracts import BUILD_TARGETS, commands
limits = json.loads(Path(sys.argv[2]).read_text())
for target in BUILD_TARGETS:
    assert len(commands(target, "a" * 40, limits=limits[target])) > 1, target
assert "hcl2" not in sys.modules and "yaml" not in sys.modules
'''
    result = subprocess.run([str(isolated_python(None)), '-I', '-c', program, str(ROOT), str(limits)],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("previous", ["failure", "success"])
def test_health_main_reports_missing_probe_dependencies_in_empty_interpreter(isolated_python, tmp_path, previous):
    """A setup failure after a failed run alerts; after a successful run it carries the report forward quietly."""
    program = '''
import json, os, sys
from unittest.mock import Mock
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
from scripts import operational_safety_check as s, slack_notify
s.GitHub = Mock()
s.alerts.context = Mock(return_value={"id": 2, "run_attempt": 1, "created_at": "2026-11-05T00:00:00Z"})
s.alerts.verify_source_event = Mock(return_value=True)
s.prior_runs = Mock(return_value=[{"id": 1, "conclusion": os.environ["PREVIOUS"], "event": "schedule", "created_at": "2026-11-04T00:00:00Z"}])
s.policy_warnings = Mock(return_value=([], []))
s.audit_freshness = Mock(return_value=[])
s.deployed_image_lag = Mock(return_value=[])
s.previous_health = Mock(return_value={"problems":[], "warnings":[], "notified_at":None})
slack_notify.notify = Mock()
s.subprocess.check_call = Mock()
s.main()
report = json.loads((Path(sys.argv[-1]) / "health/cache.json").read_text())
if os.environ["PREVIOUS"] == "success":
    assert report == {"scope": s.HEALTH_SCOPE, "problems": [], "warnings": [], "notified_at": None}
    slack_notify.notify.assert_not_called()
else:
    assert any("(freshness): ModuleNotFoundError" in p for p in report["problems"])
    slack_notify.notify.assert_called_once()
s.subprocess.check_call.assert_not_called()
'''
    result = subprocess.run([str(isolated_python(None)), '-I', '-c', program, str(ROOT),
        '--health', '--work-dir', str(tmp_path)], cwd=ROOT,
        env={**os.environ, 'SAFETY_PROBE_OUTCOME': 'skipped', 'PREVIOUS': previous,
             'SHARED_DATASETS_SLACK_CHANNEL_ID': ''}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_production_policy_paths_use_real_yaml_and_hcl_parsers_without_pytest_shims(isolated_python):
    from scripts.terraform_target_contracts import resource_index, workflow
    program = '''
import json, sys, yaml, hcl2
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.terraform_target_contracts import resource_index, workflow
assert yaml.safe_load.__module__ == 'yaml'
assert hcl2.loads.__module__.startswith('hcl2')
assert 'pytest' not in sys.modules and 'conftest' not in sys.modules
root = Path(sys.argv[1])
print(json.dumps([sorted(workflow(root, 'ci.yml')['jobs']),
                  {name: sorted(rows) for name, rows in resource_index(root).items()}]))
'''
    result = subprocess.run([str(isolated_python(('--only-group', 'ci-plan'))), '-I', '-c', program, str(ROOT)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [sorted(workflow(ROOT, 'ci.yml')['jobs']),
                                        {name: sorted(rows) for name, rows in resource_index(ROOT).items()}]

"""The interpreter executing locked Python commands must match recorded pins."""

from __future__ import annotations

from pathlib import Path
import re

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]


# A shell command whose program is the PATH `python`, not `uv run` or a container.
BARE_PYTHON = re.compile(r"(?m)(?:^\s*(?:\w+=\S*\s+)*|\$\(\s*|[|&;]\s*)python3?\s")


def local_steps(steps):
    for step in steps:
        action = step.get("uses", "")
        if action.startswith("./.github/actions/"):
            yield from local_steps(yaml.safe_load((ROOT / action / "action.yml").read_text())["runs"]["steps"])
        else:
            yield step


def installs_default_python(step):
    return "uv python install --default" in step.get("run", "")


def puts_python_on_path(step):
    return installs_default_python(step) or step.get("uses", "").startswith("actions/setup-python@")


def workflow_jobs():
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for job_id, job in yaml.safe_load(path.read_text())["jobs"].items():
            yield pytest.param(path.name, list(local_steps(job.get("steps", []))), id=f"{path.name}/{job_id}")


@pytest.mark.parametrize("workflow,steps", workflow_jobs())
def test_setup_uv_never_stands_in_for_the_bare_python_pin(workflow, steps):
    """setup-uv >= 6 selects uv's interpreter without activating a venv on PATH."""
    uv_installed = False
    for step in steps:
        if puts_python_on_path(step):
            return
        uv_installed = uv_installed or step.get("uses", "").startswith("astral-sh/setup-uv@")
        assert not (uv_installed and BARE_PYTHON.search(step.get("run", ""))), step.get("name")

"""Real immutable Git histories at the mutation-selection CLI boundary."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

import pytest

from scripts import dataset_mutation_authorization as auth


class GitHistory:
    def __init__(self, root):
        self.root = root
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
                    "GIT_AUTHOR_DATE": "2026-10-22T16:00:00Z", "GIT_COMMITTER_DATE": "2026-10-22T16:00:00Z",
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.git("init", "--quiet", "--initial-branch=main")

    def git(self, *args, body=None):
        return subprocess.check_output(["git", *args], cwd=self.root, input=body, env=self.env, stderr=subprocess.PIPE)

    def commit(self, files, *parents):
        # Only this disposable test repository has an index or object writes.
        self.git("read-tree", "--empty")
        for name, body in files.items():
            blob = self.git("hash-object", "-w", "--stdin", body=body.encode()).decode().strip()
            self.git("update-index", "--add", "--cacheinfo", "100644", blob, name)
        tree = self.git("write-tree").decode().strip()
        options = [item for parent in parents for item in ("-p", parent)]
        commit = self.git("commit-tree", tree, *options, "-m", "fixture").decode().strip()
        self.git("update-ref", "refs/heads/main", commit)
        return commit


@pytest.fixture
def history(monkeypatch):
    work_root = Path(os.environ.get("SHARED_DATASETS_WORKDIR", Path(tempfile.gettempdir()) / "shared-datasets-1"))
    parent = work_root / "_scratch/skip-unnecessary-github-checks-tests"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent) as temporary:
        result = GitHistory(Path(temporary))
        monkeypatch.chdir(result.root)
        yield result


class UnavailableAPI:
    def __init__(self):
        self.calls = []

    def pages(self, path):
        self.calls.append(path)
        raise subprocess.CalledProcessError(1, ["gh", "api", path], stderr=b"associated PR read unavailable")

    def get(self, path):
        raise AssertionError("no successful PR enumeration can authorize this read")


def context(before, after):
    event = {"repository": {"id": 100, "full_name": "SkyTruth/shared-datasets-1", "default_branch": "main"},
             "ref": "refs/heads/main", "before": before, "after": after, "forced": False, "deleted": False}
    environment = {"GITHUB_REF": "refs/heads/main", "GITHUB_SHA": after, "GITHUB_EVENT_NAME": "push"}
    return event, environment


def discover(api, before, after, *, documents_only=True):
    event, environment = context(before, after)
    return auth.discover_push_prs(api, event, environment, documents_only=documents_only)


def test_real_discovery_cli_serializes_no_mutation_despite_associated_pr_outage(history, monkeypatch, capsys):
    before = history.commit({"README.md": "before"})
    after = history.commit({"README.md": "after"}, before)
    event, environment = context(before, after)
    event_path, outputs = history.root / "event.json", history.root / "outputs"
    event_path.write_text(json.dumps(event))
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    api = UnavailableAPI()
    monkeypatch.setattr(auth, "GitHub", lambda: api)
    assert auth.main(["discover", "--event-path", str(event_path), "--github-output", str(outputs)]) == 0
    assert outputs.read_text() == "pr_numbers=[]\nhas_mutations=false\n"
    assert api.calls == [] and capsys.readouterr().err == ""


def test_code_only_merge_and_non_json_plan_directory_changes_still_skip_apis(history):
    before = history.commit({"README.md": "before"})
    left = history.commit({"README.md": "before", ".github/dataset-plans/README.md": "guide"}, before)
    right = history.commit({"README.md": "before", ".github/dataset-plans/demo/template.txt": "template"}, before)
    after = history.commit({"README.md": "before", ".github/dataset-plans/README.md": "guide",
                            ".github/dataset-plans/demo/template.txt": "template"}, left, right)
    assert discover(UnavailableAPI(), before, after) == []

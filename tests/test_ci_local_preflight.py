"""Local reuse and cancellation never become hosted release evidence."""
from __future__ import annotations

import sys

import pytest

from scripts import ci_preflight as p, production_image_contracts as producer
from scripts.ci_contract import verify_results
from scripts.tested_image_bundle import ImageError, validate_manifest
from test_ci_preflight import fixture_repo, results_for, plan


def local_results(validation):
    results = results_for(validation)
    for result in results:
        if result['suite'] == 'production-images':
            manifest = result['production_images']
            manifest['transport'] = 'local-daemon'
            manifest['images'] = {target: dict(image_id=image['config_digest'], source_tag=image['source_tag'], platform=image['platform'])
                                  for target, image in manifest['images'].items()}
    return results


def test_local_manifest_never_passes_hosted_verification():
    validation = plan()
    results = local_results(validation)
    verify_results(validation, results, local=True)
    with pytest.raises(ValueError, match='invalid production-image evidence'):
        verify_results(validation, results)
    with pytest.raises(ValueError, match='cannot authorize hosted'):
        verify_results(validation, results, local=True, jobs={})
    manifest = next(row['production_images'] for row in results if row['suite'] == 'production-images')
    with pytest.raises(ImageError):
        validate_manifest(manifest, validation['tested_sha'])


def test_actions_cannot_request_local_image_receipts(tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_RUN_ID', '1')
    monkeypatch.setattr(sys, 'argv', ['images', '--local-images', '--output', str(tmp_path)])
    with pytest.raises(SystemExit):
        producer.main()


def test_origin_only_base_is_fetched_and_merge_identity_is_reproducible(tmp_path):
    source, git = fixture_repo(tmp_path)
    initial = git('rev-parse', 'HEAD')
    (source / 'base-only.txt').write_text('base\n')
    git('add', '.')
    git('commit', '-m', 'base')
    base = git('rev-parse', 'HEAD')
    git('update-ref', 'refs/remotes/origin/main', base)
    git('checkout', '-b', 'feature', initial)
    git('branch', '-D', 'main')
    (source / 'head-only.txt').write_text('head\n')
    git('add', '.')
    git('commit', '-m', 'head')
    head = git('rev-parse', 'HEAD')
    before = (source / '.git/index').read_bytes()
    first, *_ = p.isolated_merge(source, base, head, tmp_path / 'first')
    second, *_ = p.isolated_merge(source, base, head, tmp_path / 'second')
    assert p.git(first, 'rev-parse', 'HEAD') == p.git(second, 'rev-parse', 'HEAD')
    assert (first / 'base-only.txt').read_text() == 'base\n'
    assert (first / 'head-only.txt').read_text() == 'head\n'
    assert (source / '.git/index').read_bytes() == before
    assert git('rev-parse', 'refs/remotes/origin/main') == base

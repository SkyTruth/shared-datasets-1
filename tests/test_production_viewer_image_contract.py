"""The actual default viewer entrypoint must start and serve its credential-free health route."""
import json
import subprocess
import urllib.error
from unittest.mock import Mock

import pytest

from scripts.production_image_contracts import INTERPRETER_PROBE, NATIVE_VERSION_PROBE, VIEWER_HEALTH_PROBE, main, verify_viewer_image

IMAGE_ID = 'sha256:' + 'a' * 64


@pytest.fixture
def native_tool_outputs(tmp_path, monkeypatch):
    outputs = {
        'ogr2ogr': 'GDAL 3.6.2, released 2023/01/02\n',
        'tippecanoe': 'tippecanoe v2.52.0\n',
        'pmtiles': 'pmtiles 1.30.1, commit none, built at unknown\n',
    }
    paths = {}
    for name in [*outputs, 'tippecanoe-decode']:
        path = tmp_path / name
        path.write_text('fixture native tool\n')
        paths[name] = path
    monkeypatch.setattr('shutil.which', lambda name: str(paths[name]) if name in paths else None)
    def run(args, **kwargs):
        assert kwargs['check'] is True
        assert kwargs['stderr'] == subprocess.STDOUT
        return subprocess.CompletedProcess(args, 0, stdout=outputs[args[0].split('/')[-1]])
    monkeypatch.setattr('subprocess.run', run)
    return outputs, paths


@pytest.mark.parametrize('tool,output', [
    ('ogr2ogr', 'GDAL 3.5.3, released 2022/10/21'),
    ('tippecanoe', 'tippecanoe v2.51.0'),
    ('pmtiles', 'pmtiles dev, commit none, built at unknown'),
    ('pmtiles', 'pmtiles 1.29.0, commit none, built at unknown'),
    ('pmtiles', 'unrecognized version output'),
])
def test_wrong_native_versions_fail_before_fixture_execution(native_tool_outputs, tool, output):
    outputs, _ = native_tool_outputs
    outputs[tool] = output
    with pytest.raises(RuntimeError, match=f'{tool} must report pinned version'):
        exec(NATIVE_VERSION_PROBE)


def test_native_probe_requires_installed_decoder(native_tool_outputs):
    _, paths = native_tool_outputs
    del paths['tippecanoe-decode']
    with pytest.raises(RuntimeError, match='Missing native image tool: tippecanoe-decode'):
        exec(NATIVE_VERSION_PROBE)


@pytest.mark.parametrize('failed_command', ['run', 'exec'])
def test_missing_default_entrypoint_fails_and_cleans_up_only_created_container(monkeypatch, failed_command):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args[:2] == ['docker', failed_command]:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.run', run)
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.check_output', lambda *args, **kwargs: IMAGE_ID + '\n')
    with pytest.raises(subprocess.CalledProcessError):
        verify_viewer_image('test-viewer-image')
    assert calls[0][:2] == ['docker', 'run']
    assert '--network' in calls[0] and 'none' in calls[0]
    assert not any(value in calls[0] for value in ['--entrypoint', '-e', '-v', '--publish'])
    assert calls[0][-1] == IMAGE_ID
    name = calls[0][calls[0].index('--name') + 1]
    assert calls[-1] == ['docker', 'rm', '--force', name]
    assert ['docker', 'logs', name] in calls
    if failed_command == 'run':
        assert not any(command[:2] == ['docker', 'exec'] for command in calls)


@pytest.mark.parametrize('invalid', ['', 'mutable:tag', 'sha256:' + 'a' * 63, 'sha256:' + 'A' * 64])
def test_unresolved_image_stops_before_launch(monkeypatch, invalid):
    run = Mock()
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.run', run)
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.check_output', lambda *args, **kwargs: invalid)
    with pytest.raises(ValueError, match='immutable image ID'):
        verify_viewer_image('missing-image')
    run.assert_not_called()


@pytest.mark.parametrize('cache', [None, 'true'])
@pytest.mark.parametrize('target', ['wdpa-monthly', 'catalog-viewer', 'monitoring-slack'])
def test_failed_build_cannot_run_or_retain_old_tagged_image(tmp_path, monkeypatch, cache, target):
    monkeypatch.delenv('SHARED_DATASETS_GITHUB_IMAGE_CACHE', raising=False)
    if cache is not None:
        monkeypatch.setenv('SHARED_DATASETS_GITHUB_IMAGE_CACHE', cache)
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args[:2] == ['docker', 'build'] or args[:3] == ['docker', 'buildx', 'build']:
            raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr('sys.argv', ['production_image_contracts.py', '--target', target, '--output', str(tmp_path)])
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.run', run)
    lookup = Mock(return_value='b' * 40)
    monkeypatch.setattr('scripts.production_image_contracts.subprocess.check_output', lookup)
    packed, loaded = Mock(), Mock()
    monkeypatch.setattr('scripts.production_image_contracts.pack_image', packed)
    monkeypatch.setattr('scripts.production_image_contracts.load_image', loaded)
    with pytest.raises(subprocess.CalledProcessError):
        main()
    lookup.assert_called_once_with(['git', 'rev-parse', 'HEAD'], text=True)
    assert not any(args[:2] == ['docker', 'run'] for args in calls)
    assert not any('--viewer-image' in args for args in calls)
    packed.assert_not_called()
    loaded.assert_not_called()
    assert not (tmp_path / 'images/manifest.json').exists()


@pytest.mark.parametrize('body,valid', [(b'ok', True), (b'wrong', False)])
@pytest.mark.parametrize('api_status', [401, 200, 404])
def test_health_probe_requires_actual_expected_response(monkeypatch, body, valid, api_status):
    response = Mock(status=200)
    response.read.return_value = body
    context = Mock()
    context.__enter__ = Mock(return_value=response)
    context.__exit__ = Mock(return_value=False)
    def request(url, **kwargs):
        if '/api/identity-review' in url and api_status != 200:
            raise urllib.error.HTTPError(url, api_status, 'synthetic response', {}, None)
        return context
    monkeypatch.setattr('urllib.request.urlopen', request)
    monkeypatch.setattr('time.sleep', lambda duration: None)
    if valid and api_status == 401:
        exec(VIEWER_HEALTH_PROBE)
    else:
        with pytest.raises(AssertionError):
            exec(VIEWER_HEALTH_PROBE)


def test_gdal_actual_shebang_interpreter_dependency_failure_is_not_hidden(tmp_path, monkeypatch):
    script = tmp_path / 'gdal_calc.py'
    script.write_text('#!/actual/gdal/python\n')
    monkeypatch.setattr('shutil.which', lambda name: str(script))
    calls = []
    def missing_numpy(args, **kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr('subprocess.run', missing_numpy)
    with pytest.raises(subprocess.CalledProcessError):
        exec(INTERPRETER_PROBE)
    assert calls[0][0] == '/actual/gdal/python'
    assert 'import numpy; from osgeo import gdal_array' in calls[0][-1]


def test_wdpa_fixture_carries_translation_fields_through_its_real_cli_input(tmp_path, monkeypatch):
    from scripts import local_ingestion_smoke as smoke
    from ingestion.wdpa_monthly import translations
    def build(command, **kwargs):
        assert command[1] == "scripts/local_wdpa_sample.py" and "--discover-only" not in command
        features = json.loads((tmp_path / "source.geojson").read_text())["features"]
        assert {row["properties"]["MARINE"] for row in features} == {"0", "1"}
        assert all(set(translations.FIELDS) <= row["properties"].keys() for row in features)
        # The installed contract decodes z0. Several tile pixels of width keep
        # these synthetic polygons through Tippecanoe's default simplification.
        for row in features:
            longitudes = [point[0] for point in row["geometry"]["coordinates"][0]]
            assert (max(longitudes) - min(longitudes)) * 4096 / 360 >= 4
        output = tmp_path / "build"
        output.mkdir()
        (output / "benchmark.json").write_text(json.dumps(dict(state="succeeded", contracts_verified=True,
            assets={slug: {"rows": 1} for slug in ("wdpa-marine", "wdpa-terrestrial")})))
    monkeypatch.setattr(smoke.subprocess, "run", build)
    assert smoke.wdpa_build(tmp_path)["state"] == "succeeded"

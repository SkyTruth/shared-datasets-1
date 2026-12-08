"""Build inputs are installed bytes and probes, with the deployment image floor."""


from scripts.ci_contract import resolve_selection
from scripts import ci_contract


def test_historical_recipe_before_probe_registry_keeps_its_copy_inputs(tmp_path, monkeypatch):
    recipe = 'ingestion/mpatlas_monthly/Dockerfile'
    monkeypatch.setattr(ci_contract, 'RECIPES', {'mpatlas-monthly': recipe})
    monkeypatch.setattr(ci_contract, 'repository_files', lambda *_: {recipe: b'FROM python:3.12\nCOPY ingestion/mpatlas_monthly /app/job\n',
                                                                 'ingestion/mpatlas_monthly/run.py': b''})
    inputs = ci_contract.dependency_inputs('before-registry', tmp_path)[0]['mpatlas-monthly']
    assert ci_contract.matches('ingestion/mpatlas_monthly/run.py', inputs)


def test_installed_fixture_change_checks_only_its_registered_producers():
    assert resolve_selection(['scripts/installed_ingestion_fixture.py'])['production_image_targets'] == ['eamlis-monthly', 'mpatlas-monthly']

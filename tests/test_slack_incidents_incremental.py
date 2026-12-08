"""Signed batch reuse retains exact records and live provenance."""
import copy
import hashlib
import json
from unittest import mock

import pytest

from scripts import deployment_emission as e
from scripts import slack_incidents as incidents
from test_slack_incidents import signed_record
from test_deployment_emission import run, verified


def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    records = [signed_record(), signed_record()]
    records[1]["id"] = 20
    state = records[1]["payload"]["state"]
    state.update(scope="deployment:dataset-usage", label="dataset-usage")
    for failure in state["incident"]["failures"]:
        failure.update(scope=state["scope"], label=state["label"])
    records = json.loads(json.dumps(records))
    records[1]["payload"] = json.dumps(records[1]["payload"])
    emitter = run(identifier=11, attempt=1, path=incidents.WORKFLOW, event="workflow_run")
    statuses = {r["id"]: {"id": r["id"] + 1, "state": "success", "description": "applied",
        "environment_url": "", "log_url": e.invocation(incidents.REPOSITORY, 11, 1)} for r in records}
    api = mock.Mock()
    def pages(path, **_):
        if "deployments?" in path:
            return copy.deepcopy(records)
        return [copy.deepcopy(statuses[int(path.split("/deployments/")[1].split("/")[0])])]
    def get(path):
        if path == "repos/" + incidents.REPOSITORY:
            return {"id": 17, "full_name": incidents.REPOSITORY}
        if "/actions/workflows/" in path:
            return {"id": emitter["workflow_id"], "path": emitter["path"]}
        return copy.deepcopy(emitter)
    api.pages.side_effect = pages
    api.get.side_effect = get
    values = [e.receipt(incidents.REPOSITORY, r, statuses[r["id"]]) for r in records]
    result = verified(values[0], emitter=emitter, signer=incidents.WORKFLOW)
    result[0]["verificationResult"]["statement"]["subject"] = [
        {"name": e.name(v), "digest": {"sha256": hashlib.sha256(e.canonical(v)).hexdigest()}} for v in values]
    return incidents.Ledger(api, {}, tmp_path), api, records, statuses, result


def test_verified_results_do_not_survive_another_ledger_invocation(tmp_path, monkeypatch):
    ledger, api, _, _, result = registry(tmp_path, monkeypatch)
    with mock.patch.object(e, "verified_output", return_value=json.dumps(result)) as verifier:
        ledger.load()
        incidents.Ledger(api, {}, tmp_path).load()
    assert verifier.call_count == 2


def test_separate_signed_batches_each_require_their_own_verification(tmp_path, monkeypatch):
    ledger, _, _, _, result = registry(tmp_path, monkeypatch)
    subjects = result[0]["verificationResult"]["statement"]["subject"]
    batches = []
    for subject in subjects:
        batch = copy.deepcopy(result)
        batch[0]["verificationResult"]["statement"]["subject"] = [subject]
        batches.append(json.dumps(batch))
    with mock.patch.object(e, "verified_output", side_effect=batches) as verifier:
        assert len(ledger.load()) == 2
    assert verifier.call_count == 2


class ProductionAPI:
    """Serialize genuine API objects through the real production validator."""
    def __init__(self):
        from test_deployment_emission import record, status
        self.record = record()
        self.records = [self.record]
        self.statuses = [status("verified", identifier=83), status("started", identifier=81)]
        for phase in self.statuses:
            phase["created_at"] = "2026-10-06T10:18:44Z"
        self.emitter = run()
        self.reads = []
        self.error = None
        self.provenance_unavailable = False

    def get(self, path):
        self.reads.append(path)
        if self.provenance_unavailable:
            raise RuntimeError("old provenance unavailable")
        if path == "repos/" + incidents.REPOSITORY:
            return {"id": 17, "full_name": incidents.REPOSITORY}
        if "/actions/workflows/" in path:
            return {"id": 12, "path": ".github/workflows/ci.yml"}
        return copy.deepcopy(self.emitter)

    def pages(self, path, field=None):
        self.reads.append(path)
        if self.error:
            raise self.error
        if "/statuses?" in path:
            return json.loads(json.dumps(self.statuses))
        if "/jobs?" in path:
            return [{"name": "ci-ready", "status": "completed", "conclusion": "success"}]
        assert "deployments?environment=production-wdpa-monthly" in path
        return json.loads(json.dumps(self.records))


def production(tmp_path, monkeypatch):
    from pathlib import Path
    from test_deployment_emission import SIGNER
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(incidents, "terminal_contract_sha256", lambda: "c" * 64)
    api = ProductionAPI()
    def crypto(command, *_):
        value = json.loads(Path(command[3]).read_text())
        return json.dumps(verified(value, emitter=api.emitter, signer=SIGNER))
    return api, mock.patch.object(e, "verified_output", side_effect=crypto)


@pytest.mark.parametrize("history_change", ["duplicate-started", "missing-started"])
def test_unchanged_terminal_receipt_cannot_hide_invalid_initial_history(history_change, tmp_path, monkeypatch):
    api, crypto = production(tmp_path, monkeypatch)
    with crypto:
        healthy, memo = incidents.terminal_success(api, "deployment:wdpa-monthly")
        if history_change == "duplicate-started":
            api.statuses.append(copy.deepcopy(api.statuses[1]))
        else:
            api.statuses.pop()
        with pytest.raises(incidents.deployments.DeploymentError, match="unambiguous protected initial"):
            incidents.terminal_success(api, "deployment:wdpa-monthly", healthy, memo)


@pytest.mark.parametrize("schema", ["v1", "v2", "v3"])
def test_historical_signed_checkpoint_migrates_without_inventing_validation(schema, tmp_path):
    from test_slack_incidents import retired_record
    record = retired_record() if schema == "v3" else signed_record()
    state = record["payload"]["state"]
    if schema != "v3":
        del state["terminal_validation"]
        record["payload"]["schema"] = incidents.LEGACY_SCHEMA if schema == "v1" else incidents.PREVIOUS_SCHEMA
        if schema == "v1":
            del state["incident"]["parent_view_sha256"]
    api = mock.Mock()
    api.pages.return_value = [{"id": 12, "state": "success", "description": "applied"}]
    original = copy.deepcopy(record)
    with mock.patch.object(e, "verify", side_effect=e.EmissionError("unsigned")):
        with pytest.raises(e.EmissionError, match="unsigned"):
            incidents.Ledger(api, {}, tmp_path).verify(json.loads(json.dumps(record)))
    assert record == original
    with mock.patch.object(e, "verify") as signature:
        migrated = incidents.Ledger(api, {}, tmp_path).verify(json.loads(json.dumps(record)))
    signature.assert_called_once()
    assert migrated["terminal_validation"] is None
    assert migrated["incident"]["id"] == state["incident"]["id"]
    assert migrated["incident"]["posts"] == state["incident"]["posts"]


def test_unsigned_notification_memo_cannot_suppress_fresh_validation(tmp_path):
    from test_slack_incidents import IDENTITY, success
    record = signed_record()
    state = incidents.fold(record["payload"]["state"], success(), IDENTITY, ancestor=lambda *_: True)
    state["terminal_validation"] = {"evidence_sha256": "a" * 64, "contract_sha256": "b" * 64}
    record["payload"]["state"] = state
    api = mock.Mock()
    api.pages.return_value = [{"id": 12, "state": "success", "description": "applied"}]
    with mock.patch.object(e, "verify", side_effect=e.EmissionError("forged memo")):
        with pytest.raises(e.EmissionError, match="forged memo"):
            incidents.Ledger(api, {}, tmp_path).verify(json.loads(json.dumps(record)))


def test_serialized_memo_preserves_parent_and_cannot_resolve_later_failure(tmp_path, monkeypatch):
    from test_slack_incidents import FakeSlack, IDENTITY, MemoryLedger, observation
    first = observation(scope="deployment:wdpa-monthly", label="wdpa-monthly")
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [first], success=lambda *_: (None, None)), slack)
    parent = ledger.states[first["scope"]]["incident"]["posts"]["parent"]["ts"]
    api, crypto = production(tmp_path, monkeypatch)
    ledger.api = api
    with crypto as verifier:
        prepared = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True)
        incidents.deliver(ledger, prepared, slack)
        saved = json.loads(json.dumps(ledger.states))
        assert saved[first["scope"]]["terminal_validation"] is not None
        assert saved[first["scope"]]["incident"]["posts"]["parent"]["ts"] == parent
        restored = MemoryLedger(saved)
        restored.api = api
        api.provenance_unavailable = True
        assert incidents.prepare(restored, IDENTITY, [], ancestor=lambda *_: True) == []
        assert verifier.call_count == 2
        later = {**first, "run_id": 105, "time": "2026-10-06T11:00:00Z"}
        next_claim = incidents.prepare(restored, IDENTITY, [later], ancestor=lambda *_: True)
        current = restored.states[first["scope"]]
        assert current["incident"]["resolution"] is None
        assert current["incident"]["failures"] == [later]
        assert len(next_claim) == 1
        # Historical parent stays audit evidence; its green acknowledgement preceded a new claim.
        assert saved[first["scope"]]["incident"]["posts"]["parent"]["ts"] == parent


@pytest.mark.parametrize("validation", [True, {}, {"evidence_sha256": "a" * 64},
    {"evidence_sha256": "bad", "contract_sha256": "b" * 64},
    {"evidence_sha256": "a" * 64, "contract_sha256": "b" * 64, "optional": True}])
def test_validation_checkpoint_has_one_strict_shape(validation):
    from test_slack_incidents import IDENTITY, success
    state = incidents.fold(signed_record()["payload"]["state"], success(), IDENTITY, ancestor=lambda *_: True)
    state["terminal_validation"] = validation
    with pytest.raises(incidents.IncidentError, match="terminal validation"):
        incidents.validate_state(state)


@pytest.mark.parametrize("source", ["deployment_revision.py", "dataset_mutation_authorization.py"])
def test_validation_contract_changes_with_source_and_requires_pinned_verifier(tmp_path, monkeypatch, source):
    sources = ("slack_incidents.py", "deployment_revision.py", "deployment_emission.py",
               "workflow_failure_alert.py", "workflow_identity.py", "github_api_read.py", "dataset_mutation_authorization.py", "install_deployment_verifier.py")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in sources:
        (scripts / name).write_text(name)
    monkeypatch.setattr(incidents, "ROOT", tmp_path)
    with mock.patch.object(incidents.subprocess, "check_output", return_value=f"gh version {incidents.verifier.VERSION} (test)\n"):
        original = incidents.terminal_contract_sha256.__wrapped__()
        (scripts / source).write_text("changed validator")
        assert incidents.terminal_contract_sha256.__wrapped__() != original
    with mock.patch.object(incidents.subprocess, "check_output", return_value="gh version 0.0.0 (wrong)\n"):
        with pytest.raises(incidents.IncidentError, match="pinned receipt verifier"):
            incidents.terminal_contract_sha256.__wrapped__()

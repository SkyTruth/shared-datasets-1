"""Failures remain visible; only exact verified recovery closes their incidents."""
from __future__ import annotations

from scripts.action_pins import pinned
import copy
from datetime import datetime, timezone
import hashlib
import io
import json
import subprocess
from pathlib import Path
from unittest import mock
import urllib.error
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts import deployment_emission as emissions
from scripts import deployment_revision as deployments
from scripts import slack_incidents as incidents
from scripts.slack_incident_api import Slack, SlackError
from workflow_helpers import load_workflow, workflow_triggers

IDENTITY = {"team": "T123456789", "user": "U123456789", "channel": "C123456789"}
SHA = "a" * 40
SCOPE = "deployment:pmtiles-cdn"


def observation(**changes):
    value = {"scope": SCOPE, "kind": "deployment", "label": "pmtiles-cdn", "run_id": 100, "attempt": 1,
             "sha": SHA, "time": "2026-10-06T08:52:58Z", "job_id": 112187253799,
             "job_name": "pmtiles-cdn / Apply PMTiles CDN route sync", "conclusion": "failure", "proof": None}
    value.update(changes)
    return value


def success(**changes):
    value = observation(conclusion="success", run_id=101, job_id=0, job_name="pmtiles-cdn", sha="b" * 40,
                        time="2026-10-06T10:18:44Z", proof={"record_id": 6881366174, "status_id": 19335159323,
                                                         "artifact": "terraform@sha256:" + "f" * 64})
    value.update(changes)
    return value


def state():
    return incidents.fold(None, observation(), IDENTITY)


class MemoryLedger:
    def __init__(self, states=None):
        self.states = copy.deepcopy(states or {})
        self.writes = []
        self.api = mock.Mock()
        self.api.pages.return_value = []
        self.run = {"event": "workflow_dispatch", "actor": {"login": "jonaraphael"}}

    def load(self):
        return copy.deepcopy(self.states)

    def save(self, value, phase):
        incidents.validate_state(value)
        value = copy.deepcopy(value)
        self.states[value["scope"]] = value
        self.writes.append((phase, value))
        return {"payload": {"state": value}}

    def verify(self, record):
        return copy.deepcopy(record["payload"]["state"])


class FakeSlack:
    def __init__(self, *, crash=None, update_crash=False):
        self.calls = []
        self.crash = crash
        self.update_crash = update_crash

    def identity(self):
        return IDENTITY

    def post(self, payload, *, thread_ts=None):
        routing = {} if thread_ts is None else {"thread_ts": thread_ts}
        self.calls.append(("post", payload, routing))
        if len([item for item in self.calls if item[0] == "post"]) == self.crash:
            raise SlackError("delivery is unconfirmed")
        return f"1791270000.{len(self.calls):06d}"

    def update(self, ts, payload):
        self.calls.append(("update", payload, {"ts": ts}))
        if self.update_crash:
            self.update_crash = False
            raise SlackError("update interrupted")

    def permalink(self, ts):
        return "https://example.slack.com/archives/" + IDENTITY["channel"] + "/p" + ts.replace(".", "")


def delivered_parent_with_uncertain_retry(first=None):
    """Retained v2 state from the retired automatic-reply writer."""
    first = first or observation()
    retry = {**first, "run_id": 102, "time": "2026-10-06T09:00:00Z"}
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [first], success=lambda *_: (None, None)), slack)
    historical = incidents.fold(ledger.states[first["scope"]], retry, IDENTITY)
    historical["incident"]["posts"]["attempt:" + incidents.observation_key(retry)] = {"state": "claimed", "ts": None}
    ledger.save(json.loads(json.dumps(historical)), "claims")
    slack.calls.clear()
    return ledger, slack, retry


def test_real_preview_sync_failures_are_distinct_from_bootstrap_and_other_jobs():
    targets = incidents.job_targets()
    scope, kind, label = incidents.scope_for_job(
        "preview-terraform-iam / Apply preview Terraform IAM sync / Apply Preview Terraform IAM sync", targets, "ci.yml")
    assert scope == "deployment:terraform-" + hashlib.sha256(b"Preview Terraform IAM sync").hexdigest()[:16]
    assert kind == "deployment"
    bootstrap = incidents.scope_for_job(
        "preview-terraform-iam / Bootstrap preview Terraform role authority / Apply Preview Terraform IAM bootstrap", targets, "ci.yml")
    assert bootstrap[0] != scope
    assert bootstrap[1] == "deployment"
    assert incidents.scope_for_job("pmtiles-cdn / Apply PMTiles CDN route sync", targets, "ci.yml")[0] == SCOPE
    assert incidents.scope_for_job("unregistered / Apply PMTiles CDN route sync", targets, "ci.yml")[1] == "job"
    assert incidents.scope_for_job("deploy", targets, "deployment-verification.yml")[1] == "job"
    assert label == "Preview Terraform IAM sync"


def test_publication_uses_original_pr_identity_and_exact_phase():
    targets = incidents.job_targets()
    first = incidents.scope_for_job("Publish PR #208 / Apply approved PR mutation plans (PR #208)", targets, "ci.yml")
    recovery = incidents.scope_for_job("Apply approved PR mutation plans (PR #208)", targets, "publish-dataset.yml")
    assert first == recovery
    assert first == incidents.scope_for_job("Complete publication receipt (PR #208; run 100; attempt 1)", targets, "publish-dataset.yml")
    assert first[0] != incidents.scope_for_job("Publish PR #209 / Apply approved PR mutation plans (PR #209)", targets, "ci.yml")[0]
    assert first[0] != incidents.scope_for_job("Publish PR #208 / Install reviewed feature-ID reset", targets, "ci.yml")[0]
    with pytest.raises(incidents.IncidentError, match="ambiguous PR"):
        incidents.scope_for_job("Publish PR #208 / Apply approved PR mutation plans (PR #209)", targets, "ci.yml")
    assert incidents.scope_for_job("Publish PR #208 / refresh-catalog / Build and publish catalog web", targets, "ci.yml")[0] == "deployment:catalog-web"
    assert incidents.scope_for_job("refresh-reviewed-catalog / Build and publish catalog web", targets, "ci.yml")[0] == "deployment:catalog-web"


@pytest.mark.parametrize("extra", [False, True])
def test_receipt_repair_resolves_only_its_exact_apply_attempt_and_updates_original_parent(extra):
    first = observation(scope="publication:pr-208:apply", kind="publication", label="Dataset PR #208 (apply)",
                        job_name="Publish PR #208 / Apply approved PR mutation plans (PR #208)")
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [first], success=lambda *_: (None, None)), slack)
    if extra:
        retry = {**first, "run_id": 102, "time": "2026-10-06T09:00:00Z"}
        incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [retry], success=lambda *_: (None, None)), slack)
    repaired = {**first, "run_id": 103, "job_id": 900, "sha": "b" * 40,
                "time": "2026-10-06T10:00:00Z", "conclusion": "success",
                "job_name": "Complete publication receipt (PR #208; run 100; attempt 1)"}
    records = incidents.prepare(ledger, IDENTITY, [repaired], ancestor=lambda *_: True, success=lambda *_: (None, None))
    before = len(slack.calls)
    incidents.deliver(ledger, records, slack)
    current = ledger.states[first["scope"]]["incident"]
    if extra:
        assert current["resolution"] is None and len(slack.calls) == before
    else:
        assert current["resolution"] == repaired
        assert slack.calls[-1][0] == "update" and "Resolved" in slack.calls[-1][1]["text"]
        assert len(slack.calls) == before + 1


@pytest.mark.parametrize("outcome", ["success", "skipped", "failure", None])
def test_receipt_wrapper_success_requires_the_actual_repair_step(outcome):
    run = {"id": 103, "run_attempt": 1, "name": "Approved dataset mutation", "event": "workflow_dispatch",
           "head_sha": SHA, "conclusion": "success", "updated_at": "2026-10-06T10:00:00Z"}
    job = {"id": 900, "name": "Complete publication receipt (PR #208; run 100; attempt 1)",
           "status": "completed", "conclusion": "success", "completed_at": run["updated_at"],
           "steps": [{"name": incidents.REPAIR_STEP, "status": "completed", "conclusion": outcome}] if outcome else []}
    api = mock.Mock()
    api.pages.return_value = [job]
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=True):
        observations = incidents.source_observations(api, {"workflow_run": run}, incidents.job_targets())
    assert any(item["scope"] == "publication:pr-208:apply" for item in observations) == (outcome == "success")


def test_retry_keeps_id_and_history_recovery_keeps_failures_and_new_failure_opens_episode():
    first = state()
    retry = observation(run_id=100, attempt=2, time="2026-10-06T09:00:00Z")
    second = incidents.fold(first, retry, IDENTITY)
    assert second["incident"]["id"] == first["incident"]["id"]
    assert len(second["incident"]["failures"]) == 2
    assert incidents.fold(second, retry, IDENTITY) == second
    recovered = incidents.fold(second, success(), IDENTITY, ancestor=lambda *_: True)
    assert recovered["incident"]["resolution"] == success()
    assert recovered["incident"]["failures"] == second["incident"]["failures"]
    assert incidents.fold(recovered, observation(), IDENTITY) == recovered
    recurrence = incidents.fold(recovered, observation(run_id=102, sha="b" * 40, time="2026-10-06T11:00:00Z"), IDENTITY)
    assert recurrence["incident"]["id"] != first["incident"]["id"]
    assert recurrence["incident"]["resolution"] is None


@pytest.mark.parametrize("update", [{"time": "2026-10-06T08:00:00Z"}, {"time": "2026-10-06T08:52:58Z"}])
def test_old_success_cannot_resolve_newer_failure(update):
    evidence = success()
    evidence.update(update)
    evidence["sha"] = SHA
    assert incidents.fold(state(), evidence, IDENTITY, ancestor=lambda *_: True) == state()


def test_divergent_revision_wrong_scope_unsigned_success_and_skips_never_resolve():
    assert incidents.fold(state(), success(), IDENTITY, ancestor=lambda *_: False) == state()
    with pytest.raises(incidents.IncidentError, match="scope changed"):
        incidents.fold(state(), success(scope="deployment:catalog-web"), IDENTITY)
    for conclusion in ("success", "skipped", "neutral"):
        with pytest.raises(incidents.IncidentError):
            incidents.fold(state(), observation(conclusion=conclusion), IDENTITY)
    with pytest.raises(incidents.IncidentError, match="another Slack"):
        incidents.fold(state(), observation(), {**IDENTITY, "channel": "C987654321"})


def test_unrelated_healthy_runs_do_not_create_messages_or_close_open_target():
    ledger = MemoryLedger({SCOPE: state()})
    observations = [observation(scope="job:unrelated", kind="job", conclusion="success", proof=None)]
    records = incidents.prepare(ledger, IDENTITY, observations, success=lambda *_: (None, None))
    assert len(records) == 1  # Send only the original open incident.
    assert ledger.states[SCOPE]["incident"]["resolution"] is None
    assert incidents.prepare(MemoryLedger(), IDENTITY, observations, success=lambda *_: (None, None)) == []


def test_repeated_failures_and_recovery_update_one_actionable_parent_through_real_slack_client(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    ledger, calls = MemoryLedger(), []
    parent = "1791270000.000001"
    def opener(request, timeout):
        method = urlsplit(request.full_url).path.rsplit("/", 1)[-1]
        body = json.loads(request.data) if request.data else None
        calls.append((method, body))
        if method == "auth.test":
            result = {"ok": True, "team_id": IDENTITY["team"], "user_id": IDENTITY["user"], "bot_id": "B123456789"}
        elif method == "chat.getPermalink":
            assert parse_qs(urlsplit(request.full_url).query)["message_ts"] == [parent]
            result = {"ok": True, "permalink": "https://example.slack.com/archives/" + IDENTITY["channel"] + "/p" + parent.replace(".", "")}
        else:
            assert method in {"chat.postMessage", "chat.update"}
            assert "thread_ts" not in body and "reply_broadcast" not in body
            assert body["channel"] == IDENTITY["channel"]
            if method == "chat.update":
                assert body["ts"] == parent
            result = {"ok": True, "channel": IDENTITY["channel"], "ts": parent}
        return io.BytesIO(json.dumps(result).encode())
    slack = Slack("fixture-token", IDENTITY["channel"], opener=opener, clock=lambda: 0, sleep=lambda _: None)
    retry = observation(run_id=102, time="2026-10-06T09:00:00Z")
    for event in (observation(), retry, success()):
        ledger.states = json.loads(json.dumps(ledger.states))
        records = incidents.prepare(ledger, IDENTITY, [event], ancestor=lambda *_: True, success=lambda *_: (None, None))
        incidents.deliver(ledger, json.loads(json.dumps(records)), slack)
    messages = [(method, body) for method, body in calls if method in {"chat.postMessage", "chat.update"}]
    assert [method for method, _ in messages] == ["chat.postMessage", "chat.update", "chat.update"]
    for _, body in messages:
        assert "*Next:*" in body["text"]
        for clutter in ("*Impact:*", "*Mutation state:*", "*Owner:*", "operation owner unknown"):
            assert clutter not in body["text"]
    assert "mutation records before retrying" in messages[0][1]["text"]
    assert "failed attempts" not in messages[0][1]["text"]
    assert "2 failed attempts" in messages[1][1]["text"]
    assert "signed terminal receipt" in messages[2][1]["text"]
    assert "Original failure" in messages[2][1]["text"] and "Resolved" in messages[2][1]["text"]
    assert set(ledger.states[SCOPE]["incident"]["posts"]) == {"parent"}
    assert incidents.prepare(ledger, IDENTITY, [retry], success=lambda *_: (success(), None)) == []
    assert "SD-" in (tmp_path / "summary.md").read_text()


def test_permalink_failure_retains_acknowledgement_and_resumes_without_another_post():
    ledger, slack = MemoryLedger(), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    with mock.patch.object(slack, "permalink", side_effect=SlackError("permalink rejected")):
        with pytest.raises(SlackError, match="permalink rejected"):
            incidents.deliver(ledger, records, slack)
    acknowledged = copy.deepcopy(ledger.states[SCOPE]["incident"]["posts"])
    assert acknowledged["parent"]["state"] == "delivered"
    assert ledger.writes[-1][0] == "outcomes"
    assert ledger.states[SCOPE]["incident"]["permalink"] == ""

    # A fresh worker loads the acknowledged state, not the original post claim.
    records = incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None))
    assert len(records) == 1
    assert records[0]["payload"]["state"]["incident"]["posts"] == acknowledged
    incidents.deliver(ledger, records, slack)
    assert len([item for item in slack.calls if item[0] == "post"]) == 1
    assert ledger.states[SCOPE]["incident"]["posts"] == acknowledged
    assert ledger.states[SCOPE]["incident"]["permalink"]
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []


def test_existing_acknowledged_parent_receives_new_fields_without_new_failure_or_post():
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None)), slack)
    previous = copy.deepcopy(ledger.states[SCOPE]["incident"]["posts"])
    # A valid acknowledgement of the previous renderer's different payload.
    ledger.states[SCOPE]["incident"]["parent_view_sha256"] = "0" * 64
    slack.calls.clear()
    records = incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == previous["parent"]["ts"]
    assert "*Next:*" in slack.calls[0][1]["text"]
    assert ledger.states[SCOPE]["incident"]["posts"] == previous
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []


def test_unconfirmed_parent_is_never_automatically_repeated():
    ledger, slack = MemoryLedger(), FakeSlack(crash=1)
    records = incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    with pytest.raises(SlackError, match="unconfirmed"):
        incidents.deliver(ledger, records, slack)
    call_count = len(slack.calls)
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []
    assert len(slack.calls) == call_count


@pytest.mark.parametrize("kind,scope", [
    ("deployment", SCOPE), ("job", "job:exact-job"),
    ("workflow", "workflow:bucket-hygiene-audit.yml"), ("publication", "publication:pr-208:apply"),
])
def test_historical_uncertain_retry_then_exact_recovery_updates_known_parent_automatically(kind, scope):
    first = observation(kind=kind, scope=scope)
    recovery = success() if kind == "deployment" else {
        **first, "conclusion": "success", "run_id": 103, "sha": "b" * 40, "time": "2026-10-06T10:18:44Z",
    }
    ledger, slack, retry = delivered_parent_with_uncertain_retry(first)
    before = copy.deepcopy(ledger.states[scope]["incident"])
    assert before["resolution"] is None
    check = mock.Mock(return_value=(recovery if kind == "deployment" else None, None))
    slack.calls.clear()
    records = incidents.prepare(ledger, IDENTITY, [] if kind == "deployment" else [recovery],
                                ancestor=lambda *_: True, success=check)
    assert len(records) == 1
    if kind == "deployment":
        check.assert_called_once_with(ledger.api, scope, None, None)
    else:
        check.assert_not_called()
    incidents.deliver(ledger, records, slack)
    after = ledger.states[scope]["incident"]
    assert after["id"] == before["id"] and after["posts"] == before["posts"]
    assert after["failures"] == [first, retry] and after["resolution"] == recovery
    assert ledger.states[scope]["deferred"] == []
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == before["posts"]["parent"]["ts"]
    assert "Resolved" in slack.calls[0][1]["text"]
    assert after["posts"]["attempt:" + incidents.observation_key(retry)] == {"state": "claimed", "ts": None}
    # A new failure cannot erase an uncertain old reply or create another post.
    later = {**first, "run_id": 104, "sha": "b" * 40, "time": "2026-10-06T11:00:00Z"}
    slack.calls.clear()
    assert incidents.prepare(ledger, IDENTITY, [later], success=lambda *_: (None, None)) == []
    assert ledger.states[scope]["deferred"] == [later]
    assert ledger.states[scope]["incident"]["posts"] == before["posts"]
    assert slack.calls == []


@pytest.mark.parametrize("failure_kind", ["covered", "divergent", "later-same-revision"])
def test_blocked_retry_recovery_covers_every_deferred_failure_before_green_update(failure_kind):
    ledger, slack, _ = delivered_parent_with_uncertain_retry()
    failed = observation(run_id=104, time="2026-10-06T09:30:00Z")
    if failure_kind == "divergent":
        failed["sha"] = "c" * 40
    elif failure_kind == "later-same-revision":
        failed.update(sha="b" * 40, time="2026-10-06T11:00:00Z")
    # This is retained signed input from an earlier blocked worker invocation.
    ledger.states[SCOPE]["deferred"] = [failed]
    before = copy.deepcopy(ledger.states[SCOPE]["incident"])
    def ancestor(old, new):
        return old != "c" * 40
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=ancestor, success=lambda *_: (success(), None))
    after = ledger.states[SCOPE]["incident"]
    assert after["id"] == before["id"] and after["posts"] == before["posts"]
    assert failed in after["failures"] and ledger.states[SCOPE]["deferred"] == []
    assert len(after["posts"]) == 2  # No new claim for the previously deferred failure.
    if failure_kind == "covered":
        assert len(records) == 1 and after["resolution"] == success()
        incidents.deliver(ledger, records, slack)
        assert [item[0] for item in slack.calls] == ["update"]
    else:
        assert records == [] and after["resolution"] is None and slack.calls == []


@pytest.mark.parametrize("kind", ["deployment", "job"])
def test_unconfirmed_original_parent_never_admits_automatic_recovery(kind):
    first = observation(kind=kind)
    ledger, slack = MemoryLedger(), FakeSlack(crash=1)
    records = incidents.prepare(ledger, IDENTITY, [first], success=lambda *_: (None, None))
    with pytest.raises(SlackError, match="unconfirmed"):
        incidents.deliver(ledger, records, slack)
    recovery = success() if kind == "deployment" else {**first, "conclusion": "success", "run_id": 103,
                                                        "time": "2026-10-06T10:18:44Z"}
    check = mock.Mock(return_value=(recovery, None))
    slack.calls.clear()
    assert incidents.prepare(ledger, IDENTITY, [] if kind == "deployment" else [recovery], success=check) == []
    check.assert_not_called()
    assert ledger.states[SCOPE]["incident"]["resolution"] is None
    assert ledger.states[SCOPE]["incident"]["posts"] == {"parent": {"state": "claimed", "ts": None}}
    if kind == "job":
        assert ledger.states[SCOPE]["deferred"] == [recovery]
    assert slack.calls == []


@pytest.mark.parametrize("state,description", [("pending", "started"), ("failure", "failed")])
def test_blocked_retry_cannot_recover_from_older_success_when_latest_record_is_not_success(state, description):
    ledger, slack, _ = delivered_parent_with_uncertain_retry()
    older, newest = {"id": 10, "sha": "b" * 40}, {"id": 11, "sha": "b" * 40}
    statuses = [{"state": state, "description": description}]
    ledger.api.pages.side_effect = lambda path: statuses if "/statuses?" in path else [older, newest]
    payload = {"target": "pmtiles-cdn", "artifact": "terraform@sha256:" + "f" * 64}
    with mock.patch.object(deployments, "record_payload", return_value=payload), \
            mock.patch.object(incidents, "terminal_contract_sha256", return_value="c" * 64), \
            mock.patch.object(deployments, "verify_record", return_value=payload) as verify, \
            mock.patch.object(deployments, "verify_receipt") as receipt:
        assert incidents.prepare(ledger, IDENTITY, []) == []
    verify.assert_called_once_with(ledger.api, incidents.REPOSITORY, newest, statuses=statuses)
    receipt.assert_called_once_with(ledger.api, incidents.REPOSITORY, newest, statuses[0])
    assert ledger.states[SCOPE]["incident"]["resolution"] is None and slack.calls == []


def test_uncertain_target_does_not_block_other_alerts_and_retains_new_events():
    ledger = MemoryLedger()
    incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    first_id = ledger.states[SCOPE]["incident"]["id"]
    newer = observation(run_id=102, time="2026-10-06T11:00:00Z")
    other = observation(scope="deployment:catalog-web", label="catalog-web", run_id=103)
    records = incidents.prepare(ledger, IDENTITY, [newer, other], success=lambda *_: (None, None))
    assert len(records) == 1 and records[0]["payload"]["state"]["scope"] == other["scope"]
    assert ledger.states[SCOPE]["incident"]["id"] == first_id
    assert ledger.states[SCOPE]["deferred"] == [newer]


@pytest.mark.parametrize("failure", ["update", "checkpoint"])
def test_recovery_update_interruption_retries_same_parent_without_post(failure):
    ledger, slack = MemoryLedger(), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    parent = ledger.states[SCOPE]["incident"]["posts"]["parent"]["ts"]
    old_view = ledger.states[SCOPE]["incident"]["parent_view_sha256"]
    slack.calls.clear()
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (success(), None))
    if failure == "update":
        slack.update_crash = True
        with pytest.raises(SlackError, match="interrupted"):
            incidents.deliver(ledger, records, slack)
    else:
        with mock.patch.object(ledger, "save", side_effect=incidents.IncidentError("checkpoint interrupted")):
            with pytest.raises(incidents.IncidentError, match="checkpoint interrupted"):
                incidents.deliver(ledger, records, slack)
    assert ledger.states[SCOPE]["incident"]["parent_view_sha256"] == old_view
    assert not any(item[0] == "post" for item in slack.calls)
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (success(), None))
    assert len(records) == 1
    incidents.deliver(ledger, records, slack)
    assert all(item[0] == "update" and item[2]["ts"] == parent for item in slack.calls)
    assert all("Resolved" in item[1]["text"] for item in slack.calls)
    assert ledger.states[SCOPE]["incident"]["parent_view_sha256"] == incidents.parent_view_sha256(ledger.states[SCOPE])
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (success(), None)) == []


def test_failure_and_verified_recovery_discovered_together_never_post_green_parent():
    ledger, slack = MemoryLedger(), FakeSlack()
    assert incidents.prepare(ledger, IDENTITY, [observation(), success()], ancestor=lambda *_: True, success=lambda *_: (success(), None)) == []
    assert ledger.states[SCOPE]["incident"]["resolution"] == success()
    assert ledger.states[SCOPE]["incident"]["posts"] == {}
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (success(), None)) == []
    assert slack.calls == []


def test_existing_parent_recovery_discovers_retry_without_posting_old_failure():
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None)), slack)
    slack.calls.clear()
    retry = observation(run_id=102, time="2026-10-06T09:00:00Z")
    records = incidents.prepare(ledger, IDENTITY, [retry, success()], ancestor=lambda *_: True, success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert "Resolved" in slack.calls[0][1]["text"]
    assert len(ledger.states[SCOPE]["incident"]["failures"]) == 2


@pytest.mark.parametrize("delivery", ["claimed", "delivered"])
def test_verified_legacy_recovery_operations_remain_audit_only(delivery, tmp_path):
    record = signed_record()
    record["payload"]["schema"] = incidents.LEGACY_SCHEMA
    legacy = incidents.fold(record["payload"]["state"], success(), IDENTITY, ancestor=lambda *_: True)
    del legacy["incident"]["parent_view_sha256"]
    del legacy["terminal_validation"]
    parent = "1791270000.000001"
    legacy["incident"]["posts"]["parent"] = {"state": "delivered", "ts": parent}
    legacy["incident"]["permalink"] = "https://example.slack.com/archives/" + IDENTITY["channel"] + "/p" + parent.replace(".", "")
    operation = "resolved:" + incidents.observation_key(success())
    historical = {"state": delivery, "ts": "1791270000.000002" if delivery == "delivered" else None}
    legacy["incident"]["posts"][operation] = historical
    record["payload"]["state"] = legacy
    api = mock.Mock()
    api.pages.return_value = [{"id": 12, "state": "success", "description": "applied"}]
    def verified(*args, **kwargs):
        assert "parent_view_sha256" not in record["payload"]["state"]["incident"]
    with mock.patch.object(emissions, "verify", side_effect=verified) as verify:
        migrated = incidents.Ledger(api, {}, tmp_path).verify(record)
    verify.assert_called_once()
    assert migrated["incident"]["parent_view_sha256"] is None
    assert migrated["identity"] == legacy["identity"]
    assert migrated["incident"]["posts"] == legacy["incident"]["posts"]
    ledger, slack = MemoryLedger({SCOPE: migrated}), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None))
    assert len(records) == 1
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == parent
    assert ledger.states[SCOPE]["incident"]["posts"][operation] == historical
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []
    with pytest.raises(incidents.IncidentError, match="active delivery"):
        incidents.reconcile(ledger, IDENTITY, migrated["incident"]["id"], operation, "not-delivered", "")


def test_legacy_migration_never_precedes_signature_verification(tmp_path):
    record = signed_record()
    record["payload"]["schema"] = incidents.LEGACY_SCHEMA
    del record["payload"]["state"]["incident"]["parent_view_sha256"]
    del record["payload"]["state"]["terminal_validation"]
    original = copy.deepcopy(record)
    api = mock.Mock()
    api.pages.return_value = [{"id": 12, "state": "success", "description": "applied"}]
    with mock.patch.object(emissions, "verify", side_effect=emissions.EmissionError("forged")), mock.patch.object(incidents, "migrate_verified_state") as migrate:
        with pytest.raises(emissions.EmissionError, match="forged"):
            incidents.Ledger(api, {}, tmp_path).verify(record)
    migrate.assert_not_called()
    assert record == original


@pytest.mark.parametrize("result,ts", [("delivered", "1791270000.000001"), ("not-delivered", "")])
def test_legacy_uncertain_parent_stays_blocked_and_owner_does_not_create_green_message(result, ts):
    value = incidents.fold(state(), success(), IDENTITY, ancestor=lambda *_: True)
    value["incident"]["posts"]["parent"] = {"state": "claimed", "ts": None}
    ledger, slack = MemoryLedger({SCOPE: value}), FakeSlack()
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []
    assert ledger.states[SCOPE] == value
    records = incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], "parent", result, ts)
    incidents.deliver(ledger, records, slack)
    assert not any(item[0] == "post" for item in slack.calls)
    if ts:
        assert [item[0] for item in slack.calls] == ["update"]
        assert slack.calls[0][2]["ts"] == ts
    else:
        assert records == [] and slack.calls == []
        assert ledger.states[SCOPE]["incident"]["posts"] == {}


def test_owner_reconciliation_uses_lifecycle_order_after_sorted_json_persistence():
    ledger = MemoryLedger()
    retry = observation(run_id=102, time="2026-10-06T09:00:00Z")
    incidents.prepare(ledger, IDENTITY, [observation(), retry], success=lambda *_: (None, None))
    # Both claims were written by the historical reply-producing worker.
    operation = "attempt:" + incidents.observation_key(retry)
    ledger.states[SCOPE]["incident"]["posts"][operation] = {"state": "claimed", "ts": None}
    ledger.states = json.loads(json.dumps(ledger.states, sort_keys=True))
    value = ledger.states[SCOPE]
    assert next(iter(value["incident"]["posts"])) == operation  # JSON lexical order differs from delivery order.
    with pytest.raises(incidents.IncidentError, match="first uncertain operation"):
        incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], operation, "not-delivered", "")
    assert incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], "parent", "delivered", "1791270000.000001") == []
    assert ledger.states[SCOPE]["incident"]["posts"][operation]["state"] == "claimed"


@pytest.mark.parametrize("recovery_source", ["deferred", "terminal"])
def test_owner_absent_parent_confirmation_rechecks_recovery_before_any_send(recovery_source):
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    original_id = ledger.states[SCOPE]["incident"]["id"]
    if recovery_source == "deferred":
        assert incidents.prepare(ledger, IDENTITY, [success()], success=lambda *_: (None, None)) == []
        assert ledger.states[SCOPE]["deferred"] == [success()]
    check = mock.Mock(return_value=(success() if recovery_source == "terminal" else None, None))
    records = incidents.reconcile(ledger, IDENTITY, original_id, "parent", "not-delivered", "",
                                  ancestor=lambda *_: True, success=check)
    check.assert_called_once_with(ledger.api, SCOPE, success() if recovery_source == "deferred" else None, None)
    incidents.deliver(ledger, records, slack)
    assert records == [] and slack.calls == []
    assert ledger.states[SCOPE]["incident"]["id"] == original_id
    assert ledger.states[SCOPE]["incident"]["resolution"] == success()
    assert ledger.states[SCOPE]["incident"]["posts"] == {}
    assert ledger.states[SCOPE]["deferred"] == []


def test_owner_confirmed_absent_old_retry_after_recovery_updates_parent_only():
    ledger, slack, retry = delivered_parent_with_uncertain_retry()
    parent = ledger.states[SCOPE]["incident"]["posts"]["parent"]["ts"]
    value = incidents.fold(ledger.states[SCOPE], success(), IDENTITY, ancestor=lambda *_: True)
    ledger.states[SCOPE] = value  # A verified old receipt can retain the uncertain retry.
    operation = "attempt:" + incidents.observation_key(retry)
    slack.calls.clear()
    records = incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None))
    assert len(records) == 1
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    slack.calls.clear()
    records = incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], operation, "not-delivered", "")
    incidents.deliver(ledger, records, slack)
    assert records == [] and slack.calls == []
    assert ledger.states[SCOPE]["incident"]["posts"]["parent"]["ts"] == parent
    assert operation not in ledger.states[SCOPE]["incident"]["posts"]


def test_owner_confirmed_absent_historical_retry_never_recreates_reply_while_open():
    ledger, slack, retry = delivered_parent_with_uncertain_retry()
    value = ledger.states[SCOPE]
    parent = value["incident"]["posts"]["parent"]["ts"]
    operation = "attempt:" + incidents.observation_key(retry)
    records = incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], operation, "not-delivered", "",
                                  success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == parent
    assert set(ledger.states[SCOPE]["incident"]["posts"]) == {"parent"}
    assert ledger.states[SCOPE]["incident"]["resolution"] is None
    assert incidents.prepare(ledger, IDENTITY, [retry], success=lambda *_: (None, None)) == []


def test_confirming_one_old_retry_never_authorizes_other_uncertain_retries_after_recovery():
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None)), slack)
    parent = ledger.states[SCOPE]["incident"]["posts"]["parent"]["ts"]
    retries = [observation(run_id=102 + index, time=f"2026-10-06T09:0{index}:00Z") for index in range(2)]
    incidents.prepare(ledger, IDENTITY, retries, success=lambda *_: (None, None))
    value = incidents.fold(ledger.states[SCOPE], success(), IDENTITY, ancestor=lambda *_: True)
    for item in retries:
        value["incident"]["posts"]["attempt:" + incidents.observation_key(item)] = {"state": "claimed", "ts": None}
    ledger.states[SCOPE] = json.loads(json.dumps(value, sort_keys=True))
    first, second = ["attempt:" + incidents.observation_key(item) for item in retries]
    slack.calls.clear()
    records = incidents.reconcile(ledger, IDENTITY, value["incident"]["id"], first, "delivered", "1791270000.000099")
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == parent
    assert ledger.states[SCOPE]["incident"]["posts"][second] == {"state": "claimed", "ts": None}
    assert incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None)) == []


@pytest.mark.parametrize("same_batch", [False, True])
def test_new_failure_waits_for_prior_parent_green_update_acknowledgement(same_batch):
    ledger, slack = MemoryLedger(), FakeSlack()
    incidents.deliver(ledger, incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None)), slack)
    old_id = ledger.states[SCOPE]["incident"]["id"]
    parent = ledger.states[SCOPE]["incident"]["posts"]["parent"]["ts"]
    newer_failure = observation(run_id=102, sha="b" * 40, time="2026-10-06T11:00:00Z")
    if same_batch:
        records = incidents.prepare(ledger, IDENTITY, [success(), newer_failure], ancestor=lambda *_: True, success=lambda *_: (None, None))
    else:
        records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (success(), None))
        slack.update_crash = True
        with pytest.raises(SlackError, match="interrupted"):
            incidents.deliver(ledger, records, slack)
        records = incidents.prepare(ledger, IDENTITY, [newer_failure], ancestor=lambda *_: True, success=lambda *_: (None, None))
    assert ledger.states[SCOPE]["incident"]["id"] == old_id
    assert ledger.states[SCOPE]["deferred"] == [newer_failure]
    slack.calls.clear()
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["update"]
    assert slack.calls[0][2]["ts"] == parent and "Resolved" in slack.calls[0][1]["text"]
    assert ledger.states[SCOPE]["incident"]["parent_view_sha256"] == incidents.parent_view_sha256(ledger.states[SCOPE])
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (None, None))
    assert records[0]["payload"]["state"]["incident"]["id"] != old_id
    assert records[0]["payload"]["state"]["incident"]["failures"] == [newer_failure]
    assert ledger.states[SCOPE]["deferred"] == []
    slack.calls.clear()
    incidents.deliver(ledger, records, slack)
    assert [item[0] for item in slack.calls] == ["post"]
    assert "Open" in slack.calls[0][1]["text"]


@pytest.mark.parametrize("change", [
    lambda value: value["incident"].update(parent_view_sha256="bad"),
    lambda value: value["incident"].update(parent_view_sha256="f" * 64),
    lambda value: value["incident"]["posts"].update({"resolved:wrong": {"state": "claimed", "ts": None}}),
])
def test_malformed_parent_acknowledgement_and_retired_operation_identity_fail(change):
    value = state()
    change(value)
    with pytest.raises(incidents.IncidentError):
        incidents.validate_state(value)


@pytest.mark.parametrize("kind,scope", [("job", "job:selector"), ("workflow", "workflow:bucket-hygiene-audit.yml")])
def test_successful_job_or_workflow_does_not_claim_verified_mutation(kind, scope):
    first = observation(kind=kind, scope=scope)
    recovery = {**first, "conclusion": "success", "run_id": 103, "time": "2026-10-06T10:18:44Z"}
    value = incidents.fold(incidents.fold(None, first, IDENTITY), recovery, IDENTITY, ancestor=lambda *_: True)
    payload = incidents.render(value)["text"]
    assert "Resolved" in payload and f"{'Job' if kind == 'job' else 'Workflow'} completed successfully" in payload
    assert "publication completed" not in payload.lower() and "deployment recovery verified" not in payload.lower()
    assert "Mutation state" not in payload and "unknown" not in payload.lower()


def test_receipt_recovery_explains_completed_publication_without_replay():
    first = observation(scope="publication:pr-208:apply", kind="publication", label="Dataset PR #208 (apply)",
                        job_name="Apply approved PR mutation plans (PR #208)")
    value = incidents.fold(None, first, IDENTITY)
    assert "mutation records before retrying" in incidents.render(value)["text"]
    repaired = {**first, "conclusion": "success", "run_id": 103, "time": "2026-10-06T10:18:44Z",
                "job_name": "Complete publication receipt (PR #208; run 100; attempt 1)"}
    value = incidents.fold(value, repaired, IDENTITY, ancestor=lambda *_: True)
    payload = incidents.render(value)["text"]
    assert "Publication completed" in payload and "receipt repaired without replaying" in payload


def test_signed_healthy_watermark_advances_without_another_recovery_post():
    ledger, slack = MemoryLedger(), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (success(), None))
    incidents.deliver(ledger, records, slack)
    count = len(slack.calls)
    newer = success(sha="c" * 40, run_id=104, time="2026-10-06T11:00:00Z")
    assert incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (newer, None)) == []
    assert ledger.states[SCOPE]["healthy"] == newer
    assert ledger.states[SCOPE]["incident"]["resolution"] == success()
    late = observation(sha="b" * 40, run_id=105, time="2026-10-06T11:30:00Z")
    assert incidents.prepare(ledger, IDENTITY, [late], ancestor=lambda *_: True, success=lambda *_: (newer, None)) == []
    assert len(slack.calls) == count


def test_checkpoint_sealing_requires_exact_owner_review_and_sends_nothing():
    ledger = MemoryLedger()
    record = signed_record()
    ledger.api.get.return_value = record
    ledger.api.pages.return_value = [record]
    digest = hashlib.sha256(emissions.canonical(record["payload"])).hexdigest()
    assert incidents.seal_checkpoint(ledger, IDENTITY, record["payload"]["state"]["incident"]["id"], f"checkpoint:10:{digest}") == []
    assert len(ledger.writes) == 1
    with pytest.raises(incidents.IncidentError, match="reviewed payload"):
        incidents.seal_checkpoint(ledger, IDENTITY, record["payload"]["state"]["incident"]["id"], "checkpoint:10:" + "0" * 64)


def test_checkpoint_sealing_reverifies_original_recovery_and_newer_health_separately():
    ledger = MemoryLedger()
    record = signed_record()
    recovered = incidents.fold(record["payload"]["state"], success(), IDENTITY, ancestor=lambda *_: True)
    newer = success(sha="c" * 40, run_id=104, time="2026-10-06T11:00:00Z",
                    proof={"record_id": 6881366175, "status_id": 19335159324, "artifact": "terraform@sha256:" + "e" * 64})
    record["payload"]["state"] = incidents.fold(recovered, newer, IDENTITY, ancestor=lambda *_: True)
    record["payload"]["state"]["terminal_validation"] = {"evidence_sha256": "a" * 64, "contract_sha256": "b" * 64}
    ledger.api.get.return_value = record
    ledger.api.pages.return_value = [record]
    digest = hashlib.sha256(emissions.canonical(record["payload"])).hexdigest()
    operation = f"checkpoint:10:{digest}"
    with mock.patch.object(incidents, "verify_saved_success") as verify, mock.patch.object(deployments, "git_ancestor", return_value=True):
        assert incidents.seal_checkpoint(ledger, IDENTITY, recovered["incident"]["id"], operation) == []
        assert [call.args[1] for call in verify.call_args_list] == [success(), newer]
        assert ledger.writes[-1][1]["terminal_validation"] is None
        assert record["payload"]["state"]["terminal_validation"] is not None
    with mock.patch.object(incidents, "verify_saved_success"), mock.patch.object(deployments, "git_ancestor", return_value=False):
        with pytest.raises(incidents.IncidentError, match="ancestry"):
            incidents.seal_checkpoint(ledger, IDENTITY, recovered["incident"]["id"], operation)


def test_saved_recovery_requires_exact_signed_historical_status_not_latest_status():
    api = mock.Mock()
    evidence = success()
    proof = evidence["proof"]
    record = {"id": proof["record_id"], "sha": evidence["sha"]}
    status = {"id": proof["status_id"], "state": "success", "description": "applied", "created_at": evidence["time"],
              "log_url": emissions.invocation(incidents.REPOSITORY, evidence["run_id"], evidence["attempt"])}
    api.get.return_value = record
    api.pages.return_value = [{**status, "id": proof["status_id"] + 1, "state": "failure"}, status]
    payload = {"target": "pmtiles-cdn", "artifact": proof["artifact"]}
    with mock.patch.object(deployments, "verify_record", return_value=payload), mock.patch.object(deployments, "verify_receipt") as verify:
        incidents.verify_saved_success(api, evidence)
        verify.assert_called_once_with(api, incidents.REPOSITORY, record, status)
        assert api.get.call_args.args[0].endswith(f"/deployments/{proof['record_id']}")
        with pytest.raises(incidents.IncidentError, match="differs"):
            incidents.verify_saved_success(api, {**evidence, "time": "2026-10-06T10:18:45Z"})
    with mock.patch.object(deployments, "verify_record", return_value=payload), mock.patch.object(deployments, "verify_receipt", side_effect=deployments.DeploymentError("unsigned")):
        with pytest.raises(deployments.DeploymentError, match="unsigned"):
            incidents.verify_saved_success(api, evidence)


@pytest.mark.parametrize("name,recovered_name,filename", [
    ("Catalog viewer deploy", "Catalog / Viewer deploy", "catalog-viewer-deploy.yml"),
    ("Deployment terminal verification", "Deployments / Completion check", "deployment-verification.yml"),
    ("Publication input retention", "Data / Publication input retention", "publication-input-retention.yml"),
    ("Scratch cleanup audit", "Data / Scratch cleanup audit", "scratch-cleanup-audit.yml"),
])
def test_unattended_startup_failure_with_no_jobs_retains_workflow_identity(name, recovered_name, filename):
    api = mock.Mock()
    run = {"id": 100, "run_attempt": 1, "name": name, "event": "workflow_run", "head_sha": SHA,
           "conclusion": "startup_failure", "updated_at": "2026-10-06T10:18:44Z", "status": "completed",
           "head_branch": "main", "head_repository": {"full_name": incidents.REPOSITORY}}
    event = {"workflow_run": run, "repository": {"full_name": incidents.REPOSITORY}}
    api.pages.return_value = []
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=True):
        failed = incidents.source_observations(api, event, {})
        assert len(failed) == 1 and failed[0]["kind"] == "workflow"
        assert failed[0]["scope"] == "workflow:" + filename
        run.update(name=recovered_name, conclusion="success", updated_at="2026-10-06T11:00:00Z")
        recovered = incidents.source_observations(api, event, {})[0]
        opened = incidents.fold(None, failed[0], IDENTITY)
        assert incidents.fold(opened, recovered, IDENTITY, ancestor=lambda *_: True)["incident"]["resolution"] == recovered
        with pytest.raises(incidents.IncidentError, match="observation scope changed"):
            incidents.fold(opened, {**recovered, "scope": "workflow:other.yml"}, IDENTITY, ancestor=lambda *_: True)
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=False):
        assert incidents.source_observations(api, event, {}) == []


@pytest.mark.parametrize("conclusion", ["success", "failure", "cancelled", "timed_out"])
@pytest.mark.parametrize("name", incidents.alerts.WORKFLOW_NAMES["catalog-web-deploy.yml"])
def test_idle_catalog_probe_neither_opens_nor_resolves_an_incident(conclusion, name):
    api = mock.Mock()
    run = {"id": 100, "run_attempt": 1, "name": name, "event": "schedule", "head_sha": SHA,
           "conclusion": conclusion, "updated_at": "2026-10-06T10:18:44Z", "status": "completed",
           "head_branch": "main", "head_repository": {"full_name": incidents.REPOSITORY}}
    event = {"workflow_run": run, "repository": {"full_name": incidents.REPOSITORY}}
    api.pages.return_value = [
        {"id": 1, "name": "Check for catalog input changes", "status": "completed", "conclusion": conclusion, "completed_at": run["updated_at"]},
        {"id": 2, "name": "Build and publish catalog web", "status": "completed", "conclusion": "skipped", "completed_at": run["updated_at"]},
    ]
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=True) as verify:
        assert incidents.source_observations(api, event, {}) == []
    verify.assert_called_once_with(api, run)


@pytest.mark.parametrize("scenario", ["probe", "obsolete", "publisher", "preactivation-publisher", "failure", "timed_out",
                                      "startup_failure", "untrusted", "jobs-error", "empty-ci", "completion"])
def test_prepare_cli_skips_only_empty_successful_scheduled_catalog_observation(tmp_path, monkeypatch, scenario):
    filename = {"empty-ci": "ci.yml", "completion": "deployment-verification.yml"}.get(scenario, "catalog-web-deploy.yml")
    name = incidents.alerts.WORKFLOW_NAMES[filename][0]
    conclusion = scenario if scenario in {"failure", "timed_out", "startup_failure"} else "success"
    repository = {"id": 1, "full_name": incidents.REPOSITORY}
    source = {"id": 100, "run_attempt": 1, "name": name, "event": "push" if scenario == "empty-ci" else "schedule",
              "workflow_id": 2, "path": ".github/workflows/" + filename, "head_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=incidents.ROOT, text=True).strip(),
              "conclusion": conclusion, "updated_at": "2026-10-06T10:18:44Z", "status": "completed",
              "head_branch": "main", "head_repository": repository, "repository": repository}
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"workflow_run": source, "repository": repository}))
    jobs = [] if scenario in {"startup_failure", "empty-ci", "completion"} else [
        {"id": 1, "name": "Check for catalog input changes", "status": "completed", "conclusion": conclusion,
         "completed_at": source["updated_at"]},
        {"id": 2, "name": "Build and publish catalog web", "status": "completed",
         "conclusion": "success" if "publisher" in scenario else "skipped", "completed_at": source["updated_at"]},
    ]
    api = mock.Mock()
    authoritative = {**source, "head_sha": "b" * 40} if scenario == "untrusted" else source
    if scenario == "obsolete":
        authoritative = {**source, "run_attempt": 2}
    api.get.side_effect = [authoritative, {"id": 2, "path": source["path"]}, repository]
    jobs_path = f"repos/{incidents.REPOSITORY}/actions/runs/100/attempts/1/jobs?per_page=100"
    def pages(path, **kwargs):
        if path == jobs_path:
            if scenario == "jobs-error":
                raise deployments.DeploymentError("incomplete jobs enumeration")
            return jobs
        assert scenario == "completion" and "/actions/runs?" in path
        return []
    api.pages.side_effect = pages
    monkeypatch.setenv("SHARED_DATASETS_SLACK_INCIDENTS_SINCE",
                       "2026-10-07T00:00:00Z" if scenario == "preactivation-publisher" else "2026-10-06T00:00:00Z")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))
    monkeypatch.setattr("sys.argv", ["slack_incidents.py", "prepare", "--event-path", str(event_path), "--work-dir", str(tmp_path)])
    with mock.patch.object(incidents, "GitHub", return_value=api), \
            mock.patch.object(incidents, "worker_context", return_value={"event": "workflow_run"}), \
            mock.patch.object(incidents, "Slack", return_value=FakeSlack()), \
            mock.patch.object(incidents.Ledger, "load", return_value={}) as load, \
            mock.patch.object(incidents.Ledger, "save") as save, \
            mock.patch.object(incidents, "prepare", wraps=incidents.prepare) as prepare:
        if scenario in {"untrusted", "jobs-error"}:
            with pytest.raises((ValueError, deployments.DeploymentError)):
                incidents.main()
            prepare.assert_not_called()
        elif scenario in {"failure", "timed_out", "startup_failure"}:
            # The existing state-machine tests cover failure delivery. Here the
            # CLI boundary must hand the real source observations to it.
            prepare.side_effect = lambda *args, **kwargs: []
            incidents.main()
            prepare.assert_called_once()
        else:
            incidents.main()
            assert load.call_count == (0 if scenario in {"probe", "obsolete"} else 1)
            assert prepare.call_count == (0 if scenario in {"probe", "obsolete"} else 1)
        save.assert_not_called()
    api.post.assert_not_called()
    if scenario not in {"untrusted", "obsolete"}:
        assert api.pages.call_args_list[0] == mock.call(jobs_path, field="jobs")
    if scenario == "completion":
        assert len(api.pages.call_args_list) == 2  # The hourly replay still runs.
    assert json.loads((tmp_path / "prepared.json").read_text()) == []


@pytest.fixture(params=["worker", "probe"])
def identity_client(request):
    from scripts import operational_safety_check as safety
    return incidents.GitHub if request.param == "worker" else safety.GitHub


@pytest.mark.parametrize("path", [
    f"repos/{incidents.REPOSITORY}",
    f"repos/{incidents.REPOSITORY}/actions/workflows/42",
    f"repos/{incidents.REPOSITORY}/actions/workflows/ci.yml",
])
def test_identity_snapshot_is_isolated_cold_and_does_not_cache_failed_reads(path, identity_client):
    with mock.patch("scripts.dataset_mutation_authorization.read", side_effect=[
            RuntimeError("identity unavailable"), b'{"nested":{"id":1}}', b'{"nested":{"id":2}}']) as read:
        api = identity_client()
        with pytest.raises(RuntimeError, match="identity unavailable"):
            api.get(path)
        first = api.get(path)
        first["nested"]["id"] = 99
        assert api.get(path) == {"nested": {"id": 1}}
        assert identity_client().get(path) == {"nested": {"id": 2}}
    assert read.call_count == 3


@pytest.mark.parametrize("path", [
    f"repos/{incidents.REPOSITORY}/actions/runs/100",
    f"repos/{incidents.REPOSITORY}/actions/runs/100/attempts/1",
    f"repos/{incidents.REPOSITORY}/deployments/10",
    f"repos/{incidents.REPOSITORY}/deployments/10/statuses?per_page=100",
    f"repos/{incidents.REPOSITORY}/actions/workflows/ci.yml?ref=main",
    f"repos/{incidents.REPOSITORY}/actions/workflows/ci.yml/extra",
    f"repos/{incidents.REPOSITORY}?extra=true",
    "repos/Other/repository",
    "repos/Other/repository/actions/workflows/ci.yml",
])
def test_operational_and_nonidentity_gets_always_refresh(path, identity_client):
    with mock.patch("scripts.dataset_mutation_authorization.read", side_effect=[b'{"id":1}', b'{"id":2}']) as read:
        api = identity_client()
        assert api.get(path) == {"id": 1}
        assert api.get(path) == {"id": 2}
    assert read.call_count == 2


def test_identity_snapshot_does_not_cache_paginated_status_history(identity_client):
    path = f"repos/{incidents.REPOSITORY}/deployments/10/statuses?per_page=100"
    with mock.patch("scripts.dataset_mutation_authorization.read", side_effect=[b'[[{"id":1}]]', b'[[{"id":2},{"id":1}]]']) as read:
        api = identity_client()
        assert api.pages(path) == [{"id": 1}]
        assert api.pages(path) == [{"id": 2}, {"id": 1}]
    assert read.call_args_list == [mock.call(path, paginate=True)] * 2


def test_worker_retains_checkpoint_post_transport():
    path = f"repos/{incidents.REPOSITORY}/deployments"
    payload = {"task": "slack-incident", "ref": SHA}
    with mock.patch.object(deployments.subprocess, "check_output", return_value=b'{"id":7}') as transport:
        assert incidents.GitHub().post(path, payload) == {"id": 7}
    assert transport.call_args.args[0] == ["gh", "api", "--method", "POST", path, "--input", "-"]
    assert json.loads(transport.call_args.kwargs["input"]) == payload


def test_hourly_cli_reuses_only_identity_reads_and_preserves_observations(tmp_path, monkeypatch):
    repository = {"id": 1, "full_name": incidents.REPOSITORY}
    now = datetime.now(timezone.utc).replace(microsecond=0)
    timestamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    source = {"id": 100, "run_attempt": 1, "name": incidents.alerts.WORKFLOW_NAMES["deployment-verification.yml"][0],
              "event": "schedule", "workflow_id": 2, "path": ".github/workflows/deployment-verification.yml",
              "head_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=incidents.ROOT, text=True).strip(), "conclusion": "success", "updated_at": timestamp, "created_at": timestamp,
              "status": "completed", "head_branch": "main", "head_repository": repository, "repository": repository}
    ci = {**source, "id": 101, "workflow_id": 3, "path": ".github/workflows/ci.yml", "name": "CI", "event": "push"}
    worker = {**source, "id": 200, "workflow_id": 4, "path": incidents.WORKFLOW, "event": "workflow_run"}
    prefix = f"repos/{incidents.REPOSITORY}"
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"workflow_run": source, "repository": repository}))
    for key, value in {
        "GITHUB_REPOSITORY": incidents.REPOSITORY, "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": incidents.REPOSITORY + "/" + incidents.WORKFLOW + "@refs/heads/main",
        "GITHUB_RUN_ID": "200", "GITHUB_RUN_ATTEMPT": "1",
        "SHARED_DATASETS_SLACK_INCIDENTS_SINCE": "2026-10-01T00:00:00Z",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("sys.argv", ["slack_incidents.py", "prepare", "--event-path", str(event_path), "--work-dir", str(tmp_path)])

    def read(path, *, paginate=False):
        if path == prefix:
            value = repository
        elif "/actions/workflows/" in path:
            key = path.rsplit("/", 1)[1]
            value = next({"id": run["workflow_id"], "path": run["path"]} for run in (source, ci, worker)
                         if key in {str(run["workflow_id"]), run["path"].rsplit("/", 1)[1]})
        elif path.endswith("/actions/runs/200/attempts/1"):
            value = worker
        elif path.endswith("/actions/runs/100"):
            value = source
        elif path.endswith("/actions/runs/101"):
            value = ci
        elif "/actions/runs?" in path:
            value = [{"total_count": 2, "workflow_runs": [source, ci]}]
        elif "/jobs?" in path:
            value = [{"total_count": 0, "jobs": []}]
        else:
            assert path == prefix + "/deployments?environment=slack-incidents&task=slack-incident&per_page=100"
            value = [[]]
        return json.dumps(value).encode()

    histories = []
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))
    for client in (deployments.GitHub, incidents.GitHub):
        with mock.patch.object(incidents, "GitHub", client), \
                mock.patch("scripts.dataset_mutation_authorization.read", side_effect=read) as transport, \
                mock.patch.object(incidents, "datetime", wraps=datetime) as clock, \
                mock.patch.object(incidents, "Slack", return_value=FakeSlack()), \
                mock.patch.object(incidents, "prepare", wraps=incidents.prepare) as prepare:
            clock.now.return_value = now
            incidents.main()
            histories.append(([call.args[0] for call in transport.call_args_list], copy.deepcopy(prepare.call_args.args[2])))
        assert json.loads((tmp_path / "prepared.json").read_text()) == []
    original, optimized = histories
    assert optimized[1] == original[1] and len(optimized[1]) == 2
    assert len(original[0]) == 17 and len(optimized[0]) == 13
    assert original[0].count(prefix) == 4 and optimized[0].count(prefix) == 1
    assert original[0].count(prefix + "/actions/workflows/2") == 2
    assert optimized[0].count(prefix + "/actions/workflows/2") == 1
    identity_paths = {prefix, *(path for path in original[0] if "/actions/workflows/" in path)}
    assert [path for path in optimized[0] if path not in identity_paths] == [
        path for path in original[0] if path not in identity_paths]


def test_batch_signatures_bind_exact_checkpoint_and_keep_production_single_subject_default():
    record = signed_record()
    status = {"id": 12, "state": "success", "description": "applied", "log_url": emissions.invocation(incidents.REPOSITORY, 11, 1)}
    value = emissions.receipt(incidents.REPOSITORY, record, status)
    subject = {"name": emissions.name(value), "digest": {"sha256": hashlib.sha256(emissions.canonical(value)).hexdigest()}}
    expected = {"sourceRepositoryRef": "refs/heads/main"}
    result = [{"verificationResult": {"signature": {"certificate": expected}, "verifiedTimestamps": ["verified"],
                                      "statement": {"_type": "https://in-toto.io/Statement/v1", "predicateType": emissions.PREDICATE,
                                                    "subject": [subject, {"name": "other.json", "digest": {"sha256": "b" * 64}}]}}}]
    emissions.verify_result(result, value, expected, batch=True)
    with pytest.raises(emissions.EmissionError):
        emissions.verify_result(result, value, expected)
    changed = copy.deepcopy(value)
    changed["payload"]["state"]["identity"]["channel"] = "C987654321"
    with pytest.raises(emissions.EmissionError):
        emissions.verify_result(result, changed, expected, batch=True)


def test_same_named_jobs_from_other_workflows_cannot_close_incident():
    assert incidents.scope_for_job("pending", {}, "deployment-verification.yml")[0] != incidents.scope_for_job("pending", {}, "deployment-recovery.yml")[0]


def test_manual_publisher_reset_uses_complete_same_attempt_pr_identity():
    api = mock.Mock()
    run = {"id": 100, "run_attempt": 1, "name": "Approved dataset mutation", "event": "workflow_dispatch",
           "head_sha": SHA, "conclusion": "success", "updated_at": "2026-10-06T10:18:44Z"}
    job = {"id": 1, "name": "Install reviewed feature-ID reset", "status": "completed", "conclusion": "success", "completed_at": observation()["time"]}
    apply = {**job, "id": 2, "name": "Apply approved PR mutation plans (PR #208)"}
    api.pages.return_value = [job, apply]
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=True):
        result = incidents.source_observations(api, {"workflow_run": run, "repository": {"full_name": incidents.REPOSITORY}}, {})
        assert result[0]["scope"] == "publication:pr-208:reset"
        api.pages.return_value = [job]
        assert incidents.source_observations(api, {"workflow_run": run, "repository": {"full_name": incidents.REPOSITORY}}, {})[0]["kind"] == "job"


@pytest.mark.parametrize("result,ts", [("delivered", "1791270000.000001"), ("not-delivered", "")])
def test_owner_reconciliation_acknowledges_exact_uncertain_operation(result, ts):
    ledger = MemoryLedger()
    records = incidents.prepare(ledger, IDENTITY, [observation()], success=lambda *_: (None, None))
    incident = records[0]["payload"]["state"]["incident"]
    result_records = incidents.reconcile(ledger, IDENTITY, incident["id"], "parent", result, ts)
    assert result_records[0]["payload"]["state"]["incident"]["posts"]["parent"]["state"] == ("delivered" if ts else "claimed")
    ledger.run["actor"]["login"] = "someone"
    with pytest.raises(incidents.IncidentError, match="repository owner"):
        incidents.reconcile(ledger, IDENTITY, incident["id"], "parent", result, ts)


def signed_record():
    value = state()
    value["incident"]["posts"]["parent"] = {"state": "claimed", "ts": None}
    return {"id": 10, "sha": SHA, "ref": SHA, "task": "slack-incident", "environment": "slack-incidents",
            "production_environment": False, "creator": {"login": "github-actions[bot]"},
            "payload": {"schema": incidents.SCHEMA, "state": value, "execution_run_id": 11, "execution_run_attempt": 1}}


def retired_record(*, empty=False):
    record = signed_record()
    record["payload"]["schema"] = "shared-datasets-slack-incident-v3"
    value = record["payload"]["state"]
    del value["terminal_validation"]
    value.update(operation_id=SCOPE, first_failure_at=observation()["time"], stable_since=None,
                 aliases=[SCOPE], source_aliases=["github:100:1"], operational={}, recoveries={},
                 watermarks={}, supervision={}, escalation_at=None, escalation_reason=None)
    if empty:
        value.update(incident=None, first_failure_at=None, source_aliases=[],
                     supervision={SCOPE: {"status": "released"}})
    return record


def load_retired(record, tmp_path):
    api = mock.Mock()
    api.pages.side_effect = lambda path, **_: ([record] if "/deployments?" in path else
                                              [{"id": 12, "state": "success", "description": "applied"}])
    return incidents.Ledger(api, {}, tmp_path).load()


def test_retired_checkpoint_recovery_edits_its_original_parent(tmp_path):
    record = retired_record()
    parent = "1791270000.000001"
    record["payload"]["state"]["incident"]["posts"]["parent"] = {"state": "delivered", "ts": parent}
    with mock.patch.object(emissions, "verify") as verify:
        states = load_retired(json.loads(json.dumps(record)), tmp_path)
    verify.assert_called_once()
    ledger, slack = MemoryLedger(states), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [success()], ancestor=lambda *_: True, success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    assert not any(call[0] == "post" for call in slack.calls)
    assert [(call[0], call[2]) for call in slack.calls] == [("update", {"ts": parent})]
    assert ledger.states[SCOPE]["incident"]["id"] == record["payload"]["state"]["incident"]["id"]
    assert ledger.states[SCOPE]["incident"]["failures"] == record["payload"]["state"]["incident"]["failures"]


def test_retired_checkpoint_does_not_resend_an_uncertain_parent(tmp_path):
    record = retired_record()
    with mock.patch.object(emissions, "verify"):
        states = load_retired(record, tmp_path)
    ledger, slack = MemoryLedger(states), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, [], success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    assert not slack.calls and incidents.pending_posts(ledger.states[SCOPE]) == {"parent": {"state": "claimed", "ts": None}}


def test_retired_registration_is_ignored_only_after_signature_verification(tmp_path):
    record = retired_record(empty=True)
    with mock.patch.object(emissions, "verify", side_effect=emissions.EmissionError("forged")):
        with pytest.raises(emissions.EmissionError, match="forged"):
            load_retired(record, tmp_path)
    with mock.patch.object(emissions, "verify") as verify:
        assert load_retired(record, tmp_path) == {}
    verify.assert_called_once()


def test_later_retired_writer_cannot_replace_current_notification_state(tmp_path):
    record = retired_record()
    record["id"] = incidents.RETIRED_CHECKPOINT_MAX_ID + 1
    with mock.patch.object(emissions, "verify") as verify, pytest.raises(incidents.IncidentError, match="state downgrade"):
        load_retired(record, tmp_path)
    verify.assert_not_called()


@pytest.mark.parametrize("change", [
    {"aliases": [SCOPE, "deployment:dataset-usage"]},
    {"watermarks": {SCOPE: success()}},
    {"unexpected": True},
])
def test_retired_checkpoint_cannot_drop_unrepresented_state(change, tmp_path):
    record = retired_record()
    record["payload"]["state"].update(change)
    with mock.patch.object(emissions, "verify"), pytest.raises(incidents.IncidentError):
        load_retired(record, tmp_path)


def test_retired_setup_requires_a_resolved_checkpoint_and_never_reactivates_deployment():
    record = retired_record()
    value = record["payload"]["state"]
    scope = "deployment:" + incidents.RETIRED_SETUP_TARGET
    value.update(scope=scope, operation_id=scope, aliases=[scope])
    for failure in value["incident"]["failures"]:
        failure["scope"] = scope
    with pytest.raises(incidents.IncidentError, match="unresolved"):
        incidents.migrate_verified_state(value, incidents.RETIRED_SCHEMA)
    value["healthy"] = value["incident"]["resolution"] = success(scope=scope)
    value["watermarks"] = value["recoveries"] = {scope: value["healthy"]}
    assert incidents.migrate_verified_state(value, incidents.RETIRED_SCHEMA)["incident"]["resolution"] == value["healthy"]
    api = mock.Mock()
    assert incidents.terminal_success(api, scope) == (None, None)
    api.pages.assert_not_called()
    with pytest.raises(incidents.IncidentError, match="unregistered"):
        incidents.terminal_success(api, "deployment:unknown")


@pytest.mark.parametrize("change", [
    {"supervision": {SCOPE: {"status": "active"}}},
    {"deferred": [observation()]},
    {"operational": {"source": {}}},
])
def test_retired_empty_registration_cannot_hide_work(change, tmp_path):
    record = retired_record(empty=True)
    record["payload"]["state"].update(change)
    with mock.patch.object(emissions, "verify"), pytest.raises(incidents.IncidentError):
        load_retired(record, tmp_path)


def test_forged_actions_bot_ledger_claim_cannot_choose_parent_or_suppress_real_alert(tmp_path):
    api = mock.Mock()
    api.pages.return_value = [{"id": 12, "state": "success", "description": "applied"}]
    ledger = incidents.Ledger(api, {}, tmp_path)
    with mock.patch.object(emissions, "verify", side_effect=emissions.EmissionError("forged receipt")):
        with pytest.raises(emissions.EmissionError, match="forged"):
            ledger.verify(signed_record())
    with mock.patch.object(emissions, "verify") as verify:
        assert ledger.verify(signed_record())["scope"] == SCOPE
        assert verify.call_args.kwargs == {"original_signer": incidents.WORKFLOW, "batch": True,
                                             "verified_statements": ledger.verified_statements}
    with pytest.raises(deployments.DeploymentError, match="unrecognized deployment record"):
        deployments.record_payload(signed_record())


def test_checkpoint_writes_disable_merges_production_and_auto_inactivation(tmp_path):
    api = mock.Mock()
    def post(path, payload):
        if path.endswith("/deployments"):
            return {"id": 10, "sha": SHA, **copy.deepcopy(payload)}
        return {"id": 12, **payload}
    api.post.side_effect = post
    ledger = incidents.Ledger(api, {"head_sha": SHA, "id": 11, "run_attempt": 1}, tmp_path)
    ledger.save(signed_record()["payload"]["state"], "claims")
    payload = api.post.call_args_list[0].args[1]
    assert payload["required_contexts"] == []
    assert payload["auto_merge"] is False and payload["production_environment"] is False
    assert payload["environment"] == "slack-incidents"
    assert api.post.call_args_list[1].args[1]["auto_inactive"] is False
    assert list((tmp_path / "claims").glob("record-*-status-*.json"))


@pytest.mark.parametrize("target", ["wdpa-monthly", "dataset-usage"])
def test_runtime_started_applied_or_missing_receipt_cannot_establish_terminal_success(target):
    api = mock.Mock()
    record = {"id": 10, "sha": SHA}
    payload = {"target": target, "artifact": "image@sha256:" + "f" * 64}
    status = {"id": 12, "state": "success", "description": "applied", "created_at": "2026-10-06T10:18:44Z",
              "log_url": emissions.invocation(incidents.REPOSITORY, 11, 1)}
    api.pages.side_effect = lambda path: [status] if "/statuses?" in path else [record]
    with mock.patch.object(deployments, "record_payload", return_value=payload), \
            mock.patch.object(incidents, "terminal_contract_sha256", return_value="c" * 64), \
            mock.patch.object(deployments, "verify_record"), mock.patch.object(deployments, "verify_receipt"):
        assert incidents.terminal_success(api, "deployment:" + target) == (None, None)
        payload["target"] = "pmtiles-cdn"
        assert incidents.terminal_success(api, SCOPE)[0]["proof"]["status_id"] == 12
        with mock.patch.object(deployments, "verify_record", side_effect=deployments.DeploymentError("unsigned")):
            with pytest.raises(deployments.DeploymentError, match="unsigned"):
                incidents.terminal_success(api, SCOPE)


def test_exact_completed_ci_jobs_and_publication_negative_controls():
    run = {"id": 100, "run_attempt": 1, "name": "CI", "event": "push", "head_sha": SHA, "conclusion": "failure"}
    event = {"workflow_run": run}
    api = mock.Mock()
    ready = {"id": 1, "name": "ci-ready", "status": "completed", "conclusion": "success", "completed_at": "2026-10-06T08:00:00Z"}
    failed = {"id": 2, "name": observation()["job_name"], "status": "completed", "conclusion": "failure", "completed_at": observation()["time"]}
    api.pages.return_value = [ready, failed]
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=True):
        result = incidents.source_observations(api, event, incidents.job_targets())
        assert len(result) == 1 and result[0]["scope"] == SCOPE
        api.pages.assert_called_with("repos/SkyTruth/shared-datasets-1/actions/runs/100/attempts/1/jobs?per_page=100", field="jobs")
        api.pages.return_value = [ready, {**failed, "conclusion": "skipped"}]
        assert incidents.source_observations(api, event, incidents.job_targets()) == []
    with mock.patch.object(incidents.alerts, "verify_source_event", return_value=False):
        assert incidents.source_observations(api, event, incidents.job_targets()) == []


@pytest.mark.parametrize("name", ["CI", "Deployment terminal verification", "Deployment completion check"])
def test_daily_replay_is_complete_bounded_main_only_and_activation_limited(name):
    api = mock.Mock()
    api.pages.return_value = [{"status": "completed", "name": name, "head_branch": "main", "head_repository": {"full_name": incidents.REPOSITORY}}]
    inside = observation(time="2026-10-06T13:00:00Z")
    with mock.patch.object(incidents, "source_observations", return_value=[observation(), inside, observation(time="2026-10-07T13:00:00Z")]):
        assert incidents.replay_observations(api, "2026-10-06T08:00:00Z", now=datetime(2026, 10, 7, 12, tzinfo=timezone.utc)) == [observation(), inside]
    path = api.pages.call_args.args[0]
    assert "2026-10-06T08%3A00%3A00Z..2026-10-07T12%3A00%3A00Z" in path and "branch=main" in path
    assert api.pages.call_args.kwargs == {"field": "workflow_runs"}
    api.pages.side_effect = deployments.DeploymentError("incomplete API enumeration")
    with pytest.raises(deployments.DeploymentError, match="incomplete"):
        incidents.replay_observations(api, "2026-10-06T08:00:00Z")


def test_owner_cutover_replay_uses_existing_recovery_and_closed_daily_windows(tmp_path, monkeypatch):
    ledger = MemoryLedger()
    operation = "replay:2026-10-06T00:00:00Z..2026-10-08T12:00:00Z"
    with mock.patch.object(incidents, "replay_observations", return_value=[observation()]) as replay, \
            mock.patch.object(incidents, "prepare", return_value=[]) as prepare:
        assert incidents.replay_window(ledger, IDENTITY, operation, now=datetime(2026, 10, 9, tzinfo=timezone.utc)) == []
    assert [(call.args[1], call.kwargs["now"].isoformat()) for call in replay.call_args_list] == [
        ("2026-10-06T00:00:00Z", "2026-10-07T00:00:00+00:00"),
        ("2026-10-07T00:00:00Z", "2026-10-08T00:00:00+00:00"),
        ("2026-10-08T00:00:00Z", "2026-10-08T12:00:00+00:00"),
    ]
    assert prepare.call_args.args == (ledger, IDENTITY, [observation()] * 3)
    assert all(call.kwargs["completed_until"] == datetime(2026, 10, 8, 12, tzinfo=timezone.utc) for call in replay.call_args_list)
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"inputs": {"delivery_result": "replay-window", "incident_id": "workflow-bot-cutover",
                                               "operation": operation, "message_ts": ""}}))
    monkeypatch.setattr("sys.argv", ["slack_incidents.py", "prepare", "--event-path", str(event_path), "--work-dir", str(tmp_path)])
    with mock.patch.object(incidents, "worker_context", return_value=ledger.run), \
            mock.patch.object(incidents, "Ledger", return_value=ledger), \
            mock.patch.object(incidents, "Slack", return_value=FakeSlack()), \
            mock.patch.object(incidents, "replay_observations", return_value=[]):
        incidents.main()
    assert json.loads((tmp_path / "prepared.json").read_text()) == []
    ledger.api.post.assert_not_called()


def test_cutover_replay_keeps_a_run_that_finishes_in_the_following_daily_window():
    ledger = MemoryLedger()
    source = {"status": "completed", "name": "CI", "head_branch": "main", "head_repository": {"full_name": incidents.REPOSITORY}}
    ledger.api.pages.side_effect = [[source], []]
    late = observation(time="2026-10-07T00:10:00Z")
    with mock.patch.object(incidents, "source_observations", return_value=[late]), \
            mock.patch.object(incidents, "prepare", return_value=[]) as prepare:
        incidents.replay_window(ledger, IDENTITY, "replay:2026-10-06T00:00:00Z..2026-10-08T00:00:00Z",
                                now=datetime(2026, 10, 9, tzinfo=timezone.utc))
    assert prepare.call_args.args[2] == [late]


@pytest.mark.parametrize("actor,operation", [
    ("other", "replay:2026-10-06T00:00:00Z..2026-10-08T12:00:00Z"),
    ("jonaraphael", "replay:2026-10-06T00:00:00Z..2026-10-06T00:00:00Z"),
    ("jonaraphael", "replay:2026-10-06T00:00:00Z..2026-10-15T00:00:00Z"),
    ("jonaraphael", "replay:2026-10-10T00:00:00Z..2026-10-11T00:00:00Z"),
    ("jonaraphael", "arbitrary"),
])
def test_cutover_replay_rejects_nonowner_unbounded_and_future_windows(actor, operation):
    ledger = MemoryLedger()
    ledger.run["actor"]["login"] = actor
    with mock.patch.object(incidents, "replay_observations") as replay, pytest.raises(incidents.IncidentError):
        incidents.replay_window(ledger, IDENTITY, operation, now=datetime(2026, 10, 9, tzinfo=timezone.utc))
    replay.assert_not_called()


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def client(responses):
    calls = []
    def opener(request, timeout):
        calls.append((request.full_url, json.loads(request.data), timeout))
        return Response(json.dumps(responses.pop(0)).encode())
    return Slack("xoxb-test-secret", IDENTITY["channel"], opener=opener), calls


def test_slack_api_uses_fixed_channel_exact_thread_without_broadcast():
    slack, calls = client([{"ok": True, "channel": IDENTITY["channel"], "ts": "1791270000.000001"}])
    assert slack.post({"text": "Another failure"}, thread_ts="1791260000.000001") == "1791270000.000001"
    assert calls[0][1]["reply_broadcast"] is False and calls[0][1]["channel"] == IDENTITY["channel"]
    with pytest.raises(TypeError):
        slack.post({"text": "hello"}, thread_ts="1791260000.000001", broadcast=True)
    with pytest.raises(SlackError, match="override routing"):
        slack.post({"text": "hello", "channel": "evil"})


def test_permalink_uses_documented_get_query_contract_without_timestamp_conversion():
    ts = "1791270000.000001"
    link = "https://example.slack.com/archives/" + IDENTITY["channel"] + "/p" + ts.replace(".", "")
    calls = []
    def opener(request, timeout):
        calls.append(request)
        assert request.get_method() == "GET"
        assert request.data is None
        parsed = urlsplit(request.full_url)
        assert parsed.scheme == "https" and parsed.netloc == "slack.com"
        assert parsed.path == "/api/chat.getPermalink"
        assert parse_qs(parsed.query) == {"channel": [IDENTITY["channel"]], "message_ts": [ts]}
        assert request.get_header("Authorization") == "Bearer xoxb-test-secret"
        assert request.get_header("Content-type") is None
        assert timeout == 30
        return Response(json.dumps({"ok": True, "permalink": link}).encode())
    slack = Slack("xoxb-test-secret", IDENTITY["channel"], opener=opener)
    assert slack.permalink(ts) == link
    assert len(calls) == 1


@pytest.mark.parametrize("response", [
    {"ok": False, "error": "invalid_arguments"}, {"ok": True}, {"ok": True, "permalink": None},
    {"ok": True, "permalink": "https://evil.example/archives/C123456789/p1791270000000001"},
    {"ok": True, "permalink": "https://example.slack.com/archives/C987654321/p1791270000000001"},
    {"ok": True, "permalink": "https://example.slack.com/archives/C123456789/p1791270000000002"},
    {"ok": True, "permalink": "https://example.slack.com/archives/C123456789/p1791270000000001?redirect=https://evil.example"},
])
def test_permalink_requires_acknowledged_success_and_exact_parent_without_retries(response):
    calls = []
    def opener(request, timeout):
        calls.append(request)
        return Response(json.dumps(response).encode())
    slack = Slack("xoxb-test-secret", IDENTITY["channel"], opener=opener)
    with pytest.raises(SlackError):
        slack.permalink("1791270000.000001")
    assert len(calls) == 1
    assert calls[0].get_method() == "GET"


@pytest.mark.parametrize("method", ["auth.test", "chat.postMessage", "chat.update"])
def test_other_slack_methods_keep_json_post_transport(method):
    def opener(request, timeout):
        assert request.get_method() == "POST"
        assert request.full_url == "https://slack.com/api/" + method
        assert request.get_header("Content-type") == "application/json; charset=utf-8"
        assert json.loads(request.data) == {"channel": IDENTITY["channel"]}
        return Response(b'{"ok":true}')
    Slack("xoxb-test-secret", IDENTITY["channel"], opener=opener).call(method, {"channel": IDENTITY["channel"]})


@pytest.mark.parametrize("response", [{"ok": False, "error": "internal_error"}, {"ok": True},
                                     {"ok": True, "channel": "evil", "ts": "1791270000.000001"},
                                     {"ok": True, "channel": IDENTITY["channel"], "ts": 1791270000.123456}])
def test_slack_http_200_is_insufficient_and_bad_responses_never_acknowledge(response):
    slack, _ = client([response])
    with pytest.raises(SlackError):
        slack.post({"text": "hello"})


def test_persisted_message_timestamp_cannot_be_a_float():
    value = state()
    value["incident"]["posts"]["parent"] = {"state": "delivered", "ts": 1791270000.123456}
    with pytest.raises(incidents.IncidentError, match="acknowledgement"):
        incidents.validate_state(value)


def test_slack_errors_do_not_echo_tokens_and_do_not_retry():
    calls = []
    def opener(request, timeout):
        calls.append(request)
        raise urllib.error.URLError("xoxb-test-secret")
    slack = Slack("xoxb-test-secret", IDENTITY["channel"], opener=opener)
    with pytest.raises(SlackError) as error:
        slack.post({"text": "hello"})
    assert "xoxb-test-secret" not in str(error.value)
    assert len(calls) == 1


def test_malicious_labels_cannot_insert_mentions_and_id_is_retained_in_metadata():
    value = state()
    value["label"] = "<@U123> & <https://evil|click>"
    payload = incidents.render(value)
    assert "<@U123>" not in payload["text"] and "&lt;@U123&gt;" in payload["text"]
    assert value["incident"]["id"] not in payload["text"]
    assert payload["metadata"]["event_payload"]["incident_id"] == value["incident"]["id"]


def test_workflow_has_safe_activation_exact_checkout_signed_claim_barrier_and_preserved_failure_filter():
    root = Path(__file__).resolve().parents[1]
    workflow = load_workflow(root / incidents.WORKFLOW)
    assert set(workflow["jobs"]) == {"incidents"}
    worker = workflow["jobs"]["incidents"]
    assert "INCIDENTS_ENABLED == 'true'" in worker["if"]
    assert worker["concurrency"]["queue"] == "max" and worker["concurrency"]["cancel-in-progress"] is False
    checkout = next(step for step in worker["steps"] if step.get("uses") == pinned('actions/checkout@v7'))
    assert checkout["with"] == {"ref": "${{ github.workflow_sha }}", "fetch-depth": 0, "persist-credentials": False}
    assert "download-artifact" not in str(worker)
    assert "id-token" in worker["permissions"] and "deployments" in worker["permissions"]
    assert "gcp" not in str(worker).lower()
    steps = {step.get("id"): step for step in worker["steps"] if step.get("id")}
    assert "steps.attest-claims.outcome == 'success'" in steps["deliver"]["if"]
    assert "always()" in steps["attest-outcomes"]["if"]
    assert "workflow_dispatch" in workflow_triggers(workflow)
    assert "CI / Validate and deliver" in workflow_triggers(workflow)["workflow_run"]["workflows"]
    assert "Data / Approved mutation" in incidents.alerts.WORKFLOW_PATHS  # Historical runs remain replayable.


@pytest.mark.parametrize('target,caller', [('wdpa-monthly','wdpa'), ('mpatlas-monthly','mpatlas'),
                                         ('eamlis-monthly','eamlis'), ('sea-ice-daily','sea-ice')])
@pytest.mark.parametrize('entrypoint', ['ci', 'manual'])
def test_replay_and_legacy_keep_historical_recovery_identity(target, caller, entrypoint, historical_graph):
    filename = target + '-deploy.yml'
    name = historical_graph.documents[filename]['jobs']['deploy'].get('name', 'deploy')
    if entrypoint == 'ci':
        name = historical_graph.documents['ci.yml']['jobs'][caller].get('name', caller) + ' / ' + name
        filename = 'ci.yml'
    repository = {'id': 17, 'full_name': incidents.REPOSITORY}
    run = {'id': 41701840527, 'run_attempt': 1, 'head_sha': historical_graph.sha, 'workflow_id': 7,
           'name': incidents.alerts.WORKFLOW_NAMES[filename][0], 'path': '.github/workflows/' + filename,
           'head_branch': 'main', 'event': 'push' if entrypoint == 'ci' else 'workflow_run',
           'repository': repository, 'head_repository': repository, 'status': 'completed',
           'conclusion': 'failure', 'updated_at': '2026-11-03T10:00:00Z'}
    failure = {'id': 10, 'name': name, 'status': 'completed', 'conclusion': 'failure',
               'completed_at': run['updated_at']}
    jobs = [failure, {**failure, 'id': 11, 'name': 'ci-ready', 'conclusion': 'success'}] if entrypoint == 'ci' else [failure]
    api = mock.Mock()
    api.get.side_effect = lambda path: repository if path == 'repos/' + incidents.REPOSITORY else (
        {'id': 7, 'path': run['path']} if '/actions/workflows/' in path else copy.deepcopy(run))
    api.pages.side_effect = lambda path, **_: [run] if '/actions/runs?' in path else jobs
    observations = incidents.replay_observations(api, '2026-11-03T00:00:00Z',
                                              now=datetime(2026,11,4,tzinfo=timezone.utc))
    failed = [item for item in observations if item['conclusion'] == 'failure']
    assert len(failed) == 1 and failed[0]['scope'] == 'deployment:' + target
    recovery = {**failed[0], 'run_id': 41701840528, 'job_id': 0, 'conclusion': 'success',
                'time': '2026-11-03T11:00:00Z',
                'proof': {'record_id': 20, 'status_id': 21, 'artifact': 'image@sha256:' + 'f'*64}}
    ledger, slack = MemoryLedger(), FakeSlack()
    records = incidents.prepare(ledger, IDENTITY, failed, success=lambda *_: (None, None))
    incidents.deliver(ledger, records, slack)
    records = incidents.prepare(ledger, IDENTITY, [], ancestor=lambda *_: True, success=lambda *_: (recovery, None))
    incidents.deliver(ledger, records, slack)
    assert ledger.states['deployment:' + target]['incident']['resolution'] == recovery
    with mock.patch.dict(incidents.verified_recovery.__kwdefaults__, success=lambda *_: (recovery, None)), \
         mock.patch.object(incidents.deployments, 'git_ancestor', return_value=True):
        incidents.alerts.resolve_legacy(api, slack, run['id'], '1791270000.000001')
    assert 'Verified ' + target + ' recovery' in json.dumps(slack.calls[-1])


def test_source_graph_rejects_unknown_revision_and_unregistered_paths(historical_graph):
    with pytest.raises(incidents.IncidentError, match='revision'):
        incidents.job_targets(revision='main', workflow='ci.yml')
    with pytest.raises(subprocess.CalledProcessError):
        incidents.job_targets(revision='f'*40, workflow='ci.yml')
    targets = incidents.job_targets(revision=historical_graph.sha, workflow='ci.yml')
    assert incidents.scope_for_job('unknown / Deploy tested WDPA ingestion image', targets, 'ci.yml')[1] == 'job'

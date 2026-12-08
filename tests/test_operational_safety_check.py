"""A periodic probe detects work without mutating incident or delivery state."""
from __future__ import annotations

from scripts.action_pins import pinned
import copy
from datetime import datetime, timedelta, timezone
from functools import cache
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs

import pytest

from scripts import catalog_drift_guard as catalog, collect_release_indexes as indexes
from scripts import deployment_emission as emissions, deployment_revision as deployments
from scripts import operational_safety_check as safety
from scripts import slack_incident_api, slack_incidents as incidents, slack_notify
from scripts.workflow_identity import WORKFLOW_NAMES
from test_deployment_emission import run as emitter_run, verified
from test_slack_incidents import IDENTITY, signed_record

PREFIX = "repos/" + safety.REPOSITORY
NOW = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
START = NOW - timedelta(hours=24)


@pytest.fixture(autouse=True)
def receipt_workspace(tmp_path, monkeypatch):
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    # Source windows and claim ages must use the same clock as the dated receipts.
    monkeypatch.setattr(safety, "datetime", FixtureClock)
    monkeypatch.setattr(safety.alerts, "datetime", FixtureClock)
    monkeypatch.setattr(incidents, "datetime", FixtureClock)
    monkeypatch.setenv("SHARED_DATASETS_SLACK_INCIDENTS_ENABLED", "true")
    monkeypatch.setenv("SHARED_DATASETS_SLACK_BOT_TOKEN", "test-bot-token")
    monkeypatch.delenv("SHARED_DATASETS_SLACK_CHANNEL_ID", raising=False)
    monkeypatch.setenv("SHARED_DATASETS_SLACK_INCIDENTS_SINCE", stamp(START))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(slack_notify, "notify", mock.Mock())
    monkeypatch.setattr(safety, "audit_freshness", mock.Mock(return_value=[]))
    monkeypatch.setattr(safety.subprocess, "check_call", mock.Mock())
    monkeypatch.setattr(safety, "heartbeat_series", mock.Mock(return_value=[]))
    monkeypatch.setattr(safety, "recovery_identity", mock.Mock(return_value=[]))


def stamp(value):
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


@cache
def repository_head():
    return deployments.subprocess.check_output(["git", "rev-parse", "HEAD"],
        cwd=Path(__file__).resolve().parents[1], text=True).strip()


class OperationalAPI:
    def __init__(self):
        self.repository = {"id": 17, "full_name": safety.REPOSITORY}
        self.definitions = {
            name: {"id": identifier, "path": ".github/workflows/" + name}
            for name, identifier in (("unattended-workflow-alert.yml", 12), ("operational-safety-check.yml", 13),
                                     ("catalog-web-deploy.yml", 14), ("bucket-hygiene-audit.yml", 15),
                                     ("deployment-verification.yml", 16))
        }
        self.head = repository_head()
        self.current = self.source(300, "operational-safety-check.yml", status="in_progress", conclusion=None)
        self.emitter = emitter_run(identifier=11, attempt=1, path=incidents.WORKFLOW, event="workflow_run")
        self.runs = {300: self.current, 11: self.emitter}
        self.jobs, self.statuses = {}, {}
        self.sources, self.records, self.production_records, self.calls, self.posts = [], [], [], [], []
        self.fail_on = None
        self.comparison = "diverged"

    def source(self, identifier, filename="bucket-hygiene-audit.yml", *, status="completed", conclusion="failure", attempt=1):
        return {"id": identifier, "run_attempt": attempt, "workflow_id": self.definitions[filename]["id"],
                "name": WORKFLOW_NAMES[filename][0], "path": ".github/workflows/" + filename,
                "head_sha": self.head, "event": "schedule", "head_branch": "main", "status": status,
                "conclusion": conclusion, "repository": copy.deepcopy(self.repository),
                "head_repository": copy.deepcopy(self.repository), "created_at": stamp(NOW - timedelta(hours=1)),
                "updated_at": stamp(NOW - timedelta(minutes=5))}

    def add_source(self, source):
        self.sources.append(source)
        self.runs[source["id"]] = source
        self.jobs[source["id"]] = [{"id": source["id"] + 1000, "name": "audit", "status": "completed",
                                   "conclusion": source["conclusion"], "completed_at": source["updated_at"]}]

    def install_state(self, state):
        record = json.loads(json.dumps(signed_record()))
        record["payload"]["state"] = state
        record["created_at"] = stamp(NOW - timedelta(hours=1))
        self.records = [record]
        self.statuses[record["id"]] = [{"id": 12, "state": "success", "description": "applied", "environment_url": "",
                                       "log_url": emissions.invocation(safety.REPOSITORY, 11, 1)}]

    def _check(self, method, path):
        self.calls.append((method, path))
        if self.fail_on and self.fail_on in path:
            raise RuntimeError("live API unavailable: " + self.fail_on)

    def get(self, path):
        self._check("get", path)
        if "/compare/" in path:
            value = {"status": self.comparison}
        elif path == PREFIX:
            value = self.repository
        elif "/actions/workflows/" in path:
            key = path.rsplit("/", 1)[-1]
            value = self.definitions[key] if key in self.definitions else next(v for v in self.definitions.values() if str(v["id"]) == key)
        elif "/actions/runs/" in path:
            value = self.runs[int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])]
        else:
            raise AssertionError("unexpected GET " + path)
        return copy.deepcopy(value)

    def pages(self, path, field=None):
        self._check("pages", path)
        if "/actions/runs?" in path or "/runs?branch=main" in path:
            value = self.sources
        elif "/jobs?" in path:
            value = self.jobs[int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])]
        elif "/deployments/" in path and "/statuses?" in path:
            value = self.statuses[int(path.split("/deployments/", 1)[1].split("/", 1)[0])]
        elif "/deployments?" in path:
            value = self.records if "environment=slack-incidents" in path else self.production_records
        else:
            raise AssertionError("unexpected enumeration " + path)
        return copy.deepcopy(value)

    def post(self, path, value):
        self.posts.append((path, value))
        pytest.fail("dry reconciliation attempted a remote write")


def acked_job_state(api):
    source = api.source(101, "operational-safety-check.yml")
    job = {"id": 1101, "name": safety.JOB, "conclusion": "failure", "completed_at": stamp(NOW - timedelta(minutes=10))}
    state = incidents.fold(None, incidents.from_job(source, job, incidents.job_targets()), IDENTITY)
    state["incident"]["posts"]["parent"] = {"state": "delivered", "ts": "1791270000.000001"}
    state["incident"]["permalink"] = "https://example.slack.com/archives/" + IDENTITY["channel"] + "/p1791270000000001"
    state["incident"]["parent_view_sha256"] = incidents.parent_view_sha256(state)
    return state


def signed_transport(api):
    record = api.records[0]
    receipt = emissions.receipt(safety.REPOSITORY, record, api.statuses[record["id"]][0])
    return mock.patch.object(emissions, "verified_output",
        return_value=json.dumps(verified(receipt, emitter=api.emitter, signer=incidents.WORKFLOW)))


def dry(api, tmp_path, sources=()):
    return safety.dry_reconciliation(api, api.current, IDENTITY, list(sources), START, NOW, tmp_path)[0]


def test_replay_keeps_three_daily_intervals_with_activation_as_a_floor():
    api = OperationalAPI()
    _, start, end = safety.source_inventory(api, api.current, stamp(NOW - timedelta(days=30)), now=NOW)
    assert end - start == timedelta(hours=72)
    assert parse_qs(api.calls[-1][1].split('?', 1)[1])['created'] == [stamp(start) + '..' + stamp(end)]


@pytest.mark.parametrize("pending", ["deferred", "permalink"])
def test_retained_delivery_or_deferred_work_needs_reconciliation_without_post(tmp_path, pending):
    api = OperationalAPI()
    state = acked_job_state(api)
    if pending == "deferred":
        state["deferred"] = copy.deepcopy(state["incident"]["failures"])
    elif pending == "permalink":
        state["incident"]["permalink"] = ""
    api.install_state(state)
    with signed_transport(api):
        assert dry(api, tmp_path) is False
    assert api.posts == []


def test_successful_safety_source_is_used_when_its_original_incident_needs_recovery(tmp_path):
    api = OperationalAPI()
    recovered = api.source(102, "operational-safety-check.yml", conclusion="success")
    api.add_source(recovered)
    api.jobs[102][0]["name"] = safety.JOB
    assert dry(api, tmp_path, [recovered]) is True
    api.install_state(acked_job_state(api))
    with signed_transport(api):
        assert dry(api, tmp_path, [recovered]) is False
    assert api.posts == []


class CatalogClient:
    def __init__(self):
        self.objects = {indexes.PREFIX + "example.json": "1", catalog.REMOTE_CSV_OBJECT: "2", catalog.REMOTE_WEB_CATALOG_OBJECT: "3"}
        self.fail = None

    def list_blobs(self, _bucket, *, prefix):
        if self.fail == "list":
            raise RuntimeError("GCS listing unavailable")
        return [SimpleNamespace(name=name, generation=value, size=100) for name, value in self.objects.items() if name.startswith(prefix)]

    def bucket(self, _name):
        return self

    def blob(self, name):
        def reload():
            if self.fail == name:
                raise RuntimeError("GCS object unavailable")
        return SimpleNamespace(generation=self.objects[name], reload=reload)


@pytest.fixture
def probe_inputs(tmp_path, monkeypatch):
    api, client = OperationalAPI(), CatalogClient()
    collect, checks = mock.Mock(), mock.Mock(return_value=[SimpleNamespace(ok=True)])
    monkeypatch.setattr(indexes, "collect", collect)
    monkeypatch.setattr(catalog, "run_checks", checks)
    return api, client, tmp_path, collect, checks


def test_discovery_cli_reuses_identities_but_keeps_live_reads_and_output(probe_inputs, monkeypatch):
    api, client, directory, _collect, _checks = probe_inputs
    for identifier in (101, 102):
        api.add_source(api.source(identifier))
    for key, value in {
        "GITHUB_REPOSITORY": safety.REPOSITORY, "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF": safety.REPOSITORY + "/" + safety.WORKFLOW + "@refs/heads/main",
        "GITHUB_RUN_ID": "300", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": str(directory / "outputs"),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(safety.sys, "argv", ["operational_safety_check.py", "--work-dir", str(directory)])
    monkeypatch.setattr(catalog, "get_client", lambda: client)
    monkeypatch.setattr(incidents, "Slack", lambda *_: SimpleNamespace(identity=lambda: IDENTITY))

    def read(path, *, paginate=False):
        if not paginate:
            return json.dumps(api.get(path)).encode()
        field = "workflow_runs" if "/actions/runs?" in path else "jobs" if "/jobs?" in path else None
        rows = api.pages(path, field=field)
        return json.dumps([{field: rows, "total_count": len(rows)}] if field else [rows]).encode()

    with mock.patch("scripts.dataset_mutation_authorization.read", side_effect=read) as transport:
        safety.main()
    paths = [call.args[0] for call in transport.call_args_list]
    assert paths.count(PREFIX) == 1
    assert paths.count(PREFIX + "/actions/workflows/15") == 1
    for identifier in (101, 102):
        assert paths.count(PREFIX + f"/actions/runs/{identifier}") == 1
        assert paths.count(PREFIX + f"/actions/runs/{identifier}/attempts/1/jobs?per_page=100") == 1
    assert json.loads((directory / "result.json").read_text()) == {
        "catalog": False, "reconcile": True, "verify": False}
    assert (directory / "outputs").read_text() == "catalog=false\nreconcile=true\nverify=false\n"
    assert api.posts == []


@pytest.fixture(params=["catalog-web-deploy.yml", "unattended-workflow-alert.yml"])
def dispatch_context(request):
    api = OperationalAPI()
    api.current = api.source(300, request.param, status="in_progress", conclusion=None)
    api.current["event"] = "workflow_dispatch"
    producer = api.source(200, "operational-safety-check.yml", status="in_progress", conclusion=None)
    api.runs.update({300: api.current, 200: producer})
    api.jobs[200] = [{"id": 1200, "run_id": 200, "run_attempt": 1, "head_sha": api.head, "name": safety.JOB,
                     "steps": [{"name": "Check operational work", "status": "completed", "conclusion": "success"}]}]
    environment = {"GITHUB_REPOSITORY": safety.REPOSITORY, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_WORKFLOW_REF": safety.REPOSITORY + "/.github/workflows/" + request.param + "@refs/heads/main",
                   "GITHUB_RUN_ID": "300", "GITHUB_RUN_ATTEMPT": "1"}
    return api, environment, {"inputs": {"safety_run_id": "200", "safety_run_attempt": "1"}}


@pytest.mark.parametrize("defect", [None, "wrong-operation", "acknowledgement", "wrong-incident", "unfinished-probe"])
def test_batch_cli_authenticates_exact_inflight_probe_without_parent_wait(tmp_path, monkeypatch, defect):
    api = OperationalAPI()
    api.current = api.source(300, "unattended-workflow-alert.yml", status="in_progress", conclusion=None)
    api.current["event"] = "workflow_dispatch"
    api.runs[300] = api.current
    api.runs[200] = api.source(200, "operational-safety-check.yml", status="in_progress", conclusion=None)
    api.jobs[200] = [{"run_id": 200, "run_attempt": 1, "head_sha": api.head, "name": safety.JOB,
                     "steps": [{"name": "Check operational work", "status": "completed", "conclusion": "success"}]}]
    inputs = {"delivery_result": "batch", "incident_id": "operational-batch", "operation": "safety:200/1"}
    if defect == "wrong-operation":
        inputs["operation"] = "safety:200/0"
    elif defect == "acknowledgement":
        inputs["message_ts"] = "1791270000.000001"
    elif defect == "wrong-incident":
        inputs["incident_id"] = "SD-123456789ABC"
    elif defect == "unfinished-probe":
        api.jobs[200][0]["steps"][0]["status"] = "in_progress"
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"inputs": inputs}))
    environment = {"GITHUB_REPOSITORY": safety.REPOSITORY, "GITHUB_REF": "refs/heads/main",
                   "GITHUB_WORKFLOW_REF": safety.REPOSITORY + "/" + incidents.WORKFLOW + "@refs/heads/main",
                   "GITHUB_RUN_ID": "300", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": str(tmp_path / "outputs"),
                   "GITHUB_EVENT_PATH": str(event_path), "SHARED_DATASETS_SLACK_INCIDENTS_SINCE": stamp(START)}
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(incidents, "GitHub", lambda: api)
    monkeypatch.setattr(safety, "GitHub", lambda: api)
    slack = mock.Mock()
    slack.identity.return_value = IDENTITY
    monkeypatch.setattr(incidents, "Slack", lambda *_: slack)
    monkeypatch.setattr(safety.sys, "argv", ["slack_incidents.py", "prepare", "--work-dir", str(tmp_path)])
    if defect:
        with pytest.raises((RuntimeError, incidents.IncidentError)):
            incidents.main()
    else:
        incidents.main()
        assert json.loads((tmp_path / "prepared.json").read_bytes()) == []
    assert api.posts == []
    slack.post.assert_not_called()
    slack.update.assert_not_called()


@pytest.mark.parametrize('age,conclusion,expected', [(1,'success',False), (23,'success',True), (24,'success',True), (1,'failure',True), (7,None,False)])
def test_pending_checks_back_off_unchanged_success_but_not_failure(age, conclusion, expected):
    api = OperationalAPI()
    source = api.source(101, 'deployment-verification.yml', status='completed' if conclusion else 'in_progress', conclusion=conclusion)
    source['created_at'] = stamp(NOW-timedelta(hours=age))
    assert safety.verification_due(api, [source], [], now=NOW) is expected
    assert safety.verification_due(api, [], [], now=NOW)


@pytest.mark.parametrize('age', [1, 25])
def test_uncertain_claim_waits_for_owner_and_health_cli_bounds_its_age(probe_inputs, monkeypatch, age):
    api, client, directory, _, _ = probe_inputs
    state = acked_job_state(api)
    state['incident'].update(posts={'parent':{'state':'claimed','ts':None}}, permalink='', parent_view_sha256=None)
    api.install_state(state)
    api.records[0]['created_at'] = stamp(NOW - timedelta(hours=age))
    with signed_transport(api):
        result = safety.probe(api, api.current, IDENTITY, stamp(START), client, directory)
    assert result == {'catalog':False, 'reconcile':False, 'verify':False}
    assert json.loads((directory/'claims.json').read_bytes()) == [{'incident':state['incident']['id'], 'since':api.records[0]['created_at']}]
    (directory/'result.json').write_text(json.dumps(result))
    for k,v in {'GITHUB_REPOSITORY':safety.REPOSITORY, 'GITHUB_REF':'refs/heads/main',
                'GITHUB_WORKFLOW_REF':safety.REPOSITORY+'/'+safety.WORKFLOW+'@refs/heads/main',
                'GITHUB_RUN_ID':'300','GITHUB_RUN_ATTEMPT':'1'}.items():
        monkeypatch.setenv(k,v)
    monkeypatch.setattr(safety,'GitHub',lambda:api)
    monkeypatch.setattr(catalog,'get_client',lambda:client)
    monkeypatch.setattr(safety,'freshness',lambda *_a,**_k:[])
    monkeypatch.setattr(safety.sys,'argv',['safety','--health','--work-dir',str(directory)])
    safety.main()
    problems = json.loads((directory/'health/cache.json').read_bytes())['problems']
    assert any('unconfirmed Slack claim >=24 h' in item for item in problems) is (age > 24)
    assert api.posts == []


def test_freshness_reads_exact_generations_and_bounds_unapproved_pause():
    calls=[]
    class Client:
        def bucket(self, name):
            assert name == catalog.DEFAULT_BUCKET
            return self
        def blob(self, name):
            slug=name.removeprefix(indexes.PREFIX).removesuffix('.json')
            def download(**kwargs):
                assert kwargs == {'if_generation_match':7}
                calls.append(slug)
                return json.dumps({'schema_version':1,'asset_slug':slug,'latest_release':{'date':stamp(NOW)[:10]}, 'releases':[]}).encode()
            return SimpleNamespace(reload=lambda:None, size=100, generation='7', download_as_bytes=download)
    def scheduler(job):
        return {'name':f'projects/shared-datasets-1/locations/us-central1/jobs/{job}', 'state':'PAUSED',
                'userUpdateTime':stamp(NOW-timedelta(hours=72))}
    problems=safety.freshness(Client(), now=NOW, scheduler=scheduler, pauses={})
    assert len(problems)==5 and all('>=72 h' in item for item in problems)
    assert len(calls)==5
    pauses={job:{'owner':'jonaraphael','reason':'reviewed maintenance','expires_at':stamp(NOW+timedelta(hours=1))} for job in safety.CRON_ASSETS}
    assert safety.freshness(Client(), now=NOW, scheduler=scheduler, pauses=pauses)==[]
    pauses['dataset-usage']['expires_at']=stamp(NOW-timedelta(seconds=1))
    assert len(safety.freshness(Client(), now=NOW, scheduler=scheduler, pauses=pauses))==1
    with pytest.raises(RuntimeError, match='unavailable'):
        safety.freshness(Client(), now=NOW, scheduler=lambda _: (_ for _ in ()).throw(RuntimeError('unavailable')))


def test_pending_backoff_never_delays_new_execution_or_new_failure(monkeypatch):
    api=OperationalAPI()
    monkeypatch.setattr(safety.subprocess, 'check_output', lambda *_a, **_k: '{"status":{}}')
    source=api.source(101,'deployment-verification.yml',conclusion='success')
    source['created_at']=stamp(NOW-timedelta(hours=1))
    api.statuses[99]=[{'created_at':stamp(NOW-timedelta(hours=2)), 'environment_url': 'https://console.cloud.google.com/run/jobs/executions/details/us-central1/wdpa-monthly-abcde?project=shared-datasets-1'}]
    assert not safety.verification_due(api,[source],[99],now=NOW)
    api.statuses[99][0]['created_at']=stamp(NOW-timedelta(minutes=30))
    assert safety.verification_due(api,[source],[99],now=NOW)
    failed={**source,'id':102,'conclusion':'failure'}
    assert safety.verification_due(api,[source,failed],[99],now=NOW)


def test_later_main_revision_accepts_only_ancestral_successful_probe_hint(dispatch_context, historical_git_repo):
    api, environment, event=dispatch_context
    previous=historical_git_repo.sha
    api.comparison='ahead'
    api.runs[200]['head_sha']=previous
    api.jobs[200][0]['head_sha']=previous
    safety.validate_safety_dispatch(api,event,environment,workflow=api.current['path'])


def test_daily_absence_uses_checkin_timestamp_at_exact_two_cadences():
    checked=NOW-timedelta(hours=47)
    payload={'updated_at':stamp(checked),'latest_run':{'date':stamp(checked)[:10],'status':'success'}}
    assert safety.fresh_activity(payload,'daily',now=NOW)
    assert not safety.fresh_activity(payload,'daily',now=NOW+timedelta(hours=1))


def test_health_bot_edits_the_same_message_until_recovery(tmp_path, monkeypatch):
    channel = 'C123456789'
    timestamps = iter(['1795624287.297689', '1795800000.000001'])
    calls = []
    def slack_call(self, method, payload):
        assert payload['channel'] == channel
        ts = next(timestamps) if method == 'chat.postMessage' else payload['ts']
        calls.append((method, ts, payload))
        return {'ok': True, 'channel': channel, 'ts': ts}
    monkeypatch.setenv('SHARED_DATASETS_SLACK_CHANNEL_ID', channel)
    monkeypatch.setattr(slack_incident_api.Slack, 'call', slack_call)
    previous = {'problems': [], 'warnings': [], 'notified_at': None}
    monkeypatch.setattr(safety, 'previous_health', lambda *_: previous)
    for hour, problems, warnings, sends in [(0, [], ['paused'], 1), (3, [], ['paused'], 1),
            (24, [], ['paused'], 2), (25, ['expired'], ['paused'], 3),
            (26, [], [], 4), (27, [], [], 4), (28, ['new failure'], [], 5)]:
        safety.report_health(None, {'id': 300 + hour}, tmp_path, problems, warnings, NOW + timedelta(hours=hour))
        previous = json.loads((tmp_path / 'health/cache.json').read_text())
        assert len(calls) == sends
        assert previous['problems'] == problems and previous['warnings'] == warnings
    first = '1795624287.297689'
    assert [(op, ts) for op, ts, _ in calls] == [
        ('chat.postMessage', first), ('chat.update', first), ('chat.update', first),
        ('chat.update', first), ('chat.postMessage', '1795800000.000001')]
    assert [p['blocks'][0]['text']['text'][0] for _, _, p in calls] == ['⚠', '⚠', '❌', '✅', '❌']
    recovered = calls[3][2]['text']
    assert all(value in recovered for value in ('expired', 'paused', '/runs/300', '/runs/326'))
    slack_notify.notify.assert_not_called()


@pytest.mark.parametrize('failure', [RuntimeError('scheduled asset inventory differs from catalog'), safety.subprocess.CalledProcessError(1, ['gcloud', 'scheduler', 'jobs', 'describe', 'wdpa-monthly'])])
def test_health_cli_captures_read_errors_and_expired_policy_without_red_runs(tmp_path, monkeypatch, failure):
    api = OperationalAPI()
    for key, value in {'GITHUB_REPOSITORY': safety.REPOSITORY, 'GITHUB_REF': 'refs/heads/main',
                       'GITHUB_WORKFLOW_REF': safety.REPOSITORY + '/' + safety.WORKFLOW + '@refs/heads/main',
                       'GITHUB_RUN_ID': '300', 'GITHUB_RUN_ATTEMPT': '1'}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(safety, 'GitHub', lambda: api)
    monkeypatch.setattr(catalog, 'get_client', lambda: None)
    monkeypatch.setattr(safety, 'policy_warnings', lambda _: ([], ['hold expired']))
    monkeypatch.setattr(safety, 'freshness', mock.Mock(side_effect=failure))
    monkeypatch.setattr(safety.sys, 'argv', ['safety', '--health', '--work-dir', str(tmp_path)])
    (tmp_path / 'result.json').write_text('{"reconcile":false}')
    (tmp_path / 'claims.json').write_text('[]')
    safety.main()
    report = json.loads((tmp_path/'health/cache.json').read_text())
    assert report['scope'] == safety.HEALTH_SCOPE
    assert report['problems'] == sorted(['hold expired', f'Health check incomplete (freshness): {type(failure).__name__}: {failure}'])
    monkeypatch.setattr(safety, 'previous_health', lambda *_: report)
    safety.main()
    assert slack_notify.notify.call_count == 1


@pytest.mark.parametrize('terminal', [{}, {'completionTime': stamp(NOW)}, {'failedCount': 1}, {'cancelledCount': 1}])
def test_pending_completion_is_probed_before_backoff_and_retry_is_capped(monkeypatch, terminal):
    api = OperationalAPI()
    source = api.source(101, 'deployment-verification.yml', conclusion='success')
    source['created_at'] = stamp(NOW - timedelta(hours=1))
    api.statuses[99] = [{'created_at': stamp(NOW - timedelta(hours=2)), 'environment_url': 'https://console.cloud.google.com/run/jobs/executions/details/us-central1/wdpa-monthly-abcde?project=shared-datasets-1'}]
    probe = mock.Mock(return_value=json.dumps({'status': terminal}))
    monkeypatch.setattr(safety.subprocess, 'check_output', probe)
    assert safety.verification_due(api, [source], [99], now=NOW) is bool(terminal)
    assert safety.verification_due(api, [source], [99], now=NOW + timedelta(hours=22) - timedelta(seconds=1)) is bool(terminal)
    assert safety.verification_due(api, [source], [99], now=NOW + timedelta(hours=23))
    assert probe.call_count == 3 and 'wdpa-monthly-abcde' in probe.call_args.args[0]


def test_health_only_failures_never_create_reconciliation_work_but_infrastructure_failures_do(tmp_path):
    api = OperationalAPI()
    source = api.source(101, 'operational-safety-check.yml')
    api.add_source(source)
    api.jobs[101][0]['steps'] = [{'name': 'Check freshness and stalled operations', 'conclusion': 'failure'}, {'name': 'Retain safety health report', 'conclusion': 'success'}]
    assert dry(api, tmp_path, [source]) is True
    api.jobs[101][0]['steps'].pop()
    assert dry(api, tmp_path, [source]) is False
    api.jobs[101][0]['steps'] = [{'name': pinned('actions/checkout@v7'), 'conclusion': 'failure'}]
    assert dry(api, tmp_path, [source]) is False


def test_expiry_warns_at_72_hours_and_alerts_afterwards_without_releasing_holds():
    holds = json.loads((safety.ROOT / safety.INGESTION_ROLLOUT_HOLDS).read_text())
    # Holds have independent deadlines; one expired hold must not hide another's warning.
    for target, hold in holds.items():
        expiry = datetime.fromisoformat(hold['expires_at'].replace('Z', '+00:00'))
        message = f"{target}: {safety.INGESTION_ROLLOUT_HOLDS} expires {hold['expires_at']} (owner {hold['owner']})"
        assert message not in safety.policy_warnings(expiry - timedelta(hours=97))[0]
        for hours in (96, 72):
            warnings, problems = safety.policy_warnings(expiry - timedelta(hours=hours))
            assert message in warnings and message not in problems
        warnings, problems = safety.policy_warnings(expiry)
        assert message not in warnings
        assert message.replace(' expires ', ' expired ') in problems
        assert set(safety.validate_suspensions(holds, now=expiry + timedelta(days=99))) == set(holds)


def test_reviewed_usage_pause_is_bounded_and_matches_pending_activation():
    pauses = json.loads((safety.ROOT / '.github/scheduler-pauses.json').read_text())
    activation = json.loads((safety.ROOT / 'catalog/dataset-usage-activation.json').read_text())
    assert activation['sources']['gcs_usage']['verified_at'] is None
    assert pauses['dataset-usage']['owner'] == 'jonaraphael'
    expiry = datetime.fromisoformat(pauses['dataset-usage']['expires_at'].replace('Z', '+00:00'))
    assert any('dataset-usage' in item for item in safety.policy_warnings(expiry - timedelta(hours=72))[0])


def test_independent_heartbeat_has_49_hour_absence_and_step_only_webhooks():
    import hcl2
    from workflow_helpers import load_workflow
    workflow = load_workflow(safety.ROOT/'.github/workflows/operational-safety-check.yml')
    job = workflow['jobs']['safety']
    assert 'SHARED_DATASETS_SLACK_WEBHOOK_URL' not in job['env']
    assert {step.get('name') for step in job['steps'] if 'SHARED_DATASETS_SLACK_WEBHOOK_URL' in step.get('env', {})} == {'Check freshness and stalled operations', 'Report safety failure directly'}
    config = hcl2.loads((safety.ROOT/'terraform/envs/prod/monitoring.tf').read_text(), serialization_options=hcl2.utils.SerializationOptions(strip_string_quotes=True))
    resources = {name: values for group in config['resource'] for entries in group.values() for name, values in entries.items()}
    absence = resources['operational_safety_absent']['conditions'][0]['condition_prometheus_query_language'][0]
    assert absence['duration'] == '0s' and absence['evaluation_interval'] == '300s'
    assert 'logging.googleapis.com/log_entry_count' in absence['query'] and '[49h]' in absence['query']
    assert 'log="operational-safety-heartbeat"' in absence['query']
    assert 'monitored_resource="global"' in absence['query']
    assert 'logging.googleapis.com/user/' not in absence['query']
    assert resources['operational_safety_absent']['enabled'] == '${var.cron_alerts_enabled}'
    variables = hcl2.loads((safety.ROOT/'terraform/envs/prod/monitoring_variables.tf').read_text(), serialization_options=hcl2.utils.SerializationOptions(strip_string_quotes=True))
    assert not any('operational_safety_absent_enabled' in item for item in variables['variable'])
    assert 'operational-safety-check.yml' in resources['operational_safety_heartbeat']['filter']
    assert 'operational-safety-heartbeat' in Path(safety.__file__).read_text()


@pytest.mark.parametrize('previous,problems,warnings,sends,status', [
    ({'problems': [], 'warnings': [], 'notified_at': None}, [], [], 0, None),
    ({'problems': [], 'warnings': [], 'notified_at': NOW.isoformat()}, [], [], 0, None),
    ({'problems': ['failed'], 'warnings': [], 'notified_at': NOW.isoformat()}, [], [], 1, 'success'),
    ({'problems': [], 'warnings': ['warn'], 'notified_at': NOW.isoformat()}, [], [], 1, 'success'),
    ({'problems': ['failed'], 'warnings': ['warn'], 'notified_at': NOW.isoformat()}, [], [], 1, 'success'),
    ({'problems': ['failed'], 'warnings': [], 'notified_at': None}, [], [], 0, None),
    ({'problems': [], 'warnings': [], 'notified_at': None}, ['failed'], [], 1, 'error'),
    ({'problems': [], 'warnings': [], 'notified_at': None}, [], ['warn'], 1, 'warning'),
])
def test_health_transitions_from_old_schema_cache(tmp_path, monkeypatch, previous, problems, warnings, sends, status):
    monkeypatch.setattr(safety, 'previous_health', lambda *_: previous)
    safety.report_health(None, {'id': 300}, tmp_path, problems, warnings, NOW)
    assert slack_notify.notify.call_count == sends
    if sends:
        kwargs = slack_notify.notify.call_args.kwargs
        assert kwargs['status'] == status and kwargs['strict'] is True
        assert kwargs['fields']['Incident scope'] == safety.HEALTH_SCOPE
        assert '/actions/runs/300' in kwargs['body']
        if status == 'success':
            assert safety.HEALTH_SCOPE in kwargs['body']
    retained = json.loads((tmp_path / 'health/cache.json').read_text())
    monkeypatch.setattr(safety, 'previous_health', lambda *_: retained)
    safety.report_health(None, {'id': 301}, tmp_path, problems, warnings, NOW)
    assert slack_notify.notify.call_count == sends


def test_first_clean_health_run_without_retained_report(tmp_path, monkeypatch):
    monkeypatch.setattr(safety, 'recent_safety_runs', lambda *_: [])
    safety.report_health(None, {'id': 300}, tmp_path, [], [], NOW)
    slack_notify.notify.assert_not_called()
    assert json.loads((tmp_path / 'health/cache.json').read_text()) == {
        'scope': safety.HEALTH_SCOPE, 'problems': [], 'warnings': [], 'notified_at': None,
    }

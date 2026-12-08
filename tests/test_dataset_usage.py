from __future__ import annotations

import contextlib
import copy
import csv
import datetime as dt
import io
import json
import shutil
import sqlite3

import pytest

from ingestion.dataset_usage import run
from ingestion.dataset_usage.model import Classifier, SOURCES, iso, report
from ingestion.dataset_usage.stream import usage_records
from services.catalog_viewer import usage

NOW = dt.datetime(2026, 10, 7, 9, tzinfo=dt.UTC)
BUCKET = "shared"
ROWS = [{"asset_slug": "example", "title": "Example", "status": "active", "canonical_path": "gs://shared/category/example/latest/example.csv", "access_tier": "public"}]
CONFIG = {"schema_version": 3, "raw_retention_days": 7, "collection_enabled": True, "referrers": {"app.example.org": "Inferred app"}}


def classifier():
    return Classifier(ROWS, copy.deepcopy(CONFIG), BUCKET)


@pytest.mark.parametrize('days', [None, True, 2, 6, 31, 7.0])
def test_raw_retention_rejects_policies_without_delivery_and_recovery_room(days):
    config = {**CONFIG, 'raw_retention_days': days}
    with pytest.raises(ValueError, match='Raw retention'):
        Classifier(ROWS, config, BUCKET)


def activation(c):
    return {"schema_version": 3, "configuration_sha256": c.version, "estimated_monthly_cost_usd": 10,
            "sources": {source: {"verified_at": iso(NOW), "checks": dict.fromkeys(run.TRAFFIC_CHECKS[source], True)} for source in SOURCES},
            "evidence": {"cost": {"measurement_days": 7, "scope": "tracker_incremental",
                                  "monthly_usd": {key: (10 if key == "worker" else 0) for key in run.COST_COMPONENTS}}}}


def raw(path="category/example/latest/example.csv", *, method="GET", status=200, identity="one", when=NOW):
    return {"cs_bucket": BUCKET, "cs_object": path, "cs_uri": "/shared/" + path,
            "time_micros": str(int(when.timestamp() * 1_000_000)), "s_request_id": identity,
            "cs_method": method, "sc_status": str(status), "sc_bytes": "23"}


@pytest.mark.parametrize("path,method,status,kind", [
    ("category/example/latest/example.csv", "GET", 206, "read"),
    ("_catalog/releases/example.json", "GET", 200, "interest"),
    ("category/example/releases/2026-10-01/example.metadata.ndjson.gz", "HEAD", 200, "interest"),
    ("category/example/latest/example.csv", "GET", 304, "interest"),
    ("category/example/latest/example.csv", "GET", 403, "failed"),
])
def test_classification_preserves_cached_sdk_interest(path, method, status, kind):
    event = classifier().event("gcs_usage", raw(path, method=method, status=status), {})
    assert event["kind"] == kind
    assert event["confidence"] == "unknown"


def test_exact_nonce_excludes_only_successful_source_and_asset_probe():
    token = "usage-probe-" + "a" * 32
    entry = raw()
    entry["cs_uri"] += "?probe=" + token
    probes = {token: {"source": "gcs_usage", "slug": "example"}}
    assert classifier().event("gcs_usage", entry, probes)["kind"] == "maintenance"
    assert classifier().event("gcs_usage", entry, {token: {"source": "catalog", "slug": "example"}})["kind"] == "read"
    entry["sc_status"] = "403"
    assert classifier().event("gcs_usage", entry, probes)["kind"] == "failed"


@pytest.mark.parametrize("path", ["_catalog/catalog.json", "category/example/README.md", "category/example/runs/one.json", "storage-usage_usage_2026.csv"])
def test_general_catalog_and_non_dataset_paths_ignored(path):
    entry = raw(path)
    entry.pop("s_request_id")
    assert classifier().event("gcs_usage", entry, {}) is None


def test_csv_header_forward_compatible_and_record_bounded():
    header = 'time_micros,cs_bucket,cs_method,cs_uri,sc_status,s_request_id,new_optional\n'
    assert list(usage_records(io.StringIO(header+'1,shared,GET,/shared/file,200,a,extra\n')))[0]['new_optional'] == 'extra'
    with pytest.raises((ValueError, csv.Error)):
        list(usage_records(io.StringIO('x\n' + 'x' * 600000)))


class Store:
    def __init__(self, root):
        self.root = root
        self.items = []
        self.generation = 0
        self.payload = None
        self.fail = False
    def load(self, destination):
        if self.generation:
            shutil.copyfile(self.root / "committed.sqlite", destination)
        manifest = {"ledger": {"sha256": run.file_digest(self.root / "committed.sqlite")}} if self.generation else None
        return manifest, self.generation
    def inputs(self):
        yield from self.items
    @contextlib.contextmanager
    def records(self, item):
        original = next(row for row in self.items if row["name"] == item["name"] and row["generation"] == item["generation"])
        yield iter(original["records"])
    def publish(self, ledger, payload, generation):
        if self.fail or generation != self.generation:
            raise RuntimeError("publication interrupted or concurrent writer")
        shutil.copyfile(ledger, self.root / "committed.sqlite")
        self.payload = payload
        self.generation += 1
        return {"generated_at": payload["generated_at"]}


def execute(store, tmp_path, when=NOW, **kwargs):
    directory = tmp_path / f"run-{len(list(tmp_path.iterdir()))}"
    directory.mkdir()
    c = classifier()
    return run.collect(store, c, activation(c), when, directory, configuration_healthy=True, **kwargs)


def seeded(tmp_path, days=460):
    db = sqlite3.connect(tmp_path / "ledger.sqlite")
    c = classifier()
    completed = (NOW-dt.timedelta(hours=48)).date()-dt.timedelta(days=1)
    start = completed-dt.timedelta(days=days-1)
    run.initialize(db, c, dt.datetime.combine(start-dt.timedelta(days=1), dt.time(9), dt.UTC), activation(c))
    for offset in range(days):
        for source in SOURCES:
            db.execute("INSERT INTO coverage VALUES(?,?, 'healthy','probe verified')", ((start+dt.timedelta(days=offset)).isoformat(), source))
    return db


@pytest.mark.parametrize("days", [0, 1, 90])
def test_activity_visible_immediately_without_required_history(tmp_path, days):
    db = seeded(tmp_path, days)
    run.add_event(db, classifier().event("gcs_usage", raw(), {}))
    payload = report(db, NOW)
    asset = payload["assets"][0]
    assert asset["last_read"] == iso(NOW)
    assert asset["windows"]["30"][0]["requests"] == 1
    assert set(asset) == {"slug", "title", "lifecycle_status", "registered_on", "last_read", "last_interest", "last_catalog", "windows"}
    assert set(asset["windows"]) == {"30", "90"}
    assert payload["observed_through"] == "2026-10-04"
    assert all(row["healthy_days"] == days and row["unknown_days"] == 460 - days for row in payload["source_health"])
    assert "logs cannot prove non-use of downloaded copies" in payload["disclaimer"]


def test_interest_gaps_policy_changes_and_lifecycle_remain_visible(tmp_path):
    db = seeded(tmp_path)
    run.add_event(db, classifier().event("gcs_usage", raw("_catalog/releases/example.json"), {}))
    assert report(db, NOW)["assets"][0]["last_interest"] == iso(NOW)
    db.execute("UPDATE coverage SET state='gap' WHERE source='gcs_usage'")
    payload = report(db, NOW)
    assert next(row for row in payload["source_health"] if row["source"] == "gcs_usage")["gap_days"] == 460
    assert payload["assets"][0]["windows"]["30"][0]["application"] == "Unknown"
    assert report(db, NOW, iso(NOW-dt.timedelta(days=3)))["stale"] is True
    c = classifier()
    c.version = "new-policy"
    run.initialize(db, c, NOW, activation(c))
    assert report(db, NOW)["assets"][0]["last_interest"] == iso(NOW)
    run.initialize(db, Classifier([], CONFIG, BUCKET), NOW, {})
    assert report(db, NOW)["assets"][0]["lifecycle_status"] == "absent"


@pytest.mark.parametrize("age,counts", [(29, (1, 1)), (30, (0, 1)), (89, (0, 1)), (90, (0, 0))])
def test_activity_window_boundaries_preserve_last_read(tmp_path, age, counts):
    db = seeded(tmp_path)
    at = NOW - dt.timedelta(days=age)
    run.add_event(db, classifier().event("gcs_usage", raw(when=at), {}))
    asset = report(db, NOW)["assets"][0]
    assert tuple(sum(group["requests"] for group in asset["windows"][window]) for window in ("30", "90")) == counts
    assert asset["last_read"] == iso(at)


@pytest.mark.parametrize("headers,status", [({}, 401), ({"X-Goog-Authenticated-User-Email": "accounts.google.com:person@other.org"}, 403)])
def test_private_usage_direct_endpoint_requires_iap(headers, status):
    response = usage.handle("GET", "/api/usage", headers, reader=None, domains=("example.org",), now=NOW)
    assert response.status == status
    assert response.headers["Cache-Control"] == "no-store"


def test_private_endpoint_missing_summary_and_independent_staleness():
    headers = {"X-Goog-Authenticated-User-Email": "accounts.google.com:person@example.org"}
    assert usage.handle("GET", "/api/usage", headers, reader=None, domains=("example.org",), now=NOW).status == 503
    class Reader:
        def read(self):
            return {"generated_at": iso(NOW-dt.timedelta(days=3)), "stale": False, "assets": []}
    response = usage.handle("GET", "/api/usage", headers, reader=Reader(), domains=("example.org",), now=NOW)
    assert json.loads(response.body)["stale"] is True
    assert usage.handle("GET", "/usage/../secrets", headers, reader=None, domains=("example.org",), now=NOW).status == 404


@pytest.mark.parametrize('days', [8, 40])
def test_expired_late_input_is_unknown_instead_of_estimated(tmp_path, days):
    store = Store(tmp_path)
    store.items = [{"name": "old", "generation": "1", "source": "gcs_usage", "records": [raw(when=NOW-dt.timedelta(days=days))]}]
    execute(store, tmp_path)
    with sqlite3.connect(tmp_path / "committed.sqlite") as db:
        assert not db.execute("SELECT * FROM daily").fetchall()
        assert db.execute("SELECT state FROM coverage WHERE source='gcs_usage'").fetchone()[0] == "gap"


class Blob:
    def __init__(self, bucket, name, generation=None):
        self.bucket, self.name, self.generation = bucket, name, generation
    def upload_from_filename(self, path, **kwargs):
        self.upload_from_string(open(path, 'rb').read(), **kwargs)
    def upload_from_string(self, data, *, if_generation_match, **kwargs):
        from google.api_core.exceptions import PreconditionFailed
        previous = self.bucket.objects.get(self.name)
        if if_generation_match != (previous[0] if previous else 0):
            raise PreconditionFailed('concurrent publication')
        if self.bucket.fail_at == self.name.split('/')[0]:
            raise OSError('interrupted upload')
        self.bucket.counter += 1
        self.generation = self.bucket.counter
        self.bucket.objects[self.name] = (self.generation, data.encode() if isinstance(data, str) else data)
        if self.name == run.MANIFEST and self.bucket.lost_ack:
            self.bucket.lost_ack = False
            raise OSError('response lost after committed publication')
    def download_as_bytes(self, **kwargs):
        from google.api_core.exceptions import NotFound
        if self.name not in self.bucket.objects:
            raise NotFound('absent')
        generation, data = self.bucket.objects[self.name]
        if self.generation is not None and generation != self.generation:
            raise OSError('generation mismatch')
        self.generation = generation
        return data
    def reload(self, **kwargs):
        self.size = len(self.download_as_bytes())
    def download_to_filename(self, path, **kwargs):
        with open(path, 'wb') as stream:
            stream.write(self.download_as_bytes())


class Bucket:
    def __init__(self):
        self.objects = {}
        self.counter = 0
        self.fail_at = None
        self.lost_ack = False
    def blob(self, name, generation=None):
        return Blob(self, name, generation)


def gcs_store():
    state = Bucket()
    class Client:
        def bucket(self, name):
            return state
    return run.GcsStore('raw', 'state', Client()), state


def test_manifest_cas_and_lost_ack_recover_committed_checkpoint(tmp_path):
    from google.api_core.exceptions import PreconditionFailed
    store, state = gcs_store()
    ledger = tmp_path/'ledger.sqlite'
    ledger.write_bytes(b'committed checkpoint')
    payload = {'schema_version': 1, 'generated_at': iso(NOW), 'assets': []}
    state.lost_ack = True
    with pytest.raises(OSError, match='response lost'):
        store.publish(ledger, payload, 0)
    recovered = tmp_path/'recovered.sqlite'
    manifest, generation = store.load(recovered)
    assert recovered.read_bytes() == ledger.read_bytes()
    with pytest.raises(PreconditionFailed):
        store.publish(ledger, payload, 0)
    assert json.loads(state.objects[run.MANIFEST][1]) == manifest
    assert generation == state.objects[run.MANIFEST][0]


@pytest.mark.parametrize('version', [1, 2, 3])
def test_compatible_reader_accepts_old_and_native_only_reports_before_writer_switch(tmp_path, version):
    store, _state = gcs_store()
    ledger = tmp_path / 'ledger.sqlite'
    ledger.write_bytes(b'checkpoint')
    payload = {'schema_version': version, 'generated_at': iso(NOW), 'assets': []}
    store.publish(ledger, payload, 0)
    assert usage.ReportReader('state', store.client).read() == payload


def test_viewer_checks_report_integrity_and_cannot_follow_ledger_reference(tmp_path):
    store, state = gcs_store()
    ledger = tmp_path/'ledger.sqlite'
    ledger.write_bytes(b'checkpoint')
    manifest = store.publish(ledger, {'schema_version': 1, 'generated_at': iso(NOW), 'assets': []}, 0)
    state.objects[manifest['report']['path']] = (int(manifest['report']['generation']), b'corrupt')
    with pytest.raises(ValueError, match='integrity'):
        usage.ReportReader('state', store.client).read()
    manifest['report'] = manifest['ledger']
    state.objects[run.MANIFEST] = (state.counter, json.dumps(manifest).encode())
    with pytest.raises(ValueError, match='Invalid published'):
        usage.ReportReader('state', store.client).read()


def test_replay_preserves_expired_history_processed_late_and_clears_pending(tmp_path):
    store = Store(tmp_path)
    old = NOW - dt.timedelta(days=6)
    name = old.strftime('storage-usage_usage_%Y_%m_%d_%H_%M_%S_abc_v0')
    store.items = [{'name': name, 'generation': '1', 'source': 'gcs_usage',
                    'records': [raw(when=old, identity='historical')]}]
    execute(store, tmp_path)
    with sqlite3.connect(tmp_path / 'committed.sqlite') as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('reconciliation_pending','1')")
    later = NOW + dt.timedelta(days=2)
    store.items = [{'name': later.strftime('storage-usage_usage_%Y_%m_%d_%H_%M_%S_def_v0'),
                    'generation': '2', 'source': 'gcs_usage',
                    'records': [raw(when=later, identity='new')]}]
    directory = tmp_path / 'replay'
    directory.mkdir()
    c = classifier()
    c.version = 'corrected-policy'
    run.collect(store, c, activation(c), later, directory, configuration_healthy=True)
    assert store.payload['collection_errors'] == []
    assert sum(group['requests'] for group in store.payload['assets'][0]['windows']['30']) == 2
    with sqlite3.connect(tmp_path / 'committed.sqlite') as db:
        assert db.execute("SELECT value FROM settings WHERE key='reconciliation_pending'").fetchone()[0] == '0'
        assert db.execute('SELECT COUNT(*) FROM inputs WHERE name=?', (name,)).fetchone()[0] == 1
        assert db.execute('SELECT requests FROM daily WHERE day=?', (old.date().isoformat(),)).fetchone()[0] == 1


@pytest.mark.parametrize('age', [1, 7])
def test_missing_hourly_generation_inside_or_on_replay_boundary_still_fails(tmp_path, age):
    store = Store(tmp_path)
    store.items = [{'name': NOW.strftime('storage-usage_usage_%Y_%m_%d_%H_%M_%S_abc_v0'),
                    'generation': '1', 'source': 'gcs_usage', 'records': [raw()]}]
    execute(store, tmp_path)
    store.items = []
    c = classifier()
    c.version = 'corrected-policy'
    directory = tmp_path / 'replay'
    directory.mkdir()
    with pytest.raises(ValueError, match='explicit gap'):
        run.collect(store, c, activation(c), NOW + dt.timedelta(days=age), directory, configuration_healthy=True)
    assert store.payload['collection_errors'] == ['IncompleteReconciliation']
    assert store.payload['assets'][0]['windows']['30'][0]['requests'] == 1


def test_failed_reconciliation_preserves_all_totals_and_retries_same_policy(tmp_path):
    store = Store(tmp_path)
    first, second = raw(identity='first'), raw(identity='second')
    for entry in (first, second):
        entry['cs_referer'] = 'https://new-app.example.org/'
    store.items = [{'name': 'a', 'generation': '1', 'source': 'gcs_usage', 'records': [first]},
                   {'name': 'b', 'generation': '2', 'source': 'gcs_usage', 'records': [second]}]
    execute(store, tmp_path)
    c = classifier()
    c.config['referrers']['new-app.example.org'] = 'New app'
    c.version = 'corrected-policy'
    store.items[1]['records'] = [second, {'cs_bucket': BUCKET}]
    directory = tmp_path/'failed-replay'
    directory.mkdir()
    with pytest.raises(ValueError, match='explicit gap'):
        run.collect(store, c, activation(c), NOW+dt.timedelta(days=1), directory, configuration_healthy=True)
    groups = store.payload['assets'][0]['windows']['30']
    assert [(g['application'], g['requests']) for g in groups] == [('Unknown', 2)]
    with sqlite3.connect(tmp_path/'committed.sqlite') as db:
        assert db.execute('SELECT COUNT(*) FROM inputs').fetchone()[0] == 2
        assert db.execute("SELECT value FROM settings WHERE key='reconciliation_pending'").fetchone()[0] == '1'
    store.items[1]['records'] = [second]
    directory = tmp_path/'retry-replay'
    directory.mkdir()
    run.collect(store, c, activation(c), NOW+dt.timedelta(days=2), directory, configuration_healthy=True)
    groups = store.payload['assets'][0]['windows']['30']
    assert [(g['application'], g['requests']) for g in groups] == [('New app', 2)]
    with sqlite3.connect(tmp_path/'committed.sqlite') as db:
        assert db.execute("SELECT value FROM settings WHERE key='reconciliation_pending'").fetchone()[0] == '0'
        assert db.execute("SELECT COUNT(*) FROM coverage WHERE state='gap'").fetchone()[0] == 457


def test_delivered_probe_marks_health_and_missing_days_remain_pending(tmp_path):
    store = Store(tmp_path)
    execute(store, tmp_path, probe=lambda source, token: 'example')
    with sqlite3.connect(tmp_path / 'committed.sqlite') as db:
        db.execute('UPDATE probes SET seen=1')
    execute(store, tmp_path, NOW + dt.timedelta(days=4))
    rows = [row for row in store.payload['coverage'] if row['source'] == 'gcs_usage']
    assert {row['state'] for row in rows if row['day'] == NOW.date().isoformat()} == {'healthy'}
    assert {row['state'] for row in rows if row['day'] == (NOW.date()+dt.timedelta(days=1)).isoformat()} == {'pending'}
    assert all(row['healthy_days'] == 1 and row['pending_days'] == 1 and row['unknown_days'] == 458 for row in store.payload['source_health'] if row['source'] == 'gcs_usage')


def test_native_csv_multiline_record_budget_is_total_not_per_line():
    fields = 'time_micros,cs_bucket,cs_method,cs_uri,sc_status,s_request_id,' + ','.join('x'+str(i) for i in range(20))
    values = '1,shared,GET,/shared/file,200,a,' + ','.join('"' + ('a'*30000) + '\n"' for _ in range(20))
    with pytest.raises(ValueError, match='budget'):
        list(usage_records(io.StringIO(fields+'\n'+values+'\n')))


def test_missing_usage_headers_and_misaligned_rows_are_explicit_failures():
    with pytest.raises(ValueError, match='header'):
        list(usage_records(io.StringIO('s_request_id,sc_status\na,200\n')))
    header = 'time_micros,cs_bucket,cs_method,cs_uri,sc_status,s_request_id\n'
    for row in ('1,shared,GET\n', '1,shared,GET,/shared/file,200,a,extra\n'):
        with pytest.raises(ValueError, match='header'):
            list(usage_records(io.StringIO(header+row)))
    with pytest.raises(KeyError):
        classifier().event('gcs_usage', {'time_micros': '1'}, {})

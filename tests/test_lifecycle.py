"""Each release-lifecycle rule, exercised through `lifecycle.run` with an in-memory job."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from ingestion.common import lifecycle as lc

ATTEMPT = dt.date(2026, 11, 3)
OCTOBER = dt.date(2026, 10, 2)
PUBLISHED_HASH = "a" * 64
CHANGED_HASH = "b" * 64
TOOLS = {"ogr2ogr": {"path": "/usr/bin/ogr2ogr", "version": "GDAL 3.6.2"}}
BASELINE = lc.Baseline(OCTOBER, PUBLISHED_HASH, 1000)
SOURCE = lc.Source(ATTEMPT, "https://example.test/data", "v2", {"source_stats": {"rows": 1000}})


def content(rows=1000, *, lost=0, fingerprint=CHANGED_HASH, hold=None):
    return lc.Content({"source_fingerprint_hash": fingerprint}, rows, lost, hold)


class FakeJob:
    slug = "example-asset"

    def __init__(self, *, baseline=BASELINE, source=SOURCE, content=content(), built_rows=None, built_lost=None,
                 done=None, loss_limit=5):
        self.loss_limit = loss_limit
        self.calls: list[str] = []
        self._baseline = baseline
        self._done = done
        self._source = source
        self._content = content
        self._built_rows = built_rows
        self._built_lost = built_lost

    def resume(self, attempt):
        self.calls.append("resume")
        return self._done

    def baseline(self):
        self.calls.append("baseline")
        if isinstance(self._baseline, Exception):
            raise self._baseline
        return self._baseline

    def acquire(self, attempt):
        self.calls.append("acquire")
        return self._source

    def describe(self, source, baseline):
        self.calls.append("describe")
        return self._content

    def build(self, source, content, baseline):
        self.calls.append("build")
        rows = self._built_rows if self._built_rows is not None else content.rows
        return lc.Built(rows, TOOLS, "gs://bucket/root/releases/2026-11-03/", self._built_lost)

    def publish(self, built, record):
        self.calls.append("publish")
        return record

    def check_in(self, record):
        self.calls.append("check_in")
        return record

    def hold(self, reason, source, content, built):
        self.calls.append("hold")
        return {"status": "held", "reason": reason, "candidate": built is not None}


@pytest.mark.parametrize(("lost", "held"), [(50, False), (51, True)])
def test_lost_objects_beyond_the_limit_hold_the_built_candidate(lost, held):
    job = FakeJob(content=content(1000 - lost, lost=lost))
    result = lc.run(job, ATTEMPT)
    assert job.calls[-2:] == (["build", "hold"] if held else ["build", "publish"])
    if held:
        assert result == {"status": "held", "reason": lc.OBJECTS_LOST, "candidate": True}


@pytest.mark.parametrize(("change", "message"), [
    ({"release_date": None}, "release_date"),
    ({"run_date": None}, "run_date"),
    ({"status": "failed"}, "status"),
    ({"row_count": True}, "row_count"),
    ({"row_count": 0}, "row_count"),
    ({"tools": {}}, "native tool"),
    ({"tools": {"ogr2ogr": {"path": "/usr/bin/ogr2ogr"}}}, "native tool"),
    ({"source_fingerprint_hash": "abc"}, "fingerprint"),
    ({"schema_version": 2}, "schema_version"),
    ({"asset_slug": ""}, "asset"),
])
def test_incomplete_success_record_is_rejected_before_publication(change, message):
    record = lc.run(FakeJob(), ATTEMPT)
    with pytest.raises(lc.LifecycleError, match=message):
        lc.check({**record, **change})


def test_skipped_record_needs_a_reason_and_an_unchanged_one_needs_its_fingerprint():
    skipped = {"schema_version": 1, "asset_slug": "example-asset", "status": "skipped",
               "run_date": "2026-11-03", "release_date": "2026-10-02"}
    with pytest.raises(lc.LifecycleError, match="reason"):
        lc.check(skipped)
    with pytest.raises(lc.LifecycleError, match="fingerprint"):
        lc.check({**skipped, "reason": lc.UNCHANGED})
    assert lc.check({**skipped, "reason": "upstream not ready"})["status"] == "skipped"


def test_loss_limit_reads_the_per_asset_policy_with_a_default(tmp_path, monkeypatch):
    assert lc.loss_limit("mpatlas-zone-assessments") == lc.DEFAULT_LOSS_LIMIT == 5
    policy = tmp_path / "ingestion-quality.json"
    monkeypatch.setattr(lc, "POLICY_FILE", policy)
    policy.write_text(json.dumps({"schema_version": 1, "assets": {
        "seasonal": {"maximum_lost_object_percent": None},
        "strict": {"maximum_lost_object_percent": 1},
        "broken": {"maximum_lost_object_percent": 100}}}))
    assert lc.loss_limit("seasonal") is None
    assert lc.loss_limit("strict") == 1
    assert lc.loss_limit("unlisted") == lc.DEFAULT_LOSS_LIMIT
    with pytest.raises(lc.LifecycleError, match="lost-object limit"):
        lc.loss_limit("broken")

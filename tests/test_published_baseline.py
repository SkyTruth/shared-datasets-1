"""The Guard's release snapshot owns every baseline read and repair boundary."""

import pytest

from ingestion.common import source_quality
from ingestion.eamlis_monthly import run as eamlis
from ingestion.mpatlas_monthly import run as mpatlas
from tests.test_shared_hold_flow import seed
from tests.test_source_loss import Client, execute


@pytest.fixture(params=[mpatlas, eamlis], ids=["mpatlas", "eamlis"])
def publication(request, tmp_path):
    job = request.param
    if job is mpatlas:
        publisher, _ = seed(Client(), tmp_path / "baseline")
        flow = job.quality
    else:
        client = Client()
        execute(client, 2, "2026-04-02")
        publisher = job.GcsPublisher(client, source_quality.BUCKET)
        flow = job.source_loss
    return job, publisher, flow.baseline(publisher.bucket)["release"]


def read(job, publisher, release):
    if job is mpatlas:
        return job.load_baseline(publisher, release)
    refresh = job.Refresh(publisher, None, layer_url=job.DEFAULT_LAYER_URL,
        where=job.DEFAULT_WHERE, page_size=2000)
    with job.source_loss.Guard(publisher.bucket) as refresh.gate:
        refresh.gate.before["release"] = release
        return refresh.baseline()


def test_manifest_index_size_is_optional(publication):
    job, publisher, release = publication
    ref = next(ref for ref in release["files"] if ref["path"].endswith(".manifest.json"))
    del ref["size"]
    assert read(job, publisher, release)


def test_valid_metadata_count_must_equal_index(publication):
    job, publisher, release = publication
    release["rows"] += 1
    with pytest.raises(RuntimeError, match="baseline.*reviewed repair required.*count differs"):
        read(job, publisher, release)


def test_standalone_mpatlas_schedule_check_captures_an_index_snapshot(tmp_path):
    publisher, _ = seed(Client(), tmp_path / "baseline")
    assert mpatlas.load_baseline(publisher).row_count == 40

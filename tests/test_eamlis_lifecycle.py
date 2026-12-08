"""e-AMLIS entrypoint -> persisted records, holds and reviewed candidates."""
import datetime as dt
import json
from unittest import mock

import pytest

from ingestion.common.source_quality import EAMLIS as quality
from ingestion.eamlis_monthly import run as job
from scripts import slack_notify
from tests.test_eamlis_monthly import TOOLS, sample_source_state
from tests.test_source_loss import Client, execute, fixture_output


def features(ids):
    return [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [index, 40]},
             "properties": {"OBJECTID": index, "PA_NAME": "Shared mine name"}} for index in ids]


def run_features(client, rows, date, *, source=None, builder=fixture_output):
    def download(*, source, dest, page_size):
        dest.write_text(json.dumps({"type": "FeatureCollection", "features": rows}))
        return job.SourceExtract(dest, len(rows), 0)
    with mock.patch.dict("os.environ", {"RUN_DATE": date}, clear=True), \
         mock.patch.object(job.storage, "Client", return_value=client), \
         mock.patch.object(job, "toolchain", return_value=TOOLS) as tools, \
         mock.patch.object(job, "fetch_source_state", return_value=source or sample_source_state(feature_count=len(rows))), \
         mock.patch.object(job, "download_source_geojson", side_effect=download), \
         mock.patch.object(job, "build_asset_output", side_effect=builder):
        result = job.run()[0]
        tools.assert_called_once()
        return result


def test_legacy_hold_raised_after_recording_is_announced_once():
    client = Client()
    execute(client, 2, "2026-04-02")
    with quality.Guard(client.bucket(quality.BUCKET)) as gate:
        gate.block("geometry_count_drop", {"geometry_count": 1, "maximum_drop_percent": 5})
    with mock.patch.object(slack_notify, "notify") as send:
        first = run_features(client, features([1, 2]), "2026-04-02")
        second = run_features(client, features([1, 2]), "2026-04-02")
    assert first["status"] == second["status"] == "held"
    assert first["reason"] == "geometry_count_drop"
    send.assert_called_once()


def test_empty_source_reserves_nothing_and_needs_no_translation_bundle():
    client = Client()
    with mock.patch.object(job.identity_state, "reserve") as reserve, \
         mock.patch.object(job, "translation_input", side_effect=AssertionError("empty source read translations")), \
         mock.patch.object(slack_notify, "notify") as send:
        result = run_features(client, [], "2026-05-02", builder=mock.Mock(side_effect=AssertionError("empty source built")))
    assert result["status"] == "held" and result["reason"] == "empty_source"
    assert result["hold"]["candidate"] is None
    reserve.assert_not_called()
    send.assert_called_once()


def test_selection_change_retains_candidate_and_holds_without_count_loss():
    client = Client()
    run_features(client, features([1, 2]), "2026-04-02")
    selected = job.replace(sample_source_state(), where="LAT_DEG >= 0")
    with mock.patch.object(slack_notify, "notify") as send:
        result = run_features(client, features([1, 2]), "2026-05-02", source=selected)
    assert result["status"] == "held" and result["reason"] == "source_selection_changed"
    assert result["hold"]["candidate"] and result["hold"]["observation"]["lost_objects"] == 0
    send.assert_called_once()


def test_failure_after_legacy_publication_started_persists_and_announces_hold():
    client = Client()
    with mock.patch.object(job.vector_pipeline, "publish_vector_bundle", side_effect=RuntimeError("write failed")), \
         mock.patch.object(slack_notify, "notify") as send, pytest.raises(RuntimeError, match="write failed"):
        run_features(client, features([1]), "2026-05-02")
    state, _ = quality.Guard(client.bucket(quality.BUCKET)).load()
    assert state["hold"]["reason"] == "identity_publication_requires_review"
    assert state["owner"] is None
    send.assert_called_once()


def test_toolchain_records_every_native_binary_and_suite_version(tmp_path, monkeypatch):
    for name in ("ogrinfo", "ogr2ogr", "pmtiles", "tippecanoe", "tippecanoe-decode"):
        path = tmp_path / name
        path.write_text("#!/bin/sh\n" + ("exit 99\n" if name == "tippecanoe-decode" else f"echo '{name} 1.0'\n"))
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    tools = job.toolchain()
    assert set(tools) == set(TOOLS)
    for name, value in tools.items():
        assert value["path"] == str((tmp_path / name).resolve())
        assert value["version"] == ("tippecanoe 1.0" if name == "tippecanoe-decode" else f"{name} 1.0")


def test_missing_native_tool_precedes_keyed_reservation_and_control_writes(tmp_path):
    from tests.test_eamlis_identity_transition import prepared, install, run, output
    from tests.test_eamlis_identity import problem, feature

    original = [problem("P1", OBJECTID=1)]
    client, plan, _ = prepared(tmp_path, history=[original])
    install(client, plan, tmp_path)
    run(client, original, "2026-05-02")
    bucket = client.bucket(quality.BUCKET)
    before = {name: (blob.generation, blob.data) for name, blob in bucket.blobs.items() if blob.exists}
    rows = [feature(p) for p in [*original, problem("NEW", OBJECTID=2)]]
    def download(*, source, dest, page_size):
        dest.write_bytes(quality.encode({"type": "FeatureCollection", "features": rows}))
        return job.SourceExtract(dest, len(rows), 0)
    with mock.patch.object(job.shutil, "which", return_value=None), \
         mock.patch.object(job, "fetch_source_state", return_value=sample_source_state(feature_count=2)), \
         mock.patch.object(job, "download_source_geojson", side_effect=download), \
         mock.patch.object(job, "build_asset_output", side_effect=output), \
         mock.patch.object(job.identity_state, "reserve", wraps=job.identity_state.reserve) as reserve, \
         mock.patch.object(slack_notify, "notify") as send:
        with pytest.raises(RuntimeError, match="Required executable not found on PATH: ogr2ogr"):
            job.ingest(job.GcsPublisher(client, quality.BUCKET), dt.date(2026, 5, 3), tmp_path,
                layer_url=job.DEFAULT_LAYER_URL, where=job.DEFAULT_WHERE, page_size=2000)
        reserve.assert_not_called()
        send.assert_not_called()
    state = json.loads(bucket.blob(quality.CONTROL).data)
    assert state["hold"] is None
    assert {name: (blob.generation, blob.data) for name, blob in bucket.blobs.items() if blob.exists} == before


def test_discovery_failure_precedes_reservation_and_persists_identity_hold():
    client = Client()
    with mock.patch.object(job.publication_readiness, "discover_batch", return_value={"state": "BLOCKED"}), \
         mock.patch.object(job.identity_state, "reserve") as reserve, \
         mock.patch.object(slack_notify, "notify") as send, \
         pytest.raises(job.keyed_identity.IdentityError, match="discovery did not complete"):
        run_features(client, features([1]), "2026-05-02")
    reserve.assert_not_called()
    assert quality.Guard(client.bucket(quality.BUCKET)).load()[0]["hold"]
    send.assert_called_once()


def test_installed_image_baseline_probe_reads_keyed_publisher_output(tmp_path):
    from ingestion.eamlis_monthly import identity as ids, identity_state
    from scripts.installed_ingestion_fixture import baseline_fixture
    from tests.test_eamlis_identity import problem, feature
    from tests.test_eamlis_identity_transition import output

    rows = [feature(problem(f"P{n}", OBJECTID=n)) for n in (1, 2, 3)]
    ledger = ids.Ledger.genesis().reserve(ids.classify_release(row["properties"] for row in rows))
    source = tmp_path / "source.geojson"
    source.write_bytes(quality.encode({"type": "FeatureCollection", "features": rows}))
    day = dt.date(2026, 5, 2)
    built = output(source=sample_source_state(feature_count=3), extract=job.SourceExtract(source, 3, 0),
        workdir=tmp_path, release_date=day,
        identity_reservation=identity_state.Reservation(ledger, {"path": "fixture"}, 1, None))
    baseline_fixture(job, built, built.sidecar_records, day, Client().bucket(quality.BUCKET))


@pytest.mark.parametrize("record_state", ["no_pointer", "no_record", "no_fingerprint", "wrong_release"])
def test_success_record_supplies_fingerprint_but_not_baseline_authority(tmp_path, record_state):
    client = Client()
    run_features(client, features([1, 2]), "2026-04-02")
    bucket = client.bucket(quality.BUCKET)
    if record_state == "no_pointer":
        blob = bucket.blob(quality.INDEX)
        index = json.loads(blob.data)
        index["latest_release"]["run_record_path"] = None
        blob.upload_from_string(quality.encode(index), if_generation_match=blob.generation)
    else:
        blob = bucket.blob(job.ASSET.run_record_object(dt.date(2026, 4, 2)))
        if record_state == "no_record":
            blob.exists = False
        else:
            record = json.loads(blob.data)
            if record_state == "no_fingerprint":
                del record["source_fingerprint"]
                del record["source_fingerprint_hash"]
            else:
                record["release_date"] = "2026-04-01"
            blob.upload_from_string(quality.encode(record), if_generation_match=blob.generation)
    if record_state == "wrong_release":
        with mock.patch.object(job, "fetch_source_state") as fetch, \
             mock.patch.object(job, "toolchain", return_value=TOOLS), \
             pytest.raises(RuntimeError, match="baseline.*reviewed repair required.*another release"):
            job.ingest(job.GcsPublisher(client, quality.BUCKET), dt.date(2026, 5, 2), tmp_path,
                layer_url=job.DEFAULT_LAYER_URL, where=job.DEFAULT_WHERE, page_size=2000)
        fetch.assert_not_called()
    else:
        result = run_features(client, features([1, 2]), "2026-05-02")
        assert result["status"] == "success" and result["lost_objects"] == 0


@pytest.mark.parametrize("malformed", ["release_path", "source_fingerprint", "inputs"])
def test_auxiliary_record_contract_fails_before_acquisition(tmp_path, malformed):
    client = Client()
    run_features(client, features([1, 2]), "2026-04-02")
    bucket = client.bucket(quality.BUCKET)
    blob = bucket.blob(job.ASSET.run_record_object(dt.date(2026, 4, 2)))
    record = json.loads(blob.data)
    if malformed == "release_path":
        del record["release_path"]
    elif malformed == "source_fingerprint":
        record["source_fingerprint"] = None
    else:
        record["source_fingerprint"]["inputs"] = None
    blob.upload_from_string(quality.encode(record), if_generation_match=blob.generation)
    with mock.patch.object(job, "fetch_source_state", side_effect=AssertionError("source acquired")) as fetch, \
         mock.patch.object(job, "toolchain", return_value=TOOLS), \
         pytest.raises(RuntimeError, match="baseline.*reviewed repair required"):
        job.ingest(job.GcsPublisher(client, quality.BUCKET), dt.date(2026, 5, 2), tmp_path,
            layer_url=job.DEFAULT_LAYER_URL, where=job.DEFAULT_WHERE, page_size=2000)
    fetch.assert_not_called()

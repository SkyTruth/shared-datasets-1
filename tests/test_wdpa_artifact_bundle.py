import copy
from dataclasses import asdict
import hashlib
import gzip
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ingestion.common.publication import PublicationError
from ingestion.common import publication as p
from ingestion.common import translation_source as translation_csv
from ingestion.common.identity_reset import CONTRACT_ID
from ingestion.wdpa_monthly import artifact_bundle as bundle, run as wdpa
from ingestion.common import release_feature_model as model
from scripts import wdpa_processing_gate as gate
from tests.test_wdpa_processing_gate import accepted_evidence
from test_publication import operation


class Objects:
    """An immutable object store that enforces real generation preconditions."""

    def __init__(self):
        self.data = {}
        self.calls = []

    def bucket(self, name):
        assert name == bundle.BUCKET
        return self

    def blob(self, name, generation=None):
        store = self

        class Blob:
            def __init__(self):
                self.name, self.generation = name, generation

            def upload_from_filename(self, path, *, if_generation_match, checksum):
                assert (
                    if_generation_match == 0
                    and name not in store.data
                    and checksum == "crc32c"
                )
                self.generation = len(store.data) + 1
                store.data[name] = (self.generation, Path(path).read_bytes())

            def download_to_filename(self, path, *, if_generation_match, checksum):
                actual, data = store.data[name]
                assert (
                    actual == self.generation == if_generation_match
                    and checksum == "crc32c"
                )
                store.calls.append(name)
                Path(path).write_bytes(data)

        return Blob()


@pytest.fixture
def built(tmp_path, request, monkeypatch):
    report = accepted_evidence()["build"]
    monkeypatch.setenv("RUN_DATE", report["run_date"])
    settings = getattr(request, "param", 5 * 1024**3)
    if isinstance(settings, dict) and "run_date" in settings:
        report["run_date"] = settings["run_date"]
        monkeypatch.setenv("RUN_DATE", report["run_date"])
        report["cloud_execution"] = "wdpa-monthly-build-aaaaa"
        report["cloud_image"] = report["cloud_image"].replace("/wdpa-validation@", "/wdpa-monthly-build@")
        for summary in report["assets"].values():
            summary["rows"] += 7
            summary["source_counts"]["rows"] += 7
    if isinstance(settings, dict) and settings.get("automatic"):
        report["cloud_execution"] = "wdpa-monthly-aaaaa"
        report["cloud_image"] = report["cloud_image"].replace("/wdpa-validation@", "/wdpa-monthly@")
        report["compatibility_sample"] = accepted_evidence()["compatibility_sample"]
    report["memory_peak_bytes"] = (
        settings.get("memory", 5 * 1024**3) if isinstance(settings, dict) else settings
    )
    monkeypatch.setenv(
        "WDPA_ACCEPTED_BUILD_SOURCE_SHA256", report["source_tree_sha256"]
    )
    report["resource_warnings"] = gate.memory_warnings(report)
    report.pop("artifact_bundle")
    store = Objects()
    stager = bundle.BuildStager(store, report["cloud_execution"])
    staged = {}
    for asset in wdpa.ASSETS:
        directory = tmp_path / asset.slug
        directory.mkdir()
        paths = {}
        for role in (
            *bundle.ROLES,
            *(f"metadata_{locale}" for locale in bundle.LOCALES),
        ):
            path = directory / (asset.slug + "." + role)
            if role == "metadata" or role.startswith("metadata_") and role != "metadata_translations":
                path.write_bytes(gzip.compress((json.dumps({"feature_id": "1", "identity_key": ["site-1"],
                    "geometry_hash": "sha256:" + "a" * 64, "properties_hash": "sha256:" + "b" * 64, "properties": {"SITE_PID": "site-1", "NAME": "Park"}}) + "\n").encode()))
            elif role == "schema":
                path.write_text(json.dumps({"fields": [{"name": "SITE_PID", "type": "String"}]}))
            elif role == "metadata_translations":
                path = directory / (asset.slug + translation_csv.SUFFIX)
                with translation_csv.write_csv(path) as handle:
                    handle.write("feature_id,field,locale,source_value_hash,value,review_state,notes\n1,NAME,es,hash,Parque,,\n")
            else:
                path.write_bytes((asset.slug + ":" + role).encode())
            paths[role] = path
        snapshot = model.GeneratedIdentitySnapshot(
            f"gs://{bundle.BUCKET}/{asset.root}/latest/{asset.slug}.manifest.json",
            101,
            "a" * 64,
        )
        hashes = {role: wdpa.sha256_file(path) for role, path in paths.items()}
        hashes["csv"] = hashes["metadata_translations"]
        summary = report["assets"][asset.slug]
        committed = (
            isinstance(settings, dict)
            and settings.get("committed_marine")
            and asset.slug == "wdpa-marine"
        )
        outputs = wdpa.AssetOutputs(
            **{role: paths[role] for role in bundle.ROLES},
            localized_metadata={
                locale: paths[f"metadata_{locale}"] for locale in bundle.LOCALES
            },
            manifest=directory / "unused.json",
            row_count=summary["rows"],
            sha256=hashes,
            schema_payload={},
            next_generated_feature_id=summary["next_generated_feature_id"],
            previous_generated_feature_id=(
                summary["next_generated_feature_id"] if committed else 10
            ),
            previous_release="2026-10-01" if committed else "2026-09-30",
            identity_baseline_snapshot=snapshot,
            identity_contract=CONTRACT_ID,
            identity_decisions={},
            localization_report={},
        )
        staged[asset.slug] = stager.stage_asset(
            asset, outputs, (wdpa.FieldSpec("SITE_PID", "String", ""),)
        )
        summary["artifact_sha256"] = hashes
        for path in paths.values():
            path.unlink()
    report["staged_assets"] = staged
    ref = stager.commit(report, tmp_path)
    return store, ref, report


def publisher_for(report):
    publisher = Mock(spec=wdpa.GcsPublisher)
    publisher.resume.return_value = None
    publisher.load_successful_run_record.return_value = None
    publisher.latest_success_record.return_value = None
    publisher.store = Mock()
    publisher.store.read_json.return_value = None

    def state(asset):
        facts = report["staged_assets"][asset.slug]["outputs"]
        return SimpleNamespace(
            value={
                "active": None,
                "current": {
                    "latest_manifest": facts["identity_baseline_snapshot"],
                    "release": facts["previous_release"],
                    "receipt_uri": f"gs://{bundle.BUCKET}/{asset.root}/publications/receipts/{'a' * 64}.json",
                    "transaction_id": "b" * 64,
                },
                "reserved_next_feature_id": facts["previous_generated_feature_id"],
            }
        )

    publisher.state.side_effect = state
    return publisher


def completed_publisher_for(report):
    """Model a real complete-release receipt that advanced each live baseline."""
    publisher = publisher_for(report)
    states, records, receipts = {}, {}, {}
    for asset in wdpa.ASSETS:
        facts = report["staged_assets"][asset.slug]["outputs"]
        context = p.Context("a" * 64, "b" * 64, "c" * 40, p.FINALIZATION_VERSION,
                            bundle.BUCKET, asset.root, asset.slug, CONTRACT_ID)
        intent = p.Intent.build({
            "schema_version": 1, "context": asdict(context), "mode": "complete_release",
            "release": report["run_date"], "predecessor": facts["identity_baseline_snapshot"],
            "reservation": {"start": facts["previous_generated_feature_id"], "next": facts["next_generated_feature_id"]},
            "prepared_at": "2026-10-03T00:00:00Z", "notification": None,
            "operations": [
                operation(f"{part}-manifest", "commit",
                          f"gs://{bundle.BUCKET}/{asset.root}/{directory}/{asset.slug}.manifest.json",
                          {"kind": "derived", "version": p.FINALIZATION_VERSION,
                           "parameters": {}, "dependencies": []})
                for part, directory in (("release", f"releases/{report['run_date']}"), ("latest", "latest"))
            ],
        })
        states[asset.slug] = SimpleNamespace(value={
            "active": None, "reserved_next_feature_id": facts["next_generated_feature_id"],
            "current": {"release": report["run_date"], "receipt_uri": context.receipt_uri,
                        "transaction_id": intent.transaction_id,
                        "release_manifest": {"sha256": "f" * 64},
                        "latest_manifest": {**facts["identity_baseline_snapshot"], "generation": 202}},
        })
        receipts[context.receipt_uri] = SimpleNamespace(value={"intent": intent.value})
        records[asset.slug] = {
            "release_date": report["run_date"], "source_version": wdpa.source_version_for(wdpa.parse_run_date(report["run_date"])),
            "source": wdpa.build_source_url(wdpa.DEFAULT_SOURCE_URL_TEMPLATE, wdpa.parse_run_date(report["run_date"])),
            "identity_contract": CONTRACT_ID, "row_count": facts["row_count"],
            "sha256": {**copy.deepcopy(facts["sha256"]), "manifest": "f" * 64},
        }
    publisher.state.side_effect = lambda asset: states[asset.slug]
    publisher.load_successful_run_record.side_effect = lambda asset, _date: (records[asset.slug], {})
    publisher.store.read_json.side_effect = receipts.get
    return publisher, states, records, receipts


@pytest.mark.parametrize("built", [5 * 1024**3, {"run_date": "2026-11-01"}], indirect=True)
@pytest.mark.parametrize("defect", [None, "baseline", "allocation", "bytes", "manifest", "receipt", "missing_receipt", "owner", "rows"])
def test_completed_build_retry_skips_without_artifact_downloads_or_publication(
    built, tmp_path, monkeypatch, defect
):
    store, ref, report = built
    publisher, states, records, receipts = completed_publisher_for(report)
    state = states["wdpa-terrestrial"].value
    receipt = receipts[state["current"]["receipt_uri"]].value
    if defect == "baseline":
        receipt["intent"]["predecessor"]["generation"] += 1
    elif defect == "allocation":
        receipt["intent"]["reservation"]["start"] += 1
    elif defect == "bytes":
        records["wdpa-terrestrial"]["sha256"]["fgb"] = "e" * 64
    elif defect == "manifest":
        records["wdpa-terrestrial"]["sha256"]["manifest"] = "e" * 64
    elif defect == "receipt":
        state["current"]["transaction_id"] = "d" * 64
    elif defect == "missing_receipt":
        del receipts[state["current"]["receipt_uri"]]
    elif defect == "owner":
        state["active"] = {"owner": "other"}
    elif defect == "rows":
        records["wdpa-terrestrial"]["row_count"] -= 1
    # Preserve the state/receipt relationship when testing a genuinely different
    # but internally valid committed predecessor/allocation.
    if defect in {"baseline", "allocation"}:
        state["current"]["transaction_id"] = p.Intent.build(receipt["intent"]).transaction_id
    published = Mock()
    monkeypatch.setattr(wdpa, "publish_asset", published)
    for name in ("build_asset_outputs", "download_file", "prepare_source_datasets"):
        monkeypatch.setattr(wdpa, name, lambda *_a, **_k: pytest.fail("retry rebuilt data"))
    if defect:
        with pytest.raises(PublicationError):
            promote(store, publisher, ref, tmp_path / "retry")
        publisher.record_existing_successful_release.assert_not_called()
    else:
        result = promote(store, publisher, ref, tmp_path / "retry")
        assert [record["status"] for record in result] == ["skipped", "skipped"]
        assert publisher.update_latest_run_index.call_count == 2
    published.assert_not_called()
    assert len(store.calls) == 1  # Only the small retained bundle descriptor.


@pytest.mark.parametrize("requested_date,allowed", [("2026-10-04", True), ("2026-11-01", False), ("2026-09-30", False)])
def test_retained_build_must_match_requested_month(built, tmp_path, monkeypatch, requested_date, allowed):
    store, ref, report = built
    monkeypatch.setenv("RUN_DATE", requested_date)
    publisher, *_ = completed_publisher_for(report)
    if allowed:
        assert len(promote(store, publisher, ref, tmp_path / "retry")) == 2
    else:
        with pytest.raises(PublicationError, match="build the requested month"):
            promote(store, publisher, ref, tmp_path / "retry")
        publisher.resume.assert_not_called()
    assert len(store.calls) == 1


@pytest.mark.parametrize("built", [5 * 1024**3, 7732400128, {"run_date": "2026-11-01"}], indirect=True)
def test_one_build_survives_local_cleanup_and_promotes_identical_bytes(
    built, tmp_path, monkeypatch
):
    store, ref, report = built
    publisher = publisher_for(report)
    published = []

    def publish(*, asset, outputs, **_kwargs):
        # Both realm downloads finished before any publication starts.
        assert len(store.calls) == 1 + 2 * (len(bundle.ROLES) + len(bundle.LOCALES))
        for role, path in bundle.artifact_paths(outputs).items():
            original = report["staged_assets"][asset.slug]["artifacts"][role]
            assert hashlib.sha256(path.read_bytes()).hexdigest() == original["sha256"]
        published.append(asset.slug)
        return {"asset_slug": asset.slug, "status": "success"}

    monkeypatch.setattr(wdpa, "publish_asset", publish)
    for name in ("build_asset_outputs", "download_file", "prepare_source_datasets"):
        monkeypatch.setattr(
            wdpa, name, lambda *_a, **_k: pytest.fail("promotion rebuilt the dataset")
        )
    result = promote(store, publisher, ref, tmp_path / "promotion")
    assert published == [asset.slug for asset in wdpa.ASSETS]
    assert len(result) == 2
    if report["memory_peak_bytes"] > gate.PREFERRED_MEMORY_PEAK_BYTES:
        assert report["resource_warnings"]


def test_changed_staged_file_fails_before_any_publication(built, tmp_path, monkeypatch):
    store, ref, report = built
    item = report["staged_assets"]["wdpa-terrestrial"]["artifacts"]["metadata"]
    name = bundle.check_reference(item)
    generation, data = store.data[name]
    store.data[name] = generation, b"x" * len(data)
    publisher = publisher_for(report)
    publish = Mock()
    monkeypatch.setattr(wdpa, "publish_asset", publish)
    with pytest.raises(PublicationError, match="bytes"):
        promote(store, publisher, ref, tmp_path / "promotion")
    publish.assert_not_called()


def test_stale_baseline_in_either_realm_fails_before_publication(
    built, tmp_path, monkeypatch
):
    store, ref, report = built
    publisher = publisher_for(report)
    original = publisher.state.side_effect

    def stale(asset):
        state = original(asset)
        if asset.slug == "wdpa-terrestrial":
            state.value["reserved_next_feature_id"] += 1
        return state

    publisher.state.side_effect = stale
    publish = Mock()
    monkeypatch.setattr(wdpa, "publish_asset", publish)
    with pytest.raises(PublicationError, match="counter"):
        promote(store, publisher, ref, tmp_path / "promotion")
    publish.assert_not_called()
    assert len(store.calls) == 1


@pytest.mark.parametrize(
    "defect",
    [
        "memory",
        "partial",
        "missing_bundle",
        "canonical",
        "generation",
        "hash",
        "counts",
    ],
)
def test_single_build_acceptance_does_not_accept_missing_or_unverified_bytes(defect):
    run = accepted_evidence()["build"]
    assert gate.check_build(run) == []
    if defect == "memory":
        run["memory_peak_bytes"] = 8 * 1024**3 + 1
    elif defect == "partial":
        run["assets"].pop("wdpa-terrestrial")
    elif defect == "missing_bundle":
        run.pop("artifact_bundle")
    elif defect == "canonical":
        run["artifact_bundle"]["uri"] = (
            "gs://skytruth-shared-datasets-1/_catalog/build-bundle.json"
        )
    elif defect == "generation":
        run["artifact_bundle"]["generation"] = 0
    elif defect == "hash":
        run["artifact_bundle"]["sha256"] = "missing"
    else:
        run["assets"]["wdpa-terrestrial"]["india_rows"] -= 1
    assert gate.check_build(run)


def test_failed_build_cannot_commit_a_promotable_descriptor(built, tmp_path):
    store, _ref, report = built
    report["state"] = "failed"
    before = len(store.data)
    with pytest.raises(PublicationError, match="acceptance"):
        bundle.BuildStager(store, report["cloud_execution"]).commit(report, tmp_path)
    assert len(store.data) == before


def test_missing_sidecar_prevents_the_final_bundle_commit(built, tmp_path):
    store, _ref, report = built
    report["staged_assets"]["wdpa-terrestrial"]["artifacts"].pop("metadata_sw")
    before = len(store.data)
    with pytest.raises(PublicationError, match="roles"):
        bundle.BuildStager(store, report["cloud_execution"]).commit(report, tmp_path)
    assert len(store.data) == before


def test_generation_pinning_prevents_replacement(built, tmp_path):
    store, ref, report = built
    ref["generation"] += 1
    with pytest.raises(AssertionError):
        bundle.load_bundle(
            store, ref, tmp_path / "load", producer_source=report["source_tree_sha256"]
        )


def test_reviewed_consumer_change_preserves_the_approved_producer(
    built, tmp_path, monkeypatch
):
    store, ref, report = built
    monkeypatch.setattr(gate, "source_digest", lambda: "0" * 64)
    published = Mock(return_value={"status": "success"})
    monkeypatch.setattr(wdpa, "publish_asset", published)
    promote(store, publisher_for(report), ref, tmp_path / "promotion")
    assert published.call_count == 2
    assert report["source_tree_sha256"] != gate.source_digest()


def test_wrong_producer_is_refused_before_artifact_downloads(
    built, tmp_path, monkeypatch
):
    store, ref, report = built
    monkeypatch.setenv("WDPA_ACCEPTED_BUILD_SOURCE_SHA256", "0" * 64)
    published = Mock()
    monkeypatch.setattr(wdpa, "publish_asset", published)
    with pytest.raises(PublicationError, match="processing source"):
        promote(store, publisher_for(report), ref, tmp_path / "promotion")
    published.assert_not_called()
    assert len(store.calls) == 1


@pytest.mark.parametrize(
    "built", [{"committed_marine": True, "memory": 7732400128}], indirect=True
)
@pytest.mark.parametrize(
    "defect",
    [
        None,
        "owner",
        "baseline",
        "counter",
        "predecessor",
        "period",
        "source",
        "identity",
        "rows",
    ],
)
def test_committed_marine_is_preserved_and_only_retained_terrestrial_is_published(
    built, tmp_path, monkeypatch, defect
):
    store, ref, report = built
    publisher = publisher_for(report)
    record = {
        "release_date": "2026-10-01",
        "source_version": "Oct2026",
        "source": wdpa.build_source_url(
            wdpa.DEFAULT_SOURCE_URL_TEMPLATE, wdpa.parse_run_date(report["run_date"])
        ),
        "identity_contract": CONTRACT_ID,
        "row_count": 17938,
        # These previously published bytes deliberately differ from the new build.
        "sha256": {
            role: "1" * 64
            for role in report["assets"]["wdpa-marine"]["artifact_sha256"]
        },
    }
    publisher.load_successful_run_record.side_effect = lambda asset, _date: (
        (record, {}) if asset.slug == "wdpa-marine" else None
    )
    original = publisher.state.side_effect

    def state(asset):
        state = original(asset)
        if asset.slug == "wdpa-marine":
            if defect == "owner":
                state.value["active"] = {"owner": "another-execution"}
            elif defect == "baseline":
                state.value["current"]["latest_manifest"] = {"generation": 202}
            elif defect == "counter":
                state.value["reserved_next_feature_id"] += 1
            elif defect == "predecessor":
                state.value["current"]["release"] = "2026-09-30"
        return state

    publisher.state.side_effect = state
    if defect == "period":
        record["source_version"] = "Sep2026"
    elif defect == "source":
        record["source"] = "https://example.org/other-input.zip"
    elif defect == "identity":
        record["identity_contract"] = "different-identity-contract"
    elif defect == "rows":
        record["row_count"] -= 1
    published = []

    def publish(*, asset, outputs, **_kwargs):
        assert asset.slug == "wdpa-terrestrial"
        assert len(store.calls) == 1 + len(bundle.ROLES) + len(bundle.LOCALES)
        for role, path in bundle.artifact_paths(outputs).items():
            assert (
                wdpa.sha256_file(path)
                == report["staged_assets"][asset.slug]["artifacts"][role]["sha256"]
            )
        published.append(asset.slug)
        return {"status": "success"}

    monkeypatch.setattr(wdpa, "publish_asset", publish)
    if defect:
        with pytest.raises(PublicationError):
            promote(store, publisher, ref, tmp_path / "promotion")
        assert not published and len(store.calls) == 1
        publisher.record_existing_successful_release.assert_not_called()
    else:
        result = promote(store, publisher, ref, tmp_path / "promotion")
        assert published == ["wdpa-terrestrial"]
        assert result[0]["status"] == "skipped"
        publisher.update_latest_run_index.assert_called_once()
        assert publisher.update_latest_run_index.call_args.kwargs["asset"] == wdpa.ASSETS[0]


def test_equal_reviewed_content_skips_large_artifacts_and_updates_checkins(built, tmp_path, monkeypatch):
    from ingestion.wdpa_monthly.source_fingerprint import retained_fingerprint
    store, ref, report = built
    previous = {}
    for asset in wdpa.ASSETS:
        staged = report["staged_assets"][asset.slug]
        paths = {}
        for role, item in staged["artifacts"].items():
            if role in {"fgb", "pmtiles"}:
                continue
            path = tmp_path / "comparison" / asset.slug / role
            path.parent.mkdir(parents=True, exist_ok=True)
            data = store.data[item["uri"].split("/", 3)[3]][1]
            if role == "metadata_translations":
                data = gzip.decompress(data)  # Baseline fingerprint predates gzip publication.
            path.write_bytes(data)
            paths[role] = path
        fingerprint = retained_fingerprint(paths, staged["outputs"], staged["source_fields"], tmp_path)
        previous[asset.slug] = {"status": "success", "release_date": "2026-09-30", "source": "upstream",
                                "source_version": "Sep2026", **fingerprint.record_fields()}
    publisher = publisher_for(report)
    publisher.latest_success_record.side_effect = lambda asset: previous[asset.slug]
    published = Mock(side_effect=AssertionError("unchanged content must not publish"))
    monkeypatch.setattr(wdpa, "publish_asset", published)
    records = promote(store, publisher, ref, tmp_path / "unchanged")
    assert [record["reason"] for record in records] == ["source fingerprint unchanged"] * 2
    assert {record["release_date"] for record in records} == {"2026-09-30"}
    assert publisher.update_latest_run_index.call_count == 2
    large_names = {item["uri"].split("/", 3)[3] for asset in report["staged_assets"].values()
                   for role, item in asset["artifacts"].items() if role in {"fgb", "pmtiles"}}
    assert not (large_names & set(store.calls))
    published.assert_not_called()


def promote(store, publisher, reference, directory):
    return bundle.promote(store, publisher, reference, directory,
        producer_source=os.environ["WDPA_ACCEPTED_BUILD_SOURCE_SHA256"],
        requested_date=wdpa.parse_run_date(os.environ.get("RUN_DATE")),
        attempt_date=wdpa.dt.date.fromisoformat(os.environ["RUN_DATE"]))


@pytest.mark.parametrize("committed", [False, True], ids=["success", "skip"])
def test_promotion_uses_explicit_attempt_day_for_success_and_skip(built, tmp_path, monkeypatch, committed):
    store, ref, report = built
    release = wdpa.parse_run_date(report["run_date"])
    attempt = release + wdpa.dt.timedelta(days=8)
    monkeypatch.setenv("RUN_DATE", (release + wdpa.dt.timedelta(days=2)).isoformat())
    publisher = completed_publisher_for(report)[0] if committed else publisher_for(report)
    published = Mock(return_value={"status": "success"})
    monkeypatch.setattr(wdpa, "publish_asset", published)
    records = bundle.promote(store, publisher, ref, tmp_path / "dated-promotion",
        producer_source=report["source_tree_sha256"], requested_date=release, attempt_date=attempt)
    if committed:
        assert {record["run_date"] for record in records} == {attempt.isoformat()}
        assert {record["release_date"] for record in records} == {release.isoformat()}
        published.assert_not_called()
    else:
        assert published.call_count == len(wdpa.ASSETS)
        for call in published.call_args_list:
            assert call.kwargs["attempt_date"] == attempt
            assert call.kwargs["run_date"] == release


@pytest.mark.parametrize("built", [{"automatic": True}], indirect=True)
def test_automatic_run_threads_attempt_day_through_bundle_promotion(built, tmp_path, monkeypatch):
    from ingestion.wdpa_monthly import automatic

    store, ref, report = built
    release = wdpa.parse_run_date(report["run_date"])
    attempt = release + wdpa.dt.timedelta(days=8)
    monkeypatch.setenv("RUN_DATE", attempt.isoformat())
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", report["cloud_execution"])
    monkeypatch.delenv("WDPA_PROMOTION_BUNDLE", raising=False)
    monkeypatch.setattr(wdpa, "prepare_scratch", lambda: None)
    monkeypatch.setattr(wdpa, "work_root", lambda: tmp_path)
    monkeypatch.setattr(wdpa, "parse_sample_spec", lambda: None)
    publisher = publisher_for(report)
    monkeypatch.setattr(automatic.storage, "Client", Mock(return_value=store))
    monkeypatch.setattr(wdpa.GcsPublisher, "from_runtime", Mock(return_value=publisher))
    build_month = Mock(return_value=ref)
    monkeypatch.setattr(automatic.build, "build_month", build_month)
    monkeypatch.setattr(automatic.gate, "source_digest", lambda: report["source_tree_sha256"])
    published = Mock(return_value={"status": "success"})
    monkeypatch.setattr(wdpa, "publish_asset", published)

    assert automatic.run() == [{"status": "success"}] * len(wdpa.ASSETS)
    assert build_month.call_args.args[1] == release
    assert published.call_count == len(wdpa.ASSETS)
    for call in published.call_args_list:
        assert call.kwargs["attempt_date"] == attempt
        assert call.kwargs["run_date"] == release


@pytest.mark.parametrize("built", [{"automatic": True}], indirect=True)
@pytest.mark.parametrize("defect", [None, "missing", "compatibility", "source", "month"])
def test_automatic_descriptor_checks_serialized_compatibility_before_publication(built, tmp_path, defect):
    store, ref, report = built
    name = ref["uri"].split(bundle.BUCKET + "/", 1)[1]
    generation, data = store.data[name]
    document = json.loads(data)
    sample = document["report"]["compatibility_sample"]
    if defect == "missing":
        del document["report"]["compatibility_sample"]
    elif defect == "compatibility":
        sample["compatibility_verified"] = False
    elif defect == "source":
        sample["source_sha256"] = "0" * 64
    elif defect == "month":
        sample["run_date"] = "2026-11-01"
    data = p.canonical(document)
    store.data[name] = generation, data
    reference = {**ref, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if defect:
        with pytest.raises(PublicationError, match="compatibility evidence"):
            bundle.load_bundle(store, reference, tmp_path / "consumer", producer_source=report["source_tree_sha256"])
    else:
        assert bundle.load_bundle(store, reference, tmp_path / "consumer", producer_source=report["source_tree_sha256"]) == document
    assert store.calls == [name]

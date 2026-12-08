from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


from ingestion.common import publication as p, release_index
from ingestion.common.identity_reset import CONTRACT_ID
from ingestion.common.owned_publication import OwnedGeneratedPublisher
from ingestion.sea_ice_daily import run as sea_ice
from ingestion.wdpa_monthly import automatic, run as wdpa
from test_identity_reset import fixture, install_fixture
from test_publication import LostResponse, publication_temp_directory
from test_sea_ice_daily import fake_asset_outputs as sea_outputs
from test_wdpa_monthly import fake_asset_outputs as wdpa_outputs


DATE = dt.date(2026, 10, 1)


def publisher_fixture(asset, *, execution="execution-1", store=None):
    if store is None:
        store, candidate, _ctx = fixture(asset.slug)
        install_fixture(store, candidate)
    client = SimpleNamespace(bucket=lambda name: SimpleNamespace(name=name))
    publisher = OwnedGeneratedPublisher(client, "bucket", execution_id=execution, executor_sha="c" * 40, configuration={}, store=store)
    return publisher, store


def outputs_fixture(directory, asset, date=DATE):
    if asset.slug.startswith("wdpa-"):
        outputs = wdpa_outputs(directory, asset=asset, release=date.isoformat())
        properties = {"SITE_PID": "test"}
    else:
        outputs = sea_outputs(directory, release=date.isoformat())
        properties = {"ice_date": date.isoformat()}
    rows = [dict(schema_version=2, asset_slug=asset.slug, release=date.isoformat(), feature_id=str(index),
                 geometry_hash="sha256:" + str(index) * 64, properties_hash="sha256:" + "b" * 64,
                 identity_key=[str(index)], properties=properties, provenance={}) for index in (1, 2)]
    data = gzip.compress(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    outputs.metadata.write_bytes(data)
    if asset.slug.startswith("wdpa-"):
        for path in outputs.localized_metadata.values():
            path.write_bytes(data)
    outputs.schema.write_text(json.dumps(outputs.schema_payload))
    hashes = {key: hashlib.sha256(getattr(outputs, key).read_bytes()).hexdigest() for key in ("fgb", "pmtiles", "metadata", "schema")}
    if asset.slug.startswith("wdpa-"):
        hashes.update({f"metadata_{locale}": hashlib.sha256(data).hexdigest() for locale in outputs.localized_metadata})
        hashes["metadata_translations"] = hashlib.sha256(outputs.metadata_translations.read_bytes()).hexdigest()
    return replace(outputs, sha256=hashes, next_generated_feature_id=3, identity_contract=CONTRACT_ID)


def publish(publisher, asset, outputs, date=DATE, *, attempt_date=DATE):
    if asset.slug.startswith("wdpa-"):
        return wdpa.publish_asset(publisher=publisher, asset=asset, outputs=outputs, run_date=date,
                                  attempt_date=attempt_date,
                                  source_url="https://example.test/source.zip", source_version="Oct2026", source_fields=())
    source_date = date - dt.timedelta(days=1)
    readme = outputs.fgb.parent / "asset_README.md"
    readme.write_text("# IMS Sea-Ice Extent\nReviewed new-contract documentation.\n")
    source = sea_ice.AvailableSource(filename_date=source_date, source_url="https://example.test/ims.tif.gz", source_filename=sea_ice.ims_filename_for_day(source_date))
    from test_sea_ice_daily import publication_record
    return sea_ice.publish_outputs(publisher=publisher, asset=asset, outputs=outputs, asset_readme=readme,
                                   source=source, record=publication_record(source, outputs, attempt_date))


def translation_plan(store, asset):
    prefix = f"gs://bucket/{asset.root}/releases/{DATE.isoformat()}/{asset.slug}"
    manifest = store.read_json(prefix + ".manifest.json").value
    plan = {"asset_slug": asset.slug, "promotions": []}
    proposal = str(len(store.events))
    for suffix in (".metadata-translations.csv.gz", *(f".metadata.{locale}.ndjson.gz" for locale in wdpa.translations.LOCALES), ".manifest.json"):
        uri = prefix + suffix
        if suffix == ".manifest.json":
            data = p.canonical(manifest)
        else:
            data = ("reviewed " + suffix).encode()
            artifact = next(entry for entry in manifest["artifacts"] if entry["path"] == uri)
            artifact.update(sha256=p.digest(data), size=len(data))
            artifact.pop("generation")
            artifact.pop("latest_generation")
        source = store.write_bytes(f"gs://bucket/_scratch/pending-publishes/edit/{proposal}/{asset.slug}{suffix}", data, 0, {}, "application/octet-stream", "")
        for target in (uri, uri.replace(f"/releases/{DATE.isoformat()}/", "/latest/")):
            plan["promotions"].append({"source_uri": source.path, "source_generation": str(source.generation),
                "destination_uri": target, "destination_generation": str(store.head(target).generation)})
    return plan


class OwnedPublicationTests(unittest.TestCase):
    def setUp(self):
        native = mock.patch("ingestion.common.publication_bundle.vector_asset.validate_metadata_lookup_bundle", return_value=SimpleNamespace(valid=True, errors=()))
        self.native = native.start()
        self.addCleanup(native.stop)

    def test_first_release_commits_partial_translations_without_weakening_identity_ownership(self):
        asset = wdpa.ASSETS[0]
        with publication_temp_directory() as temporary:
            publisher, store = publisher_fixture(asset)
            approved = publisher.reset_translation_supplement(asset)
            self.assertIn("/_scratch/pending-publishes/", approved.path)
            outputs = outputs_fixture(Path(temporary), asset)
            incomplete = replace(outputs, localization_report={**outputs.localization_report, "requested_rows_complete": False,
                "translations": {"schema_version": 1, "locales": {
                    locale: {**counts, "current": 1, "missing": 1, "coverage": 0.5, "review_states": {"human_reviewed": 1}}
                    for locale, counts in outputs.localization_report["translations"]["locales"].items()}}})
            record = publish(publisher, asset, incomplete)
            self.assertEqual(record["status"], "success")
            state = store.read_json(publisher.context(asset).state_uri).value
            self.assertEqual(state["reserved_next_feature_id"], 3)
            self.assertIsNone(state["active"])
            manifest = store.read_json(f"gs://bucket/{asset.release_object(DATE, '.manifest.json')}").value
            self.assertTrue(all(counts["missing"] == 1 for counts in manifest["translations"]["locales"].values()))
            with self.assertRaisesRegex(p.PublicationError, "only available before"):
                publisher.reset_translation_supplement(asset)


    def test_two_actual_publishers_cannot_publish_the_same_reset_range(self):
        asset = sea_ice.ASSET
        with publication_temp_directory() as temporary:
            first, store = publisher_fixture(asset)
            second, _ = publisher_fixture(asset, store=store, execution="execution-2")
            outputs = outputs_fixture(Path(temporary), asset)
            store.events.clear()
            store.fail_after = 2
            with self.assertRaises(LostResponse):
                publish(first, asset, outputs)
            store.fail_after = None
            before = list(store.events)
            with self.assertRaisesRegex(p.PublicationError, "another publication"):
                publish(second, asset, outputs)
            self.assertEqual(store.events, before)


    def test_wdpa_unavailable_source_checkin_reaches_the_real_persisted_index(self):
        for asset in wdpa.ASSETS:
            with self.subTest(asset=asset.slug), publication_temp_directory() as temporary:
                publisher, store = publisher_fixture(asset)
                publish(publisher, asset, outputs_fixture(Path(temporary), asset))
                checker, _ = publisher_fixture(asset, execution="november-check", store=store)
                before = store.read_json(checker.context(asset).state_uri).value
                with mock.patch.object(wdpa, "ASSETS", (asset,)):
                    records = automatic.check_in(checker, dt.date(2026, 11, 1),
                                                 dt.date(2026, 11, 2), "source not available (HTTP 404)")
                index = store.read_json(release_index.release_index_uri("bucket", asset.slug)).value
                self.assertEqual(index["latest_run"]["date"], "2026-11-02")
                self.assertEqual(index["latest_run"]["status"], "skipped")
                self.assertEqual(records[0]["target_release_date"], "2026-11-01")
                self.assertEqual(records[0]["run_date"], "2026-11-02")
                self.assertEqual(records[0]["release_date"], "2026-11-02")
                self.assertEqual(index["latest_release"]["date"], DATE.isoformat())
                self.assertEqual(store.read_json(checker.context(asset).state_uri).value, before)


    def test_legacy_success_never_skips_first_new_contract_release(self):
        publisher, store = publisher_fixture(sea_ice.ASSET)
        store.write_json(f"gs://bucket/{sea_ice.ASSET.run_record_object(DATE)}", {"status": "success"}, 0)
        self.assertIsNone(publisher.load_successful_run_record(sea_ice.ASSET, DATE))
        self.assertEqual(publisher.load_generated_identity_baseline(sea_ice.ASSET, contract_id=CONTRACT_ID).next_feature_id, 1)


    def test_missing_supported_locale_refuses_before_any_publication_write(self):
        asset = wdpa.ASSETS[0]
        with publication_temp_directory() as temporary:
            publisher, store = publisher_fixture(asset)
            outputs = outputs_fixture(Path(temporary), asset)
            outputs.localized_metadata.pop("fr")
            store.events.clear()
            with self.assertRaisesRegex(RuntimeError, "every supported locale"):
                publish(publisher, asset, outputs)
            self.assertEqual(store.events, [])

    def test_translation_inputs_use_committed_release_generations(self):
        asset = wdpa.ASSETS[0]
        with publication_temp_directory() as temporary:
            publisher, store = publisher_fixture(asset)
            self.assertIsNone(publisher.committed_artifacts(asset, suffixes=wdpa.translations.SUFFIXES))
            publish(publisher, asset, outputs_fixture(Path(temporary), asset))
            versions = publisher.committed_artifacts(asset, suffixes=wdpa.translations.SUFFIXES)
            for version in versions.values():
                self.assertEqual(version.identity(), store.inspect(version.path).identity())

    def test_translation_edit_preserves_identity_and_becomes_next_build_input(self):
        asset = wdpa.ASSETS[0]
        with publication_temp_directory() as temporary:
            publisher, store = publisher_fixture(asset)
            publish(publisher, asset, outputs_fixture(Path(temporary), asset))
            before = store.read_json(publisher.context(asset).state_uri).value
            base = store.inspect(f"gs://bucket/{asset.release_object(DATE, '.metadata.ndjson.gz')}")
            plan = translation_plan(store, asset)
            editor, _ = publisher_fixture(asset, execution="reviewed-edit", store=store)
            record = editor.publish_translation_update(asset=asset, plan=plan)
            after = store.read_json(editor.context(asset).state_uri).value
            self.assertEqual(after["reserved_next_feature_id"], before["reserved_next_feature_id"])
            self.assertEqual(after["current"]["release"], before["current"]["release"])
            self.assertNotEqual(after["current"]["receipt_uri"], before["current"]["receipt_uri"])
            self.assertEqual(store.inspect(base.path), base)
            self.assertIsNone(after["active"])
            self.assertEqual(editor.load_successful_run_record(asset, DATE)[0], record)
            versions = editor.committed_artifacts(asset, suffixes=wdpa.translations.SUFFIXES)
            csv = versions[".metadata-translations.csv"]
            self.assertEqual(csv.identity(), store.inspect(csv.path).identity())
            self.assertEqual(csv.sha256, p.digest(b"reviewed .metadata-translations.csv.gz"))
            self.assertEqual(len(record["release_paths"]), 12)
            before_retry = list(store.events)
            self.assertEqual(editor.publish_translation_update(asset=asset, plan=plan), record)
            self.assertEqual(store.events, before_retry)


    def test_translation_edit_rejects_incomplete_or_changed_bundle_before_claim(self):
        asset = wdpa.ASSETS[0]
        for bad in ("missing-locale", "old-generation", "changed-source", "identity", "wrong-release"):
            with self.subTest(bad=bad), publication_temp_directory() as temporary:
                publisher, store = publisher_fixture(asset)
                publish(publisher, asset, outputs_fixture(Path(temporary), asset))
                plan = translation_plan(store, asset)
                if bad == "missing-locale":
                    plan["promotions"].pop(0)
                elif bad == "old-generation":
                    plan["promotions"][-1]["destination_generation"] = "1"
                elif bad == "wrong-release":
                    for item in plan["promotions"]:
                        item["destination_uri"] = item["destination_uri"].replace(DATE.isoformat(), "2026-09-01")
                else:
                    item = plan["promotions"][-1]
                    staged = store.read_json(item["source_uri"])
                    if bad == "identity":
                        staged.value["identity"]["next_generated_feature_id_after_release"] = 999
                    version = store.write_json(item["source_uri"], staged.value, staged.version.generation)
                    if bad == "identity":
                        for item in plan["promotions"][-2:]:
                            item["source_generation"] = str(version.generation)
                editor, _ = publisher_fixture(asset, execution="reviewed-edit", store=store)
                store.events.clear()
                with self.assertRaises(p.PublicationError):
                    editor.publish_translation_update(asset=asset, plan=plan)
                self.assertEqual(store.events, [])

    def test_runtime_requires_execution_identity_and_pinned_executor(self):
        publisher, _ = publisher_fixture(sea_ice.ASSET)
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(p.PublicationError):
            OwnedGeneratedPublisher.from_runtime(SimpleNamespace(bucket=lambda name: publisher.bucket), "bucket")
        publisher.executor_sha = "unversioned"
        with self.assertRaises(p.PublicationError):
            publisher.resume(sea_ice.ASSET)

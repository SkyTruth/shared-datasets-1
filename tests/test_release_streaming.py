"""Tests for the streaming generated-identity release writer.

The writer exists so peak memory tracks the identity data (one key and two
hashes per feature) instead of the release payload. These tests pin that
property directly, not just the output contents, because a regression to
list-materialization would still produce correct files — it would only fail in
production, on the largest asset, after a 30-minute build.
"""

from __future__ import annotations

import datetime as dt
from contextlib import closing
import gc
import gzip
import json
import tempfile
import unittest
import weakref
from pathlib import Path
from typing import Any
from unittest import mock

from ingestion.common import feature_metadata
from release_streaming_helpers import write_generated_release, synthetic_baseline
from ingestion.common import release_feature_model as model


def synthetic_native_tools(names):
    """Tool identities for builders whose native conversion boundary is mocked."""
    return {name: {"path": f"/fixture/{name}", "version": "synthetic", "sha256": "a" * 64} for name in names}


class TrackedGeometry(dict):
    """A dict that supports weak references, so tests can observe retention."""


def geojson_feature(index: int) -> dict:
    return {
        "type": "Feature",
        "properties": {"SITE_PID": str(index), "NAME": f"Site {index}"},
        "geometry": TrackedGeometry({"type": "Point", "coordinates": [index, 0]}),
    }


class ReleaseStreamingTests(unittest.TestCase):
    def test_writer_bounds_live_feature_payloads(self):
        geometry_refs: list[weakref.ref] = []

        def open_features():
            for index in range(1, 26):
                feature = geojson_feature(index)
                geometry_refs.append(weakref.ref(feature["geometry"]))
                # The source's next row and the consumer's current row may
                # overlap, but previous rows must not accumulate in either pass.
                self.assertLessEqual(sum(ref() is not None for ref in geometry_refs), 2)
                yield feature

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            result = feature_metadata.write_generated_id_release(
                open_features=open_features,
                asset_slug="wdpa-marine",
                release="2026-08-01",
                provenance={},
                source_fields=["SITE_PID"],
                enriched_features_path=tmp_path / "enriched.geojsonseq",
                sidecar_path=tmp_path / "metadata.ndjson.gz",
                baseline=model.GeneratedIdentityBaseline.genesis(contract_id="test-v1"),
            )

        self.assertEqual(result.feature_count, 25)
        gc.collect()
        live = [ref for ref in geometry_refs if ref() is not None]
        self.assertEqual(
            live,
            [],
            f"{len(live)} feature geometries are still reachable after writing; "
            "the writer must not retain payloads",
        )

    def test_writer_makes_exactly_two_passes(self):
        calls = 0
        features = [geojson_feature(index) for index in range(1, 6)]

        def open_features():
            nonlocal calls
            calls += 1
            return iter(features)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            feature_metadata.write_generated_id_release(
                open_features=open_features,
                asset_slug="wdpa-marine",
                release="2026-08-01",
                provenance={},
                source_fields=["SITE_PID"],
                enriched_features_path=tmp_path / "enriched.geojsonseq",
                sidecar_path=tmp_path / "metadata.ndjson.gz",
                baseline=model.GeneratedIdentityBaseline.genesis(contract_id="test-v1"),
            )

        self.assertEqual(calls, 2)

    def test_written_artifacts_agree_and_preserve_source_order(self):
        features = [geojson_feature(index) for index in range(1, 8)]

        enriched, sidecar, result = write_generated_release(
            features,
            asset_slug="wdpa-marine",
            release="2026-08-01",
            provenance={"source": "test"},
            source_fields=["SITE_PID"],
        )

        self.assertEqual(result.feature_count, 7)
        self.assertEqual(len(enriched), 7)
        self.assertEqual(len(sidecar), 7)
        self.assertEqual(
            [record["feature_id"] for record in sidecar],
            [str(index) for index in range(1, 8)],
        )
        for index, (enriched_feature, record) in enumerate(zip(enriched, sidecar), start=1):
            self.assertEqual(enriched_feature["properties"]["SITE_PID"], str(index))
            self.assertEqual(enriched_feature["properties"]["feature_id"], record["feature_id"])
            self.assertEqual(enriched_feature["properties"]["geometry_hash"], record["geometry_hash"])
            self.assertEqual(enriched_feature["properties"]["properties_hash"], record["properties_hash"])
            self.assertEqual(record["provenance"]["source_row_number"], index)
            self.assertNotIn("feature_id", record["properties"])
        validation = model.validate_sidecar_records(
            sidecar,
            expected_asset_slug="wdpa-marine",
            expected_release="2026-08-01",
        )
        self.assertTrue(validation.valid, validation.errors)
        self.assertEqual(result.next_generated_feature_id, 8)

    def test_schema_preserves_field_order_types_and_nullability(self):
        features = [geojson_feature(index) for index in range(1, 5)]
        features.append(
            {
                "type": "Feature",
                "properties": {"SITE_PID": "9", "NAME": None, "EXTRA": 1.5},
                "geometry": TrackedGeometry({"type": "Point", "coordinates": [9, 0]}),
            }
        )

        _enriched, _sidecar, result = write_generated_release(
            features,
            asset_slug="wdpa-marine",
            release="2026-08-01",
            provenance={},
            source_fields=["SITE_PID"],
        )

        self.assertEqual(
            result.schema_payload["fields"],
            [
                {"name": "SITE_PID", "type": "String", "nullable": False, "projectable": True},
                {"name": "NAME", "type": "String", "nullable": True, "projectable": True},
                {"name": "EXTRA", "type": "Real", "nullable": False, "projectable": True},
            ],
        )

    def test_unresolved_ambiguity_writes_no_artifacts(self):
        geometry = TrackedGeometry({"type": "Point", "coordinates": [0, 0]})
        geometry_hash, properties_hash = feature_metadata.content_hashes(
            geometry=geometry,
            properties={"SITE_PID": "1", "NAME": "Old"},
            exclude_properties=(),
        )
        previous_records = [
            {
                "feature_id": "7",
                "geometry_hash": geometry_hash,
                "properties_hash": properties_hash,
                "identity_key": ["7"],
                "properties": {"SITE_PID": "1", "NAME": "Old"},
            }
        ]
        feature = {
            "type": "Feature",
            "properties": {"SITE_PID": "2", "NAME": "Renamed"},
            "geometry": geometry,
        }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            enriched_path = tmp_path / "enriched.geojsonseq"
            sidecar_path = tmp_path / "metadata.ndjson.gz"
            with mock.patch("scripts.slack_notify.notify", return_value=True):
                with self.assertRaisesRegex(
                    feature_metadata.IdentityDecisionRequired,
                    "waiting on .* maintainer identity decision",
                ):
                    feature_metadata.write_generated_id_release(
                        open_features=lambda: iter([feature]),
                        asset_slug="wdpa-marine",
                        release="2026-08-01",
                        provenance={},
                        source_fields=["SITE_PID"],
                        enriched_features_path=enriched_path,
                        sidecar_path=sidecar_path,
                        baseline=synthetic_baseline(previous_records),
                    )

            self.assertFalse(enriched_path.exists(), "no enriched output may exist for a blocked release")
            self.assertFalse(sidecar_path.exists(), "no sidecar may exist for a blocked release")

    def test_reviewed_decision_unblocks_and_reuses_the_previous_feature_id(self):
        geometry = TrackedGeometry({"type": "Point", "coordinates": [0, 0]})
        previous_geometry_hash, previous_properties_hash = feature_metadata.content_hashes(
            geometry=geometry,
            properties={"SITE_PID": "1", "NAME": "Old"},
            exclude_properties=(),
        )
        previous_records = [
            {
                "feature_id": "7",
                "geometry_hash": previous_geometry_hash,
                "properties_hash": previous_properties_hash,
                "identity_key": ["1"],
                "properties": {"SITE_PID": "1", "NAME": "Old"},
            }
        ]
        feature = {
            "type": "Feature",
            "properties": {"SITE_PID": "2", "NAME": "Renamed"},
            "geometry": geometry,
        }
        new_geometry_hash, new_properties_hash = feature_metadata.content_hashes(
            geometry=geometry,
            properties={"SITE_PID": "2", "NAME": "Renamed"},
            exclude_properties=(),
        )

        _enriched, sidecar, _result = write_generated_release(
            [feature],
            asset_slug="wdpa-marine",
            release="2026-08-01",
            provenance={},
            source_fields=["SITE_PID"],
            previous_records=previous_records,
            identity_resolution_decisions=[
                {
                    "release": "2026-08-01",
                    "action": "reuse_previous_feature_id",
                    "new_identity_key": ["2"],
                    "new_geometry_hash": new_geometry_hash,
                    "new_properties_hash": new_properties_hash,
                    "matching_geometry_feature_ids": ["7"],
                    "matching_properties_feature_ids": [],
                    "matching_geometry_properties_hashes": [previous_properties_hash],
                    "matching_properties_geometry_hashes": [],
                    "reuse_feature_id": "7",
                    "rationale": "Same footprint; upstream renamed the site.",
                    "reviewer": "jonaraphael",
                    "pr_reference": "https://github.com/SkyTruth/shared-datasets-1/pull/133",
                }
            ],
        )

        self.assertEqual(sidecar[0]["feature_id"], "7")

    def test_duplicate_identity_key_with_different_content_fails_in_the_identity_pass(self):
        features = [
            {
                "type": "Feature",
                "properties": {"SITE_PID": "1", "NAME": "First"},
                "geometry": TrackedGeometry({"type": "Point", "coordinates": [0, 0]}),
            },
            {
                "type": "Feature",
                "properties": {"SITE_PID": "1", "NAME": "Conflicting"},
                "geometry": TrackedGeometry({"type": "Point", "coordinates": [1, 1]}),
            },
        ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            enriched_path = tmp_path / "enriched.geojsonseq"
            with self.assertRaisesRegex(RuntimeError, "duplicate generated identity key"):
                feature_metadata.write_generated_id_release(
                    open_features=lambda: iter(features),
                    asset_slug="wdpa-marine",
                    release="2026-08-01",
                    provenance={},
                    source_fields=["SITE_PID"],
                    enriched_features_path=enriched_path,
                    sidecar_path=tmp_path / "metadata.ndjson.gz",
                    baseline=model.GeneratedIdentityBaseline.genesis(contract_id="test-v1"),
                )
            self.assertFalse(enriched_path.exists())

    def test_duplicate_rows_collapse_and_record_every_duplicate_ordinal(self):
        feature = {
            "type": "Feature",
            "properties": {"SITE_PID": "1", "NAME": "Repeated"},
            "geometry": TrackedGeometry({"type": "Point", "coordinates": [0, 0]}),
        }
        other = geojson_feature(2)

        enriched, sidecar, result = write_generated_release(
            [feature, other, feature, feature],
            asset_slug="wdpa-marine",
            release="2026-08-01",
            provenance={},
            source_fields=["SITE_PID"],
        )

        self.assertEqual(result.feature_count, 2)
        self.assertEqual(len(enriched), 2)
        self.assertEqual(sidecar[0]["provenance"]["duplicate_source_row_numbers"], [3, 4])
        self.assertNotIn("duplicate_source_row_numbers", sidecar[1]["provenance"])

    def test_empty_source_carries_previous_sequence(self):
        enriched, sidecar, result = write_generated_release(
            [], asset_slug="wdpa-marine", release="2026-08-01", provenance={},
            baseline=synthetic_baseline(next_feature_id=100),
        )
        self.assertEqual((enriched, sidecar), ([], []))
        self.assertEqual(result.next_generated_feature_id, 100)

    def test_source_shrinking_between_passes_fails_loudly(self):
        features = [geojson_feature(index) for index in range(1, 5)]
        passes = 0

        def open_features():
            nonlocal passes
            passes += 1
            if passes == 1:
                return iter(features)
            return iter(features[:2])

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with self.assertRaisesRegex(RuntimeError, "source changed between identity and write passes"):
                feature_metadata.write_generated_id_release(
                    open_features=open_features,
                    asset_slug="wdpa-marine",
                    release="2026-08-01",
                    provenance={},
                    source_fields=["SITE_PID"],
                    enriched_features_path=tmp_path / "enriched.geojsonseq",
                    sidecar_path=tmp_path / "metadata.ndjson.gz",
                    baseline=model.GeneratedIdentityBaseline.genesis(contract_id="test-v1"),
                )


class SidecarWriterTests(unittest.TestCase):
    def test_write_sidecar_streams_a_generator_and_returns_the_count(self):
        def records():
            for index in range(1, 4):
                yield feature_metadata.sidecar_record(
                    asset_slug="wdpa-marine",
                    release="2026-08-01",
                    feature_id=str(index),
                    geometry_hash="sha256:" + f"{index}".rjust(64, "a"),
                    properties_hash="sha256:" + f"{index}".rjust(64, "b"),
                    properties={"NAME": f"Site {index}"},
                    provenance={},
                    identity_key=[str(index)],
                )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metadata.ndjson.gz"
            written = feature_metadata.write_sidecar(records(), path)
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                lines = [json.loads(line) for line in handle if line.strip()]

        self.assertEqual(written, 3)
        self.assertEqual([record["feature_id"] for record in lines], ["1", "2", "3"])

    def test_write_sidecar_raises_on_duplicate_feature_ids(self):
        record = feature_metadata.sidecar_record(
            asset_slug="wdpa-marine",
            release="2026-08-01",
            feature_id="1",
            geometry_hash="sha256:" + "a" * 64,
            properties_hash="sha256:" + "b" * 64,
            properties={},
            provenance={},
            identity_key=["1"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metadata.ndjson.gz"
            with self.assertRaisesRegex(RuntimeError, "metadata sidecar validation failed"):
                feature_metadata.write_sidecar([record, dict(record)], path)


if __name__ == "__main__":
    unittest.main()


class WdpaBuildPipelineTests(unittest.TestCase):
    """Integration coverage for the wdpa-monthly call site of the writer."""

    def _run_build(self, tmp_path: Path, indices=(1, 2), **build_kwargs) -> tuple[Any, list[str]]:
        from ingestion.wdpa_monthly import run as wdpa
        from scripts.feature_metadata_translation_reuse import build_memory, TranslationMemory
        from test_feature_metadata_translation_reuse import record, row, source_bundle

        build_kwargs.setdefault("baseline", model.GeneratedIdentityBaseline.genesis(contract_id="test-v1"))
        events: list[str] = []
        asset = wdpa.ASSETS[0]
        source_fields = (
            wdpa.FieldSpec(name="SITE_PID", type="String"),
            wdpa.FieldSpec(name="NAME_ENG", type="String"),
        )
        source_layers = [
            wdpa.SourceLayer(name="polygons", fields=source_fields, geometry_type="Polygon", source="source.shp")
        ]

        def fake_build_filtered_gpkg(**kwargs):
            events.append("build_gpkg")
            kwargs["output"].write_text("gpkg", encoding="utf-8")

        def source_features():
            return ({"type": "Feature", "properties": {"SITE_PID": str(index), "NAME_ENG": f"Site {index}"},
                     "geometry": {"type": "Point", "coordinates": [index, 0]}} for index in indices)

        class FixtureGeometryStore:
            # Mock only the native boundary. Allocation, validation and the
            # translation join still use the real SQLite production path.
            def __init__(self, path, *, layer_name):
                self.path = path
                path.write_bytes(b"normalized geometry fixture")
                self.features = {}
            def add(self, feature, ordinal):
                self.features[ordinal] = feature
            def finish_input(self):
                self.path.write_text(json.dumps(self.features))
                self.path.with_suffix(".sha256").write_text(wdpa.sha256_file(self.path))
                self.path.with_suffix(".schema.geojsonseq").write_text("fixture schema\n")
            @classmethod
            def open(cls, path, *, layer_name, read_only=False):
                store = cls.__new__(cls)
                store.path = path
                store.features = {int(key): value for key, value in json.loads(path.read_text()).items()}
                return store
            def prepare_fields(self, attributes_path):
                attributes_path.write_bytes(b"fixture attributes")
                self.field_names = tuple(field.name for field in source_fields)
            def projection_sql(self):
                return "SELECT geometry fixture"
            def tile_sql(self):
                return self.projection_sql()
            def close(self):
                pass
            def sidecar_records(self, *, plan, asset_slug, release, provenance):
                for ordinal, feature in self.features.items():
                    row = plan.record(ordinal)
                    yield feature_metadata.sidecar_record(asset_slug=asset_slug, release=release,
                        feature_id=row["feature_id"], geometry_hash=row["geometry_hash"], properties_hash=row["properties_hash"],
                        properties=feature["properties"], identity_key=row["identity_key"],
                        provenance={**provenance, "source_row_number": ordinal, "identity_key": list(row["identity_key"])})

        def fake_remove_if_exists(path):
            events.append(f"remove:{Path(path).name}")
            Path(path).unlink(missing_ok=True)

        def fake_build_pmtiles(_gpkg, _sql, _asset, output):
            events.append("build_pmtiles")
            output.write_text("pmtiles", encoding="utf-8")

        def fake_export(args):
            events.append("gpkg->fgb")
            Path(args[3]).write_bytes(b"fgb")

        # Exercise the real translation join with old IDs that differ from the
        # release writer's IDs, rather than mocking the retired Spanish scaffold.
        old = record("99", "1", "Site 1", slug=asset.slug)
        old["properties"]["NAME_ENG"] = old["properties"].pop("name")
        rows = [{**row("99", "Site 1", "Translated site 1", "human_reviewed"), "field": "NAME_ENG", "locale": locale} for locale in wdpa.translations.LOCALES]
        bundle = source_bundle(tmp_path / "translations", [old], rows)
        build_memory(database=tmp_path / "memory.sqlite", sources=[bundle], fields=["NAME_ENG"], locales=wdpa.translations.LOCALES, source_key_fields=["SITE_PID"])
        with (
            closing(TranslationMemory(tmp_path / "memory.sqlite")) as memory,
            mock.patch("ingestion.common.stage_checkpoints.native_tools", side_effect=synthetic_native_tools),
            mock.patch.object(wdpa, "expected_feature_count", return_value=len(indices)),
            mock.patch.object(wdpa, "build_filtered_gpkg", fake_build_filtered_gpkg),
            mock.patch.object(wdpa, "feature_stream", side_effect=lambda *a, **kw: __import__("contextlib").nullcontext(source_features())),
            mock.patch.object(wdpa, "NormalizedGeometryStore", FixtureGeometryStore),
            mock.patch("ingestion.wdpa_monthly.metadata.NormalizedGeometryStore", FixtureGeometryStore),
            mock.patch.object(wdpa, "remove_if_exists", fake_remove_if_exists),
            mock.patch.object(wdpa, "build_streamed_pmtiles", fake_build_pmtiles),
            mock.patch.object(wdpa, "run_command", fake_export),
            mock.patch.object(wdpa, "feature_count", return_value=len(indices)),
            mock.patch.object(wdpa, "layer_fields", return_value=source_fields + (
                wdpa.FieldSpec(name="feature_id", type="String"),
                wdpa.FieldSpec(name="geometry_hash", type="String"),
                wdpa.FieldSpec(name="properties_hash", type="String"),
            )),
            mock.patch.object(wdpa, "validate_pmtiles", return_value=None),
            mock.patch.object(wdpa, "sha256_file", return_value="deadbeef"),
            mock.patch.object(wdpa.feature_metadata, "validate_release_vector_contract", return_value=None),
        ):
            outputs = wdpa.build_asset_outputs(
                source="source.shp",
                source_layers=source_layers,
                source_fields=source_fields,
                asset=asset,
                where="REALM = 'Marine'",
                workdir=tmp_path,
                run_date=dt.date(2026, 8, 1),
                translation_memory=memory,
                **build_kwargs,
            )
        return outputs, events

    def test_gpkg_is_deleted_before_the_fgb_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            outputs, events = self._run_build(Path(tmp))

        gpkg_removal = events.index(f"remove:{outputs.fgb.stem}.filtered.gpkg")
        self.assertLess(gpkg_removal, events.index("gpkg->fgb"))
        self.assertLess(gpkg_removal, events.index("build_pmtiles"))
        normalized_removal = events.index(f"remove:{outputs.fgb.stem}.normalized.gpkg")
        self.assertLess(events.index("build_pmtiles"), normalized_removal)
        self.assertLess(events.index("gpkg->fgb"), normalized_removal)

    def test_build_writes_metadata_translations_and_next_feature_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            outputs, _events = self._run_build(tmp_path)

            self.assertEqual(outputs.row_count, 2)
            self.assertEqual(outputs.next_generated_feature_id, 3)
            with gzip.open(outputs.metadata, "rt", encoding="utf-8") as handle:
                sidecar = [json.loads(line) for line in handle if line.strip()]
            self.assertEqual([record["feature_id"] for record in sidecar], ["1", "2"])
            with gzip.open(outputs.metadata_translations, "rt", encoding="utf-8") as handle:
                translation_rows = handle.read().strip().splitlines()
            self.assertEqual(len(translation_rows), 13)  # header + two features in six locales
            self.assertIn("feature_id", translation_rows[0])
            self.assertEqual(len(outputs.localized_metadata), 6)
            for path in outputs.localized_metadata.values():
                localized = list(model.read_metadata_sidecar(path))
                self.assertEqual(localized[0]["feature_id"], "1")
                self.assertEqual(localized[0]["properties"]["NAME_ENG"], "Translated site 1")
                self.assertEqual(localized[1]["properties"]["NAME_ENG"], "Site 2")

    def test_real_builder_preserves_highwater_after_deletion(self):
        baseline = model.GeneratedIdentityBaseline.genesis(contract_id="test-v1")
        observed = []
        with tempfile.TemporaryDirectory() as tmp:
            for number, indices in enumerate(((1, 2), (1,), (1, 3), (1, 2, 3))):
                directory = Path(tmp) / str(number)
                directory.mkdir()
                outputs, _ = self._run_build(directory, indices, baseline=baseline)
                previous = list(model.read_metadata_sidecar(outputs.metadata))
                baseline = synthetic_baseline(previous, next_feature_id=outputs.next_generated_feature_id)
                observed.append(([row["feature_id"] for row in previous], outputs.next_generated_feature_id))
        self.assertEqual(observed, [(["1", "2"], 3), (["1"], 3), (["1", "3"], 4), (["1", "4", "3"], 5)])


class SeaIceSequenceBuilderTests(unittest.TestCase):
    def test_real_builder_preserves_highwater_and_hash_exclusions(self):
        from contextlib import ExitStack
        from ingestion.sea_ice_daily import run as sea_ice

        baseline = synthetic_baseline(next_feature_id=100)
        def touch_output(_source, output, *_rest):
            Path(output).write_bytes(b'fixture')
        def source_stream(_source, output):
            feature = {'type': 'Feature', 'geometry': {'type': 'Point', 'coordinates': [0, 0]}, 'properties': {'DN': 3, 'ice_date': '2026-08-01'}}
            Path(output).write_text(json.dumps(feature)+'\n')
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
            (Path(tmp) / "source.tif").write_bytes(b"frozen raster fixture")
            patches.enter_context(mock.patch("ingestion.common.stage_checkpoints.native_tools",
                                             side_effect=synthetic_native_tools))
            for name in ('build_ice_mask_raster', 'polygonize_ice_mask', 'filter_ice_polygons', 'convert_gpkg_to_fgb', 'convert_geojsonseq_to_fgb', 'build_pmtiles'):
                patches.enter_context(mock.patch.object(sea_ice, name, touch_output))
            patches.enter_context(mock.patch.object(sea_ice, 'convert_fgb_to_geojsonseq', source_stream))
            patches.enter_context(mock.patch.object(sea_ice, 'feature_count', return_value=1))
            patches.enter_context(mock.patch.object(sea_ice, 'layer_fields', return_value=('DN', 'ice_date', 'feature_id', 'geometry_hash', 'properties_hash')))
            patches.enter_context(mock.patch.object(sea_ice, 'validate_pmtiles'))
            patches.enter_context(mock.patch.object(sea_ice.feature_metadata, 'validate_release_vector_contract'))
            outputs = sea_ice.build_outputs(source_tif=Path(tmp)/'source.tif', source_date=dt.date(2026, 8, 1), workdir=Path(tmp), baseline=baseline)
            records = list(model.read_metadata_sidecar(outputs.metadata))
            self.assertEqual(records[0]['feature_id'], '100')
            self.assertEqual(records[0]['properties_hash'], model.properties_hash({'DN': 3, 'ice_date': '2026-08-01'}, exclude_properties=('ice_date',)))
            self.assertEqual((outputs.previous_generated_feature_id, outputs.next_generated_feature_id, outputs.previous_release), (100, 101, baseline.release))


class CompactGeneratedBaselineTests(unittest.TestCase):
    def test_baseline_does_not_copy_or_retain_source_properties(self):
        class Properties(dict):
            def __deepcopy__(self, memo):
                raise AssertionError('full properties must not be copied')
        payload = Properties({'large': 'payload'})
        reference = weakref.ref(payload)
        geometry_hash = 'sha256:' + 'a' * 64
        properties_hash = 'sha256:' + 'b' * 64
        baseline = model.GeneratedIdentityBaseline(({
            'feature_id': '1', 'identity_key': ['key'],
            'geometry_hash': geometry_hash, 'properties_hash': properties_hash,
            'properties': payload, 'provenance': {'source_row_number': 1},
        },), 100, 'r1', contract_id='test-v1')
        del payload
        gc.collect()
        self.assertIsNone(reference())
        self.assertEqual(dict(baseline.records[0]), {
            'feature_id': '1', 'identity_key': ('key',),
            'geometry_hash': geometry_hash, 'properties_hash': properties_hash,
        })

    def test_manifest_projection_applies_exclusion_before_discarding_payload(self):
        identity = model.build_identity_metadata(
            contract_id="test-v1",
            strategy='generated_sequence_content_hash', properties_hash_excluded_properties=['ice_date'],
            next_generated_feature_id_before_release=100, next_generated_feature_id_after_release=100,
        )
        geometry_hash = 'sha256:' + 'a'*64
        records = [{
            'feature_id': '1', 'geometry_hash': geometry_hash,
            'properties_hash': 'sha256:' + 'b' * 64, 'identity_key': ['stale'],
            'properties': {'DN': 3, 'ice_date': 'old'},
        }]
        baseline = model.generated_baseline_from_manifest({'identity': identity, 'release': 'r1'}, iter(records), expected_contract_id='test-v1')
        expected_hash = model.properties_hash({'DN': 3})
        self.assertEqual(baseline.records[0]['properties_hash'], expected_hash)
        self.assertEqual(baseline.records[0]['identity_key'], (geometry_hash, expected_hash))
        self.assertNotIn('properties', baseline.records[0])

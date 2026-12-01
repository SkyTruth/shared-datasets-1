from __future__ import annotations

import datetime as dt
import json
import csv
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from google.api_core.exceptions import NotFound, PreconditionFailed
from typer.testing import CliRunner

from scripts import publish_release
from ingestion.common import release_feature_model
from scripts.gcs_asset import app


CATALOG_HEADER = (
    "asset_slug,title,category,subcategory,status,owner,update_cadence,canonical_path,"
    "canonical_format,available_formats,metadata_paths,has_pmtiles,has_geojson,has_csv,"
    "source,license,citation,notes\n"
)


class FakeBlob:
    def __init__(self, name: str, *, exists: bool = False, generation: int = 1) -> None:
        self.name = name
        self.exists = exists
        self.generation = generation
        self.size = 0
        self.metadata = None
        self.content_type = None
        self.text = ""
        self.data = b""
        self.uploads = []

    def reload(self) -> None:
        if not self.exists:
            raise NotFound("not found")

    def download_as_text(self) -> str:
        self.reload()
        return self.text

    def download_as_bytes(self) -> bytes:
        self.reload()
        return self.data

    def upload_from_filename(self, filename, *, content_type=None, if_generation_match=None):
        self._check_generation(if_generation_match)
        self.exists = True
        self.generation += 1
        self.content_type = content_type
        self.size = Path(filename).stat().st_size
        self.data = Path(filename).read_bytes()
        self.text = self.data.decode("utf-8", errors="replace")
        self.uploads.append(("filename", if_generation_match, content_type))

    def upload_from_string(self, data, *, content_type=None, if_generation_match=None):
        self._check_generation(if_generation_match)
        self.exists = True
        self.generation += 1
        self.content_type = content_type
        self.text = data
        self.data = data.encode()
        self.size = len(self.data)
        self.uploads.append(("string", if_generation_match, content_type))

    def _check_generation(self, if_generation_match):
        if if_generation_match == 0 and self.exists:
            raise PreconditionFailed("exists")
        if if_generation_match not in (None, 0) and if_generation_match != self.generation:
            raise PreconditionFailed("generation mismatch")


class FakeBucket:
    def __init__(self, name: str = "test-bucket") -> None:
        self.name = name
        self.blobs = {}

    def blob(self, name: str) -> FakeBlob:
        if name not in self.blobs:
            self.blobs[name] = FakeBlob(name)
        return self.blobs[name]

    def list_blobs(self, prefix: str = ""):
        return [blob for blob in self.blobs.values() if blob.exists and blob.name.startswith(prefix)]


class FakeClient:
    def __init__(self, bucket: FakeBucket) -> None:
        self._bucket = bucket

    def bucket(self, _name: str) -> FakeBucket:
        return self._bucket


def write_catalog(tmp_path: Path, *, canonical_format: str = "fgb", available_formats: str = "fgb;pmtiles") -> Path:
    path = tmp_path / "catalog.csv"
    path.write_text(
        CATALOG_HEADER
        + (
            "example-asset,Example Asset,100-geographic-reference,110-boundaries,active,"
            "SkyTruth,manual,gs://test-bucket/100-geographic-reference/110-boundaries/"
            f"example-asset/latest/example-asset.{ 'tif' if canonical_format == 'cog' else canonical_format },"
            f"{canonical_format},{available_formats},README.md,true,false,false,"
            "Example source,Example license,Example citation,Example notes\n"
        )
    )
    return path


def write_artifact(tmp_path: Path, name: str, data: bytes = b"dataset bytes") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def write_vector_bundle(
    tmp_path: Path,
    *,
    asset_slug: str = "example-asset",
    release: str = "2026-05-01",
    bucket_name: str = "test-bucket",
    asset_root: str | None = None,
) -> dict[str, Path]:
    paths = {
        "fgb": write_artifact(tmp_path, f"{asset_slug}.fgb", b"fgb bytes"),
        "pmtiles": write_artifact(tmp_path, f"{asset_slug}.pmtiles", b"pmtiles bytes"),
    }
    feature = release_feature_model.FeatureRecord(
        feature_id="1",
        geometry_hash="sha256:" + "b" * 64,
        properties_hash="sha256:" + "a" * 64,
        geometry=None,
        properties={"feature_id": "1", "name": "A"},
        provenance={"source": "fixture"},
    )
    sidecar = tmp_path / f"{asset_slug}.metadata.ndjson.gz"
    release_feature_model.write_metadata_sidecar(
        [release_feature_model.sidecar_record(asset_slug=asset_slug, release=release, feature=feature)],
        sidecar,
    )
    schema_payload = release_feature_model.build_release_schema(
        asset_slug=asset_slug,
        release=release,
        fields=[
            release_feature_model.ReleaseSchemaField("feature_id", "String"),
            release_feature_model.ReleaseSchemaField("name", "String"),
        ],
    )
    schema = tmp_path / f"{asset_slug}.schema.json"
    schema.write_text(json.dumps(schema_payload, sort_keys=True) + "\n")
    paths["metadata"] = sidecar
    paths["schema"] = schema
    root = asset_root or f"100-geographic-reference/110-boundaries/{asset_slug}"
    release_base = f"gs://{bucket_name}/{root}/releases/{release}/{asset_slug}"
    artifacts = [
        {"role": "fgb", "path": f"{release_base}.fgb", "sha256": publish_release.sha256_file(paths["fgb"])},
        {"role": "pmtiles", "path": f"{release_base}.pmtiles", "sha256": publish_release.sha256_file(paths["pmtiles"])},
        {"role": "metadata", "path": f"{release_base}.metadata.ndjson.gz", "sha256": publish_release.sha256_file(sidecar)},
        {"role": "schema", "path": f"{release_base}.schema.json", "sha256": publish_release.sha256_file(schema)},
        {"role": "manifest", "path": f"{release_base}.manifest.json"},
    ]
    manifest = tmp_path / f"{asset_slug}.manifest.json"
    manifest.write_text(
        json.dumps(
            release_feature_model.build_release_manifest(
                asset_slug=asset_slug,
                release=release,
                source_inputs=[],
                artifacts=artifacts,
                schema=schema_payload,
                identity=release_feature_model.build_identity_metadata(strategy="source_field", source_fields=["id"]),
                validation={"valid": True, "feature_count": 1},
            ),
            sort_keys=True,
        )
        + "\n"
    )
    paths["manifest"] = manifest
    return paths


def skip_schema_compatibility(**_kwargs):
    return None


class PublishReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._vector_validator = mock.patch(
            "scripts.publish_release.default_vector_bundle_validator",
            return_value=SimpleNamespace(valid=True, errors=()),
        )
        self._vector_validator.start()

    def tearDown(self) -> None:
        self._vector_validator.stop()

    def test_maintained_language_bundle_is_required_hashed_and_published_with_manifest(self):
        from scripts import feature_metadata_localization as loc

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            catalog = write_catalog(directory, available_formats="fgb;pmtiles")
            with catalog.open() as handle:
                rows = list(csv.DictReader(handle))
            rows[0].update(translation_locales="es;fr", translation_fields="name")
            with catalog.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            publish_dir = directory / "publish"
            publish_dir.mkdir()
            paths = write_vector_bundle(publish_dir)
            client = FakeClient(FakeBucket())
            def prepare():
                return publish_release.build_publish_plan(asset_slug="example-asset", release_date="2026-05-01",
                    publish_dir=publish_dir, catalog_path=catalog, client=client,
                    schema_reader=lambda _path: [], schema_compatibility_checker=skip_schema_compatibility)
            with self.assertRaisesRegex(publish_release.PublishReleaseError, "whole bundle"):
                prepare()
            source = publish_dir / "example-asset.metadata-translations.csv.gz"
            with loc.translation_csv.write_csv(source) as handle:
                handle.write(",".join(loc.REQUIRED_TRANSLATION_COLUMNS) + "\n")
            reports = loc.materialize_locale_sidecars(canonical_sidecar=paths["metadata"], translation_source=source,
                output_dir=publish_dir, locales=["es", "fr"], translatable_fields={"name"})
            loc.update_release_manifest(paths["manifest"], canonical_sidecar=paths["metadata"], translation_source=source, reports=reports)
            plan = prepare()
            self.assertTrue({"metadata-translations", "metadata-es", "metadata-fr"} <= {item.format for item in plan.artifacts})
            result = publish_release.execute_publish_plan(plan, client=client, notify=False, update_schema_snapshot=False)
            self.assertEqual(len(result.release_objects), 8)
            bucket = client.bucket(plan.bucket)
            release_source = bucket.blob(f"{plan.asset_root}/releases/2026-05-01/{source.name}")
            latest_source = bucket.blob(f"{plan.asset_root}/latest/{source.name}")
            for blob in (release_source, latest_source):
                self.assertEqual(blob.data, source.read_bytes())
                self.assertEqual(blob.content_type, "application/gzip")
                self.assertIsNone(getattr(blob, "content_encoding", None))
            manifest = json.loads(client.bucket(plan.bucket).blob(f"{plan.asset_root}/releases/2026-05-01/example-asset.manifest.json").data)
            self.assertEqual(manifest["translations"]["locales"]["fr"]["missing"], 1)
            for artifact in manifest["artifacts"]:
                if artifact["role"].startswith("metadata-"):
                    self.assertIn("generation", artifact)
                    self.assertIn("latest_generation", artifact)

    def test_plan_derives_release_and_latest_paths_from_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path)
            publish_dir = tmp_path / "publish"
            publish_dir.mkdir()
            write_vector_bundle(publish_dir)
            bucket = FakeBucket()
            bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb").exists = True
            bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb").generation = 7

            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=publish_dir,
                catalog_path=catalog,
                client=FakeClient(bucket),
                schema_reader=lambda _path: [{"name": "id", "type": "Integer"}],
                schema_compatibility_checker=skip_schema_compatibility,
            )

        self.assertEqual(plan.asset_root, "100-geographic-reference/110-boundaries/example-asset")
        self.assertEqual(plan.release_path, "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/")
        self.assertEqual([artifact.format for artifact in plan.artifacts], ["fgb", "pmtiles", "metadata", "schema", "manifest"])
        self.assertEqual(
            plan.remote_generations[
                "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb"
            ],
            7,
        )

    def test_manual_publish_plan_reports_identity_ambiguities_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path)
            publish_dir = tmp_path / "publish"
            publish_dir.mkdir()
            write_vector_bundle(publish_dir)
            previous_metadata = tmp_path / "previous.metadata.ndjson.gz"
            previous_feature = release_feature_model.FeatureRecord(
                feature_id="7",
                geometry_hash="sha256:" + "b" * 64,
                properties_hash="sha256:" + "b" * 64,
                geometry=None,
                properties={"name": "previous"},
                provenance={"source": "fixture"},
            )
            release_feature_model.write_metadata_sidecar(
                [
                    release_feature_model.sidecar_record(
                        asset_slug="example-asset",
                        release="2026-04-01",
                        feature=previous_feature,
                        identity_key=("previous",),
                    )
                ],
                previous_metadata,
            )
            report_path = tmp_path / "identity-ambiguities.json"
            bucket = FakeBucket()
            latest_metadata = bucket.blob(
                "100-geographic-reference/110-boundaries/example-asset/latest/example-asset.metadata.ndjson.gz"
            )
            latest_metadata.exists = True
            latest_metadata.data = previous_metadata.read_bytes()
            latest_metadata.size = len(latest_metadata.data)

            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=publish_dir,
                catalog_path=catalog,
                client=FakeClient(bucket),
                schema_reader=lambda _path: [{"name": "id", "type": "Integer"}],
                schema_compatibility_checker=skip_schema_compatibility,
                identity_ambiguity_report_path=report_path,
            )
            written_report = json.loads(report_path.read_text())

            self.assertIsNotNone(plan.identity_ambiguity_report)
            self.assertEqual(plan.identity_ambiguity_report["ambiguity_count"], 1)
            self.assertIn("feature identity ambiguities require reviewer attention", plan.checks[-1])
            self.assertEqual(written_report["ambiguities"][0]["ambiguity_type"], "same_geometry_changed_properties")

    def test_plan_includes_release_metadata_sidecar_schema_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb;pmtiles")
            publish_dir = tmp_path / "publish"
            publish_dir.mkdir()
            write_vector_bundle(publish_dir)

            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=publish_dir,
                catalog_path=catalog,
                client=FakeClient(FakeBucket()),
                schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )

        self.assertEqual(
            [artifact.format for artifact in plan.artifacts],
            ["fgb", "pmtiles", "metadata", "schema", "manifest"],
        )
        sidecar = next(artifact for artifact in plan.artifacts if artifact.format == "metadata")
        self.assertEqual(
            sidecar.release_uri,
            "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.metadata.ndjson.gz",
        )
        self.assertEqual(
            sidecar.latest_uri,
            "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/latest/example-asset.metadata.ndjson.gz",
        )

    def test_companion_formats_must_be_explicitly_allowed_to_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path)
            artifact = write_artifact(tmp_path, "example-asset.fgb")

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "complete feature metadata bundle"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides={"fgb": artifact},
                    catalog_path=catalog,
                    client=FakeClient(FakeBucket()),
                    schema_reader=lambda _path: [],
                    schema_compatibility_checker=skip_schema_compatibility,
                )

    def test_vector_lookup_tile_validation_failure_blocks_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path)
            artifacts = write_vector_bundle(tmp_path)

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "lookup-tile validation failed"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides=artifacts,
                    catalog_path=catalog,
                    client=FakeClient(FakeBucket()),
                    schema_reader=lambda _path: [],
                    schema_compatibility_checker=skip_schema_compatibility,
                    vector_bundle_validator=lambda _fgb, _pmtiles: SimpleNamespace(
                        valid=False,
                        errors=("PMTiles decoded feature properties must be exactly: feature_id",),
                    ),
                )

    def test_artifact_override_format_must_be_canonical_id(self):
        with self.assertRaisesRegex(publish_release.PublishReleaseError, "unsupported artifact format"):
            publish_release.parse_artifact_overrides([".fgb=/tmp/example-asset.fgb"])
        with self.assertRaisesRegex(publish_release.PublishReleaseError, "unsupported artifact format"):
            publish_release.parse_artifact_overrides(["sidecar=/tmp/example-asset.metadata.ndjson.gz"])

    def test_supporting_release_formats_are_not_canonical_data_formats(self):
        self.assertEqual(
            publish_release.SINGLE_OBJECT_FORMATS,
            {"fgb", "pmtiles", "geojson", "ndgeojson", "csv", "cog"},
        )
        self.assertTrue(publish_release.SUPPORTING_RELEASE_FORMATS.isdisjoint(publish_release.SINGLE_OBJECT_FORMATS))
        self.assertLessEqual(publish_release.SUPPORTING_RELEASE_FORMATS, publish_release.PUBLISH_ARTIFACT_FORMATS)

    def test_catalog_available_formats_must_include_canonical_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="pmtiles")
            artifacts = write_vector_bundle(tmp_path)

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "available_formats"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides=artifacts,
                    catalog_path=catalog,
                    client=FakeClient(FakeBucket()),
                    schema_reader=lambda _path: [],
                    schema_compatibility_checker=skip_schema_compatibility,
                )

    def test_partial_release_blocks_publish_before_latest_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            bucket = FakeBucket()
            bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb").exists = True

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "release object already exists"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides=artifacts,
                    catalog_path=catalog,
                    client=FakeClient(bucket),
                    schema_reader=lambda _path: [],
                    schema_compatibility_checker=skip_schema_compatibility,
                )

    def test_execute_uploads_release_then_latest_with_generation_and_writes_run_record(self):
        def pass_schema_compatibility(**_kwargs):
            return {"blocked_diffs": [], "warning_diffs": []}

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            bucket = FakeBucket()
            latest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb")
            latest.exists = True
            latest.generation = 12
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=None,
                artifact_overrides=artifacts,
                catalog_path=catalog,
                client=FakeClient(bucket),
                schema_reader=lambda _path: [],
                schema_compatibility_checker=pass_schema_compatibility,
            )
            schema_updates = []
            notifications = []

            with mock.patch.object(publish_release.dt, "datetime", wraps=dt.datetime) as clock:
                clock.now.return_value = dt.datetime(2026, 5, 8, 0, 30, tzinfo=dt.UTC)
                result = publish_release.execute_publish_plan(
                    plan,
                    client=FakeClient(bucket),
                    source_version="source-v1",
                    row_count=3,
                    notes="published in test",
                    schema_reader=lambda _path: [],
                    schema_compatibility_checker=pass_schema_compatibility,
                    schema_updater=lambda slug, path: schema_updates.append((slug, path.name)),
                    notifier=lambda publish_plan, count: notifications.append((publish_plan.asset_slug, count)),
                )
                clock.now.assert_called_with(dt.UTC)

        release = bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb")
        release_manifest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.manifest.json")
        run_record = bucket.blob("100-geographic-reference/110-boundaries/example-asset/runs/2026-05-01.json")
        self.assertEqual(release.uploads[0][1], 0)
        self.assertEqual(release_manifest.uploads[0][0], "string")
        self.assertEqual(latest.uploads[0][1], 12)
        self.assertEqual(run_record.uploads[0][1], 0)
        payload = json.loads(run_record.text)
        self.assertEqual(payload["run_date"], "2026-05-08")
        self.assertEqual(payload["release_date"], "2026-05-01")
        self.assertEqual(payload["published_at"], "2026-05-08T00:30:00+00:00")
        self.assertEqual(payload["source_version"], "source-v1")
        self.assertEqual(payload["row_count"], 3)
        release_index_blob = bucket.blob("_catalog/releases/example-asset.json")
        self.assertTrue(release_index_blob.exists)
        release_index_payload = json.loads(release_index_blob.text)
        self.assertEqual(release_index_payload["latest_release"]["date"], "2026-05-01")
        self.assertEqual(release_index_payload["latest_run"]["date"], "2026-05-08")
        self.assertEqual(result.run_record["release_index"]["path"], "gs://test-bucket/_catalog/releases/example-asset.json")
        self.assertEqual(schema_updates, [("example-asset", "example-asset.fgb")])
        self.assertEqual(notifications, [("example-asset", 3)])
        self.assertEqual(result.warnings, ())
        stored_hashes = {entry["path"]: entry["sha256"] for entry in payload["release_paths"]}
        for artifact in payload["artifacts"]:
            self.assertEqual(artifact["sha256"], stored_hashes[artifact["release_uri"]])
        self.assertEqual(
            stored_hashes[f"{plan.release_path}example-asset.manifest.json"],
            hashlib.sha256(release_manifest.text.encode()).hexdigest(),
        )
        manifest_payload = json.loads(release_manifest.text)
        manifest_entry = next(item for item in manifest_payload["artifacts"] if item["role"] == "manifest")
        self.assertNotIn("generation", manifest_entry)

    def test_execute_rejects_changed_inputs_before_any_upload(self):
        for changed in ("fgb", "pmtiles", "metadata", "schema", "manifest", "readme", "catalog"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                catalog = write_catalog(root)
                artifacts = write_vector_bundle(root)
                readme = write_artifact(root, "README.md", b"reviewed readme")
                remote_catalog = write_artifact(root, "remote-catalog.csv", b"reviewed catalog")
                bucket = FakeBucket()
                plan = publish_release.build_publish_plan(
                    asset_slug="example-asset", release_date="2026-05-01",
                    publish_dir=None, artifact_overrides=artifacts, catalog_path=catalog,
                    readme_path=readme, remote_catalog_path=remote_catalog,
                    client=FakeClient(bucket), schema_reader=lambda _path: [],
                    schema_compatibility_checker=skip_schema_compatibility,
                )
                path = {**artifacts, "readme": readme, "catalog": remote_catalog}[changed]
                # Same size isolates the digest check from the size check.
                original = path.read_bytes()
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                with self.assertRaises(publish_release.PublishReleaseError):
                    publish_release.execute_publish_plan(
                        plan, client=FakeClient(bucket), notify=False, update_schema_snapshot=False,
                    )
                self.assertFalse(any(blob.uploads for blob in bucket.blobs.values()))

    def test_execute_uses_frozen_inputs_when_originals_change_during_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = write_catalog(root)
            artifacts = write_vector_bundle(root)
            readme = write_artifact(root, "README.md", b"reviewed readme")
            bucket = FakeBucket()
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset", release_date="2026-05-01",
                publish_dir=None, artifact_overrides=artifacts, catalog_path=catalog,
                readme_path=readme, client=FakeClient(bucket), schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )
            original_bytes = {name: path.read_bytes() for name, path in artifacts.items()}
            upload = FakeBlob.upload_from_filename
            upload_paths = []

            def change_originals_then_upload(blob, filename, **kwargs):
                upload_paths.append(Path(filename))
                for path in (*artifacts.values(), readme):
                    path.write_bytes(b"changed after capture")
                upload(blob, filename, **kwargs)

            with mock.patch.object(FakeBlob, "upload_from_filename", change_originals_then_upload):
                result = publish_release.execute_publish_plan(
                    plan, client=FakeClient(bucket), notify=False, update_schema_snapshot=False,
                )
            for artifact in plan.artifacts:
                if artifact.format == "manifest":
                    continue
                for destination in (artifact.release_uri, artifact.latest_uri):
                    blob = bucket.blob(publish_release.object_name_from_uri(destination))
                    self.assertEqual(blob.data, original_bytes[artifact.format])
            self.assertEqual(bucket.blob(publish_release.object_name_from_uri(plan.metadata_uploads[0].uri)).data, b"reviewed readme")
            self.assertEqual(result.warnings, ())
            self.assertTrue(all(path not in artifacts.values() and path != readme for path in upload_paths))
            self.assertTrue(all(not path.exists() for path in upload_paths))
            run = json.loads(bucket.blob(publish_release.object_name_from_uri(plan.run_record_uri)).text)
            self.assertEqual([item["local_path"] for item in run["artifacts"]], [item.local_path for item in plan.artifacts])

    def test_capture_detects_in_copy_change_and_cleans_private_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = write_catalog(root, canonical_format="csv", available_formats="csv")
            source = write_artifact(root, "example-asset.csv", b"id\n1\n")
            bucket = FakeBucket()
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset", release_date="2026-05-01", publish_dir=None,
                artifact_overrides={"csv": source}, catalog_path=catalog,
                client=FakeClient(bucket), schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )
            copy = publish_release.shutil.copyfile

            def change_during_copy(original, destination):
                original.write_bytes(b"id\n2\n")
                return copy(original, destination)

            with (
                mock.patch.dict("os.environ", {"SHARED_DATASETS_WORKDIR": str(root / "work")}),
                mock.patch.object(publish_release.shutil, "copyfile", side_effect=change_during_copy),
                self.assertRaisesRegex(publish_release.PublishReleaseError, "changed since publish plan"),
            ):
                publish_release.execute_publish_plan(plan, client=FakeClient(bucket), notify=False)
            self.assertFalse(any(blob.uploads for blob in bucket.blobs.values()))
            self.assertEqual(list((root / "work" / "_scratch").iterdir()), [])

    def test_native_and_schema_validation_use_same_snapshots_as_uploads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = write_catalog(root)
            artifacts = write_vector_bundle(root)
            bucket = FakeBucket()
            def checker(**_kwargs):
                return {"blocked_diffs": [], "warning_diffs": []}
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset", release_date="2026-05-01", publish_dir=None,
                artifact_overrides=artifacts, catalog_path=catalog, client=FakeClient(bucket),
                schema_reader=lambda _path: [], schema_compatibility_checker=checker,
            )
            checked = []

            def check_native(fgb, pmtiles):
                checked.extend((fgb, pmtiles))
                self.assertNotEqual(fgb, artifacts["fgb"])
                self.assertNotEqual(pmtiles, artifacts["pmtiles"])
                for path in artifacts.values():
                    path.write_bytes(b"changed originals")
                return SimpleNamespace(valid=True)

            with mock.patch.object(publish_release, "default_vector_bundle_validator", side_effect=check_native):
                publish_release.execute_publish_plan(
                    plan, client=FakeClient(bucket),
                    schema_reader=lambda path: self.assertEqual(path, checked[0]) or [],
                    schema_compatibility_checker=checker,
                    schema_updater=lambda _slug, path: self.assertEqual(path, checked[0]),
                    notifier=lambda snapshot_plan, _count: self.assertEqual(Path(snapshot_plan.artifacts[0].local_path), checked[0]),
                )
            self.assertTrue(all(not path.exists() for path in checked))
            self.assertEqual(bucket.blob(publish_release.object_name_from_uri(plan.artifacts[0].release_uri)).data, b"fgb bytes")

    def test_execute_native_failure_precedes_uploads_and_cleans_snapshots(self):
        for canonical in ("fgb", "cog"):
            with self.subTest(canonical=canonical), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                catalog = write_catalog(root, canonical_format=canonical, available_formats=canonical)
                artifacts = write_vector_bundle(root) if canonical == "fgb" else {
                    "cog": write_artifact(root, "example-asset.tif"),
                }
                bucket = FakeBucket()
                plan = publish_release.build_publish_plan(
                    asset_slug="example-asset", release_date="2026-05-01", publish_dir=None,
                    artifact_overrides=artifacts, catalog_path=catalog, client=FakeClient(bucket),
                    schema_reader=lambda _path: [], schema_compatibility_checker=skip_schema_compatibility,
                    cog_validator=lambda _path: SimpleNamespace(valid=True),
                )
                with (
                    mock.patch.dict("os.environ", {"SHARED_DATASETS_WORKDIR": str(root / "work")}),
                    mock.patch.object(publish_release, "default_vector_bundle_validator", return_value=SimpleNamespace(valid=False, errors=("native failure",))),
                    mock.patch.object(publish_release, "validate_cog", return_value=SimpleNamespace(valid=False, errors=("native failure",))),
                    self.assertRaisesRegex(publish_release.PublishReleaseError, "native failure"),
                ):
                    publish_release.execute_publish_plan(plan, client=FakeClient(bucket), notify=False)
                self.assertFalse(any(blob.uploads for blob in bucket.blobs.values()))
                self.assertEqual(list((root / "work" / "_scratch").iterdir()), [])

    def test_upload_failure_cleans_snapshots_without_replanning_remote_generations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = write_catalog(root, canonical_format="csv", available_formats="csv")
            source = write_artifact(root, "example-asset.csv", b"id\n1\n")
            bucket = FakeBucket()
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset", release_date="2026-05-01", publish_dir=None,
                artifact_overrides={"csv": source}, catalog_path=catalog, client=FakeClient(bucket),
                schema_reader=lambda _path: [], schema_compatibility_checker=skip_schema_compatibility,
            )
            latest = bucket.blob(publish_release.object_name_from_uri(plan.artifacts[0].latest_uri))
            latest.exists = True
            latest.generation = 9
            with (
                mock.patch.dict("os.environ", {"SHARED_DATASETS_WORKDIR": str(root / "work")}),
                self.assertRaisesRegex(publish_release.PublishReleaseError, "generation changed"),
            ):
                publish_release.execute_publish_plan(plan, client=FakeClient(bucket), notify=False)
            self.assertEqual(latest.uploads, [])
            self.assertEqual(list((root / "work" / "_scratch").iterdir()), [])

    def test_default_notifier_marks_existing_canonical_object_as_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            bucket = FakeBucket()
            latest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb")
            latest.exists = True
            latest.generation = 12
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=None,
                artifact_overrides=artifacts,
                catalog_path=catalog,
                client=FakeClient(bucket),
                schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )

            with mock.patch("scripts.dataset_alerts.upload_summary") as upload_summary:
                publish_release.default_notifier(plan, 3)

        self.assertIs(upload_summary.call_args.kwargs["new_dataset"], False)

    def test_default_notifier_marks_missing_canonical_object_as_new_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=None,
                artifact_overrides=artifacts,
                catalog_path=catalog,
                client=FakeClient(FakeBucket()),
                schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )

            with mock.patch("scripts.dataset_alerts.upload_summary") as upload_summary:
                publish_release.default_notifier(plan, 3)

        self.assertIs(upload_summary.call_args.kwargs["new_dataset"], True)

    def test_metadata_generation_mismatch_blocks_success_run_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            readme = write_artifact(tmp_path, "README.md", b"# Updated docs\n")
            bucket = FakeBucket()
            latest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb")
            latest.exists = True
            latest.generation = 12
            remote_readme = bucket.blob("100-geographic-reference/110-boundaries/example-asset/README.md")
            remote_readme.exists = True
            remote_readme.generation = 5
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=None,
                artifact_overrides=artifacts,
                catalog_path=catalog,
                client=FakeClient(bucket),
                readme_path=readme,
                schema_reader=lambda _path: [],
                schema_compatibility_checker=skip_schema_compatibility,
            )
            remote_readme.generation = 6

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "metadata object generation changed"):
                publish_release.execute_publish_plan(
                    plan,
                    client=FakeClient(bucket),
                    schema_updater=lambda _slug, _path: None,
                    notifier=lambda _plan, _count: None,
                )

        release = bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb")
        run_record = bucket.blob("100-geographic-reference/110-boundaries/example-asset/runs/2026-05-01.json")
        self.assertEqual(release.uploads[0][1], 0)
        self.assertFalse(run_record.exists)
        self.assertEqual(run_record.uploads, [])

    def test_schema_compatibility_blocks_plan_before_uploads(self):
        def fail_schema_compatibility(**_kwargs):
            raise RuntimeError("blocked incompatible schema change")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            bucket = FakeBucket()

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "schema compatibility check failed"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides=artifacts,
                    catalog_path=catalog,
                    client=FakeClient(bucket),
                    schema_reader=lambda _path: [{"name": "id", "type": "Integer"}],
                    schema_compatibility_checker=fail_schema_compatibility,
                )

        release = bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb")
        latest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb")
        self.assertEqual(release.uploads, [])
        self.assertEqual(latest.uploads, [])

    def test_schema_compatibility_recheck_blocks_execute_before_uploads(self):
        def pass_schema_compatibility(**_kwargs):
            return {"blocked_diffs": [], "warning_diffs": []}

        def fail_schema_compatibility(**_kwargs):
            raise RuntimeError("snapshot changed before publish")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            artifacts = write_vector_bundle(tmp_path)
            bucket = FakeBucket()
            plan = publish_release.build_publish_plan(
                asset_slug="example-asset",
                release_date="2026-05-01",
                publish_dir=None,
                artifact_overrides=artifacts,
                catalog_path=catalog,
                client=FakeClient(bucket),
                schema_reader=lambda _path: [{"name": "id", "type": "Integer"}],
                schema_compatibility_checker=pass_schema_compatibility,
            )

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "schema compatibility check failed"):
                publish_release.execute_publish_plan(
                    plan,
                    client=FakeClient(bucket),
                    schema_reader=lambda _path: [{"name": "id", "type": "Integer"}],
                    schema_compatibility_checker=fail_schema_compatibility,
                    schema_updater=lambda _slug, _path: None,
                    notifier=lambda _plan, _count: None,
                )

        release = bucket.blob("100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb")
        latest = bucket.blob("100-geographic-reference/110-boundaries/example-asset/latest/example-asset.fgb")
        self.assertEqual(release.uploads, [])
        self.assertEqual(latest.uploads, [])

    def test_cog_validation_failure_blocks_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, canonical_format="cog", available_formats="cog")
            artifact = write_artifact(tmp_path, "example-asset.tif")

            with self.assertRaisesRegex(publish_release.PublishReleaseError, "COG validation failed"):
                publish_release.build_publish_plan(
                    asset_slug="example-asset",
                    release_date="2026-05-01",
                    publish_dir=None,
                    artifact_overrides={"cog": artifact},
                    catalog_path=catalog,
                    client=FakeClient(FakeBucket()),
                    cog_validator=lambda _path: SimpleNamespace(valid=False, errors=("not a COG",)),
                )

    def test_cli_dry_run_prints_json_plan_for_explicit_artifact(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            artifacts = write_vector_bundle(
                Path(tmp),
                asset_slug="gfw-fixed-infrastructure",
                bucket_name="skytruth-shared-datasets-1",
                asset_root="300-infrastructure-industrial/330-offshore-platforms/gfw-fixed-infrastructure",
            )
            bucket = FakeBucket("skytruth-shared-datasets-1")
            with (
                mock.patch("scripts.gcs_asset.get_client", return_value=FakeClient(bucket)),
                mock.patch("scripts.publish_release.default_schema_reader", return_value=[]),
                mock.patch("scripts.publish_release.default_schema_compatibility_checker", return_value=None),
            ):
                result = runner.invoke(
                    app,
                    [
                        "publish-release",
                        "--asset-slug",
                        "gfw-fixed-infrastructure",
                        "--release-date",
                        "2026-05-01",
                        "--artifact",
                        f"fgb={artifacts['fgb']}",
                        "--artifact",
                        f"pmtiles={artifacts['pmtiles']}",
                        "--artifact",
                        f"metadata={artifacts['metadata']}",
                        "--artifact",
                        f"schema={artifacts['schema']}",
                        "--artifact",
                        f"manifest={artifacts['manifest']}",
                        "--dry-run",
                    ],
                )

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["asset_slug"], "gfw-fixed-infrastructure")
        self.assertEqual(payload["stale_formats"], [])

    def test_cli_release_index_rebuild_dry_run_reads_remote_runs_and_releases(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            bucket = FakeBucket()
            release = bucket.blob(
                "100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb"
            )
            release.exists = True
            release.generation = 8
            release.size = 13
            run_record = bucket.blob(
                "100-geographic-reference/110-boundaries/example-asset/runs/2026-05-01.json"
            )
            run_record.exists = True
            run_record.text = json.dumps(
                {
                    "schema_version": 1,
                    "asset_slug": "example-asset",
                    "release_date": "2026-05-01",
                    "status": "success",
                    "release_path": "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/",
                    "release_paths": [
                        "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb"
                    ],
                    "row_count": 13,
                }
            )
            with mock.patch("scripts.gcs_asset.get_client", return_value=FakeClient(bucket)):
                result = runner.invoke(
                    app,
                    [
                        "release-index",
                        "rebuild",
                        "--asset-slug",
                        "example-asset",
                        "--catalog",
                        str(catalog),
                        "--dry-run",
                    ],
                )

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["payload"]["latest_release"]["date"], "2026-05-01")
        self.assertEqual(payload["payload"]["latest_release"]["files"][0]["generation"], 8)
        self.assertFalse(bucket.blob("_catalog/releases/example-asset.json").exists)

    def test_cli_release_index_rebuild_dry_run_reads_releases_without_runs(self):
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            catalog = write_catalog(tmp_path, available_formats="fgb")
            bucket = FakeBucket()
            release = bucket.blob(
                "100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb"
            )
            release.exists = True
            release.generation = 8
            release.size = 13
            with mock.patch("scripts.gcs_asset.get_client", return_value=FakeClient(bucket)):
                result = runner.invoke(
                    app,
                    [
                        "release-index",
                        "rebuild",
                        "--asset-slug",
                        "example-asset",
                        "--catalog",
                        str(catalog),
                        "--dry-run",
                    ],
                )

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["payload"]["latest_release"]["date"], "2026-05-01")
        self.assertEqual(
            payload["payload"]["latest_release"]["files"][0]["path"],
            "gs://test-bucket/100-geographic-reference/110-boundaries/example-asset/releases/2026-05-01/example-asset.fgb",
        )
        self.assertEqual(payload["payload"]["latest_run"]["status"], "success")
        self.assertFalse(bucket.blob("_catalog/releases/example-asset.json").exists)

    def test_invalid_release_date_is_rejected(self):
        with self.assertRaisesRegex(publish_release.PublishReleaseError, "YYYY-MM-DD"):
            publish_release.parse_release_date("2026-5-1")


if __name__ == "__main__":
    unittest.main()

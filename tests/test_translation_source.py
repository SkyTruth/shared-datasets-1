import gzip

from ingestion.common import publication, publication_bundle, release_index, runtime, source_fingerprint
from ingestion.common import translation_source as source
from scripts import catalog_docs, gcs_asset


def test_translation_source_gzip_contract(tmp_path):
    data = "feature_id,value\n1,café\n"
    plain = tmp_path / ("asset" + source.LEGACY_SUFFIX)
    plain.write_text(data, encoding="utf-8")
    outputs = [tmp_path / (slug + source.SUFFIX) for slug in ("asset", "other")]
    for path in outputs:
        with source.write_csv(path) as handle:
            handle.write(data)
    payload = outputs[0].read_bytes()
    assert payload == outputs[1].read_bytes()
    assert payload[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
    assert gzip.decompress(payload) == plain.read_bytes()
    assert source_fingerprint.csv_digest(plain) == source_fingerprint.csv_digest(outputs[0])
    assert release_index.infer_format(outputs[0].name) == "csv_gzip"
    assert catalog_docs.infer_format(outputs[0].name) == "csv_gzip"
    assert runtime.content_type_for(outputs[0]) == "application/gzip"
    assert gcs_asset.content_type_for(outputs[0], None) == "application/gzip"
    assert publication.INPUT_NAME.fullmatch("4.csv.gz")


def test_translation_run_replaces_legacy_paths():
    release = "gs://bucket/category/subcategory/asset/releases/2026-12-01/asset"
    latest = "gs://bucket/category/subcategory/asset/latest/asset"
    parameters = {
        "kind": "translation-run-v1",
        "payload": {
            "release_paths": [{"path": release + source.LEGACY_SUFFIX}, {"path": release + ".fgb"}],
            "latest_paths": [{"path": latest + source.LEGACY_SUFFIX}, {"path": latest + ".fgb"}],
            "sha256": {},
        },
        "artifact_operations": ["release-translation-source", "latest-translation-source"],
        "hash_roles": {"csv": "release-translation-source"},
    }
    results = {
        "release-translation-source": publication.ObjectVersion(release + source.SUFFIX, 1, "a" * 64, 42),
        "latest-translation-source": publication.ObjectVersion(latest + source.SUFFIX, 2, "a" * 64, 42),
        "release-manifest": publication.ObjectVersion(release + ".manifest.json", 3, "b" * 64, 120),
    }
    run = publication.strict_json(publication_bundle.derive(parameters, results))
    for directory, prefix in (("release", release), ("latest", latest)):
        assert {entry["path"] for entry in run[directory + "_paths"]} == {prefix + ".fgb", prefix + source.SUFFIX}
    assert release_index.blob_file_entry(run["release_paths"][-1], sha256_by_format=run["sha256"])["sha256"] == "a" * 64

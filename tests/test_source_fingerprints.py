"""Exercise serialized inputs and the success-only comparison boundary."""

import gzip
import json
from unittest.mock import Mock

import pytest

from ingestion.common import source_fingerprint as fp
from ingestion.eamlis_monthly import run as eamlis
from ingestion.wdpa_monthly.source_fingerprint import retained_fingerprint


def test_multiset_contract_in_memory_and_disk(tmp_path):
    for values in ([], [None], [{"b": 1, "a": 2}, {"x": 3}], [1, 1, 2]):
        expected = fp.unordered_digest(values)
        assert expected == fp.unordered_digest(reversed(values))
        assert expected == fp.unordered_digest(values, workdir=tmp_path)
    assert fp.unordered_digest([1, 1]) != fp.unordered_digest([1])
    with pytest.raises(ValueError):
        fp.digest(float("nan"))


def test_canonical_value_types_are_part_of_fingerprint_equality():
    integer = fp.Fingerprint("example-v1", {"value": 1})
    floating = fp.Fingerprint("example-v1", {"value": 1.0})
    assert integer.sha256 != floating.sha256
    assert not integer.matches({"status": "success", **floating.record_fields()})


def test_latest_success_ignores_intervening_skip():
    publisher = Mock()
    publisher.bucket.name = "bucket"
    publisher.load_json.side_effect = [
        {
            "latest_release": {
                "run_record_path": "gs://bucket/asset/runs/2026-10-01.json"
            },
            "latest_run": {
                "run_record_path": "gs://bucket/asset/runs/2026-10-02.json",
                "status": "skipped",
            },
        },
        {"status": "success", "release_date": "2026-10-01"},
    ]
    assert (
        fp.latest_success_record(
            publisher, Mock(slug="asset", runs_prefix="asset/runs/")
        )["release_date"]
        == "2026-10-01"
    )
    assert publisher.load_json.call_args.args == ("asset/runs/2026-10-01.json",)


def test_csv_record_and_column_order_are_not_content(tmp_path):
    path = tmp_path / "translations.csv"
    path.write_text("id,value\n1,Alpha\n2,Beta\n")
    original = fp.csv_digest(path)
    path.write_text("value,id\r\nBeta,2\r\nAlpha,1\r\n")
    assert fp.csv_digest(path) == original
    path.write_text("id,id\n1,2\n")
    with pytest.raises(ValueError):
        fp.csv_digest(path)


def retained_paths(tmp_path):
    from ingestion.wdpa_monthly.translations import LOCALES

    paths = {
        role: tmp_path / role
        for role in (
            "metadata",
            "schema",
            "metadata_translations",
            *(f"metadata_{locale}" for locale in LOCALES),
        )
    }
    records = [
        {
            "feature_id": str(i),
            "identity_key": [str(i)],
            "release": "2026-10-01",
            "geometry_hash": "sha256:" + str(i) * 64,
            "properties_hash": "sha256:" + "a" * 64,
            "provenance": {"retrieved": "today"},
            "properties": {"SITE_PID": str(i), "NAME": f"Park {i}"},
        }
        for i in (1, 2)
    ]
    for role, path in paths.items():
        if role == "schema":
            path.write_text(
                json.dumps({"fields": [{"name": "SITE_PID", "type": "String"}]})
            )
        elif role == "metadata_translations":
            path.write_text(
                "feature_id,field,locale,source_value_hash,value,review_state,notes\n1,NAME,es,hash,Parque,,\n2,NAME,es,hash,Parque dos,,\n"
            )
        else:
            path.write_bytes(
                gzip.compress(
                    "".join(json.dumps(row) + "\n" for row in records).encode()
                )
            )
    return paths


def wdpa_fingerprint(paths, tmp_path):
    return retained_fingerprint(
        paths,
        {"identity_contract": "generated-2026-v1", "identity_decisions": {}},
        [{"name": "SITE_PID", "type": "String"}],
        tmp_path,
    )


def test_wdpa_retained_content_excludes_packaging_order_release_and_retrieval(tmp_path):
    paths = retained_paths(tmp_path)
    original = wdpa_fingerprint(paths, tmp_path)
    for role, path in paths.items():
        if role in {"schema", "metadata_translations"}:
            continue
        records = [
            json.loads(line) for line in gzip.decompress(path.read_bytes()).splitlines()
        ]
        for record in records:
            record["release"] = "2026-11-01"
            record["provenance"] = {"retrieved": "tomorrow"}
            record["feature_id"] = str(int(record["feature_id"]) + 100)
        path.write_bytes(
            gzip.compress(
                "".join(
                    json.dumps(row, sort_keys=True) + "\n" for row in reversed(records)
                ).encode(),
                mtime=123,
            )
        )
    paths["metadata_translations"].write_text(
        "notes,review_state,value,source_value_hash,locale,field,feature_id\n,,Parque dos,hash,es,NAME,102\n,,Parque,hash,es,NAME,101\n"
    )
    assert original == wdpa_fingerprint(paths, tmp_path)
    assert original == retained_fingerprint(
        paths,
        {
            "identity_contract": "generated-2026-v1",
            "identity_decisions": {"ambiguities_detected": 99},
        },
        [{"name": "SITE_PID", "type": "String"}],
        tmp_path,
    )


def test_eamlis_partial_release_cannot_be_converted_to_a_skip(monkeypatch):
    from tests.test_eamlis_monthly import FakeBucket, TOOLS
    publisher = Mock(spec=eamlis.GcsPublisher)
    publisher.bucket = FakeBucket()
    publisher.load_json.return_value = None
    publisher.assert_no_partial_release.side_effect = RuntimeError("partial release")
    monkeypatch.setattr(eamlis, "GcsPublisher", Mock(return_value=publisher))
    monkeypatch.setattr(eamlis.storage, "Client", Mock())
    monkeypatch.setattr(eamlis, "toolchain", Mock(return_value=TOOLS))
    source = Mock(
        side_effect=AssertionError("incomplete publication must fail before polling")
    )
    monkeypatch.setattr(eamlis, "fetch_source_state", source)
    with pytest.raises(RuntimeError, match="partial release"):
        eamlis.run()
    source.assert_not_called()

"""Versioned geometry hashes survive numeric serialization without moving IDs."""
import hashlib
import json
from types import SimpleNamespace

import pytest

from ingestion.eamlis_monthly import identity as ids, identity_state
from ingestion.common import release_feature_model as model
from tests.test_eamlis_identity import feature, problem


V2 = "sha256:canonical-geometry:v2"


def test_v1_bytes_stay_frozen_and_v2_preserves_actual_coordinate_edits():
    integer = {"type": "Point", "coordinates": [-81.038888888889, 38]}
    decimal = {"type": "Point", "coordinates": [-81.038888888889, 38.0]}
    assert model.geometry_hash(integer) == "sha256:3937d1d63e58dd99d82949b6a8bd87e58ae44b96ca9cbc5abb86ca67a83c9a11"
    assert model.geometry_hash(decimal) == "sha256:125778c755113233a911c22991ab7222a8269e060077bddbf9c5a549dc163818"
    expected = "sha256:" + hashlib.sha256(model.canonical_json(integer).encode()).hexdigest()
    assert model.geometry_hash(decimal, algorithm=V2) == expected
    moved = {**integer, "coordinates": [-81.038888888889, 38.00000000000001]}
    assert model.geometry_hash(moved, algorithm=V2) != expected
    with pytest.raises(model.ReleaseFeatureModelError, match="geometry hash algorithm"):
        model.geometry_hash(integer, algorithm="sha256:unknown")


def test_keyed_fingerprint_forces_hash_upgrade_then_ignores_number_spelling(tmp_path):
    from ingestion.common.source_fingerprint import Fingerprint
    from ingestion.eamlis_monthly import run as eamlis
    from tests.test_eamlis_monthly import sample_source_state
    path = tmp_path / "source.geojson"
    csv = tmp_path / "translations.csv"
    csv.write_text("feature_id,field,locale,source_value_hash,value,review_state,notes\n")

    def fingerprint(coordinates, objectid=1):
        path.write_text(json.dumps({"type": "FeatureCollection", "features": [feature(problem(OBJECTID=objectid), coordinates)]}))
        return eamlis.fingerprint_source(sample_source_state(feature_count=1), eamlis.SourceExtract(path, 1, 0),
            csv, identity_contract=ids.CONTRACT)

    original = fingerprint((-81.038888888889, 38))
    assert original.fingerprint["definition"] == "eamlis-keyed-content-v2"
    assert original.fingerprint["inputs"]["geometry_hash_algorithm"] == V2
    old_inputs = dict(original.fingerprint["inputs"])
    old_inputs.pop("geometry_hash_algorithm")
    assert original.fingerprint_hash != Fingerprint("eamlis-keyed-content-v1", old_inputs).sha256
    assert original.fingerprint_hash == fingerprint((-81.038888888889, 38.0), 999).fingerprint_hash
    assert original.fingerprint_hash != fingerprint((-81.038888888889, 38.00000000000001)).fingerprint_hash


@pytest.mark.parametrize("destinations,rebuild,phase,allowed", [
    (["README.md"], False, "active", True),
    (["README.md"], False, "prepared", False),
    (["README.md"], True, "active", False),
    (["README.md", "latest/example.fgb"], False, "active", False),
    (["latest/README.md"], False, "active", False),
    (["publications/identity-ledgers/new.json"], False, "active", False),
    ([], False, "active", False),
])
def test_reviewed_readme_update_cannot_replace_features_or_identity(destinations, rebuild, phase, allowed):
    guard = SimpleNamespace(state={"identity": {"phase": phase}}, before={"release": {"date": "2026-10-29"}})
    root = f"gs://{identity_state.BUCKET}/{identity_state.ROOT}/"
    plan = {"promotions": [{"destination_uri": root + path} for path in destinations]}
    if rebuild:
        plan["release_index_asset_slugs"] = [identity_state.SLUG]
    if allowed:
        identity_state.require_metadata_only(guard, plan)
    else:
        with pytest.raises(ids.IdentityError):
            identity_state.require_metadata_only(guard, plan)

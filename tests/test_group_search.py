import gzip
import json

import pytest

from ingestion.common import group_search, release_feature_model as model
from test_publish_release import write_vector_bundle


def test_site_membership_is_unambiguous_and_independent_of_row_order(tmp_path):
    paths = write_vector_bundle(tmp_path, asset_slug="wdpa-marine")
    manifest = json.loads(paths["manifest"].read_bytes())
    source = next(a for a in manifest["artifacts"] if a["role"] == "metadata")
    sample = next(model.read_metadata_sidecar(paths["metadata"]))
    members = [
        dict(
            sample,
            feature_id=fid,
            identity_key=[pid],
            properties={"SITE_ID": "002", "SITE_PID": pid, "NAME": name, "NAME_ENG": "West"},
        )
        for fid, pid, name in (("254", "002_1", "\ufeff A \ufeff"), ("255", "002_2", "B"))
    ]
    manifest["schema"] = model.build_release_schema(
        asset_slug=manifest["asset_slug"],
        release=manifest["release"],
        fields=[model.ReleaseSchemaField(name, "String") for name in members[0]["properties"]],
    )
    manifest["validation"]["feature_count"] = len(members)

    def build():
        data = gzip.compress("\n".join(map(json.dumps, members)).encode(), mtime=0)
        source["sha256"] = model.sha256_hex(data)
        return group_search.build_search(data, manifest)

    payload = build()
    assert group_search.encode_search(payload) == group_search.encode_search(build())
    members.reverse()
    assert (
        build()["groups"]
        == payload["groups"]
        == [
            {
                "group_id": "002",
                "label": "Site 002",
                "feature_ids": ["254", "255"],
                "aliases": ["A", "B", "West"],
                "member_ids": ["002_1", "002_2"],
            }
        ]
    )
    members[0]["properties"]["SITE_ID"] = " "
    with pytest.raises(ValueError, match="SITE_ID"):
        build()
    members[0]["properties"].update(SITE_ID=2.0, SITE_PID="002_1")
    with pytest.raises(ValueError, match="conflicting SITE_PID"):
        build()

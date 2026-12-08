from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ingestion.common import feature_metadata
from release_streaming_helpers import synthetic_baseline
from ingestion.common import release_feature_model as model


VALID_HASH_A = "sha256:" + "a" * 64
VALID_HASH_B = "sha256:" + "b" * 64


class ReleaseFeatureModelTests(unittest.TestCase):

    def test_source_fields_identity_key_preserves_zero_values(self):
        self.assertEqual(model.source_fields_identity_key({"SITE_PID": 0}, ["SITE_PID"]), ("0",))
        for properties in ({"SITE_PID": None}, {"SITE_PID": ""}, {}):
            with self.subTest(properties=properties), self.assertRaisesRegex(model.ReleaseFeatureModelError, "blank"):
                model.source_fields_identity_key(properties, ["SITE_PID"])


    def test_generated_sequence_source_fields_rejects_three_fields(self):
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, "one or two source fields"):
            model.build_identity_metadata(
                contract_id="test-v1",
                strategy="generated_sequence_source_fields",
                source_fields=["week", "region", "country"],
                next_generated_feature_id_before_release=1,
                next_generated_feature_id_after_release=1,
            )


    def test_partial_hash_matches_report_ambiguities(self):
        new = {
            "feature_id": "2",
            "identity_key": ["new"],
            "geometry_hash": VALID_HASH_A,
            "properties_hash": VALID_HASH_B,
            "properties": {},
        }
        previous = [
            {"feature_id": "1", "identity_key": ["old"], "geometry_hash": VALID_HASH_A, "properties_hash": VALID_HASH_A},
        ]

        ambiguities = model.find_identity_ambiguities([new], previous_records=previous)

        self.assertEqual(len(ambiguities), 1)
        self.assertEqual(ambiguities[0].ambiguity_type, "same_geometry_changed_properties")
        self.assertEqual(ambiguities[0].matching_geometry_feature_ids, ("1",))
        self.assertEqual(ambiguities[0].matching_properties_feature_ids, ())


    def test_stale_resolution_is_rejected(self):
        ambiguity = model.IdentityAmbiguity(
            ambiguity_type="same_geometry_changed_properties",
            identity_key=("new",),
            geometry_hash=VALID_HASH_A,
            properties_hash=VALID_HASH_B,
            matching_geometry_feature_ids=("1",),
            matching_properties_feature_ids=(),
            matching_geometry_properties_hashes=(VALID_HASH_A,),
            matching_properties_geometry_hashes=(),
        )

        with self.assertRaisesRegex(model.ReleaseFeatureModelError, "stale"):
            model.validate_identity_resolutions(
                release="2026-05-01",
                ambiguities=[ambiguity],
                decisions=[
                    {
                        "release": "2026-05-01",
                        "action": "assign_new_feature_id",
                        "new_identity_key": ["other"],
                        "new_geometry_hash": VALID_HASH_A,
                        "new_properties_hash": VALID_HASH_B,
                        "matching_geometry_feature_ids": ["1"],
                        "matching_properties_feature_ids": [],
                        "matching_geometry_properties_hashes": [VALID_HASH_A],
                        "matching_properties_geometry_hashes": [],
                        "rationale": "Wrong record.",
                        "reviewer": "jonaraphael",
                        "pr_reference": "https://github.com/SkyTruth/shared-datasets-1/pull/123",
                    }
                ],
            )


    def test_unresolved_ambiguities_log_full_evidence_and_cap_message(self):
        def ambiguity_for(index: int) -> model.IdentityAmbiguity:
            return model.IdentityAmbiguity(
                ambiguity_type="same_geometry_changed_properties",
                identity_key=(f"new-{index}",),
                geometry_hash=VALID_HASH_A,
                properties_hash=VALID_HASH_B,
                matching_geometry_feature_ids=("1",),
                matching_properties_feature_ids=(),
                matching_geometry_properties_hashes=(VALID_HASH_A,),
                matching_properties_geometry_hashes=(),
            )

        total = feature_metadata.IDENTITY_AMBIGUITY_MESSAGE_LIMIT + 5
        ambiguities = [ambiguity_for(index) for index in range(total)]

        with mock.patch("ingestion.common.decision_events.publish", return_value=True):
            with self.assertLogs("ingestion.common.feature_metadata", level="ERROR") as logs:
                with self.assertRaisesRegex(
                    feature_metadata.IdentityDecisionRequired,
                    "waiting on .* maintainer identity decision",
                ) as raised:
                    feature_metadata.raise_unresolved_identity_ambiguities(
                        asset_slug="example",
                        release="2026-05-01",
                        ambiguities=ambiguities,
                    )

        evidence_lines = [line for line in logs.output if "identity ambiguity evidence" in line]
        self.assertEqual(len(evidence_lines), total)
        self.assertIn(f"identity ambiguity evidence example 2026-05-01 1/{total}:", evidence_lines[0])
        self.assertIn(f"{total}/{total}", evidence_lines[-1])

        message = str(raised.exception)
        self.assertIn(f"waiting on {total} maintainer identity decision(s)", message)
        self.assertEqual(
            message.count('"ambiguity_type"'),
            feature_metadata.IDENTITY_AMBIGUITY_MESSAGE_LIMIT,
        )
        self.assertIn("full evidence is in the per-ambiguity", message)


    def test_common_sidecar_writer_rejects_missing_hashes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "bad.metadata.ndjson.gz"

            with self.assertRaisesRegex(RuntimeError, "metadata sidecar validation failed"):
                feature_metadata.write_sidecar(
                    [
                        {
                            "schema_version": model.METADATA_SIDECAR_SCHEMA_VERSION,
                            "asset_slug": "example",
                            "release": "2026-05-01",
                            "feature_id": "1",
                            "properties": {},
                            "provenance": {},
                        }
                    ],
                    path,
                )


if __name__ == "__main__":
    unittest.main()


class GeneratedSequenceBoundaryTests(unittest.TestCase):
    def test_versioned_old_contract_is_readable_but_cannot_seed_new_ids(self):
        identity = model.build_identity_metadata(
            contract_id="retired-v1", strategy="generated_sequence_content_hash",
            next_generated_feature_id_before_release=1, next_generated_feature_id_after_release=2,
        )
        manifest = {"identity": identity, "release": "2026-09-01"}
        model.validate_identity_metadata(identity)
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, "different identity contract"):
            model.generated_baseline_from_manifest(manifest, (), expected_contract_id="new-v1")
        identity.pop("contract_id")
        model.validate_identity_metadata(identity)
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, "retired"):
            model.generated_baseline_from_manifest(manifest, (), expected_contract_id="new-v1")

    def test_generated_contract_cannot_be_omitted_or_guessed(self):
        for contract in (None, True, "", "bad contract", "UPPER", "x" * 65):
            with self.subTest(contract=contract), self.assertRaises(model.ReleaseFeatureModelError):
                model.GeneratedIdentityBaseline.genesis(contract_id=contract)
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, "identity contract"):
            model.build_identity_metadata(strategy="generated_sequence_content_hash", next_generated_feature_id_before_release=1, next_generated_feature_id_after_release=2)


    def test_reuse_and_force_new_cannot_lower_highwater(self):
        baseline = synthetic_baseline([{'feature_id': '7', 'identity_key': ['old']}], next_feature_id=100)
        reused = model.assign_generated_feature_ids([['new']], baseline=baseline, feature_id_overrides={('new',): '7'})
        self.assertEqual((reused.ids_by_key[('new',)], reused.next_feature_id), ('7', 100))
        forced = model.assign_generated_feature_ids([['old']], baseline=baseline, force_new_identity_keys=[['old']])
        self.assertEqual((forced.ids_by_key[('old',)], forced.next_feature_id), ('100', 101))
        for override in ('8', '100', 'bad'):
            with self.subTest(override=override), self.assertRaises(model.ReleaseFeatureModelError):
                model.assign_generated_feature_ids([['new']], baseline=baseline, feature_id_overrides={('new',): override})
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, 'multiple identities'):
            model.assign_generated_feature_ids([['old'], ['new']], baseline=baseline, feature_id_overrides={('new',): '7'})

    def test_corrupt_baselines_fail_at_construction(self):
        for value in (None, True, False, 0, -1, '100', 1.5, 10**64 + 1):
            with self.subTest(value=value), self.assertRaises(model.ReleaseFeatureModelError):
                synthetic_baseline(next_feature_id=value) if value is not None else model.GeneratedIdentityBaseline((), None, 'r1', contract_id='test-v1')
        for value in (1, 7):
            with self.subTest(value=value), self.assertRaisesRegex(model.ReleaseFeatureModelError, 'exceed'):
                synthetic_baseline([{'feature_id': '7', 'identity_key': ['old']}], next_feature_id=value)

    def test_sequence_exhaustion_preserves_final_id_and_reuse(self):
        last = 10**64 - 1
        allocated = model.assign_generated_feature_ids([['last']], baseline=synthetic_baseline(next_feature_id=last))
        self.assertEqual(allocated.ids_by_key[('last',)], str(last))
        self.assertEqual(allocated.next_feature_id, 10**64)
        baseline = synthetic_baseline([{'feature_id': str(last), 'identity_key': ['last']}], next_feature_id=allocated.next_feature_id)
        self.assertEqual(model.assign_generated_feature_ids([['last']], baseline=baseline).next_feature_id, 10**64)
        with self.assertRaisesRegex(model.ReleaseFeatureModelError, 'exhausted'):
            model.assign_generated_feature_ids([['new']], baseline=baseline)

    def test_archive_legacy_is_readable_but_never_allocation_authority(self):
        identity = model.build_identity_metadata(contract_id="test-v1",strategy='generated_sequence_source_fields', source_fields=['key'], next_generated_feature_id_before_release=1, next_generated_feature_id_after_release=2)
        identity.pop('sequence_state_version')
        identity.pop('contract_id')
        identity.pop('next_generated_feature_id_before_release')
        for value in (None, 2):
            identity['next_generated_feature_id_after_release'] = value
            model.validate_identity_metadata(identity)
            with self.assertRaisesRegex(model.ReleaseFeatureModelError, 'migration required'):
                model.generated_baseline_from_manifest({'identity': identity, 'release': 'r1'}, (), expected_contract_id='test-v1')
        for value in (True, 0, -1, '2', 1.5):
            identity['next_generated_feature_id_after_release'] = value
            with self.assertRaises(model.ReleaseFeatureModelError):
                model.validate_identity_metadata(identity)

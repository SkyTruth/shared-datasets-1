from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from unittest import mock

from ingestion.common import publication as p

ROOT = "100-geographic-reference/110-boundaries/example-asset"
URI = f"gs://bucket/{ROOT}"
SLUG = "example-asset"


def publication_temp_directory():
    root = Path(os.environ.get("SHARED_DATASETS_WORKDIR") or Path(tempfile.gettempdir()) / "shared-datasets-1") / "_scratch"
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(prefix="test-publication-", dir=root)


class LostResponse(RuntimeError):
    pass


class MemoryStore:
    """Immutable generations, fixed CAS, and post-commit transport failure."""
    def __init__(self):
        self.objects = {}
        self.history = {}
        self.serial = 0
        self.events = []
        self.inspect_calls = []
        self.fail_after = None
        self.before_write = None

    def head(self, uri):
        version = self.objects.get(uri)
        if version is None:
            return None
        return p.ObjectHead(version.path, version.generation, version.size, version.content_type, version.cache_control, version.metadata)

    def list_heads(self, prefix):
        return [self.head(uri) for uri in self.objects if uri.startswith(prefix)]

    def inspect(self, uri, generation=None):
        self.inspect_calls.append((uri, generation))
        if generation is None:
            return self.objects.get(uri)
        entry = self.history.get((uri, generation))
        return entry[0] if entry else None

    def read_json(self, uri):
        version = self.objects.get(uri)
        if version is None:
            return None
        return p.JsonObject(json.loads(self.history[(uri, version.generation)][1]), version)

    def write_json(self, uri, value, expected):
        return self.write_bytes(uri, p.canonical(value), expected, {}, "application/json", "no-cache")

    def write_bytes(self, uri, data, expected, tags, content_type, cache_control):
        if self.before_write:
            callback, self.before_write = self.before_write, None
            callback(uri)
        current = self.objects.get(uri)
        if expected != (current.generation if current else 0):
            raise p.Conflict("generation mismatch")
        self.serial += 1
        version = p.ObjectVersion(uri, self.serial, p.digest(data), len(data), content_type, cache_control, tuple(sorted(tags.items())))
        self.objects[uri] = version
        self.history[(uri, version.generation)] = (version, data)
        self.events.append(uri)
        if self.fail_after == len(self.events):
            raise LostResponse(uri)
        return version

    def upload(self, uri, path, expected, tags, content_type, cache_control):
        data = path.read_bytes()
        p.require(p.digest(data) == tags["publication-sha256"], "changed local bytes")
        return self.write_bytes(uri, data, expected, tags, content_type, cache_control)

    def copy(self, source, uri, expected, tags, content_type, cache_control):
        entry = self.history.get((source.path, source.generation))
        if entry is None:
            raise p.NotRecoverableSource("source is gone")
        p.require(entry[0].sha256 == source.sha256, "source changed")
        return self.write_bytes(uri, entry[1], expected, tags, content_type, cache_control)


def context(key="a"):
    return p.Context(key * 64, "d" * 64, "e" * 40, p.FINALIZATION_VERSION, "bucket", ROOT, SLUG, "test-v1")


def seed(store, *, generated=True, genesis=False):
    baseline = None
    if not genesis:
        release = store.write_bytes(f"{URI}/releases/2026-09-01/{SLUG}.manifest.json", b"old manifest", 0, {}, "application/json", "")
        latest = store.write_bytes(f"{URI}/latest/{SLUG}.manifest.json", b"old manifest", 0, {}, "application/json", "")
        baseline = {"release": "2026-09-01", "release_manifest": release.identity(), "latest_manifest": latest.identity()}
    adoption_uri = f"{URI}/publications/receipts/{'f' * 64}.json"
    record = {"schema_version": 1, "kind": "adoption", "asset_slug": SLUG, "asset_root": ROOT, "bucket": "bucket", "baseline": baseline, "reserved_next_feature_id": (1 if genesis else 42) if generated else None, "evidence_sha256": "b" * 64, "identity_contract": "test-v1" if generated else None, "reset_release": None}
    store.write_json(adoption_uri, record, 0)
    current = None if genesis else {**baseline, "transaction_id": p.digest(p.canonical(record)), "receipt_uri": adoption_uri}
    store.write_json(context().state_uri, {"schema_version": 1, "asset_slug": SLUG, "adoption_receipt": adoption_uri, "reserved_next_feature_id": record["reserved_next_feature_id"], "current": current, "active": None}, 0)
    store.events.clear()


def operation(operation_id, phase, destination, source, expected=0):
    return {"id": operation_id, "phase": phase, "destination": destination, "expected_generation": expected, "source": source,
            "content_type": "application/json" if destination.endswith(".json") else "application/octet-stream", "cache_control": "no-cache", "user_metadata": {"asset_slug": SLUG, "source_version": "fixture", "format": "fixture"}}


def make_intent(store, ctx=None, *, source_path=None, release="2026-09-22", next_id=50, global_output=False):
    ctx = ctx or context()
    state = store.read_json(ctx.state_uri).value
    current = state["current"]
    data = source_path.read_bytes() if source_path else b"dataset"
    source = {"kind": "local", "key": "data", "sha256": p.digest(data), "size": len(data)}
    if source_path is None:
        upstream = "gs://bucket/_scratch/pending-publishes/source/data.fgb"
        if upstream not in store.objects:
            store.write_bytes(upstream, data, 0, {}, "application/octet-stream", "")
        version = store.objects[upstream]
        source = {"kind": "gcs", "path": upstream, "generation": version.generation, "sha256": version.sha256, "size": version.size}
    operations = []
    if source_path:
        operations.append(operation("input", "checkpoint", f"{URI}/publications/inputs/{ctx.proposal_key}/0.fgb", source))
        source = {"kind": "result", "operation": "input"}
    operations.append(operation("data", "data", f"{URI}/releases/{release}/{SLUG}.fgb", source))
    derived = {"kind": "derived", "version": p.FINALIZATION_VERSION, "parameters": {"kind": "manifest", "release": release}, "dependencies": ["data"]}
    operations.extend([
        operation("release-manifest", "commit", f"{URI}/releases/{release}/{SLUG}.manifest.json", derived),
        operation("latest-manifest", "commit", f"{URI}/latest/{SLUG}.manifest.json", {"kind": "result", "operation": "release-manifest"}, current["latest_manifest"]["generation"] if current else 0),
        operation("index", "asset_derived", "gs://bucket/_catalog/releases/example-asset.json", {"kind": "derived", "version": p.FINALIZATION_VERSION, "parameters": {"kind": "index"}, "dependencies": ["release-manifest"]}, store.objects["gs://bucket/_catalog/releases/example-asset.json"].generation if "gs://bucket/_catalog/releases/example-asset.json" in store.objects else 0),
    ])
    if global_output:
        operations.append(operation("catalog", "global_derived", "gs://bucket/_catalog/web/catalog.json", {"kind": "derived", "version": p.FINALIZATION_VERSION, "parameters": {"kind": "catalog"}, "dependencies": ["index"]}))
    return p.Intent.build({"schema_version": 1, "context": asdict(ctx), "mode": "complete_release", "release": release,
                           "predecessor": current["latest_manifest"] if current else None,
                           "reservation": {"start": state["reserved_next_feature_id"], "next": next_id} if state["reserved_next_feature_id"] is not None else None,
                           "prepared_at": "2026-09-22T12:00:00Z", "operations": operations, "notification": None})


def derive(parameters, results):
    return p.canonical({"parameters": parameters, "results": {key: result.record() for key, result in results.items()}})


def executor(store, **kwargs):
    return p.Executor(store, validate_semantics=kwargs.get("validate_semantics", lambda intent: p.require(intent.value["mode"] in p.MODES, "mode")),
                      preflight_sources=kwargs.get("preflight_sources", lambda intent: p.require(bool(intent.value["operations"]), "operations")), derive=derive)


class PublicationTests(unittest.TestCase):

    def test_resume_after_every_durable_write_reuses_original_plan(self):
        initial = MemoryStore()
        seed(initial)
        intent = make_intent(initial, global_output=True)
        initial.events.clear()
        executor(initial).run(context(), prepare=lambda: intent, local_sources={})
        transitions = len(initial.events)
        for crash_after in range(1, transitions + 1):
            with self.subTest(crash_after=crash_after):
                store = MemoryStore()
                seed(store)
                intent = make_intent(store, global_output=True)
                store.events.clear()
                store.fail_after = crash_after
                with self.assertRaises(LostResponse):
                    executor(store).run(context(), prepare=lambda: intent, local_sources={})
                store.fail_after = None
                prepare = mock.Mock(side_effect=AssertionError("must not replan"))
                result = executor(store).run(context(), prepare=prepare, local_sources={})
                self.assertEqual(result["phase"], "derived_complete")
                self.assertEqual(result["transaction_id"], intent.transaction_id)
                self.assertIsNone(store.read_json(context().state_uri).value["active"])
                for op in intent.value["operations"]:
                    self.assertEqual(store.events.count(op["destination"]), 1)


    def test_local_checkpoint_loss_before_and_after_completion(self):
        for crash_after in (2, 3, 4):
            with self.subTest(crash_after=crash_after), publication_temp_directory() as tmp:
                source = Path(tmp) / "data.fgb"
                source.write_bytes(b"local bytes")
                store = MemoryStore()
                seed(store)
                intent = make_intent(store, source_path=source)
                store.events.clear()
                store.fail_after = crash_after
                with self.assertRaises(LostResponse):
                    executor(store).run(context(), prepare=lambda: intent, local_sources={"data": source})
                source.unlink()
                store.fail_after = None
                if crash_after == 2:
                    with self.assertRaises(p.NotRecoverableSource):
                        executor(store).run(context(), prepare=lambda: intent, local_sources={})
                    state = store.read_json(context().state_uri).value
                    self.assertEqual(state["reserved_next_feature_id"], 50)
                    self.assertIsNotNone(state["active"])
                    self.assertFalse(any("/releases/2026-09-22/" in path for path in store.events))
                else:
                    result = executor(store).run(context(), prepare=lambda: intent, local_sources={})
                    self.assertEqual(result["phase"], "derived_complete")


    def test_malformed_receipts_fail_before_any_resume_mutation(self):
        mutations = [
            lambda r: r["results"]["data"].update(content_type="wrong"),
            lambda r: r["results"].pop("data"),
            lambda r: r.update(phase="prepared"),
            lambda r: r["intent"]["operations"][0].update(destination=f"gs://bucket/{ROOT}/../foreign.fgb"),
            lambda r: r["intent"]["reservation"].update(next=True),
        ]
        for case, mutate in enumerate(mutations):
            with self.subTest(mutate=case):
                store = MemoryStore()
                seed(store)
                intent = make_intent(store)
                executor(store).run(context(), prepare=lambda: intent, local_sources={})
                receipt = store.read_json(context().receipt_uri)
                mutate(receipt.value)
                store.write_json(context().receipt_uri, receipt.value, receipt.version.generation)
                before = list(store.events)
                with self.assertRaises((p.PublicationError, ValueError)):
                    executor(store).run(context(), prepare=lambda: intent, local_sources={})
                self.assertEqual(store.events, before)

    def test_catalog_cannot_smuggle_protected_or_foreign_asset_targets(self):
        store = MemoryStore()
        seed(store)
        for destination in ("gs://bucket/_catalog/releases/example-asset.json", "gs://bucket/_catalog/schema-snapshots/example-asset.json", f"{URI}/latest/{SLUG}.fgb"):
            with self.subTest(destination=destination):
                ctx = replace(context(), asset_root=None, asset_slug=None, identity_contract=None)
                value = make_intent(store).value
                value.update(context=asdict(ctx), mode="catalog_update", release=None, predecessor=None, reservation=None)
                value["operations"] = [operation("catalog", "global_derived", destination, {"kind": "derived", "version": p.FINALIZATION_VERSION, "parameters": {}, "dependencies": []})]
                with self.assertRaises(p.PublicationError):
                    p.Intent.build(value)

    def test_metadata_and_repair_on_generated_assets_preserve_highwater_and_activation(self):
        for mode in ("metadata_update", "object_repair"):
            with self.subTest(mode=mode):
                store = MemoryStore()
                seed(store)
                baseline = store.read_json(context().state_uri).value
                value = make_intent(store).value
                value.update(mode=mode, release=baseline["current"]["release"], reservation=None)
                source = value["operations"][0]["source"]
                target = f"{URI}/latest/{SLUG}.metadata.fr.ndjson.gz" if mode == "metadata_update" else f"{URI}/README.md"
                phase = "data" if mode == "metadata_update" else "asset_derived"
                value["operations"] = [operation("metadata", phase, target, source)]
                intent = p.Intent.build(value)
                executor(store).run(context(), prepare=lambda: intent, local_sources={})
                state = store.read_json(context().state_uri).value
                self.assertEqual(state["reserved_next_feature_id"], 42)
                self.assertEqual(state["current"], baseline["current"])
                self.assertIsNone(state["active"])

    def test_metadata_manifest_update_cannot_reserve_new_ids(self):
        store = MemoryStore()
        seed(store)
        value = make_intent(store).value
        value.update(mode="metadata_update", release="2026-09-01")
        with self.assertRaisesRegex(p.PublicationError, "cannot allocate IDs"):
            p.Intent.build(value)

    def test_genesis_claim_rechecks_existing_allocation_objects(self):
        for existing in (False, True):
            with self.subTest(existing=existing):
                store = MemoryStore()
                seed(store, genesis=True)
                intent = make_intent(store, next_id=9)
                if existing:
                    store.write_bytes(f"{URI}/releases/2020-01-01/{SLUG}.fgb", b"unaccounted allocations", 0, {}, "application/octet-stream", "")
                    with self.assertRaisesRegex(p.PublicationError, "genesis"):
                        executor(store).run(context(), prepare=lambda: intent, local_sources={})
                    self.assertEqual(store.read_json(context().state_uri).value["reserved_next_feature_id"], 9)
                else:
                    executor(store).run(context(), prepare=lambda: intent, local_sources={})
                    self.assertIsNone(store.read_json(context().state_uri).value["active"])


    def test_notification_retry_is_independent_and_uncertain_send_is_not_repeated(self):
        store = MemoryStore()
        seed(store)
        value = make_intent(store).value
        value["notification"] = {"text": "Published example-asset"}
        intent = p.Intent.build(value)
        engine = executor(store)
        engine.run(context(), prepare=lambda: intent, local_sources={})
        before = list(store.events)
        self.assertEqual(engine.begin_notification(context(), attempt_id="run-1"), value["notification"])
        with self.assertRaises(p.PublicationError):
            engine.begin_notification(context(), attempt_id="run-2")
        engine.finish_notification(context(), attempt_id="run-1", outcome="unknown")
        with self.assertRaises(p.PublicationError):
            engine.begin_notification(context(), attempt_id="run-2", retry_failed=True)
        engine.run(context(), prepare=mock.Mock(side_effect=AssertionError("do not replan")), local_sources={})
        self.assertEqual(store.read_json(context().receipt_uri).value["notification"]["state"], "unknown")
        self.assertTrue(all(path == context().receipt_uri for path in store.events[len(before):]))

    def test_known_failed_notification_can_retry_explicitly_without_data_replay(self):
        store = MemoryStore()
        seed(store)
        value = make_intent(store).value
        value["notification"] = {"text": "Published example-asset"}
        intent = p.Intent.build(value)
        engine = executor(store)
        engine.run(context(), prepare=lambda: intent, local_sources={})
        engine.begin_notification(context(), attempt_id="first")
        engine.finish_notification(context(), attempt_id="first", outcome="failed", delivery_reference="rejected before delivery")
        before = list(store.events)
        for attempt, explicit in (("second", False), ("first", True)):
            with self.subTest(attempt=attempt, explicit=explicit), self.assertRaises(p.PublicationError):
                engine.begin_notification(context(), attempt_id=attempt, retry_failed=explicit)
        engine.begin_notification(context(), attempt_id="second", retry_failed=True)
        with self.assertRaises(p.PublicationError):
            engine.finish_notification(context(), attempt_id="first", outcome="sent", delivery_reference="stale callback")
        engine.finish_notification(context(), attempt_id="second", outcome="sent", delivery_reference="message-123")
        self.assertEqual(store.read_json(context().receipt_uri).value["notification"]["state"], "sent")
        self.assertTrue(all(path == context().receipt_uri for path in store.events[len(before):]))


    def test_protocol_does_not_support_deletes_or_unknown_versions(self):
        store = MemoryStore()
        seed(store)
        for change in (lambda value: value.update(schema_version=True), lambda value: value["operations"][0].update(action="delete")):
            value = make_intent(store).value
            change(value)
            with self.assertRaises(p.PublicationError):
                p.Intent.build(value)


if __name__ == "__main__":
    unittest.main()

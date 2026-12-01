from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from google.api_core.exceptions import NotFound, PreconditionFailed

from ingestion.common import publication as p
from scripts import publication_input_retention as retention
from tests.test_publication import MemoryStore, context, executor, make_intent, seed

NOW = datetime(2027, 4, 1, tzinfo=UTC)
OPTIONS = dict(now=NOW, retain_days=90, notice_days=30, held=False)


class RetentionMemoryStore(MemoryStore):
    delete_error = None
    before_inventory = None

    def inventory(self, prefix):
        if self.before_inventory:
            self.before_inventory(prefix)
        for uri, version in self.objects.items():
            if uri.startswith(prefix.rstrip("/") + "/"):
                yield retention.Blob(uri, version.generation, version.size,
                                     datetime(2026, 9, 20, tzinfo=UTC) + timedelta(hours=version.generation))

    def delete_checkpoint(self, blob):
        if self.delete_error is NotFound:
            del self.objects[blob.uri]
            raise NotFound(blob.uri)
        if self.delete_error:
            raise self.delete_error(blob.uri)
        assert self.objects.pop(blob.uri).generation == blob.generation
        del self.history[blob.uri, blob.generation]


@pytest.fixture
def publications(tmp_path):
    store = RetentionMemoryStore()
    seed(store)
    source = tmp_path / "data"
    source.write_bytes(b"test feature")
    for key, date in zip("abc", ("2026-09-22", "2026-10-22", "2026-11-22"), strict=True):
        ctx = context(key)
        executor(store).run(ctx, prepare=lambda: make_intent(store, ctx, source_path=source, release=date),
                            local_sources={"data": source})
    return store


def test_applies_only_to_superseded_checkpoints_and_terminal_resume_works(publications):
    store = publications
    dry = retention.process_asset(store, context(), apply=False, **OPTIONS)
    assert [row["status"] for row in dry["decisions"]] == ["eligible", "eligible", "keep"]
    assert len(list(store.inventory(context().state_uri.replace("state.json", "inputs")))) == 3
    actual = retention.process_asset(store, context(), apply=True, **OPTIONS)
    assert len(actual["deleted"]) == 2
    assert executor(store)._state(context()).value["current"]["release"] == "2026-11-22"
    executor(store).run(context(), prepare=lambda: pytest.fail("terminal receipt missing"), local_sources={})
    assert retention.process_asset(store, context(), apply=True, **OPTIONS)["deleted"] == []


@pytest.mark.parametrize("error,deleted,errors", [(NotFound, 2, 0), (PreconditionFailed, 0, 2)])
def test_delete_preconditions(publications, error, deleted, errors):
    publications.delete_error = error
    report = retention.process_asset(publications, context(), apply=True, **OPTIONS)
    assert len(report["deleted"]) == deleted
    assert len(report["errors"]) == errors
    publications.delete_error = None
    assert len(retention.process_asset(publications, context(), apply=True, **OPTIONS)["deleted"]) == 2 - deleted


def test_hold_and_state_change(publications):
    store = publications
    assert retention.process_asset(store, context(), apply=True, **{**OPTIONS, "held": True})["deleted"] == []

    def change_state(prefix):
        if prefix.endswith("inputs"):
            loaded = store.read_json(context().state_uri)
            store.write_json(context().state_uri, loaded.value, loaded.version.generation)

    store.before_inventory = change_state
    with pytest.raises(p.PublicationError, match="changed before deletion"):
        retention.process_asset(store, context(), apply=True, **OPTIONS)


def test_planner_preserves_current_incomplete_referenced_orphan_and_evidence():
    date = NOW - timedelta(days=190)
    old = retention.Receipt("2026-09-22", True, True, date, {"old": 1, "referenced": 1}, frozenset())
    current = retention.Receipt("2026-10-22", True, True, date + timedelta(days=1),
                                {"current": 1}, frozenset({("referenced", 1)}))
    update = replace(current, activation=False, checkpoints={"update": 1})
    incomplete = replace(old, activation=False, complete=False, checkpoints={"incomplete": 1})
    blobs = [retention.Blob(uri, 1, 12, date) for uri in
             ("old", "referenced", "current", "update", "incomplete", "orphan", "0.catalog.json")]
    decisions = retention.plan(blobs, [old, current, update, incomplete], current=current.release, baseline=None, **OPTIONS)
    assert [row.status for row in decisions] == ["eligible", "referenced", "keep", "keep", "keep", "orphan", "evidence"]
    assert decisions[0].eligible_at == retention.FIRST_DELETE
    assert retention.plan(blobs[:1], [old], current=old.release, baseline=None, **OPTIONS)[0].status == "keep"
    with pytest.raises(p.PublicationError, match="generation differs"):
        retention.plan([replace(blobs[0], generation=2)], [old, current], current=current.release, baseline=None, **OPTIONS)
    with pytest.raises(p.PublicationError, match="disagree with release order"):
        retention.plan(blobs, [old, replace(current, created=date)], current=current.release, baseline=None, **OPTIONS)


def test_reset_evidence_and_deployment_gate_survive_expiry():
    from scripts.publication_rollout_gate import BUCKET, check_deployment
    from test_identity_reset import fixture, install_fixture, intent_for
    from test_publication import operation

    initial, candidate, ctx = fixture("ims-sea-ice-extent", bucket=BUCKET)
    store = RetentionMemoryStore()
    store.__dict__.update(initial.__dict__)
    install_fixture(store, candidate)
    intent = intent_for(store, candidate, ctx).value
    source = intent["operations"][0]["source"]
    checkpoint = operation("input", "checkpoint",
                           f"{candidate.root_uri}/publications/inputs/{ctx.proposal_key}/0.fgb", source)
    intent["operations"].insert(0, checkpoint)
    executor(store).run(ctx, prepare=lambda: p.Intent.build(intent), local_sources={})

    current = executor(store)._state(ctx).value["current"]
    next_ctx = replace(ctx, proposal_key="c" * 64)
    operations = [
        {**op, "destination": op["destination"].replace("/2026-10-01/", "/2026-10-02/")}
        for op in intent["operations"] if op["phase"] == "commit"
    ]
    operations[0]["source"]["dependencies"] = []
    operations[1]["expected_generation"] = current["latest_manifest"]["generation"]
    successor = p.Intent.build({**intent, "context": {**intent["context"], "proposal_key": next_ctx.proposal_key},
                                "release": "2026-10-02", "predecessor": current["latest_manifest"],
                                "operations": operations, "reservation": {"start": 3, "next": 3}})
    executor(store).run(next_ctx, prepare=lambda: successor, local_sources={})
    report = retention.process_asset(store, ctx, apply=True, **OPTIONS)
    assert report["deleted"] == [checkpoint["destination"]]
    check_deployment(store, "sea-ice-daily", require_published=True)
    del store.objects[candidate.evidence_uri]
    with pytest.raises(p.PublicationError, match="reset evidence is missing"):
        executor(store)._state(ctx)


def test_active_publication_skips_inventory(publications):
    store = publications
    ctx = context("d")
    intent = make_intent(store, ctx, release="2026-12-22")
    store.write_json(ctx.receipt_uri, p.receipt_value(intent, {}), 0)
    executor(store)._claim(intent, ctx)
    report = retention.process_asset(store, ctx, apply=True, **OPTIONS)
    assert report == {"skipped": True, "decisions": [], "deleted": [], "errors": []}


def test_mpatlas_owner_skips_inventory():
    ctx = p.Context("a" * 64, "b" * 64, "c" * 40, p.FINALIZATION_VERSION, "bucket",
                    retention.MPATLAS.ROOT, retention.MPATLAS.SLUG)
    store = RetentionMemoryStore()
    adoption = ctx.receipt_uri
    store.write_json(adoption, {"schema_version": 1, "kind": "adoption", "asset_slug": ctx.asset_slug,
                                "asset_root": ctx.asset_root, "bucket": ctx.bucket, "baseline": None,
                                "reserved_next_feature_id": None, "evidence_sha256": "b" * 64,
                                "identity_contract": None, "reset_release": None}, 0)
    store.write_json(ctx.state_uri, {"schema_version": 1, "asset_slug": ctx.asset_slug,
                                    "adoption_receipt": adoption, "reserved_next_feature_id": None,
                                    "active": None, "current": None}, 0)
    store.write_json(f"gs://bucket/{retention.MPATLAS.CONTROL}",
                     {"schema_version": 1, "asset_slug": ctx.asset_slug, "owner": "execution", "hold": None}, 0)
    report = retention.process_asset(store, ctx, apply=True, **OPTIONS)
    assert report == {"skipped": True, "decisions": [], "deleted": [], "errors": []}


def test_wdpa_consumers_and_metadata_predecessor_survive_expiry(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from ingestion.common.publication_bundle import vector_asset
    from ingestion.common.release_feature_model import GeneratedIdentitySnapshot
    from ingestion.wdpa_monthly import run as wdpa
    from ingestion.wdpa_monthly.artifact_bundle import verify_committed_build
    import test_owned_publication as owned_tests
    from test_owned_publication import DATE, outputs_fixture, publisher_fixture, translation_plan

    monkeypatch.setattr(vector_asset, "validate_metadata_lookup_bundle",
                        lambda *args, **kwargs: SimpleNamespace(valid=True, errors=()))
    asset = wdpa.ASSETS[0]
    _, initial = publisher_fixture(asset)
    store = RetentionMemoryStore()
    store.__dict__.update(initial.__dict__)
    first, _ = publisher_fixture(asset, store=store)

    def publish(publisher, date, directory):
        directory.mkdir()
        outputs = outputs_fixture(directory, asset, date)
        if date != DATE:
            state = publisher.state(asset).value
            outputs = replace(outputs, previous_generated_feature_id=state["reserved_next_feature_id"],
                              previous_release=state["current"]["release"],
                              identity_baseline_snapshot=GeneratedIdentitySnapshot(**state["current"]["latest_manifest"]))
        outputs.sha256["csv"] = outputs.sha256["metadata_translations"]
        return wdpa.publish_asset(publisher=publisher, asset=asset, outputs=outputs, run_date=date,
                                  attempt_date=date, source_url="https://example.test/source.zip",
                                  source_version=wdpa.source_version_for(date), source_fields=())

    publish(first, DATE, tmp_path / "first")
    # Commit a same-release metadata update before proceeding to a newer release.
    edit, _ = publisher_fixture(asset, execution="first-edit", store=store)
    edit.publish_translation_update(asset=asset, plan=translation_plan(store, asset))
    successor, _ = publisher_fixture(asset, execution="second", store=store)
    later = DATE.replace(month=11)
    original = publish(successor, later, tmp_path / "second")
    state = successor.state(asset).value
    ctx = successor.context(asset)
    intent = store.read_json(state["current"]["receipt_uri"]).value["intent"]
    facts = {"identity_contract": ctx.identity_contract, "row_count": original["row_count"],
             "previous_generated_feature_id": intent["reservation"]["start"],
             "next_generated_feature_id": state["reserved_next_feature_id"],
             "identity_baseline_snapshot": state["current"]["latest_manifest"],
             "previous_release": later.isoformat(),
             "sha256": {k: v for k, v in original["sha256"].items() if k != "manifest"}}
    report = retention.process_asset(store, ctx, apply=True, **OPTIONS)
    assert report["deleted"]
    assert first.resume(asset) is not None
    assert successor.latest_success_record(asset) == original
    assert successor.committed_artifacts(asset, suffixes=(".fgb",))
    monkeypatch.setattr(owned_tests, "DATE", later)
    editor, _ = publisher_fixture(asset, execution="current-edit", store=store)
    record = editor.publish_translation_update(asset=asset, plan=translation_plan(store, asset))
    verify_committed_build(editor, editor.state(asset).value, record, facts, run_date=later, source=original["source"])


def test_next_run_finishes_after_partial_deletion(publications, monkeypatch):
    store = publications
    delete = store.delete_checkpoint
    attempts = []

    def fail_second(blob):
        attempts.append(blob.uri)
        if len(attempts) == 2:
            raise PreconditionFailed(blob.uri)
        delete(blob)

    monkeypatch.setattr(store, "delete_checkpoint", fail_second)
    report = retention.process_asset(store, context(), apply=True, **OPTIONS)
    assert report["deleted"] == attempts[:1]
    assert len(report["errors"]) == 1
    assert retention.process_asset(store, context(), apply=True, **OPTIONS)["deleted"] == attempts[1:2]

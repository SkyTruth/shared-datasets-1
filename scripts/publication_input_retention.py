#!/usr/bin/env python3
"""Inventory and expire superseded publication checkpoints."""
from __future__ import annotations

import datetime as dt
import json
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import typer
from google.api_core.exceptions import GoogleAPICallError, NotFound, PreconditionFailed

from ingestion.common import publication as p
from ingestion.common.identity_reset import ASSET_ROOTS, CONTRACT_ID
from ingestion.common.publication_gcs import GcsStore
from ingestion.common.source_quality import MPATLAS
from scripts.gcs_asset import get_client

MANAGED_ROOTS = {**ASSET_ROOTS, MPATLAS.SLUG: MPATLAS.ROOT}
POLICY = ROOT / "catalog/publication-input-retention.json"
FIRST_DELETE = dt.datetime(2026, 12, 30, 14, 59, tzinfo=dt.UTC)
app = typer.Typer(no_args_is_help=True)


@dataclass(frozen=True)
class Blob:
    uri: str
    generation: int
    size: int
    created: dt.datetime


@dataclass(frozen=True)
class Receipt:
    release: str
    complete: bool
    activation: bool
    created: dt.datetime
    checkpoints: dict[str, int]
    sources: frozenset[tuple[str, int]]


@dataclass(frozen=True)
class Decision:
    blob: Blob
    releases: tuple[str, ...]
    status: str
    eligible_at: dt.datetime | None = None


class RetentionStore:
    def __init__(self, client):
        self.client = client
        self.reader = GcsStore(client)

    def read_json(self, uri):
        return self.reader.read_json(uri)

    def inventory(self, prefix):
        bucket, name = p.split_uri(prefix.rstrip("/"))
        for blob in self.client.list_blobs(bucket, prefix=name + "/"):
            p.require(blob.time_created is not None and blob.size is not None and blob.generation is not None,
                      f"incomplete listing metadata: {blob.name}")
            yield Blob(f"gs://{bucket}/{blob.name}", int(blob.generation), blob.size, blob.time_created)

    def delete_checkpoint(self, blob):
        bucket, name = p.split_uri(blob.uri)
        self.client.bucket(bucket).blob(name).delete(if_generation_match=blob.generation)


def plan(blobs, receipts, *, current, baseline, now, retain_days, notice_days, held):
    """Classify live names using only validated receipt facts and object generations."""
    p.require(type(retain_days) is int and retain_days >= 30, "retain_days must be at least 30")
    p.require(type(notice_days) is int and notice_days >= 0, "invalid notice_days")
    activations = [receipt for receipt in receipts if receipt.activation]
    p.require(len({receipt.release for receipt in activations}) == len(activations), "duplicate release receipt")
    commits = [(receipt.release, receipt.created) for receipt in activations if receipt.complete]
    if baseline:
        commits.append(baseline)
    commits.sort()
    for earlier, later in zip(commits, commits[1:]):
        p.require(earlier[0] < later[0] and earlier[1] < later[1],
                  "duplicate release or receipt timestamps disagree with release order")
    p.require(not commits or current is not None and commits[-1][0] <= current,
              "completed release is newer than current state")
    owners = {}
    references = defaultdict(set)
    for receipt in receipts:
        for uri, generation in receipt.checkpoints.items():
            p.require(uri not in owners, f"multiple checkpoint owners: {uri}")
            owners[uri] = (receipt, generation)
        for uri, generation in receipt.sources:
            references[uri].add((receipt.release, generation))
    decisions = []
    for blob in blobs:
        if blob.uri.endswith(".catalog.json"):
            decision = Decision(blob, (), "evidence")
        elif blob.uri in owners and owners[blob.uri][1] != blob.generation:
            raise p.PublicationError(f"checkpoint generation differs from receipt: {blob.uri}")
        elif blob.uri in references:
            # Reusable stages may be selected by a new owner before its receipt exists.
            source_refs = references[blob.uri]
            p.require(all(generation == blob.generation for _, generation in source_refs),
                      f"staged input generation differs from receipt: {blob.uri}")
            decision = Decision(blob, tuple(sorted({release for release, _ in source_refs})), "referenced")
        elif blob.uri not in owners:
            decision = Decision(blob, (), "orphan")
        else:
            receipt, _generation = owners[blob.uri]
            releases = (receipt.release,)
            successor = next((created for release, created in commits if release > receipt.release), None)
            if held or not receipt.complete or current is None or receipt.release >= current or successor is None:
                decision = Decision(blob, releases, "held" if held else "keep")
            else:
                eligible = max(FIRST_DELETE, successor + dt.timedelta(days=retain_days))
                status = "eligible" if now >= eligible else "notice" if now >= eligible - dt.timedelta(days=notice_days) else "superseded"
                decision = Decision(blob, releases, status, eligible)
        decisions.append(decision)
    return decisions


def load_receipt(store, blob, context):
    loaded = store.read_json(blob.uri)
    p.require(loaded is not None and loaded.version.generation == blob.generation,
              f"receipt changed during inventory: {blob.uri}")
    receipt_context = p.receipt_context(loaded.value)
    p.require(
        receipt_context.receipt_uri == blob.uri and
        (receipt_context.bucket, receipt_context.asset_root, receipt_context.identity_contract) ==
        (context.bucket, context.asset_root, context.identity_contract),
        f"foreign receipt: {blob.uri}",
    )
    intent, results = p.parse_receipt(loaded.value, receipt_context)
    sources = frozenset((op["source"]["path"], op["source"]["generation"])
                        for op in intent.value["operations"] if op["source"]["kind"] == "gcs")
    checkpoints = {
        op["destination"]: results[op["id"]]["generation"]
        for op in intent.value["operations"] if op["phase"] == "checkpoint" and op["id"] in results
    }
    return Receipt(intent.value["release"], loaded.value["phase"] == "derived_complete",
                   intent.value["mode"] == "complete_release", blob.created, checkpoints, sources)


def control_snapshot(store, context):
    if context.asset_slug != MPATLAS.SLUG:
        return None, None
    control = store.read_json(f"gs://{context.bucket}/{MPATLAS.CONTROL}")
    if control is None:
        return 0, None
    return control.version.generation, MPATLAS.validate_control(control.value)["owner"]


def inventory_asset(store, context, *, now, retain_days, notice_days, held):
    state = store.read_json(context.state_uri)
    p.require(state is not None, "publication state is missing")
    p.validate_state(state.value, context)
    p.validate_state_references(store, state.value, context)
    control = control_snapshot(store, context)
    if state.value["active"] is not None or control[1] is not None:
        return None, []
    prefix = context.state_uri.removesuffix("state.json")
    adoption_uri = state.value["adoption_receipt"]
    receipts = []
    baseline = None
    found_adoption = False
    for blob in store.inventory(prefix + "receipts"):
        if blob.uri == adoption_uri:
            adoption = store.read_json(adoption_uri)
            p.require(adoption is not None and adoption.version.generation == blob.generation,
                      "adoption changed during inventory")
            if adoption.value["baseline"]:
                baseline = (adoption.value["baseline"]["release"], blob.created)
            found_adoption = True
        else:
            receipts.append(load_receipt(store, blob, context))
    p.require(found_adoption, "adoption absent from receipt inventory")
    current = state.value["current"]
    decisions = plan(store.inventory(prefix + "inputs"), receipts, current=current["release"] if current else None,
                     baseline=baseline, now=now, retain_days=retain_days, notice_days=notice_days, held=held)
    return (state.version.generation, control), decisions


def process_asset(store, context, *, apply, **options):
    snapshot, decisions = inventory_asset(store, context, **options)
    candidates = [decision.blob for decision in decisions if decision.status == "eligible"]
    errors = []
    deleted = []
    if apply and candidates:
        refreshed, latest = inventory_asset(store, context, **options)
        p.require(refreshed == snapshot and latest == decisions, "publication inventory changed before deletion")
        for blob in candidates:
            state = store.read_json(context.state_uri)
            if state is None or (state.version.generation, control_snapshot(store, context)) != snapshot:
                errors.append("publication state or control changed during deletion")
                break
            try:
                store.delete_checkpoint(blob)
            except NotFound:
                pass
            except PreconditionFailed:
                errors.append(f"generation changed during deletion: {blob.uri}")
                continue
            deleted.append(blob.uri)
    return {"skipped": snapshot is None, "decisions": [asdict(decision) for decision in decisions],
            "deleted": deleted, "errors": errors}


@app.callback()
def cli():
    """Manage the publication input retention audit."""


@app.command()
def run(
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
    summary_path: Path = typer.Option(...),
    bucket: str = "skytruth-shared-datasets-1",
):
    policy = p.strict_json(POLICY.read_bytes())
    p.keys(policy, {"retain_days", "notice_days", "holds"}, "retention policy")
    holds = policy.pop("holds")
    p.require(isinstance(holds, list) and all(isinstance(slug, str) and slug in MANAGED_ROOTS for slug in holds),
              "holds must list managed asset slugs")
    store = RetentionStore(get_client())
    now = dt.datetime.now(dt.UTC)
    reports = {}
    lines = ["## Publication input retention", "", f"Mode: {'dry run' if dry_run else 'apply'}", "",
             "| Asset | Input set | Releases | Status | Objects | Bytes | Eligible at |",
             "| --- | --- | --- | --- | ---: | ---: | --- |"]
    notes = []
    for slug, root in MANAGED_ROOTS.items():
        context = p.Context("0" * 64, "0" * 64, "0" * 40, p.FINALIZATION_VERSION, bucket, root, slug,
                            CONTRACT_ID if slug in ASSET_ROOTS else None)
        try:
            report = process_asset(store, context, now=now, apply=not dry_run, held=slug in holds, **policy)
        except (p.PublicationError, ValueError, GoogleAPICallError) as exc:
            report = {"skipped": True, "decisions": [], "deleted": [], "errors": [str(exc)]}
        reports[slug] = report
        groups = defaultdict(list)
        for decision in report["decisions"]:
            key = decision["blob"]["uri"].rsplit("/", 2)[-2]
            groups[key, decision["releases"], decision["status"], decision["eligible_at"]].append(decision["blob"])
        for (key, releases, status, eligible), objects in sorted(groups.items(), key=lambda item: str(item[0])):
            lines.append(f"| {slug} | {key} | {', '.join(releases)} | {status} | {len(objects)} | "
                         f"{sum(blob['size'] for blob in objects)} | {eligible or ''} |")
        if report["skipped"]:
            notes.append(f"- {slug}: inventory skipped")
        if report["deleted"]:
            notes.append(f"- {slug}: deleted {len(report['deleted'])} checkpoints")
        notes.extend(f"- {slug}: {error}" for error in report["errors"])
    with summary_path.open("a") as handle:
        handle.write("\n".join([*lines, "", *notes, ""]) + "\n")
    summary_path.with_name(summary_path.name + ".json").write_text(json.dumps(reports, default=str, indent=2) + "\n")
    if any(report["errors"] for report in reports.values()):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()

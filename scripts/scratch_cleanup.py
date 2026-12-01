#!/usr/bin/env python3
"""Audit and clean stale shared-datasets scratch units."""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Keep direct invocation (`python scripts/scratch_cleanup.py ...`) equivalent to
# module/imported use by making repo-root packages importable.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import typer
from google.api_core.exceptions import NotFound, PreconditionFailed
from google.cloud import storage
from rich import print

from scripts.gcs_asset import get_client


DEFAULT_BUCKET = "skytruth-shared-datasets-1"
SCRATCH_PREFIX = "_scratch/"
WARNING_PREFIX = "_scratch/cleanup-audit/"
# The bucket-level scratch README and folder placeholder are permanent.
PERMANENT_NAMES = frozenset({"_scratch/", "_scratch/README.md"})
# A unit is `_scratch/{area}/{a}/{b}`: a pending-publish proposal
# (`pending-publishes/{asset}/{proposal}`), one realm of a WDPA build, or one
# release of translation debt. Shallower files are their own unit.
UNIT_DEPTH = 3
DEFAULT_WARN_AGE_DAYS = 60
DEFAULT_DELETE_AGE_DAYS = 90

app = typer.Typer(no_args_is_help=True)


@dataclass(frozen=True)
class BlobRecord:
    name: str
    size: int
    updated: dt.datetime
    generation: str


@dataclass(frozen=True)
class WarningMarker:
    name: str
    generation: str
    newest_object_name: str
    newest_generation: str
    newest_updated: str


@dataclass(frozen=True)
class ScratchUnit:
    key: str
    blobs: tuple[BlobRecord, ...]

    @property
    def prefix(self) -> str:
        exact = SCRATCH_PREFIX + self.key
        return exact if all(blob.name == exact for blob in self.blobs) else exact + "/"

    @property
    def newest_blob(self) -> BlobRecord:
        return max(self.blobs, key=lambda blob: blob.updated)

    @property
    def total_size(self) -> int:
        return sum(blob.size for blob in self.blobs)

    @property
    def marker_name(self) -> str:
        return f"{WARNING_PREFIX}{self.key}.json"


def ensure_aware_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def object_generation(blob: storage.Blob) -> str:
    generation = str(blob.generation)
    if not generation.isascii() or not generation.isdecimal() or int(generation) <= 0:
        raise ValueError(f"Invalid object generation for {blob.name}: {generation!r}")
    return generation


def blob_record(blob: storage.Blob) -> BlobRecord:
    updated = blob.updated
    if updated is None:
        updated = dt.datetime.fromtimestamp(0, tz=dt.UTC)
    return BlobRecord(
        name=blob.name,
        size=int(blob.size or 0),
        updated=ensure_aware_utc(updated),
        generation=object_generation(blob),
    )


def unit_key(name: str) -> str | None:
    """Return the cleanup unit of one scratch object, or None when it is never cleaned."""
    if not name.startswith(SCRATCH_PREFIX) or name in PERMANENT_NAMES or name.startswith(WARNING_PREFIX):
        return None
    parts = name.removeprefix(SCRATCH_PREFIX).split("/")
    if len(parts) > UNIT_DEPTH:
        return "/".join(parts[:UNIT_DEPTH])
    if not parts[-1]:
        # Folder placeholder above unit depth; it holds no data.
        return None
    return "/".join(parts)


def group_scratch_blobs(blobs: list[BlobRecord]) -> list[ScratchUnit]:
    grouped: dict[str, list[BlobRecord]] = defaultdict(list)
    for blob in blobs:
        key = unit_key(blob.name)
        if key is not None:
            grouped[key].append(blob)
    return [
        ScratchUnit(key=key, blobs=tuple(sorted(unit_blobs, key=lambda blob: blob.name)))
        for key, unit_blobs in sorted(grouped.items())
    ]


def retention_exemption(unit: ScratchUnit) -> str | None:
    """Held review evidence stays until explicit reviewed cleanup."""
    if re.fullmatch(r"pending-publishes/eamlis-abandoned-mine-land-inventory/source-loss-[0-9a-f]{64}", unit.key):
        return "source-quality-review-evidence"
    review_name = f"{SCRATCH_PREFIX}{unit.key}/identity-review.json"
    if unit.key.startswith("wdpa-builds/") and any(blob.name == review_name for blob in unit.blobs):
        return "identity-review-evidence"
    return None


def marker_matches_current_state(marker: WarningMarker | None, unit: ScratchUnit) -> bool:
    if marker is None:
        return False
    newest = unit.newest_blob
    return (
        marker.newest_object_name == newest.name
        and marker.newest_generation == newest.generation
        and marker.newest_updated == newest.updated.isoformat()
    )


def classify_unit(
    unit: ScratchUnit,
    *,
    now: dt.datetime,
    warn_age_days: int,
    delete_age_days: int,
    warning_marker: WarningMarker | None,
) -> dict[str, object]:
    newest = unit.newest_blob
    age_days = (ensure_aware_utc(now) - newest.updated).total_seconds() / 86400
    warned_for_current_state = marker_matches_current_state(warning_marker, unit)
    base = {
        "unit": unit.key,
        "prefix": unit.prefix,
        "object_count": len(unit.blobs),
        "total_size": unit.total_size,
        "newest_object": newest.name,
        "newest_generation": newest.generation,
        "newest_updated": newest.updated.isoformat(),
        "age_days": round(age_days, 2),
    }

    # This is an age-based abandonment policy, not proof of publication or PR status.
    exemption = retention_exemption(unit)
    if exemption is not None:
        return {**base, "action": "keep", "reason": exemption}
    if age_days >= delete_age_days and warned_for_current_state:
        return {**base, "action": "delete", "reason": "stale-after-warning"}
    if age_days >= warn_age_days and not warned_for_current_state:
        return {
            **base,
            "action": "warn",
            "reason": "stale-warning",
            "delete_after": (newest.updated + dt.timedelta(days=delete_age_days)).isoformat(),
        }
    return {**base, "action": "keep", "reason": "not-eligible"}


def list_records(client: storage.Client, *, bucket: str, prefix: str) -> list[BlobRecord]:
    return [blob_record(blob) for blob in client.list_blobs(bucket, prefix=prefix)]


def load_warning_markers(client: storage.Client, *, bucket: str) -> dict[str, WarningMarker]:
    markers: dict[str, WarningMarker] = {}
    for blob in client.list_blobs(bucket, prefix=WARNING_PREFIX):
        key = blob.name.removeprefix(WARNING_PREFIX).removesuffix(".json")
        if not blob.name.endswith(".json") or not key:
            continue
        generation = object_generation(blob)
        try:
            payload = json.loads(blob.download_as_text(if_generation_match=int(generation)))
        except json.JSONDecodeError:
            payload = None
        state_fields = ("newest_object_name", "newest_generation", "newest_updated")
        if not isinstance(payload, dict) or not all(
            isinstance(payload.get(field), str) and payload[field] for field in state_fields
        ):
            # Invalid evidence cannot authorize deletion. Retain the observed
            # marker generation so a new warning can replace it with a CAS.
            payload = {}
        markers[key] = WarningMarker(
            name=blob.name,
            generation=generation,
            newest_object_name=payload.get("newest_object_name", ""),
            newest_generation=payload.get("newest_generation", ""),
            newest_updated=payload.get("newest_updated", ""),
        )
    return markers


def write_warning_marker(
    client: storage.Client,
    *,
    bucket: str,
    unit: ScratchUnit,
    now: dt.datetime,
    existing_marker: WarningMarker | None,
) -> None:
    newest = unit.newest_blob
    payload = {
        "unit": unit.key,
        "prefix": unit.prefix,
        "warned_at": ensure_aware_utc(now).isoformat(),
        "newest_object_name": newest.name,
        "newest_generation": newest.generation,
        "newest_updated": newest.updated.isoformat(),
    }
    blob = client.bucket(bucket).blob(unit.marker_name)
    kwargs = {"if_generation_match": 0}
    if existing_marker is not None:
        kwargs = {"if_generation_match": int(existing_marker.generation)}
    blob.upload_from_string(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        content_type="application/json",
        **kwargs,
    )


def delete_blob_record(client: storage.Client, *, bucket: str, blob: BlobRecord) -> None:
    client.bucket(bucket).blob(blob.name).delete(if_generation_match=int(blob.generation))


def delete_warning_marker(
    client: storage.Client,
    *,
    bucket: str,
    marker: WarningMarker | None,
) -> None:
    if marker is None:
        return
    try:
        client.bucket(bucket).blob(marker.name).delete(if_generation_match=int(marker.generation))
    except NotFound:
        return


def append_markdown_summary(path: Path, summary: dict[str, object]) -> None:
    lines = [
        "## Scratch Cleanup Audit",
        "",
        f"- Scratch units scanned: `{summary['unit_count']}`",
        f"- Warning candidates: `{len(summary['warnings'])}`",
        f"- Deletion candidates: `{len(summary['deletions'])}`",
        f"- Objects deleted: `{summary['deleted_object_count']}`",
        f"- Units kept: `{len(summary['kept'])}`",
        f"- Dry run: `{summary['dry_run']}`",
    ]
    for heading, key in (("Warning candidates", "warnings"), ("Deletion candidates", "deletions")):
        items = summary[key]
        if not items:
            continue
        lines.extend(["", f"### {heading}"])
        for item in items[:20]:
            lines.append(f"- `{item['prefix']}`: `{item['reason']}`")
        remaining = len(items) - 20
        if remaining > 0:
            lines.append(f"- plus {remaining} more")
    with path.open("a") as file_obj:
        file_obj.write("\n".join(lines) + "\n")


def run_cleanup(
    *,
    client: storage.Client,
    bucket: str,
    now: dt.datetime,
    warn_age_days: int,
    delete_age_days: int,
    apply_changes: bool,
    summary_path: Path | None = None,
) -> dict[str, object]:
    units = group_scratch_blobs(list_records(client, bucket=bucket, prefix=SCRATCH_PREFIX))
    warning_markers = load_warning_markers(client, bucket=bucket)

    units_by_key = {unit.key: unit for unit in units}
    decisions = [
        classify_unit(
            unit,
            now=now,
            warn_age_days=warn_age_days,
            delete_age_days=delete_age_days,
            warning_marker=warning_markers.get(unit.key),
        )
        for unit in units
    ]

    warnings = [decision for decision in decisions if decision["action"] == "warn"]
    deletions = [decision for decision in decisions if decision["action"] == "delete"]
    kept = [decision for decision in decisions if decision["action"] == "keep"]

    if apply_changes:
        for warning in warnings:
            unit = units_by_key[str(warning["unit"])]
            write_warning_marker(
                client,
                bucket=bucket,
                unit=unit,
                now=now,
                existing_marker=warning_markers.get(unit.key),
            )

        deleted_object_count = 0
        for deletion in deletions:
            unit = units_by_key[str(deletion["unit"])]
            for blob in unit.blobs:
                try:
                    delete_blob_record(client, bucket=bucket, blob=blob)
                    deleted_object_count += 1
                except PreconditionFailed:
                    print(f"[red]Skipped changed object during cleanup:[/red] gs://{bucket}/{blob.name}")
            delete_warning_marker(client, bucket=bucket, marker=warning_markers.get(unit.key))
    else:
        deleted_object_count = 0

    summary = {
        "bucket": bucket,
        "scratch_prefix": SCRATCH_PREFIX,
        "unit_count": len(units),
        "warning_count": len(warnings),
        "deletion_count": len(deletions),
        "deleted_object_count": deleted_object_count,
        "dry_run": not apply_changes,
        "warnings": warnings,
        "deletions": deletions,
        "kept": kept,
    }
    if summary_path is not None:
        append_markdown_summary(summary_path, summary)
    return summary


@app.command("run")
def run_command(
    bucket: str = typer.Option(DEFAULT_BUCKET, help="Shared datasets bucket name."),
    warn_age_days: int = typer.Option(DEFAULT_WARN_AGE_DAYS, min=1, help="Warn when the newest object in a scratch unit is this old."),
    delete_age_days: int = typer.Option(
        DEFAULT_DELETE_AGE_DAYS,
        min=1,
        help="Delete stale scratch units after this age, but only after a matching warning marker.",
    ),
    apply_changes: bool = typer.Option(False, "--apply/--dry-run", help="Apply warning markers and deletions."),
    summary_path: Optional[Path] = typer.Option(None, help="Append a Markdown summary to this path."),
) -> None:
    """Audit scratch units using the age-based abandonment policy."""
    if warn_age_days >= delete_age_days:
        raise typer.BadParameter("warn-age-days must be less than delete-age-days")
    summary = run_cleanup(
        client=get_client(),
        bucket=bucket,
        now=dt.datetime.now(dt.UTC),
        warn_age_days=warn_age_days,
        delete_age_days=delete_age_days,
        apply_changes=apply_changes,
        summary_path=summary_path,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    app()

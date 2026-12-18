"""Release index helpers for shared dataset version history."""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from google.api_core.exceptions import NotFound, PreconditionFailed

from ingestion.common import translation_source as translation_csv
from ingestion.common.group_search import SUFFIX as SEARCH_SUFFIX

SCHEMA_VERSION = 1
RELEASE_INDEX_PREFIX = "_catalog/releases"
RELEASE_INDEX_CONTENT_TYPE = "application/json"
INDEX_LOAD_STATUS = "Firestore metadata serving is inactive"
INDEX_STATUS_MODE = "inactive_firestore_serving"

FORMAT_EXTENSIONS = {
    SEARCH_SUFFIX: "search",
    ".metadata.ndjson.gz": "metadata",
    ".schema.json": "schema",
    ".manifest.json": "manifest",
    ".fgb": "fgb",
    ".pmtiles": "pmtiles",
    ".geojson": "geojson",
    ".ndgeojson": "ndgeojson",
    translation_csv.SUFFIX: translation_csv.FORMAT,
    ".csv": "csv",
    ".tif": "cog",
    ".tiff": "cog",
}
LOCALIZED_METADATA_RE = re.compile(r"\.metadata\.(?P<locale>[a-z]{2,3}(?:_[a-z0-9]{2,8})*)\.ndjson\.gz$")


class ReleaseIndexError(RuntimeError):
    """Raised when a release index cannot be read, merged, or written."""


def normalize_sha256(value: Any, *, label: str) -> str:
    """Translate stored artifact hash notation to the index's plain digest."""
    if not isinstance(value, str) or not re.fullmatch(r"(?:sha256:)?[0-9a-fA-F]{64}", value):
        raise ReleaseIndexError(f"{label}: sha256 must contain exactly 64 hexadecimal characters (optional sha256: prefix)")
    return value.removeprefix("sha256:").lower()


@dataclass(frozen=True)
class LoadedReleaseIndex:
    payload: dict[str, Any]
    generation: int | None


def release_index_object(asset_slug: str) -> str:
    return f"{RELEASE_INDEX_PREFIX}/{asset_slug}.json"


def release_index_uri(bucket_name: str, asset_slug: str) -> str:
    return f"gs://{bucket_name}/{release_index_object(asset_slug)}"


def utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def empty_release_index(asset_slug: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "asset_slug": asset_slug,
        "updated_at": "",
        "latest_release": None,
        "latest_run": None,
        "releases": [],
    }


def coerce_release_index(payload: dict[str, Any] | None, asset_slug: str) -> dict[str, Any]:
    if payload is None:
        return empty_release_index(asset_slug)
    index = copy.deepcopy(payload)
    if not isinstance(index, dict):
        raise ReleaseIndexError("release index payload must be a JSON object")
    if index.get("schema_version") != SCHEMA_VERSION:
        raise ReleaseIndexError(f"unsupported release index schema_version: {index.get('schema_version')!r}")
    if index.get("asset_slug") != asset_slug:
        raise ReleaseIndexError(f"release index asset_slug does not match {asset_slug!r}")
    index.setdefault("updated_at", "")
    index.setdefault("latest_release", None)
    index.setdefault("latest_run", None)
    releases = index.setdefault("releases", [])
    if not isinstance(releases, list):
        raise ReleaseIndexError("release index releases must be a list")
    for release in [*releases, index["latest_release"]]:
        if release is not None:
            for entry in release.get("files", []):
                if "sha256" in entry:
                    entry["sha256"] = normalize_sha256(entry["sha256"], label=entry.get("path", "release file"))
    return index


def load_release_index(bucket: Any, asset_slug: str) -> LoadedReleaseIndex:
    blob = bucket.blob(release_index_object(asset_slug))
    try:
        blob.reload()
    except NotFound:
        return LoadedReleaseIndex(empty_release_index(asset_slug), None)
    payload = json.loads(blob.download_as_text())
    return LoadedReleaseIndex(coerce_release_index(payload, asset_slug), int(blob.generation))


def write_release_index(
    bucket: Any,
    asset_slug: str,
    payload: dict[str, Any],
    *,
    generation: int | None,
) -> dict[str, Any]:
    index = coerce_release_index(payload, asset_slug)
    blob = bucket.blob(release_index_object(asset_slug))
    blob.metadata = {"asset_slug": asset_slug}
    blob.upload_from_string(
        json.dumps(index, indent=2, sort_keys=True) + "\n",
        content_type=RELEASE_INDEX_CONTENT_TYPE,
        if_generation_match=generation if generation is not None else 0,
    )
    blob.reload()
    return {
        "path": f"gs://{bucket.name}/{blob.name}",
        "generation": int(blob.generation),
        "size": int(blob.size or 0),
    }


def update_release_index(
    bucket: Any,
    asset_slug: str,
    updater: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    max_attempts: int = 2,
) -> dict[str, Any]:
    last_error: Exception | None = None
    for _attempt in range(max_attempts):
        loaded = load_release_index(bucket, asset_slug)
        next_payload = updater(loaded.payload)
        try:
            return write_release_index(bucket, asset_slug, next_payload, generation=loaded.generation)
        except PreconditionFailed as exc:
            last_error = exc
    raise ReleaseIndexError(f"release index changed while updating {asset_slug}") from last_error


def infer_format(path: str) -> str:
    lowered = path.lower()
    if LOCALIZED_METADATA_RE.search(lowered):
        return "metadata"
    for suffix, format_name in FORMAT_EXTENSIONS.items():
        if lowered.endswith(suffix):
            return format_name
    return "unknown"


def metadata_locale_from_path(path: str) -> str:
    match = LOCALIZED_METADATA_RE.search(path.lower())
    return match.group("locale") if match else ""


def path_from_info(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("path") or "")
    if isinstance(value, str):
        return value
    return ""


def blob_file_entry(
    value: Any,
    *,
    sha256_by_format: dict[str, str] | None = None,
    sha256_by_path: dict[str, str] | None = None,
) -> dict[str, Any]:
    if isinstance(value, str):
        value = {"path": value}
    if not isinstance(value, dict):
        raise ReleaseIndexError("release path entries must be JSON objects")
    path = path_from_info(value)
    if not path:
        raise ReleaseIndexError("release path entry is missing path")
    format_name = "search" if path.lower().endswith(SEARCH_SUFFIX) else str(value.get("format") or infer_format(path))
    entry: dict[str, Any] = {
        "path": path,
        "format": format_name,
    }
    locale = metadata_locale_from_path(path)
    if locale:
        entry["role"] = "metadata"
        entry["locale"] = locale
    for key in ("generation", "size", "content_type"):
        if value.get(key) is not None:
            entry[key] = value[key]
    checksum_key = f"metadata_{locale}" if locale else format_name
    if format_name == translation_csv.FORMAT and path.endswith(translation_csv.SUFFIX):
        checksum_key = "csv"
    checksums = {
        normalize_sha256(source[key], label=path)
        for source, key in (
            (value, "sha256"),
            (sha256_by_path or {}, path),
            (sha256_by_format or {}, checksum_key),
        )
        if key in source
    }
    if len(checksums) > 1:
        raise ReleaseIndexError(f"conflicting SHA-256 declarations for {path}")
    if checksums:
        entry["sha256"] = checksums.pop()
    return entry


def sha256_by_format(record: dict[str, Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    raw_sha = record.get("sha256")
    if isinstance(raw_sha, dict):
        mapping.update({str(key): normalize_sha256(value, label=f"format {key}") for key, value in raw_sha.items()})
    for artifact in record.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        if artifact.get("path") or artifact.get("release_uri"):
            # Path-scoped artifacts belong in sha256_by_path: localized sidecars
            # and translation sources can share their canonical file's format.
            continue
        format_name = str(artifact.get("format") or "")
        sha = artifact.get("sha256")
        if format_name and "sha256" in artifact:
            sha = normalize_sha256(sha, label=f"format {format_name}")
            if mapping.get(format_name) and mapping[format_name] != sha:
                raise ReleaseIndexError(f"conflicting SHA-256 declarations for format {format_name}")
            mapping[format_name] = sha
    return mapping


def sha256_by_path(record: dict[str, Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for artifact in record.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        path = str(artifact.get("path") or artifact.get("release_uri") or "")
        sha = artifact.get("sha256")
        if path and "sha256" in artifact:
            sha = normalize_sha256(sha, label=path)
            if mapping.get(path) and mapping[path] != sha:
                raise ReleaseIndexError(f"conflicting SHA-256 declarations for {path}")
            mapping[path] = sha
    return mapping


def files_from_run_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    by_format = sha256_by_format(record)
    by_path = sha256_by_path(record)
    files: list[dict[str, Any]] = []
    release_paths = record.get("release_paths")
    if not isinstance(release_paths, list):
        raise ReleaseIndexError("successful run record is missing release_paths")
    for value in release_paths:
        files.append(blob_file_entry(value, sha256_by_format=by_format, sha256_by_path=by_path))
    if not files:
        raise ReleaseIndexError("successful run record release_paths must not be empty")
    return sorted(files, key=lambda item: (item.get("format", ""), item.get("path", "")))


def canonical_metadata_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    for file_entry in files:
        if str(file_entry.get("format") or file_entry.get("role") or "") != "metadata":
            continue
        path = str(file_entry.get("path") or "")
        if file_entry.get("locale") or metadata_locale_from_path(path):
            continue
        return file_entry
    return None


def _search_pair(files: list[dict[str, Any]], slug: str, date: str) -> tuple[dict, dict]:
    """Only a finalized run can attest to both sides of this join."""
    searches = [f for f in files if f["format"] == "search"]
    sources = [f for f in files if f["format"] == "metadata" and not f.get("locale")]
    if len(searches) != 1 or len(sources) != 1:
        raise ReleaseIndexError("search requires one search file and one canonical metadata file")
    search, source = searches[0], sources[0]
    base = source["path"].removesuffix(".metadata.ndjson.gz")
    if (not slug or not base.endswith(f"/{slug}/releases/{date}/{slug}") or source["path"] != base + ".metadata.ndjson.gz"
            or search["path"] != base + SEARCH_SUFFIX):
        raise ReleaseIndexError("search and canonical metadata must belong to the same asset release")
    for entry in (source, search):
        if (not entry.get("sha256") or type(entry.get("size")) is not int or entry["size"] <= 0
                or not re.fullmatch(r"[1-9][0-9]*", str(entry.get("generation")))):
            raise ReleaseIndexError(f"search requires generation, size and SHA-256 for {entry['path']}")
    return search, source


def _unrecorded_files(entries: list[dict[str, Any]], seen: set[str]) -> list[dict[str, Any]]:
    """Blob listings can discover ordinary files but cannot establish search membership."""
    files = []
    for entry in entries:
        if entry["path"] in seen:
            continue
        if entry["format"] == "search":
            logging.warning("Withholding unpaired search file %s", entry["path"])
        else:
            files.append(entry)
    return files


def release_file_for_format(files: list[dict[str, Any]], format_name: str) -> dict[str, Any] | None:
    for file_entry in files:
        if str(file_entry.get("format") or file_entry.get("role") or "") == format_name:
            return file_entry
    return None


def index_status_policy_for_release(files: list[dict[str, Any]], release: str) -> dict[str, Any] | None:
    metadata_entry = canonical_metadata_file(files)
    if not metadata_entry or not release_file_for_format(files, "schema") or not release_file_for_format(files, "manifest"):
        return None
    return {
        "mode": INDEX_STATUS_MODE,
        "path": None,
    }


def add_index_status_policy(release_entry: dict[str, Any]) -> dict[str, Any]:
    files = release_entry.get("files")
    release = str(release_entry.get("date") or "")
    if not isinstance(files, list) or not release:
        return release_entry
    policy = index_status_policy_for_release(files, release)
    if policy:
        release_entry["index_load_status"] = INDEX_LOAD_STATUS
        release_entry["index_status_policy"] = policy
    return release_entry


def normalize_rebuild_run_record(record: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize historical run records enough for release-index rebuilds."""
    if not isinstance(record, dict):
        return None
    normalized = copy.deepcopy(record)

    if normalized.get("schema_version") != SCHEMA_VERSION:
        if normalized.get("record_version") is None:
            return None
        normalized["schema_version"] = SCHEMA_VERSION

    release_date = str(
        normalized.get("release_date")
        or normalized.get("run_date")
        or normalized.get("target_release_date")
        or ""
    )
    if not release_date:
        return None
    normalized["release_date"] = release_date

    if "row_count" not in normalized and "rows" in normalized:
        normalized["row_count"] = normalized.get("rows")

    if not normalized.get("source_version"):
        source_version = (
            normalized.get("source_filename")
            or normalized.get("source_fingerprint_hash")
            or normalized.get("source")
            or ""
        )
        if source_version:
            normalized["source_version"] = str(source_version)

    return normalized


def run_record_path(record: dict[str, Any], run_record_info: dict[str, Any] | None = None) -> str:
    if run_record_info and run_record_info.get("path"):
        return str(run_record_info["path"])
    nested = record.get("run_record")
    if isinstance(nested, dict) and nested.get("path"):
        return str(nested["path"])
    return ""


def run_entry_from_record(
    record: dict[str, Any],
    *,
    run_record_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if record.get("schema_version") != SCHEMA_VERSION:
        raise ReleaseIndexError(f"unsupported run record schema_version: {record.get('schema_version')!r}")
    release_date = str(record.get("release_date") or "")
    if not release_date:
        raise ReleaseIndexError("run record is missing release_date")
    entry: dict[str, Any] = {
        # The day the job ran. Records without run_date predate the split and
        # carry the attempt date as release_date (WDPA check-ins, old history).
        "date": str(record.get("run_date") or release_date),
        "status": str(record.get("status") or ""),
        "source_version": str(record.get("source_version") or ""),
        "reason": str(record.get("reason") or ""),
        "release_path": str(record.get("release_path") or ""),
        "run_record_path": run_record_path(record, run_record_info),
        "rows": record.get("row_count"),
    }
    if record.get("identity_contract"):
        entry["identity_contract"] = record["identity_contract"]
    return {key: value for key, value in entry.items() if value not in ("", None)}


def release_entry_from_record(
    record: dict[str, Any],
    *,
    run_record_info: dict[str, Any] | None = None,
    access_tier: str | None = None,
) -> dict[str, Any]:
    if record.get("schema_version") != SCHEMA_VERSION:
        raise ReleaseIndexError(f"unsupported run record schema_version: {record.get('schema_version')!r}")
    if record.get("status") != "success":
        raise ReleaseIndexError("only successful run records can produce release entries")
    if "row_count" not in record:
        raise ReleaseIndexError("successful run record is missing row_count")
    release_date = str(record.get("release_date") or "")
    if not release_date:
        raise ReleaseIndexError("successful run record is missing release_date")
    files = files_from_run_record(record)
    if any(f["format"] == "search" for f in files):
        if access_tier != "public":
            raise ReleaseIndexError("search is only available for public assets")
        search, source = _search_pair(files, record.get("asset_slug"), release_date)
        search["metadata_generation"] = str(source["generation"])
    entry = {
        "date": release_date,
        "release_path": str(record.get("release_path") or ""),
        "files": files,
        "run_record_path": run_record_path(record, run_record_info),
        "rows": record.get("row_count"),
        "source_version": str(record.get("source_version") or ""),
    }
    if record.get("identity_contract"):
        entry["identity_contract"] = record["identity_contract"]
    return add_index_status_policy(entry)


def merge_latest_run(
    index: dict[str, Any],
    run_entry: dict[str, Any],
    *,
    updated_at: str | None = None,
) -> dict[str, Any]:
    merged = coerce_release_index(index, str(index.get("asset_slug") or ""))
    merged["latest_run"] = copy.deepcopy(run_entry)
    merged["updated_at"] = updated_at or utc_now_iso()
    return merged


def merge_successful_release(
    index: dict[str, Any],
    release_entry: dict[str, Any],
    *,
    latest_run: dict[str, Any] | None = None,
    updated_at: str | None = None,
) -> dict[str, Any]:
    merged = copy.deepcopy(index)
    release_date = release_entry.get("date")
    if not release_date:
        raise ReleaseIndexError("release entry is missing date")
    if any(f.get("format") == "search" for f in release_entry.get("files", [])):
        _search_pair(release_entry["files"], index["asset_slug"], release_date)
    releases = [
        copy.deepcopy(item)
        for item in merged.get("releases", [])
        if item.get("date") != release_date
    ]
    releases.append(copy.deepcopy(release_entry))
    releases.sort(key=lambda item: str(item.get("date") or ""), reverse=True)
    merged["releases"] = releases
    merged["latest_release"] = copy.deepcopy(releases[0]) if releases else None
    merged["latest_run"] = copy.deepcopy(latest_run) if latest_run else run_entry_from_release(release_entry)
    merged["updated_at"] = updated_at or utc_now_iso()
    return coerce_release_index(merged, str(index.get("asset_slug") or ""))


def run_entry_from_release(release_entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "date": release_entry.get("date"),
        "status": "success",
        "source_version": release_entry.get("source_version", ""),
        "release_path": release_entry.get("release_path", ""),
        "run_record_path": release_entry.get("run_record_path", ""),
        "rows": release_entry.get("rows"),
    }


def record_successful_release(
    bucket: Any,
    asset_slug: str,
    record: dict[str, Any],
    *,
    run_record_info: dict[str, Any] | None = None,
    access_tier: str | None = None,
) -> dict[str, Any]:
    release_entry = release_entry_from_record(record, run_record_info=run_record_info, access_tier=access_tier)
    latest_run = run_entry_from_record(record, run_record_info=run_record_info)

    def updater(index: dict[str, Any]) -> dict[str, Any]:
        return merge_successful_release(index, release_entry, latest_run=latest_run)

    return update_release_index(bucket, asset_slug, updater)


def record_latest_run(
    bucket: Any,
    asset_slug: str,
    record: dict[str, Any],
    *,
    run_record_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    latest_run = run_entry_from_record(record, run_record_info=run_record_info)

    def updater(index: dict[str, Any]) -> dict[str, Any]:
        return merge_latest_run(index, latest_run)

    return update_release_index(bucket, asset_slug, updater)


def split_gs_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("gs://"):
        raise ReleaseIndexError(f"expected gs:// URI, got: {uri}")
    bucket, separator, name = uri[5:].partition("/")
    if not bucket or not separator or not name:
        raise ReleaseIndexError(f"expected gs:// object URI, got: {uri}")
    return bucket, name


def object_name_from_uri(uri: str) -> str:
    return split_gs_uri(uri)[1]


def release_file_entries_from_blobs(bucket_name: str, blobs: list[Any]) -> list[dict[str, Any]]:
    entries = []
    for blob in sorted(blobs, key=lambda item: item.name):
        path = f"gs://{bucket_name}/{blob.name}"
        format_name = infer_format(path)
        entry = {
            "path": path,
            "format": format_name,
            "generation": int(blob.generation),
            "size": int(blob.size or 0),
        }
        metadata = blob.metadata or {}
        checksum_key = "sha256" if "sha256" in metadata else f"{format_name}_sha256"
        if checksum_key in metadata:
            entry["sha256"] = normalize_sha256(metadata[checksum_key], label=path)
        entries.append(entry)
    return entries


def release_date_from_object_name(name: str) -> str:
    parts = name.split("/")
    if "releases" not in parts:
        return ""
    index = parts.index("releases")
    if index + 1 >= len(parts):
        return ""
    return parts[index + 1]


def build_index_from_records(
    *,
    asset_slug: str,
    records: list[tuple[dict[str, Any], dict[str, Any] | None]],
    access_tier: str | None = None,
) -> dict[str, Any]:
    index = empty_release_index(asset_slug)
    latest_run: dict[str, Any] | None = None
    for record, run_record_info in sorted(records, key=lambda item: str(item[0].get("release_date") or "")):
        run_entry = run_entry_from_record(record, run_record_info=run_record_info)
        if run_entry and (not latest_run or str(run_entry.get("date", "")) >= str(latest_run.get("date", ""))):
            latest_run = run_entry
        if record.get("status") == "success":
            index = merge_successful_release(
                index,
                release_entry_from_record(record, run_record_info=run_record_info, access_tier=access_tier),
                latest_run=run_entry,
            )
    if latest_run:
        index = merge_latest_run(index, latest_run)
    return index


def asset_root_from_catalog_row(row: dict[str, str]) -> tuple[str, str]:
    canonical_path = row.get("canonical_path", "")
    bucket_name, object_name = split_gs_uri(canonical_path)
    if "/latest/" not in object_name:
        raise ReleaseIndexError(f"catalog canonical_path must contain /latest/: {canonical_path}")
    return bucket_name, object_name.split("/latest/", 1)[0]


def canonical_format_from_catalog_row(row: dict[str, str]) -> str:
    return str(row.get("canonical_format") or infer_format(row.get("canonical_path", "")))


def has_canonical_release_file(entries: list[dict[str, Any]], canonical_format: str) -> bool:
    return any(str(entry.get("format") or "") == canonical_format for entry in entries)


def rebuild_index_from_bucket(bucket: Any, row: dict[str, str]) -> dict[str, Any]:
    asset_slug = row["asset_slug"]
    bucket_name, asset_root = asset_root_from_catalog_row(row)
    if bucket_name != bucket.name:
        raise ReleaseIndexError(f"catalog bucket {bucket_name!r} does not match client bucket {bucket.name!r}")
    canonical_format = canonical_format_from_catalog_row(row)

    releases_by_date: dict[str, list[Any]] = {}
    for blob in bucket.list_blobs(prefix=f"{asset_root}/releases/"):
        release_date = release_date_from_object_name(blob.name)
        if release_date:
            releases_by_date.setdefault(release_date, []).append(blob)

    records: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    successful_run_dates: set[str] = set()
    for blob in bucket.list_blobs(prefix=f"{asset_root}/runs/"):
        if not blob.name.endswith(".json"):
            continue
        try:
            record = json.loads(blob.download_as_text())
        except (json.JSONDecodeError, NotFound):
            continue
        record = normalize_rebuild_run_record(record)
        if record is None:
            continue
        run_date = str(record.get("release_date") or "")
        if not run_date:
            continue
        if record.get("status") == "success":
            successful_run_dates.add(run_date)
            release_entries = release_file_entries_from_blobs(
                bucket.name,
                releases_by_date.get(run_date, []),
            )
            release_entry_by_path = {entry["path"]: entry for entry in release_entries}
            if record.get("release_paths"):
                merged_release_paths = []
                seen_release_paths = set()
                recorded = files_from_run_record(record)
                if any(f["format"] == "search" for f in recorded):
                    # Merging live fields first could pair an old digest with a new generation.
                    try:
                        if row.get("access_tier") != "public" or record.get("asset_slug") != asset_slug:
                            raise ReleaseIndexError("missing matching public asset")
                        for member in _search_pair(recorded, asset_slug, run_date):
                            live = release_entry_by_path.get(member["path"])
                            if (not live or str(live["generation"]) != str(member["generation"])
                                    or live["size"] != member["size"]
                                    or (live.get("sha256") and live["sha256"] != member["sha256"])):
                                raise ReleaseIndexError(f"changed or missing {member['path']}")
                    except ReleaseIndexError as exc:
                        logging.warning("Withholding search for %s/%s: %s", asset_slug, run_date, exc)
                        seen_release_paths.update(f["path"] for f in recorded if f["format"] == "search")
                        recorded = [f for f in recorded if f["format"] != "search"]
                for file_entry in recorded:
                    path = file_entry["path"]
                    blob_entry = release_entry_by_path.get(path, {})
                    if (
                        file_entry.get("generation") == blob_entry.get("generation")
                        and file_entry.get("sha256")
                        and blob_entry.get("sha256")
                        and file_entry["sha256"] != blob_entry["sha256"]
                    ):
                        raise ReleaseIndexError(f"conflicting SHA-256 declarations for {path}")
                    merged_release_paths.append({**file_entry, **blob_entry})
                    seen_release_paths.add(path)
                merged_release_paths.extend(_unrecorded_files(release_entries, seen_release_paths))
                record["release_paths"] = merged_release_paths
            else:
                record["release_paths"] = _unrecorded_files(release_entries, set())
            # Checksums were reconciled before any live generation updates.
            # The resolved path entries now own the indexed object identities.
            record.pop("sha256", None)
            record.pop("artifacts", None)
        records.append(
            (
                record,
                {
                    "path": f"gs://{bucket.name}/{blob.name}",
                    "generation": int(blob.generation),
                    "size": int(blob.size or 0),
                },
            )
        )
    for release_date, blobs in releases_by_date.items():
        if release_date in successful_run_dates:
            continue
        release_entries = _unrecorded_files(release_file_entries_from_blobs(bucket.name, blobs), set())
        if canonical_format and not has_canonical_release_file(release_entries, canonical_format):
            continue
        records.append(
            (
                {
                    "schema_version": SCHEMA_VERSION,
                    "release_date": release_date,
                    "status": "success",
                    "release_path": f"gs://{bucket.name}/{asset_root}/releases/{release_date}/",
                    "release_paths": release_entries,
                    "row_count": None,
                },
                None,
            )
        )
    return build_index_from_records(asset_slug=asset_slug, records=records, access_tier=row.get("access_tier"))

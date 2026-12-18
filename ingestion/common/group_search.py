"""Build a release-bound group search projection from canonical feature metadata."""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import io
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ingestion.common import release_feature_model as model

SUFFIX = ".search.json.gz"
CONTENT_TYPE = "application/gzip"
LABELS = {"area": "Area", "site": "Site", "metadata_group": "Coral group"}


def is_search_path(slug: str, relative: str) -> bool:
    directory, _, name = relative.rpartition("/")
    return name == slug + SUFFIX and (
        directory == "latest" or re.fullmatch(r"releases/\d{4}-\d{2}-\d{2}", directory) is not None
    )


def profile(slug: str) -> dict[str, Any]:
    from scripts import catalog_docs

    if not isinstance(slug, str) or not catalog_docs.SLUG_RE.fullmatch(slug):
        raise ValueError("invalid search asset slug")
    path = catalog_docs.REPO_ROOT / "docs" / "assets" / f"{slug}.md"
    doc, _ = catalog_docs.split_frontmatter(path.read_text(encoding="utf-8"), path)
    if doc.get("asset_slug") != slug or doc.get("access_tier") != "public":
        raise ValueError("group search requires a matching public asset")
    metadata = doc.get("feature_metadata")
    config = metadata.get("group_search") if isinstance(metadata, dict) else None
    if not isinstance(config, dict) or not isinstance(config.get("kind"), str) or config["kind"] not in LABELS:
        raise ValueError(f"{slug} has no valid group_search declaration")
    fields = ("group_by", "member_id", "polygon_type")
    lists = ("names", "sovereign", "territory", "exclude")
    if config.keys() - {"kind", *fields, *lists}:
        raise ValueError(f"{slug} has unknown group_search options")
    for key in fields:
        if key in config or key == "group_by":
            _text(config.get(key), key)
    for key in lists:
        if key not in config and key != "names":
            continue
        values = config.get(key)
        if (
            not isinstance(values, list)
            or not values
            or (key in ("sovereign", "territory") and len(values) != 2)
        ):
            raise ValueError(f"invalid group_search.{key}")
        for value in values:
            _text(value, key)
    return config


def _trim(value: Any, field_name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"expected text for {field_name}")
    # JavaScript trim() also removes a byte order mark at either end.
    return re.sub(r"^[\s\ufeff]+|[\s\ufeff]+$", "", value) if "\ufeff" in value else value.strip()


def _text(value: Any, field_name: str) -> str:
    value = _trim(value, field_name)
    if not value:
        raise ValueError(f"expected nonempty text for {field_name}")
    return value


def _identifier(value: Any, key: str) -> str:
    if type(value) is int or (isinstance(value, float) and value.is_integer()):
        return str(int(value))
    return _text(value, key)


def _fold_id(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


@dataclass
class _Group:
    features: list[str] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    primary: set[str] = field(default_factory=set)
    member_ids: set[str] = field(default_factory=set)
    countries: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    polygon_type: str = ""

    def render(self, key: str, kind: str) -> dict[str, Any]:
        label = next(iter(self.primary)) if len(self.primary) == 1 else f"{LABELS[kind]} {key}"
        result = {
            "group_id": key,
            "label": label,
            "feature_ids": sorted(self.features),
            "aliases": sorted(self.names - {label}),
        }
        if self.member_ids:
            result["member_ids"] = sorted(self.member_ids)
        if self.polygon_type:
            result["polygon_type"] = self.polygon_type
        for role, pairs in self.countries.items():
            # A later slot can repeat a territory with its code missing.
            coded_names = {name for name, code in pairs if code}
            result[role] = [
                {k: v for k, v in (("name", name), ("code", code)) if v}
                for name, code in sorted(pairs)
                if code or name not in coded_names
            ]
        return result


def build_search(metadata: bytes, manifest: dict[str, Any]) -> dict[str, Any]:
    """Verify the exact compressed input and project each record during validation."""
    slug, release = manifest["asset_slug"], manifest["release"]
    config = profile(slug)
    if dt.date.fromisoformat(release).isoformat() != release:
        raise ValueError("invalid search release")
    artifacts = model.validate_release_manifest(manifest, expected_asset_slug=slug, expected_release=release)
    source = artifacts["metadata"]
    digest = model.sha256_hex(metadata)
    if (
        not source["path"].endswith(f"/{slug}/releases/{release}/{slug}.metadata.ndjson.gz")
        or source["sha256"].removeprefix("sha256:") != digest
    ):
        raise ValueError("search input does not match canonical metadata")
    by = config["group_by"]
    names = config["names"]
    required = {by, *names}
    required.update(config[k] for k in ("member_id", "polygon_type") if k in config)
    for dimension in ("sovereign", "territory"):
        required.update(prefix + slot for prefix in config.get(dimension, []) for slot in "123")
    missing = required - {f["name"] for f in manifest["schema"]["fields"] if f.get("projectable", True)}
    if missing:
        raise ValueError(f"missing or non-projectable group search fields: {sorted(missing)}")
    validation = manifest.get("validation") or {}
    if validation.get("valid") is not True or type(validation.get("feature_count")) is not int:
        raise ValueError("search requires a validated release with a feature count")
    excluded = {value.casefold() for value in config.get("exclude", [])}
    groups: dict[str, _Group] = {}
    owners: dict[str, str] = {}

    def project():
        for record in model.read_metadata_sidecar_bytes(metadata):
            if "translation" in record or not isinstance(record.get("properties"), dict):
                raise ValueError("search requires canonical feature properties")
            props = record["properties"]
            key = _identifier(props.get(by), by)
            group = groups.setdefault(key, _Group())
            group.features.append(_text(record.get("feature_id"), "feature_id"))
            if member := config.get("member_id"):
                identifier = _identifier(props.get(member), member)
                if owners.setdefault(_fold_id(identifier), key) != key:
                    raise ValueError(f"conflicting {member} membership for {identifier}")
                group.member_ids.add(identifier)
            labels = [v for name in names if (v := _trim(props.get(name), name)) and v.casefold() not in excluded]
            if labels:
                group.names.update(labels)
                group.primary.add(labels[0])
            if polygon := config.get("polygon_type"):
                value = _trim(props.get(polygon), polygon)
                if value:
                    if group.polygon_type and group.polygon_type != value:
                        raise ValueError(f"conflicting {polygon} for group {key}")
                    group.polygon_type = value
            for dimension, role in (("sovereign", "sovereigns"), ("territory", "territories")):
                if dimension not in config:
                    continue
                name, code = config[dimension]
                for slot in ("1", "2", "3"):
                    pair = (_trim(props.get(name + slot), name), _trim(props.get(code + slot), code))
                    if any(pair):
                        group.countries.setdefault(role, set()).add(pair)
            yield record

    result = model.validate_sidecar_records(project(), expected_asset_slug=slug, expected_release=release)
    if not result.valid:
        raise ValueError("; ".join(result.errors))
    if not result.feature_count or result.feature_count != validation["feature_count"]:
        raise ValueError("search membership count differs from the release manifest")
    if len({_fold_id(key) for key in groups}) != len(groups):
        raise ValueError("ambiguous group IDs after case folding")
    payload = {
        "schema_version": 1,
        "asset_slug": slug,
        "release": release,
        "metadata_sha256": digest,
        "group_by": by,
        "kind": config["kind"],
        "groups": [group.render(key, config["kind"]) for key, group in sorted(groups.items())],
    }
    if contract := manifest["identity"].get("contract_id"):
        payload["identity_contract"] = contract
    return payload


def encode_search(payload: dict[str, Any]) -> bytes:
    return gzip.compress(model.canonical_json(payload).encode(), compresslevel=6, mtime=0)


def verify_search(metadata: bytes, manifest: dict[str, Any], data: bytes) -> str:
    """Verify the projection independently of the local gzip implementation and return its dated URI."""
    payload = build_search(metadata, manifest)
    source = next(a for a in manifest["artifacts"] if (a.get("role") or a["format"]) == "metadata")
    entry = next((a for a in manifest["artifacts"] if a.get("role") == "search"), None)
    if (
        not entry
        or entry.get("format") != "search"
        or entry["path"] != source["path"].removesuffix(".metadata.ndjson.gz") + SUFFIX
        or entry.get("size") != len(data)
        or entry["sha256"].removeprefix("sha256:") != model.sha256_hex(data)
    ):
        raise ValueError("manifest search entry does not match prepared artifact")
    expected = model.canonical_json(payload).encode()
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        if stream.read(len(expected) + 1) != expected:
            raise ValueError("search projection differs from canonical metadata")
    return entry["path"]


def verify_run(run: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Check both prepared hashes before destination generations are assigned."""
    from ingestion.common.release_index import files_from_run_record

    if (
        run.get("schema_version") != 1
        or run.get("status") != "success"
        or run.get("asset_slug") != manifest["asset_slug"]
        or run.get("release_date") != manifest["release"]
        or run.get("row_count") != manifest["validation"]["feature_count"]
        or run.get("identity_contract") != manifest["identity"].get("contract_id")
    ):
        raise ValueError("search run record does not match this release")
    files = files_from_run_record(run)
    for role in ("metadata", "search"):
        artifact = next(a for a in manifest["artifacts"] if (a.get("role") or a["format"]) == role)
        matches = [f for f in files if f["format"] == role and not f.get("locale")]
        if (
            len(matches) != 1
            or matches[0]["path"] != artifact["path"]
            or matches[0].get("sha256") != artifact["sha256"].removeprefix("sha256:")
        ):
            raise ValueError(f"run record and manifest disagree on {role}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True, help="Canonical .metadata.ndjson.gz")
    parser.add_argument("--manifest", type=Path, required=True, help="Matching local release manifest")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--prepare", action="store_true", help="Also write a prepared manifest with the search artifact"
    )
    parser.add_argument(
        "--run-record", type=Path, help="Include search in a local successful run template with --prepare"
    )
    args = parser.parse_args()
    if args.run_record and not args.prepare:
        parser.error("--run-record requires --prepare")
    manifest = json.loads(args.manifest.read_bytes())
    payload = build_search(args.metadata.read_bytes(), manifest)
    slug = payload["asset_slug"]
    data = encode_search(payload)
    sha = model.sha256_hex(data)
    groups = payload["groups"]
    fallback = LABELS[payload["kind"]]
    review = [g for g in groups if g["label"] == f"{fallback} {g['group_id']}"]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output = args.output_dir / (slug + SUFFIX)
    if args.prepare:
        source = next(a for a in manifest["artifacts"] if (a.get("role") or a["format"]) == "metadata")
        path = source["path"].removesuffix(".metadata.ndjson.gz") + SUFFIX
        manifest["artifacts"] = [a for a in manifest["artifacts"] if (a.get("role") or a["format"]) != "search"]
        manifest["artifacts"].append(
            {"role": "search", "format": "search", "path": path, "size": len(data), "sha256": sha}
        )
        if args.run_record:
            run = json.loads(args.run_record.read_bytes())
            run["release_paths"].append({"path": path, "size": len(data), "sha256": sha})
            if "identity_contract" in payload:
                run.setdefault("identity_contract", payload["identity_contract"])
            verify_run(run, manifest)
            (args.output_dir / f"{payload['release']}.json").write_text(
                json.dumps(run, indent=2, sort_keys=True) + "\n"
            )
        (args.output_dir / f"{slug}.manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n"
        )
    output.write_bytes(data)
    print(
        json.dumps(
            {
                "path": str(output),
                "release": payload["release"],
                "sha256": sha,
                "size": len(data),
                "features": manifest["validation"]["feature_count"],
                "groups": len(groups),
                "ambiguous_labels": [g["group_id"] for g in review if g["aliases"]],
                "unnamed_groups": [g["group_id"] for g in review if not g["aliases"]],
            }
        )
    )


if __name__ == "__main__":
    main()

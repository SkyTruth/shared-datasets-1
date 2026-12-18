#!/usr/bin/env python3
"""Workflow-step commands for the approved dataset mutation workflows.

Each subcommand replaces an inline Python block previously embedded in
`.github/workflows/publish-dataset.yml` or
`.github/workflows/dataset-breaking-change-alert.yml`.

The module is stdlib-only at import time because several steps run on the
runner's system Python before `uv sync`. The `promote` subcommand imports the
GCS client stack lazily and must run under `uv run`.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import urllib.parse
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import catalog_csv
from ingestion.common import group_search
from ingestion.common.identity_reset import ASSET_ROOTS, require_unmanaged_target
from ingestion.common.publication import is_protocol_namespace, require, split_uri

CATALOG_CSV_PATH = str(catalog_csv.DEFAULT_CATALOG_CSV)
SCHEMA_SUFFIXES = {".fgb", ".geojson", ".ndgeojson", ".csv"}
BREAKING_ALERT_MARKER_PREFIX = "shared-datasets-breaking-alert"
CATALOG_ROW_FILES = (
    ("current-catalog-row.json", "--current-catalog-row-json"),
    ("proposed-catalog-row.json", "--proposed-catalog-row-json"),
)
SCHEMA_RESULTS_DIR = "schema-results"


def bucket_name() -> str:
    return os.environ["SHARED_DATASETS_BUCKET"]


def repository() -> str:
    return os.environ["GITHUB_REPOSITORY"]


def load_plan(plan_json: str) -> dict[str, Any]:
    return json.loads(pathlib.Path(plan_json).read_text())


def require_unmanaged_plan(plan: dict[str, Any]) -> None:
    """Reject the entire plan before any item can mutate managed publication."""
    uris = [item["destination_uri"] for item in plan.get("promotions", [])]
    uris.extend(item["uri"] for item in plan.get("deletions", []))
    for uri in uris:
        _bucket, name = split_uri(uri)
        from ingestion.common.source_quality import control_target
        require(not control_target(name), "source-quality control requires its own reviewed resolver")
        require_unmanaged_target(name)
        require(not is_protocol_namespace(name), "publication operational objects require their own executor")


def validate_translation_bundles(plan: dict[str, Any], row: dict[str, str] | None) -> None:
    """A reviewed language edit always replaces a whole prepared bundle."""
    if not row or not row.get("translation_locales"):
        return
    slug = plan["asset_slug"]
    locales = row["translation_locales"].split(";")
    targets = {item["destination_uri"] for item in plan["promotions"]}
    translation_names = {f"{slug}.metadata-translations.csv.gz", f"{slug}.metadata-translations.csv"}
    names = {f"{slug}.metadata.ndjson.gz", *translation_names, f"{slug}.manifest.json",
             *(f"{slug}.metadata.{locale}.ndjson.gz" for locale in locales)}
    directories = {uri.rsplit("/", 1)[0] for uri in targets if uri.rsplit("/", 1)[1] in names}
    for directory in directories:
        required_names = {f"{slug}.manifest.json",
                          *(f"{slug}.metadata.{locale}.ndjson.gz" for locale in locales)}
        missing = sorted(f"{directory}/{name}" for name in required_names if f"{directory}/{name}" not in targets)
        require(not missing, "reviewed translation bundle is incomplete: " + ", ".join(missing))
        require(sum(f"{directory}/{name}" in targets for name in translation_names) == 1,
                "reviewed translation bundle is incomplete or ambiguous: expected one translation source")


def validate_publish_plan(plan):
    require("publication_recovery" not in plan, "owned check-in recovery requires the protected control installer")
    row = catalog_row(plan["asset_slug"])
    for item in plan["promotions"]:
        target = item["destination_uri"]
        if target.endswith(group_search.SUFFIX):
            require(row is not None and row.get("access_tier") == "public", "search requires a public asset")
            root = row["canonical_path"].split("/latest/")[0] + "/"
            require(group_search.is_search_path(plan["asset_slug"], target.removeprefix(root)),
                    "search must belong to the selected asset")
    validate_translation_bundles(plan, row)
    if plan["asset_slug"] in ASSET_ROOTS:
        from ingestion.common.identity_reset import translation_update_release
        translation_update_release(plan, bucket=bucket_name(), locales=row["translation_locales"].split(";") if row and row.get("translation_locales") else [])
        require(not plan.get("release_index_asset_slugs"), "owned translation edits cannot rebuild other release indexes")
    else:
        require_unmanaged_plan(plan)
    return row


def verify_staged_search(plan, client):
    """Check the reviewed release inputs before copying any search bytes."""
    from ingestion.common.release_index import path_from_info
    from scripts.finalize_promoted_release_metadata import manifest_destination_uris, run_record_destination_uris

    targets = {p["destination_uri"]: p for p in plan["promotions"]}
    slug = plan["asset_slug"]

    def read(uri):
        require(uri in targets, f"search bundle is missing {uri}")
        item = targets[uri]
        bucket, name = split_uri(item["source_uri"])
        gen = int(item["source_generation"])
        return client.bucket(bucket).blob(name, generation=gen).download_as_bytes(if_generation_match=gen)

    # Finalization replaces recorded generations with live ones. A correction
    # must not carry the previous search forward under a new metadata generation.
    documents = {uri: json.loads(read(uri)) for uri in run_record_destination_uris(plan) + manifest_destination_uris(plan)}
    for uri, document in documents.items():
        field = "artifacts" if uri.endswith(".manifest.json") else "release_paths"
        for entry in document.get(field) or []:
            path = path_from_info(entry)
            if path.endswith(group_search.SUFFIX) and path not in targets:
                metadata = path.removesuffix(group_search.SUFFIX) + ".metadata.ndjson.gz"
                require(metadata not in targets, f"metadata replacement must include search or remove its reference from {uri}")

    searches = [uri for uri in targets if uri.endswith(group_search.SUFFIX)]
    if not searches:
        return
    dated = [uri for uri in searches if "/releases/" in uri]
    require(len(dated) == 1, "search requires one dated release")
    base = dated[0].removesuffix(group_search.SUFFIX)
    root, tail = base.rsplit("/releases/", 1)
    date = tail.split("/")[0]
    manifest_uri = base + ".manifest.json"
    require(manifest_uri in documents, f"search bundle is missing {manifest_uri}")
    manifest = documents[manifest_uri]
    require(manifest["asset_slug"] == slug and manifest["release"] == date, "search manifest release mismatch")
    data = read(dated[0])
    path = group_search.verify_search(read(base + ".metadata.ndjson.gz"), manifest, data)
    require(path == dated[0], "search manifest belongs to another asset root")
    for uri in searches:
        if uri != dated[0]:
            require(uri == f"{root}/latest/{slug}{group_search.SUFFIX}" and read(uri) == data,
                    "latest search must match the release")
    run_uri = f"{root}/runs/{date}.json"
    require(run_uri in documents, f"search bundle is missing {run_uri}")
    group_search.verify_run(documents[run_uri], manifest)


def promote_owned_translations(plan):
    from types import SimpleNamespace
    import google.auth
    from google.cloud import storage
    from ingestion.common.owned_publication import OwnedGeneratedPublisher
    from ingestion.common.reset_controls import PROJECT, PUBLISHER_ACCOUNT
    from scripts import dataset_mutation_authorization as auth

    auth.require_production_context(dict(os.environ))
    envelope = auth.verified_envelope(auth.GitHub(), pathlib.Path("authorization"), os.environ["EXPECTED_SHA256"], dict(os.environ))
    require(envelope["outcome"] == "mutation" and envelope["document"].get("publish") == plan and "delete" not in envelope["document"],
            "translation update must match the immutable approved publish plan")
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    require(getattr(credentials, "service_account_email", None) == PUBLISHER_ACCOUNT, "approved publisher identity is required")
    identity = auth.identity_digests(envelope)
    publisher = OwnedGeneratedPublisher(storage.Client(project=PROJECT, credentials=credentials), bucket_name(),
        execution_id=identity["proposal_key"], executor_sha=envelope["trusted_executor_sha"], configuration=identity)
    slug = plan["asset_slug"]
    asset = SimpleNamespace(slug=slug, root=ASSET_ROOTS[slug], run_record_object=lambda date: f"{ASSET_ROOTS[slug]}/runs/{date.isoformat()}.json")
    result = publisher.publish_translation_update(asset=asset, plan=plan)
    print(json.dumps(result, indent=2, sort_keys=True))


def plan_asset_slug() -> str:
    """Read the asset slug from the extracted plan file.

    The workflow steps that call this only run when a plan was detected and
    extracted, so a missing plan file is a wiring bug and fails loudly.
    """
    for path in ("publish-plan.json", "delete-plan.json"):
        plan_path = pathlib.Path(path)
        if plan_path.exists():
            return json.loads(plan_path.read_text())["asset_slug"]
    raise RuntimeError("no publish-plan.json or delete-plan.json in the working directory")


def catalog_row(asset_slug: str) -> dict[str, str] | None:
    return catalog_csv.catalog_row(asset_slug)


def is_schema_target(asset_slug: str, destination_uri: str, *, bucket: str, row: dict[str, str] | None) -> bool:
    """Decide whether a promotion destination carries the asset's schema contract.

    `row` is the asset's catalog row (or None when the asset is not in the
    catalog yet). Single owner for a rule that previously existed in five
    inline copies across two workflows.
    """
    prefix = f"gs://{bucket}/"
    if not destination_uri.startswith(prefix):
        return False
    destination_name = destination_uri.removeprefix(prefix)
    filename = destination_name.rsplit("/", 1)[-1]
    suffix = pathlib.Path(filename).suffix.lower()
    if suffix not in SCHEMA_SUFFIXES or not ("/latest/" in destination_name or "/releases/" in destination_name):
        return False
    if row:
        canonical_path = row.get("canonical_path", "")
        canonical_filename = canonical_path.rsplit("/", 1)[-1]
        if destination_uri == canonical_path:
            return True
        if "/latest/" in canonical_path:
            asset_root = canonical_path.split("/latest/", 1)[0]
            if destination_uri.startswith(f"{asset_root}/releases/") and filename == canonical_filename:
                return True
        return False
    return pathlib.Path(filename).stem == asset_slug


def gcs_asset_args(*args: str) -> list[str]:
    return ["uv", "run", "python", "scripts/gcs_asset.py", *args]


def gh_api_json(path: str) -> Any:
    return json.loads(subprocess.check_output(["gh", "api", path], text=True))


def download_promotion_source(promotion: dict[str, Any], dataset_path: pathlib.Path) -> None:
    subprocess.run(
        gcs_asset_args(
            "download",
            promotion["source_uri"],
            str(dataset_path),
            "--generation",
            promotion["source_generation"],
        ),
        check=True,
    )


def remote_catalog_text(ref: str) -> str:
    if not ref:
        raise ValueError("exact catalog revision is required")
    quoted_ref = urllib.parse.quote(ref, safe="")
    payload = gh_api_json(
        f"repos/{repository()}/contents/{CATALOG_CSV_PATH}?ref={quoted_ref}"
    )
    return base64.b64decode(payload["content"]).decode("utf-8")


def first_parent(ref: str) -> str:
    if not ref:
        raise ValueError("exact merge revision is required")
    quoted_ref = urllib.parse.quote(ref, safe="")
    payload = gh_api_json(f"repos/{repository()}/commits/{quoted_ref}")
    parents = payload.get("parents") or []
    if not parents or not parents[0].get("sha"):
        raise ValueError("merge commit has no baseline parent")
    return str(parents[0]["sha"])


def command_collect_catalog_rows(args: argparse.Namespace) -> int:
    asset_slug = plan_asset_slug()
    event = json.loads(pathlib.Path(args.event_path).read_text())
    pull_request = event.get("pull_request") or {}
    proposed_ref = str(pull_request["merge_commit_sha"])
    current_ref = first_parent(proposed_ref)

    current_text = remote_catalog_text(current_ref)
    proposed_text = remote_catalog_text(proposed_ref)

    if current_text:
        row = catalog_csv.catalog_row_from_text(current_text, asset_slug, label="current catalog")
        if row:
            pathlib.Path("current-catalog-row.json").write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
    if proposed_text:
        row = catalog_csv.catalog_row_from_text(proposed_text, asset_slug, label="proposed catalog")
        if row:
            pathlib.Path("proposed-catalog-row.json").write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
    if not pathlib.Path("current-catalog-row.json").exists():
        print(f"No baseline catalog row found for {asset_slug}; skipping catalog contract comparison.")
    if not pathlib.Path("proposed-catalog-row.json").exists():
        print(f"No proposed catalog row found for {asset_slug}; skipping catalog contract comparison.")
    return 0


def command_collect_proposed_catalog_row(args: argparse.Namespace) -> int:
    asset_slug = plan_asset_slug()
    ref = urllib.parse.quote(args.head_sha, safe="")
    payload = gh_api_json(f"repos/{repository()}/contents/{CATALOG_CSV_PATH}?ref={ref}")
    content = base64.b64decode(payload["content"]).decode("utf-8")
    row = catalog_csv.catalog_row_from_text(content, asset_slug, label="proposed catalog")
    if row:
        pathlib.Path("proposed-catalog-row.json").write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
    else:
        print(f"No proposed catalog row found for {asset_slug}; skipping catalog contract comparison.")
    return 0


def command_validate_plan_paths(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    if args.plan_type == "publish":
        validate_publish_plan(plan)
        uris = [promotion["destination_uri"] for promotion in plan["promotions"]]
    else:
        require_unmanaged_plan(plan)
        uris = [deletion["uri"] for deletion in plan["deletions"]]
    for uri in uris:
        subprocess.run(gcs_asset_args("validate-path", uri), check=True)
    return 0


def command_detect_schema_targets(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    asset_slug = plan["asset_slug"]
    row = catalog_row(asset_slug)
    bucket = bucket_name()
    targets = [
        promotion["destination_uri"]
        for promotion in plan["promotions"]
        if promotion.get("destination_generation")
        and is_schema_target(asset_slug, promotion["destination_uri"], bucket=bucket, row=row)
    ]
    with open(args.github_output, "a") as output:
        output.write(f"has_schema_targets={str(bool(targets)).lower()}\n")
        output.write(f"schema_target_count={len(targets)}\n")
    return 0


def command_check_schema_compatibility(args: argparse.Namespace) -> int:
    skip_label = "schema compatibility check" if args.phase == "live" else "planned schema alert"
    plan = load_plan(args.plan_json)
    asset_slug = plan["asset_slug"]
    row = catalog_row(asset_slug)
    bucket = bucket_name()
    pathlib.Path(SCHEMA_RESULTS_DIR).mkdir(exist_ok=True)
    for index, promotion in enumerate(plan["promotions"], start=1):
        destination_uri = promotion["destination_uri"]
        if not promotion.get("destination_generation"):
            print(f"Skipping {skip_label} for new destination {index}: {destination_uri}")
            continue
        if not is_schema_target(asset_slug, destination_uri, bucket=bucket, row=row):
            print(f"Skipping {skip_label} for promotion {index}: {destination_uri}")
            continue
        filename = destination_uri.rsplit("/", 1)[-1]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            dataset_path = tmp_path / filename
            download_promotion_source(promotion, dataset_path)
            check_args = [
                "uv",
                "run",
                "python",
                "scripts/dataset_alerts.py",
                "check-schema-compatibility",
                "--asset-slug",
                asset_slug,
                "--dataset-path",
                str(dataset_path),
            ]
            waiver = promotion.get("compatibility_waiver")
            if waiver:
                waiver_path = tmp_path / "compatibility-waiver.json"
                waiver_path.write_text(json.dumps(waiver, indent=2, sort_keys=True) + "\n")
                check_args.extend(["--compatibility-waiver", str(waiver_path)])
            completed = subprocess.run(check_args, check=True, capture_output=True, text=True)
            output = completed.stdout.strip()
            if output:
                if args.phase == "live":
                    print(output)
                pathlib.Path(SCHEMA_RESULTS_DIR, f"promotion-{index}.json").write_text(output + "\n")
    return 0


def command_promote(args: argparse.Namespace) -> int:
    from google.api_core.exceptions import NotFound

    from scripts import gcs_asset
    from scripts.catalog_drift_guard import (
        CatalogDriftGuardError,
        load_json_payload,
        normalize_web_catalog_payload,
    )

    bucket = bucket_name()
    catalog_web_catalog_uri = f"gs://{bucket}/_catalog/web/catalog.json"

    def catalog_json_destination_already_current(promotion: dict[str, Any]) -> bool:
        if promotion["destination_uri"] != catalog_web_catalog_uri:
            return False

        client = gcs_asset.get_client()
        destination_blob = gcs_asset.get_blob(promotion["destination_uri"])
        try:
            destination_blob.reload()
        except NotFound:
            return False

        if promotion["content_type"] and destination_blob.content_type != promotion["content_type"]:
            return False
        if promotion["cache_control"] and destination_blob.cache_control != promotion["cache_control"]:
            return False

        source_bucket, source_name = gcs_asset.parse_gs_uri(promotion["source_uri"])
        destination_bucket, destination_name = gcs_asset.parse_gs_uri(promotion["destination_uri"])
        source_blob = client.bucket(source_bucket).blob(
            source_name,
            generation=int(promotion["source_generation"]),
        )
        current_destination_blob = client.bucket(destination_bucket).blob(
            destination_name,
            generation=int(destination_blob.generation),
        )

        try:
            source_payload = normalize_web_catalog_payload(
                load_json_payload(source_blob.download_as_text(), label=promotion["source_uri"]),
                label=promotion["source_uri"],
            )
            destination_payload = normalize_web_catalog_payload(
                load_json_payload(current_destination_blob.download_as_text(), label=promotion["destination_uri"]),
                label=promotion["destination_uri"],
            )
        except CatalogDriftGuardError:
            return False

        if source_payload != destination_payload:
            return False

        print(
            "Skipping catalog.json promotion because the destination already matches "
            "the staged source after ignoring generated_at, with matching content "
            "type and cache-control metadata."
        )
        return True

    plan = load_plan(args.plan_json)
    asset_slug = plan["asset_slug"]
    row = validate_publish_plan(plan)
    if asset_slug in ASSET_ROOTS:
        promote_owned_translations(plan)
        return 0
    if any(item["destination_uri"].endswith((group_search.SUFFIX, ".metadata.ndjson.gz")) for item in plan["promotions"]):
        verify_staged_search(plan, gcs_asset.get_client())
    if row and row.get("translation_locales"):
        from ingestion.common import release_feature_model as model
        # Validate all prepared coverage manifests before the first copy. The
        # reviewed source generations remain the authority for their bytes.
        for promotion in plan["promotions"]:
            if promotion["destination_uri"].endswith(f"/{asset_slug}.manifest.json"):
                source_bucket, source_name = split_uri(promotion["source_uri"])
                blob = gcs_asset.get_client().bucket(source_bucket).blob(source_name, generation=int(promotion["source_generation"]))
                manifest = json.loads(blob.download_as_bytes(if_generation_match=int(promotion["source_generation"])))
                model.validate_release_manifest(manifest, expected_asset_slug=asset_slug)
                model.validate_translation_bundle_manifest(manifest, row["translation_locales"].split(";"))
                artifact_prefix = next(entry["path"] for entry in manifest["artifacts"] if entry["role"] == "metadata").removesuffix(".metadata.ndjson.gz")
                expected = artifact_prefix + ".manifest.json"
                latest = expected.replace(f"/releases/{manifest['release']}/", "/latest/")
                require(promotion["destination_uri"] in {expected, latest}, "prepared manifest belongs to another release")
    from ingestion.common import source_quality as source_loss
    source_quality_claim = source_loss.touches_asset(plan) or "source_loss_review" in plan
    if source_quality_claim:
        source_loss.begin_promotion(gcs_asset.get_client(), plan)
    if "historical_checksum_repair" in plan:
        from ingestion.eamlis_monthly import checksum_repair
        checksum_repair.patch_manifest(gcs_asset.get_client(), plan)
    for index, promotion in enumerate(plan["promotions"], start=1):
        if source_quality_claim and source_loss.already_promoted(gcs_asset.get_client(), promotion, plan):
            print(f"Verified already-promoted source-quality object: {promotion['destination_uri']}")
            continue
        print(f"Promoting object {index} of {len(plan['promotions'])}: {promotion['destination_uri']}")
        subprocess.run(gcs_asset_args("stat", promotion["source_uri"]), check=True)
        if catalog_json_destination_already_current(promotion):
            continue
        copy_args = gcs_asset_args(
            "copy",
            promotion["source_uri"],
            promotion["destination_uri"],
            "--source-generation",
            promotion["source_generation"],
        )
        if promotion["destination_generation"]:
            copy_args.extend(["--replace-generation", promotion["destination_generation"]])
        if promotion["content_type"]:
            copy_args.extend(["--content-type", promotion["content_type"]])
        if promotion["cache_control"]:
            copy_args.extend(["--cache-control", promotion["cache_control"]])
        print("running:", " ".join(shlex.quote(part) for part in copy_args))
        subprocess.run(copy_args, check=True)
        subprocess.run(gcs_asset_args("stat", promotion["destination_uri"]), check=True)
        if not is_schema_target(asset_slug, promotion["destination_uri"], bucket=bucket, row=row):
            print(f"Skipping schema snapshot update for promotion {index}: {promotion['destination_uri']}")
            continue
        filename = promotion["destination_uri"].rsplit("/", 1)[-1]
        with tempfile.TemporaryDirectory() as tmp:
            dataset_path = pathlib.Path(tmp) / filename
            download_promotion_source(promotion, dataset_path)
            subprocess.run(
                [
                    "uv",
                    "run",
                    "python",
                    "scripts/dataset_alerts.py",
                    "check-schema",
                    "--asset-slug",
                    asset_slug,
                    "--dataset-path",
                    str(dataset_path),
                    "--upload-snapshot",
                ],
                check=True,
            )
    return 0


def command_rebuild_release_index(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    if plan["asset_slug"] in ASSET_ROOTS:
        validate_publish_plan(plan)
        print("The publication owner already finalized the release index.")
        return 0
    requested_slugs = [plan["asset_slug"], *plan.get("release_index_asset_slugs", [])]
    asset_slugs = []
    seen = set()
    catalog = catalog_csv.load_catalog()
    for index, asset_slug in enumerate(requested_slugs):
        if not asset_slug or asset_slug in seen:
            continue
        if asset_slug not in catalog:
            if index == 0:
                print(f"Skipping release-index rebuild because {asset_slug!r} is not a catalog asset.")
                seen.add(asset_slug)
                continue
            raise RuntimeError(f"requested release-index rebuild asset is not in catalog: {asset_slug!r}")
        asset_slugs.append(asset_slug)
        seen.add(asset_slug)
    if not asset_slugs:
        print("No catalog asset release indexes requested for rebuild.")
        return 0

    promoted_destinations = {item["destination_uri"] for item in plan["promotions"]}
    if "historical_checksum_repair" in plan:
        from scripts import gcs_asset
        from ingestion.eamlis_monthly import checksum_repair
        checksum_repair.repair_index(gcs_asset.get_client(), plan, catalog[plan["asset_slug"]])
        return 0
    for asset_slug in asset_slugs:
        readme_uri = catalog[asset_slug]["canonical_path"].split("/latest/", 1)[0] + "/README.md"
        if (asset_slug == plan["asset_slug"] and asset_slug not in plan.get("release_index_asset_slugs", [])
                and [item["destination_uri"] for item in plan["promotions"]] == [readme_uri]):
            print(f"Keeping the unchanged release index for README-only update of {asset_slug}.")
            continue
        if f"gs://{bucket_name()}/_catalog/releases/{asset_slug}.json" in promoted_destinations:
            print(f"Keeping the explicitly promoted release index for {asset_slug}; its reviewed bytes and generation precondition already define this update.")
            continue
        subprocess.run(
            gcs_asset_args("release-index", "rebuild", "--asset-slug", asset_slug),
            check=True,
        )
    return 0


def breaking_alert_base_args(
    *,
    phase: str,
    plan_type: str,
    plan_json: str,
    run_url: str | None,
    pr_number: str,
    pr_url: str,
    include_current_row: bool,
    include_schema_results: bool,
) -> list[str]:
    alert_args = [
        "uv",
        "run",
        "python",
        "scripts/dataset_alerts.py",
        "breaking-alert",
        "--phase",
        phase,
        "--plan-type",
        plan_type,
        "--plan-json",
        plan_json,
    ]
    if run_url:
        alert_args.extend(["--run-url", run_url])
    if pr_number:
        alert_args.extend(["--pr-number", pr_number])
    if pr_url:
        alert_args.extend(["--pr-url", pr_url])
    for row_path, option in CATALOG_ROW_FILES:
        if option == "--current-catalog-row-json" and not include_current_row:
            continue
        if pathlib.Path(row_path).exists():
            alert_args.extend([option, row_path])
    if include_schema_results:
        for path in sorted(pathlib.Path(SCHEMA_RESULTS_DIR).glob("*.json")):
            alert_args.extend(["--schema-result", str(path)])
    return alert_args


def pr_comment_has_marker(pr_number: str, marker: str) -> bool:
    comments = gh_api_json(f"repos/{repository()}/issues/{pr_number}/comments?per_page=100")
    return any(marker in str(comment.get("body") or "") for comment in comments)


def post_pr_comment(pr_number: str, body: str) -> None:
    subprocess.run(
        ["gh", "api", f"repos/{repository()}/issues/{pr_number}/comments", "-f", f"body={body}"],
        check=True,
    )


def command_live_breaking_alert(args: argparse.Namespace) -> int:
    run_url = f"{os.environ['GITHUB_SERVER_URL']}/{repository()}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    pr_number = os.environ.get("PR_NUMBER", "").strip()
    pr_url = os.environ.get("PR_URL", "").strip()
    if not pr_url and pr_number:
        pr_url = f"{os.environ['GITHUB_SERVER_URL']}/{repository()}/pull/{pr_number}"
    base_args = breaking_alert_base_args(
        phase="live",
        plan_type=args.plan_type,
        plan_json=args.plan_json,
        run_url=run_url,
        pr_number=pr_number,
        pr_url=pr_url,
        include_current_row=True,
        include_schema_results=args.plan_type == "publish",
    )
    subprocess.run(base_args + ["--summary-json", args.summary_json, "--dry-run"], check=True)

    summary = json.loads(pathlib.Path(args.summary_json).read_text())
    if not summary.get("has_breaking_changes"):
        return 0
    marker = summary["marker"]
    if not marker.startswith(BREAKING_ALERT_MARKER_PREFIX):
        raise ValueError(f"unexpected breaking alert marker: {marker}")
    if pr_number and pr_comment_has_marker(pr_number, marker):
        print(f"Breaking alert already sent for marker {marker}; skipping Slack.")
        return 0
    subprocess.run(base_args, check=True)
    if pr_number:
        if args.plan_type == "publish":
            body = (
                f"<!-- {marker} -->\n"
                f"Live breaking change Slack alert sent for `{summary['asset_slug']}` "
                f"({summary['plan_type']})."
            )
        else:
            body = (
                f"<!-- {marker} -->\n"
                f"Live breaking deletion Slack alert sent for `{summary['asset_slug']}`."
            )
        post_pr_comment(pr_number, body)
    return 0


def command_planned_breaking_alert(args: argparse.Namespace) -> int:
    base_args = breaking_alert_base_args(
        phase="planned",
        plan_type=args.plan_type,
        plan_json=args.plan_json,
        run_url=None,
        pr_number=os.environ["PR_NUMBER"],
        pr_url=os.environ["PR_URL"],
        include_current_row=False,
        include_schema_results=args.plan_type == "publish",
    )
    subprocess.run(base_args + ["--summary-json", args.summary_json, "--dry-run"], check=True)
    return 0


def command_send_planned_breaking_alerts(args: argparse.Namespace) -> int:
    def post_if_needed(summary_path: str, plan_path: str) -> None:
        path = pathlib.Path(summary_path)
        if not path.exists():
            return
        summary = json.loads(path.read_text())
        if not summary.get("has_breaking_changes"):
            print(f"No breaking changes in {summary_path}; skipping Slack.")
            return
        marker = summary["marker"]
        if not marker.startswith(BREAKING_ALERT_MARKER_PREFIX):
            raise ValueError(f"unexpected breaking alert marker: {marker}")
        pr_number = os.environ["PR_NUMBER"]
        if pr_comment_has_marker(pr_number, marker):
            print(f"Breaking alert already sent for marker {marker}; skipping Slack.")
            return
        send_args = breaking_alert_base_args(
            phase=summary["phase"],
            plan_type=summary["plan_type"],
            plan_json=plan_path,
            run_url=None,
            pr_number=pr_number,
            pr_url=os.environ["PR_URL"],
            include_current_row=False,
            include_schema_results=summary["plan_type"] == "publish",
        )
        subprocess.run(send_args, check=True)
        body = (
            f"<!-- {marker} -->\n"
            f"Breaking change Slack alert sent for `{summary['asset_slug']}` "
            f"({summary['phase']}/{summary['plan_type']})."
        )
        post_pr_comment(pr_number, body)

    post_if_needed("publish-breaking-alert.json", "publish-plan.json")
    post_if_needed("delete-breaking-alert.json", "delete-plan.json")
    return 0


def release_path_for(destinations: list[str]) -> str:
    for uri in destinations:
        prefix, marker, suffix = uri.partition("/releases/")
        if not marker:
            continue
        release_date = suffix.split("/", 1)[0]
        if release_date:
            return f"{prefix}/releases/{release_date}/"
    return ""


def command_upload_summary(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    asset_slug = plan["asset_slug"]
    row = catalog_row(asset_slug)
    if row is None:
        print(f"Skipping dataset upload summary because {asset_slug!r} is not a catalog asset.")
        return 0

    destinations = [promotion["destination_uri"] for promotion in plan["promotions"]]
    canonical_path = row.get("canonical_path", "")
    canonical_promotion = next(
        (
            promotion
            for promotion in plan["promotions"]
            if promotion["destination_uri"] == canonical_path
        ),
        None,
    )
    new_dataset = bool(
        canonical_promotion
        and not str(canonical_promotion.get("destination_generation", "")).strip()
    )
    summary_args = [
        "uv",
        "run",
        "python",
        "scripts/dataset_alerts.py",
        "upload-summary",
        "--asset-slug",
        asset_slug,
    ]
    if new_dataset:
        summary_args.append("--new-dataset")
    for destination in destinations:
        summary_args.extend(["--changed-path", destination])
    release_path = release_path_for(destinations)
    if release_path:
        summary_args.extend(["--release-path", release_path])

    bucket = bucket_name()
    schema_promotion = next(
        (
            promotion
            for promotion in plan["promotions"]
            if is_schema_target(asset_slug, promotion["destination_uri"], bucket=bucket, row=row)
        ),
        None,
    )
    if schema_promotion is None:
        subprocess.run(summary_args, check=True)
        return 0

    filename = schema_promotion["destination_uri"].rsplit("/", 1)[-1]
    with tempfile.TemporaryDirectory() as tmp:
        dataset_path = pathlib.Path(tmp) / filename
        download_promotion_source(schema_promotion, dataset_path)
        subprocess.run(summary_args + ["--dataset-path", str(dataset_path)], check=True)
    return 0


def command_translation_notice(args: argparse.Namespace) -> int:
    from google.cloud import storage
    from ingestion.common.translation_notices import notify_release
    plan = load_plan(args.plan_json)
    manifests = sorted({item["destination_uri"] for item in plan["promotions"]
                        if "/releases/" in item["destination_uri"] and item["destination_uri"].endswith(".manifest.json")})
    client = storage.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "shared-datasets-1"))
    for uri in manifests:
        print(f"Translation notice for {uri}: {notify_release(client, uri)}")
    return 0


def delete_object_with_verification(uri: str, generation: str, *, exists_label: str, verify_label: str) -> int:
    """Delete an object by generation and verify its absence. Returns an exit code."""
    delete_args = gcs_asset_args("delete", uri, "--generation", generation, "--confirm", "DELETE")
    print("running:", " ".join(shlex.quote(part) for part in delete_args))
    subprocess.run(delete_args, check=True)
    exists = subprocess.run(gcs_asset_args("exists", uri), check=False)
    if exists.returncode == 0:
        print(f"{exists_label}: {uri}", file=sys.stderr)
        return 1
    if exists.returncode != 1:
        print(f"{verify_label}: {uri}", file=sys.stderr)
        return exists.returncode
    return 0


def command_delete_scratch_sources(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    seen = set()
    promotions = []
    for promotion in plan["promotions"]:
        key = (promotion["source_uri"], promotion["source_generation"])
        if key in seen:
            continue
        seen.add(key)
        promotions.append(promotion)

    for index, promotion in enumerate(promotions, start=1):
        print(f"Deleting promoted scratch source {index} of {len(promotions)}: {promotion['source_uri']}")
        exit_code = delete_object_with_verification(
            promotion["source_uri"],
            promotion["source_generation"],
            exists_label="deleted scratch source still exists",
            verify_label="could not verify scratch source absence",
        )
        if exit_code != 0:
            return exit_code
    return 0


def command_delete_canonical_objects(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan_json)
    require_unmanaged_plan(plan)
    for index, deletion in enumerate(plan["deletions"], start=1):
        print(f"Deleting object {index} of {len(plan['deletions'])}: {deletion['uri']}")
        subprocess.run(gcs_asset_args("stat", deletion["uri"]), check=True)
        exit_code = delete_object_with_verification(
            deletion["uri"],
            deletion["generation"],
            exists_label="deleted object still exists",
            verify_label="could not verify deleted object absence",
        )
        if exit_code != 0:
            return exit_code
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    collect_rows = subparsers.add_parser(
        "collect-catalog-rows",
        help="Write current/proposed catalog row JSON for the merged PR's plan asset.",
    )
    collect_rows.add_argument("--event-path", required=True)
    collect_rows.set_defaults(func=command_collect_catalog_rows)

    collect_proposed = subparsers.add_parser(
        "collect-proposed-catalog-row",
        help="Write the proposed catalog row JSON from a PR head commit.",
    )
    collect_proposed.add_argument("--head-sha", required=True)
    collect_proposed.set_defaults(func=command_collect_proposed_catalog_row)

    validate_paths = subparsers.add_parser(
        "validate-plan-paths",
        help="Validate plan destination/target URIs against bucket layout rules.",
    )
    validate_paths.add_argument("--plan-type", required=True, choices=["publish", "delete"])
    validate_paths.add_argument("--plan-json", required=True)
    validate_paths.set_defaults(func=command_validate_plan_paths)

    detect_targets = subparsers.add_parser(
        "detect-schema-targets",
        help="Report whether a publish plan has schema-bearing replacement targets.",
    )
    detect_targets.add_argument("--plan-json", required=True)
    detect_targets.add_argument("--github-output", required=True)
    detect_targets.set_defaults(func=command_detect_schema_targets)

    check_schema = subparsers.add_parser(
        "check-schema-compatibility",
        help="Run schema compatibility checks for schema-bearing plan promotions.",
    )
    check_schema.add_argument("--plan-json", required=True)
    check_schema.add_argument("--phase", required=True, choices=["live", "planned"])
    check_schema.set_defaults(func=command_check_schema_compatibility)

    promote = subparsers.add_parser(
        "promote",
        help="Promote approved staged objects with generation preconditions. Run under uv.",
    )
    promote.add_argument("--plan-json", required=True)
    promote.set_defaults(func=command_promote)
    notice = subparsers.add_parser("translation-notice", help="Attempt one combined translation-debt notice after publication.")
    notice.add_argument("--plan-json", required=True)
    notice.set_defaults(func=command_translation_notice)

    rebuild_index = subparsers.add_parser(
        "rebuild-release-index",
        help="Rebuild release indexes for the plan asset and requested catalog assets.",
    )
    rebuild_index.add_argument("--plan-json", required=True)
    rebuild_index.set_defaults(func=command_rebuild_release_index)

    live_alert = subparsers.add_parser(
        "live-breaking-alert",
        help="Send the live breaking change Slack alert with PR comment dedup.",
    )
    live_alert.add_argument("--plan-type", required=True, choices=["publish", "delete"])
    live_alert.add_argument("--plan-json", required=True)
    live_alert.add_argument("--summary-json", required=True)
    live_alert.set_defaults(func=command_live_breaking_alert)

    planned_alert = subparsers.add_parser(
        "planned-breaking-alert",
        help="Summarize a planned breaking change alert as JSON (dry run).",
    )
    planned_alert.add_argument("--plan-type", required=True, choices=["publish", "delete"])
    planned_alert.add_argument("--plan-json", required=True)
    planned_alert.add_argument("--summary-json", required=True)
    planned_alert.set_defaults(func=command_planned_breaking_alert)

    send_planned = subparsers.add_parser(
        "send-planned-breaking-alerts",
        help="Send planned breaking alerts from summary JSON files with PR comment dedup.",
    )
    send_planned.set_defaults(func=command_send_planned_breaking_alerts)

    upload_summary = subparsers.add_parser(
        "upload-summary",
        help="Send the dataset upload summary for a promoted publish plan.",
    )
    upload_summary.add_argument("--plan-json", required=True)
    upload_summary.set_defaults(func=command_upload_summary)

    delete_scratch = subparsers.add_parser(
        "delete-scratch-sources",
        help="Delete promoted scratch source objects and verify their absence.",
    )
    delete_scratch.add_argument("--plan-json", required=True)
    delete_scratch.set_defaults(func=command_delete_scratch_sources)

    delete_canonical = subparsers.add_parser(
        "delete-canonical-objects",
        help="Delete approved canonical objects and verify their absence.",
    )
    delete_canonical.add_argument("--plan-json", required=True)
    delete_canonical.set_defaults(func=command_delete_canonical_objects)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

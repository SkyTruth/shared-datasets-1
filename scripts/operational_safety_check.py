#!/usr/bin/env python3
"""Read operational inputs; wake existing protected workers only for real work."""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

WORKFLOW = ".github/workflows/operational-safety-check.yml"
JOB = "Check for operational work"
HEALTH_SCOPE = "health:operational-safety-check"

from scripts import incident_health_artifacts as native
from scripts import slack_incident_api, slack_notify
from scripts.ingestion_targets import TARGETS, DEPLOY_TARGETS
from scripts.ci_contract import INGESTION_ROLLOUT_HOLDS, ROLLOUT_HOLD_TARGETS, rollout_holds as validate_suspensions
from scripts.dataset_mutation_authorization import IdentityGitHub
from scripts import workflow_failure_alert as alerts
from scripts.workflow_failure_alert import API_ROOT, REPOSITORY, source_inventory
from scripts.catalog_refresh_check import catalog_changed
from scripts.dataset_stewardship import FRESHNESS_DAYS, review_problems

ROOT = Path(__file__).resolve().parents[1]
with (ROOT / "catalog/shared-datasets-catalog.csv").open() as stream:
    CATALOG = {row["asset_slug"]: row for row in csv.DictReader(stream)}
CRON_ASSETS = {job: tuple(slug for slug in CATALOG if slug == config["asset_slug"] or
               (not config["asset_slug"] and slug.startswith(config["selection"] + "-")))
               for job, config in TARGETS.items()} | {"dataset-usage": ()}
SAFETY_INTERVAL = timedelta(days=1)
HEARTBEAT_WINDOW = 2 * SAFETY_INTERVAL + timedelta(hours=1)
REPLAY_WINDOW = 3 * SAFETY_INTERVAL
UNCHANGED_REASONS = {"source fingerprint unchanged", "monthly source already published",
                     "latest available source already published"}


class GitHub(IdentityGitHub):
    """Keep discovery read-only while sharing identity snapshots."""

    def __init__(self):
        super().__init__(REPOSITORY)


class ReconciliationWrite(RuntimeError):
    """Reconciliation requires the signed worker."""


def utc(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def require(value, message):
    if not value:
        raise RuntimeError("OPERATIONAL_SAFETY: " + message)


def validate_safety_dispatch(api, event, environment=os.environ, *, workflow=".github/workflows/catalog-web-deploy.yml"):
    current = alerts.context(api, environment, workflow=workflow)
    require(current["event"] == "workflow_dispatch", "refresh admission requires dispatch")
    inputs = event.get("inputs", {})
    values = [str(inputs.get(key, "")) for key in ("safety_run_id", "safety_run_attempt")]
    require(all(re.fullmatch(r"[1-9][0-9]*", value) for value in values), "missing safety producer attempt")
    identifier, attempt = map(int, values)
    producer = api.get(f"{API_ROOT}/actions/runs/{identifier}")
    definition = api.get(f"{API_ROOT}/actions/workflows/{WORKFLOW.rsplit('/', 1)[-1]}")
    alerts.source_identity(api, producer, WORKFLOW, definition)
    require(producer.get("id") == identifier and producer.get("run_attempt") == attempt
            and (producer["head_sha"] == current["head_sha"] or api.get(
                f"{API_ROOT}/compare/{producer['head_sha']}...{current['head_sha']}").get("status") == "ahead")
            and producer.get("event") in {"schedule", "workflow_dispatch"},
            "untrusted safety producer")
    jobs = api.pages(f"{API_ROOT}/actions/runs/{identifier}/attempts/{attempt}/jobs?per_page=100", field="jobs")
    found = [job for job in jobs if job.get("name") == JOB]
    require(len(found) == 1 and found[0].get("run_id") == identifier
            and found[0].get("run_attempt") == attempt and found[0].get("head_sha") == producer["head_sha"],
            "missing exact safety job")
    probes = [step for step in found[0].get("steps", []) if step.get("name") == "Check operational work"]
    require(len(probes) == 1 and probes[0].get("status") == "completed" and probes[0].get("conclusion") == "success",
            "safety discovery did not succeed")


def catalog_inventory(client):
    from scripts import catalog_drift_guard as catalog, collect_release_indexes as indexes
    # Collection validates index names, generations, sizes and payloads once.
    result = {row.name: str(row.generation) for row in client.list_blobs(catalog.DEFAULT_BUCKET, prefix=indexes.PREFIX)}
    for name in (catalog.REMOTE_CSV_OBJECT, catalog.REMOTE_WEB_CATALOG_OBJECT):
        blob = client.bucket(catalog.DEFAULT_BUCKET).blob(name)
        blob.reload()  # Missing objects and failed reads remain failures.
        require(re.fullmatch(r"[1-9][0-9]*", str(blob.generation)), "catalog object lacks an immutable generation")
        result[name] = str(blob.generation)
    return result


def dry_reconciliation(api, run, identity, source_runs, start, end, directory):
    from scripts import slack_incidents as incidents

    claims = []
    class DryLedger(incidents.Ledger):
        def verify(self, record):
            state = super().verify(record)
            if state and incidents.pending_posts(state):
                claims.append({"incident": state["incident"]["id"], "since": record["created_at"]})
            return state

        def save(self, state, _phase):
            existing = states.get(state["scope"])
            if existing and {**state, "healthy": existing["healthy"],
                             "terminal_validation": existing["terminal_validation"]} == existing:
                # Watermarks alone need no wake-up; the next worker retains them.
                return {"payload": {"state": state}}
            raise ReconciliationWrite("normal reconciliation must persist this transition")

    ledger = DryLedger(api, run, directory)
    states = ledger.load()
    ledger.load = lambda: copy.deepcopy(states)
    safety_scopes = {"workflow:" + WORKFLOW.rsplit("/", 1)[-1],
                     incidents.scope_for_job(JOB, {}, WORKFLOW.rsplit("/", 1)[-1])[0]}
    safety_open = any(scope in safety_scopes and state["incident"]["resolution"] is None for scope, state in states.items())
    observations = [item for source in source_runs if source.get("status") == "completed"
        and (source.get("path") != WORKFLOW or source.get("conclusion") != "success" or safety_open)
        for item in incidents.source_observations(api, {"repository": {"full_name": REPOSITORY}, "workflow_run": source})
        if start <= incidents.instant(item["time"]) <= end]
    try:
        settled = not incidents.prepare(ledger, identity, observations)
    except ReconciliationWrite:
        settled = False
    return settled, claims


def verification_due(api, sources, pending, *, now):
    from scripts.deployment_revision import execution_name
    checks = [item for item in sources if item.get("path") == ".github/workflows/deployment-verification.yml"]
    if any(item.get("status") != "completed" for item in checks):
        return False
    latest = max(checks, key=lambda item: item["id"], default=None)
    if not latest or latest["conclusion"] != "success":
        return True
    # Live hints wake the observer; signed exact-image proof still gates completion.
    statuses = [api.pages(f"{API_ROOT}/deployments/{identifier}/statuses?per_page=100")[0] for identifier in pending]
    for status in statuses:
        execution = json.loads(subprocess.check_output(["gcloud", "run", "jobs", "executions", "describe", execution_name(status["environment_url"]),
            "--region=us-central1", "--project=shared-datasets-1", "--format=json(status)"], text=True))
        if any(execution.get("status", {}).get(key) for key in ("completionTime", "failedCount", "cancelledCount")):
            return True
    return now - utc(latest["created_at"]) >= SAFETY_INTERVAL - timedelta(hours=1) or any(utc(status["created_at"]) > utc(latest["created_at"]) for status in statuses)


def fresh_activity(payload, cadence, *, now):
    latest, release = payload.get("latest_run") or {}, payload.get("latest_release") or {}
    healthy = latest.get("status") == "success" or (latest.get("status") == "skipped"
              and latest.get("reason") in UNCHANGED_REASONS and bool(release))
    # Metadata rewrites cannot advance the check-in date.
    date = latest.get("date") if healthy else release.get("date")
    if not date:
        return False
    checked = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
    updated = utc(payload["updated_at"]) if healthy and payload.get("updated_at") else checked
    checked = updated if updated.date() == checked.date() else checked
    return timedelta(0) <= now - checked < timedelta(days=FRESHNESS_DAYS[cadence])


def freshness(client, *, now, scheduler, pauses=None):
    """Count healthy unchanged-source checks toward freshness."""
    from ingestion.common.release_index import coerce_release_index
    from scripts.catalog_drift_guard import DEFAULT_BUCKET
    from scripts import collect_release_indexes as indexes

    pauses = json.loads((ROOT / ".github/scheduler-pauses.json").read_text()) if pauses is None else pauses
    validate_suspensions(pauses, targets=CRON_ASSETS)
    require({slug for slugs in CRON_ASSETS.values() for slug in slugs} ==
            {slug for slug, row in CATALOG.items() if row["status"] == "active" and row["update_cadence"] in FRESHNESS_DAYS},
            "scheduled asset inventory differs from catalog")
    problems = []
    for job, slugs in CRON_ASSETS.items():
        state = scheduler(job)  # Missing jobs/failed reads are failures, not pauses.
        require(state.get("name") == f"projects/shared-datasets-1/locations/us-central1/jobs/{job}", "Scheduler identity changed")
        pause = pauses.get(job)
        if state["state"] == "PAUSED" and pause and now < utc(pause["expires_at"]):
            continue
        if state["state"] != "ENABLED" and now - utc(state["userUpdateTime"]) >= timedelta(hours=72):
            problems.append(f"{job}: Scheduler {state['state']} for >=72 h without an approved pause")
        for slug in slugs:
            cadence = CATALOG[slug]["update_cadence"]
            blob = client.bucket(DEFAULT_BUCKET).blob(indexes.PREFIX + slug + ".json")
            blob.reload()
            require(0 < blob.size <= indexes.MAX_INDEX_BYTES, "invalid release-index size")
            payload = coerce_release_index(json.loads(blob.download_as_bytes(if_generation_match=int(blob.generation))), slug)
            if not fresh_activity(payload, cadence, now=now):
                problems.append(f"{slug}: no successful release or unchanged-source check-in within {FRESHNESS_DAYS[cadence]} days ({cadence})")
    return problems


def probe(api, run, identity, since, client, directory):
    from scripts import deployment_revision as deployments

    pending = deployments.pending(api, REPOSITORY)
    since = since if identity else (datetime.now(timezone.utc) - REPLAY_WINDOW).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_sources, start, end = source_inventory(api, run, since) if identity or pending else ([], None, None)
    generations = catalog_inventory(client)
    changed = catalog_changed(client, directory)
    settled, claims = dry_reconciliation(api, run, identity, all_sources, start, end, directory) if identity else (True, [])
    (directory / "claims.json").write_text(json.dumps(claims))
    return {"catalog": changed or catalog_inventory(client) != generations, "reconcile": not settled,
            "verify": bool(pending) and verification_due(api, all_sources, pending, now=end)}


def policy_warnings(now):
    warnings, problems = [], []
    for filename in (INGESTION_ROLLOUT_HOLDS, ".github/scheduler-pauses.json"):
        entries = json.loads((ROOT / filename).read_text())
        validate_suspensions(entries, targets=(CRON_ASSETS if filename.endswith("scheduler-pauses.json") else ROLLOUT_HOLD_TARGETS))
        for target, entry in entries.items():
            remaining = utc(entry["expires_at"]) - now
            if remaining <= timedelta(hours=72) + SAFETY_INTERVAL:  # Daily sampling still warns >=72 hours ahead.
                message = f"{target}: {filename} {'expired' if remaining <= timedelta(0) else 'expires'} {entry['expires_at']} (owner {entry['owner']})"
                (problems if remaining <= timedelta(0) else warnings).append(message)
    return warnings, problems


def incident_problems():
    disabled = [] if os.environ.get("SHARED_DATASETS_SLACK_INCIDENTS_ENABLED") == "true" else ["Event incident alerting disabled: SHARED_DATASETS_SLACK_INCIDENTS_ENABLED is not true"]
    return disabled + [f"Event incident alerting unavailable: SHARED_DATASETS_SLACK_{key} missing"
                       for key in ("INCIDENTS_SINCE", "BOT_TOKEN") if not os.environ.get("SHARED_DATASETS_SLACK_" + key, "").strip()]


def deployed_image_lag(api, *, now):
    """Compare live images with admitted protected starts."""
    from scripts import deployment_revision as deployments
    holds = json.loads((ROOT / INGESTION_ROLLOUT_HOLDS).read_text())
    validate_suspensions(holds)
    problems = []
    for target, config in DEPLOY_TARGETS.items():
        if config["selection"] in holds and now < utc(holds[config["selection"]]["expires_at"]):
            continue
        records = api.pages(f"{API_ROOT}/deployments?environment=production-{target}&per_page=100")
        if not records:
            continue
        latest = max(records, key=lambda row: row["id"])
        payload = deployments.verify_record(api, REPOSITORY, latest)
        require(payload["target"] == target, "deployment inventory target mismatch")
        if now - utc(latest["created_at"]) <= timedelta(hours=72):
            continue
        live = subprocess.check_output(["gcloud", "run", "jobs", "describe", target, "--region=us-central1",
            "--project=shared-datasets-1", "--format=value(spec.template.spec.template.spec.containers[0].image)"], text=True, timeout=60).strip()
        if live != payload["artifact"]:
            problems.append(f"{target}: deployed image trails accepted main deployment {latest['id']} ({latest['sha']}) for >72 h")
    return problems


def audit_freshness(api, *, now):
    """Require successful weekly audits within nine days."""
    problems = []
    # GitHub's status filters can omit completed runs. Check conclusions locally.
    query = urlencode({"branch": "main", "per_page": 100,
                       "created": ">=" + (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%SZ")})
    for filename in ("bucket-hygiene-audit.yml", "scratch-cleanup-audit.yml", "publication-input-retention.yml"):
        runs = api.pages(f"{API_ROOT}/actions/workflows/{filename}/runs?{query}", field="workflow_runs")
        if not any(run.get("path") == ".github/workflows/" + filename and run.get("conclusion") == "success"
                   and alerts.verify_source_event(api, run)
                   and timedelta(0) <= now - utc(run["updated_at"]) < timedelta(days=9)
                   for run in runs):
            problems.append(f"{filename}: no successful main completion within 9 days")
    return problems


def latest_completed_recovery(api):
    """Read main runs newest first, stopping at the first completed run."""
    path = f"{API_ROOT}/actions/workflows/deployment-recovery.yml/runs"
    page = 1
    while True:
        runs = api.get(f"{path}?branch=main&per_page=100&page={page}")["workflow_runs"]
        for run in runs:
            if run["status"] == "completed":
                return run
        if len(runs) < 100:
            return None
        page += 1


def recovery_identity(api):
    """Missing signed manual provisioning and failed recovery auth stay visible."""
    from scripts import deployment_revision as deployments
    target = "terraform-" + hashlib.sha256(b"PR plan identity provisioning").hexdigest()[:16]
    records = api.pages(f"{API_ROOT}/deployments?environment=production-{target}&per_page=100")
    require(records, "Recovery identity readiness unproven: complete the protected manual PR plan identity provisioning scope")
    record = max(records, key=lambda row: row["id"])
    require(deployments.verify_record(api, REPOSITORY, record)["target"] == target, "recovery provisioning target mismatch")
    statuses = deployments.verified_statuses(api, REPOSITORY, record)
    require(statuses and (statuses[0].get("state"), statuses[0].get("description")) == ("success", "applied"),
            "Recovery identity provisioning has no signed successful apply")
    run = latest_completed_recovery(api)
    if run and alerts.verify_source_event(api, run):
        require(not any(step.get("name") == "Authenticate read-only recovery" and step.get("conclusion") == "failure"
            for job in api.pages(f"{API_ROOT}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100", field="jobs")
            for step in job.get("steps", [])), "Recovery authentication failed: " + deployments.emissions.invocation(REPOSITORY, run['id'], run['run_attempt']))
    return []


def recent_safety_runs(api):
    query = urlencode({"branch": "main", "created": ">=" + (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"), "per_page": 100})
    rows = api.pages(f"{API_ROOT}/actions/workflows/{WORKFLOW.rsplit('/', 1)[-1]}/runs?{query}", field="workflow_runs")
    return [row for row in rows if row.get("path") == WORKFLOW]


def prior_runs(api, run):
    """Completed earlier safety runs on main within report retention, newest first."""
    return sorted((row for row in recent_safety_runs(api) if row["id"] < run["id"] and row.get("status") == "completed"),
                  key=lambda row: row["id"], reverse=True)


def isolated_setup_failure(api, run):
    """Setup that fails right after a trusted successful run waits for the next run before alerting.

    Only a first attempt qualifies: a re-run of a quiet failure is the next try and alerts.
    """
    previous = next(iter(prior_runs(api, run)), None)
    return (run["run_attempt"] == 1 and previous is not None and previous.get("conclusion") == "success"
            and timedelta(0) <= utc(run["created_at"]) - utc(previous["created_at"]) <= SAFETY_INTERVAL + timedelta(hours=1)
            and previous.get("event") in {"schedule", "workflow_dispatch"} and alerts.verify_source_event(api, previous))


def health_report_attempts(api, run):
    """Reruns keep their run ID. Restore reports in completion order, including earlier attempts."""
    rows = {row["id"]: row for row in recent_safety_runs(api)}
    if run.get("run_attempt", 1) > 1:
        rows[run["id"]] = run
    attempts = []
    for row in rows.values():
        if row["id"] != run["id"] and row["status"] == "completed":
            attempts.append(row)
        for number in range(1, row["run_attempt"]):
            earlier = api.get(f"{API_ROOT}/actions/runs/{row['id']}/attempts/{number}")
            require((earlier["id"], earlier["run_attempt"], earlier["status"]) == (row["id"], number, "completed"),
                    "invalid historical safety attempt")
            attempts.append(earlier)
    return sorted(attempts, key=lambda row: (row["updated_at"], row["id"], row["run_attempt"]), reverse=True)


def previous_health(api, run):
    for row in health_report_attempts(api, run):
        identifier, attempt = row["id"], row["run_attempt"]
        artifacts = api.pages(f"{API_ROOT}/actions/runs/{identifier}/artifacts?per_page=100", field="artifacts")
        selected = [a for a in artifacts if a["name"] == f"safety-health-{identifier}-{attempt}" and not a["expired"]]
        if not selected:
            continue
        attempt_path = f"{API_ROOT}/actions/runs/{identifier}/attempts/{attempt}"
        producer = api.get(attempt_path)
        require(len(selected) == 1 and (producer["id"], producer["run_attempt"], producer["status"]) == (identifier, attempt, "completed")
                and producer.get("event") in {"schedule", "workflow_dispatch"}, "untrusted safety health report")
        definition = api.get(f"{API_ROOT}/actions/workflows/{WORKFLOW.rsplit('/', 1)[-1]}")
        alerts.source_identity(api, producer, WORKFLOW, definition)
        jobs = api.pages(f"{attempt_path}/jobs?per_page=100", field="jobs")
        job, = [row for row in jobs if row["name"] == JOB]
        require(any(step["name"] == "Retain safety health report" and step.get("status") == "completed" and step["conclusion"] == "success" for step in job["steps"]), "health report upload did not succeed")
        report = native.artifact_payload(api, {**producer, "cache_job_started_at": job["started_at"], "cache_job_completed_at": job["completed_at"]}, selected[0])
        fields = {"problems", "warnings", "notified_at"}
        require(set(report) in (fields, fields | {"scope"}, fields | {"scope", "slack_parent"})
                and report.get("scope", HEALTH_SCOPE) == HEALTH_SCOPE
                and all(isinstance(report[key], list) and all(isinstance(item, str) for item in report[key]) for key in ("problems", "warnings")), "invalid safety health report")
        if "slack_parent" in report:
            parent = report["slack_parent"]
            require(isinstance(parent, dict) and set(parent) == {"channel", "ts", "run_id"}
                    and isinstance(parent["channel"], str) and slack_incident_api.CHANNEL.fullmatch(parent["channel"])
                    and isinstance(parent["ts"], str) and slack_incident_api.TIMESTAMP.fullmatch(parent["ts"])
                    and type(parent["run_id"]) is int and parent["run_id"] > 0
                    and report["notified_at"] and (report["problems"] or report["warnings"]), "invalid safety Slack parent")
        return report
    return {"problems": [], "warnings": [], "notified_at": None}


def deliver_health_message(report, run_id, message, *, resolving):
    parent = report.get("slack_parent")
    token = os.environ.get("SHARED_DATASETS_SLACK_BOT_TOKEN", "").strip()
    channel = os.environ.get("SHARED_DATASETS_SLACK_CHANNEL_ID", "")
    if not token or not channel or (resolving and not parent):
        # Webhook-only alerts have no editable parent. Missing bot configuration is itself reportable.
        require(not (parent and resolving), "bot configuration required to resolve the open health alert")
        slack_notify.notify(**message, strict=True)
        return

    slack = slack_incident_api.Slack(token, channel)
    payload = slack_notify.build_slack_payload(**message)
    if parent:
        require(channel == parent["channel"], "configured Slack channel differs from open health alert")
        slack.update(parent["ts"], payload)
        if resolving:
            del report["slack_parent"]
    else:
        report["slack_parent"] = {"channel": channel, "ts": slack.post(payload), "run_id": run_id}


def report_health(api, run, directory, problems, warnings, now):
    previous = previous_health(api, run)
    report = {**previous, "scope": HEALTH_SCOPE, "problems": sorted(set(problems)), "warnings": sorted(set(warnings))}
    findings = report["problems"] + report["warnings"]
    due = findings and (any(report[key] != previous[key] for key in ("problems", "warnings")) or not report["notified_at"] or
                        now - datetime.fromisoformat(report["notified_at"]) >= SAFETY_INTERVAL)
    resolving = not findings and previous["notified_at"] and (previous["problems"] or previous["warnings"])
    if due or resolving:
        parent = report.get("slack_parent")
        runs_url = f"https://github.com/{REPOSITORY}/actions/runs"
        evidence = f"<{runs_url}/{run['id']}|{'Resolving' if resolving else 'Safety'} run>"
        if parent and parent["run_id"] != run["id"]:
            evidence = f"<{runs_url}/{parent['run_id']}|Opening run> · " + evidence
        details = findings
        if resolving:
            details = [f"{HEALTH_SCOPE}: all findings cleared.", *previous["problems"], *previous["warnings"]]
        message = {
            "title": "Operational safety findings resolved" if resolving else "Operational safety findings",
            "status": "success" if resolving else "error" if problems else "warning",
            "body": "\n".join([evidence, *details]),
            "fields": {"Incident scope": HEALTH_SCOPE},
        }
        deliver_health_message(report, run["id"], message, resolving=resolving)
        report["notified_at"] = now.isoformat() if findings else None
    retain_health(directory, report)
    for finding in findings:
        print("::warning::" + finding)


def retain_health(directory, report):
    (directory / "health").mkdir(exist_ok=True)
    (directory / "health/cache.json").write_bytes(native.canonical(report))


def heartbeat_series(now):
    """Absence detection requires an existing metric series."""
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/monitoring.read"])
    query = {"filter": 'metric.type="logging.googleapis.com/user/operational-safety-heartbeat" AND resource.type="global"',
             "interval.startTime": (now - HEARTBEAT_WINDOW).isoformat(), "interval.endTime": now.isoformat(),
             "view": "HEADERS", "pageSize": 1}
    with AuthorizedSession(credentials) as session:
        response = session.get("https://monitoring.googleapis.com/v3/projects/shared-datasets-1/timeSeries", params=query, timeout=30)
        response.raise_for_status()
        series = response.json().get("timeSeries", [])
        require(isinstance(series, list), "invalid heartbeat time-series response")
        return [] if series else ["Heartbeat metric has no recent time series; absence detection is not established"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate-catalog-dispatch", action="store_true")
    parser.add_argument("--health", action="store_true")
    parser.add_argument("--work-dir", type=Path)
    args = parser.parse_args()
    if args.validate_catalog_dispatch:
        validate_safety_dispatch(GitHub(), json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()))
        return
    require(args.work_dir is not None, "require a working directory")
    args.work_dir.mkdir(parents=True, exist_ok=True)
    api = GitHub()
    run = alerts.context(api, workflow=WORKFLOW)
    if args.health:
        now = datetime.now(timezone.utc)
        def scheduler(job):
            return json.loads(subprocess.check_output(["gcloud", "scheduler", "jobs", "describe", job,
                "--location=us-central1", "--project=shared-datasets-1", "--format=json"], text=True))
        configuration = incident_problems()
        warnings, problems = [], list(configuration)
        probe_outcome = os.environ.get("SAFETY_PROBE_OUTCOME", "success")
        if probe_outcome == "skipped" and isolated_setup_failure(api, run):
            # Release-download outages usually clear before the next scheduled run.
            # Carry the last report forward so a second consecutive failure is a change.
            retain_health(args.work_dir, {"scope": HEALTH_SCOPE, **previous_health(api, run)})
            print("::warning::Operational setup failed before discovery (" + os.environ.get("SAFETY_SETUP_OUTCOMES", "inspect setup steps")
                  + "); the previous run succeeded, so Slack waits for a second consecutive failure")
            return
        def dataset_freshness():
            from scripts import catalog_drift_guard as catalog
            return freshness(catalog.get_client(), now=now, scheduler=scheduler)

        def reconciliation_problems():
            return [
                f"{claim['incident']}: unchanged unconfirmed Slack claim >=24 h; owner reconciliation required"
                for claim in (json.loads((args.work_dir / "claims.json").read_text()) if not configuration else [])
                if now - native.timestamp(claim["since"]) >= timedelta(hours=24)]

        readers = [
            ("stewardship_reviews", lambda: ([], review_problems(CATALOG.values(), today=now.date()))),
            ("policy_warnings", lambda: policy_warnings(now)),
            ("audit_freshness", lambda: ([], audit_freshness(api, now=now))),
            ("deployed_image_lag", lambda: ([], deployed_image_lag(api, now=now))),
            ("freshness", lambda: ([], dataset_freshness())),
            ("recovery_identity", lambda: ([], recovery_identity(api))),
        ]
        if probe_outcome == "success":
            readers += [("reconciliation", lambda: ([], reconciliation_problems())),
                        ("heartbeat_series", lambda: (heartbeat_series(now), []))]
        for name, reader in readers:
            try:
                reader_warnings, reader_problems = reader()
                warnings += reader_warnings
                problems += reader_problems
            except Exception as error:  # Each external reader owns its failure finding.
                problems.append(f"Health check incomplete ({name}): {type(error).__name__}: {error}")
        if probe_outcome == "skipped":
            problems.append("Operational setup failed before discovery: " + os.environ.get("SAFETY_SETUP_OUTCOMES", "inspect setup steps"))
        if probe_outcome != "success":
            problems.append(f"Operational discovery {probe_outcome}; inspect Check operational work")
        report_health(api, run, args.work_dir, problems, warnings, now)
        if probe_outcome == "success":
            subprocess.check_call(["gcloud", "logging", "write", "operational-safety-heartbeat", '{"workflow":"operational-safety-check.yml"}',
                "--payload-type=json", "--severity=INFO", "--project=shared-datasets-1"])
        return
    from scripts import catalog_drift_guard as catalog, slack_incidents as incidents
    identity = None if incident_problems() else incidents.Slack(os.environ["SHARED_DATASETS_SLACK_BOT_TOKEN"],
                               os.environ.get("SHARED_DATASETS_SLACK_CHANNEL_ID", "")).identity()
    result = probe(api, run, identity, os.environ.get("SHARED_DATASETS_SLACK_INCIDENTS_SINCE", ""), catalog.get_client(), args.work_dir)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.writelines(f"{key}={str(value).lower()}\n" for key, value in result.items())
    (args.work_dir / "result.json").write_text(json.dumps(result))
    print("OPERATIONAL_SAFETY: " + json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

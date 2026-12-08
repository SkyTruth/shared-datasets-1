from pathlib import Path
import os
import subprocess
import unittest

from ingestion.common import publication as p
from ingestion.common.reset_controls import BUCKET
from scripts import publication_rollout_gate as gate
from test_identity_reset import fixture, install_fixture
from test_publication import MemoryStore
from workflow_helpers import load_workflow, workflow_steps_by_name
from test_ingestion_deploy_workflow import shared_workflow, target_table

ROOT = Path(__file__).resolve().parents[1]


def installed_store(slugs):
    combined = MemoryStore()
    for slug in slugs:
        store, candidate, _ctx = fixture(slug, bucket=BUCKET)
        install_fixture(store, candidate)
        combined.objects.update(store.objects)
        combined.history.update(store.history)
        combined.serial = max(combined.serial, store.serial)
    return combined


class PublicationDeploymentTests(unittest.TestCase):


    def test_both_wdpa_assets_are_required_but_sea_ice_is_independent(self):
        with self.assertRaisesRegex(p.PublicationError, "wdpa-terrestrial"):
            gate.check_deployment(installed_store(["wdpa-marine"]), "wdpa-monthly")
        gate.check_deployment(installed_store(["ims-sea-ice-extent"]), "sea-ice-daily")


    def test_workflows_check_real_state_before_build_and_apply_and_leave_eamlis_alone(self):
        workflow = shared_workflow()
        steps = workflow_steps_by_name(workflow, "prepare")
        for job in ("wdpa-monthly", "sea-ice-daily", "eamlis-monthly"):
            names = list(steps)
            gate_name = "Verify feature-ID publication state"
            self.assertNotIn("Enforce publication rollout HOLD", names)
            self.assertEqual(target_table()[job]["rollout_gate"], job != "eamlis-monthly")
            step = steps[gate_name]
            # An already verified revision performs no mutation. Every fresh
            # attempt still verifies actual installed state before building.
            self.assertEqual(step["if"], "steps.replay.outputs.proceed == 'true' && env.ROLLOUT_GATE == 'true'")
            self.assertNotIn("continue-on-error", step)
            self.assertEqual(step["run"].strip(), 'uv run --frozen --no-dev python scripts/publication_rollout_gate.py --job "$TARGET"')
            self.assertLess(names.index("Authenticate to Google Cloud"), names.index(gate_name))
            self.assertLess(names.index(gate_name), names.index("Load exact tested image"))
            self.assertEqual(workflow["jobs"]["apply"]["needs"], "prepare")


class ScheduleControlTests(unittest.TestCase):
    def setUp(self):
        self.workflow = load_workflow(ROOT / ".github/workflows/ingestion-schedule-control.yml")
        self.steps = workflow_steps_by_name(self.workflow, "control")

    def test_protected_queue_and_resume_requires_publication(self):
        job = self.workflow["jobs"]["control"]
        self.assertEqual(job["environment"], "shared-datasets-production")
        self.assertEqual(job["concurrency"], {"group": "prod-terraform-state", "queue": "max", "cancel-in-progress": False})
        check = self.steps["Verify publication before resuming"]
        self.assertEqual(check["if"], "${{ inputs.action == 'resume' }}")
        self.assertIn('--job "$JOB_NAME" --require-published', check["run"])
        self.assertLess(list(self.steps).index("Verify publication before resuming"), list(self.steps).index("Set schedule state"))

    def test_scope_rejects_other_refs_jobs_and_actions(self):
        script = "\n".join(self.steps[name]["run"] for name in
                           ("Require trusted main workflow", "Validate fixed schedule scope"))
        for ref, job, action, allowed in (
            ("refs/heads/main", "wdpa-monthly", "pause", True),
            ("refs/heads/main", "sea-ice-daily", "resume", True),
            ("refs/heads/other", "wdpa-monthly", "pause", False),
            ("refs/heads/main", "eamlis-monthly", "pause", True),
            ("refs/heads/main", "other-job", "pause", False),
            ("refs/heads/main", "wdpa-monthly", "delete", False),
        ):
            with self.subTest(ref=ref, job=job, action=action):
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                        env={**os.environ, "GITHUB_REF": ref, "JOB_NAME": job, "SCHEDULE_ACTION": action,
                                             "GITHUB_REPOSITORY": "SkyTruth/shared-datasets-1",
                                             "GITHUB_WORKFLOW_REF": "SkyTruth/shared-datasets-1/.github/workflows/ingestion-schedule-control.yml@refs/heads/main"})
                self.assertEqual(result.returncode == 0, allowed, result.stderr)

    def test_eamlis_resume_executes_its_installed_identity_gate(self):
        recorder = 'uv() { printf "%s\\n" "$*"; }\n'
        script = recorder + self.steps["Verify publication before resuming"]["run"]
        for job, tool in (("eamlis-monthly", "eamlis_identity_transition.py require-published"),
                          ("wdpa-monthly", 'publication_rollout_gate.py --job wdpa-monthly --require-published')):
            with self.subTest(job=job):
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                        env={**os.environ, "JOB_NAME": job})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(tool, result.stdout)

    def test_schedule_transitions_are_idempotent_and_reject_unknown_state(self):
        recorder = 'gcloud() { if [[ "$*" == *"value(state)"* ]]; then echo "$TEST_STATE"; else printf "%s\\n" "$*"; fi; }\n'
        script = recorder + self.steps["Set schedule state"]["run"]
        for action, state, mutation, allowed in (
            ("pause", "ENABLED", True, True), ("pause", "PAUSED", False, True),
            ("resume", "PAUSED", True, True), ("resume", "ENABLED", False, True),
            ("pause", "DISABLED", False, False),
        ):
            with self.subTest(action=action, state=state):
                result = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                                        env={**os.environ, "JOB_NAME": "wdpa-monthly", "SCHEDULE_ACTION": action, "TEST_STATE": state})
                self.assertEqual(result.returncode == 0, allowed, result.stderr)
                command = f"scheduler jobs {action} wdpa-monthly --location=us-central1 --project=shared-datasets-1"
                self.assertEqual(command in result.stdout.splitlines(), mutation)

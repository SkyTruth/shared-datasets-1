"""The independent health report exposes disabled event incident alerting."""

import yaml

from scripts import operational_safety_check as safety


def test_independent_health_step_receives_kill_switch_and_bot_availability():
    workflow = yaml.safe_load((safety.ROOT / ".github/workflows/operational-safety-check.yml").read_text())
    job = workflow["jobs"]["safety"]
    health = next(step for step in job["steps"] if step.get("id") == "health")
    assert "SHARED_DATASETS_SLACK_INCIDENTS_ENABLED" not in job.get("if", "")
    assert health["env"]["SHARED_DATASETS_SLACK_INCIDENTS_ENABLED"] == "${{ vars.SHARED_DATASETS_SLACK_INCIDENTS_ENABLED }}"
    assert health["env"]["SHARED_DATASETS_SLACK_BOT_TOKEN"] == "${{ secrets.SHARED_DATASETS_SLACK_BOT_TOKEN }}"
    assert health["env"]["SHARED_DATASETS_SLACK_CHANNEL_ID"] == "${{ vars.SHARED_DATASETS_SLACK_CHANNEL_ID }}"
    assert health["env"]["SHARED_DATASETS_SLACK_WEBHOOK_URL"] == "${{ secrets.SHARED_DATASETS_SLACK_WEBHOOK_URL }}"

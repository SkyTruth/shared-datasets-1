FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:0.11.8 /uv /usr/local/bin/uv
COPY .github/docker/runtime-dependencies/pylock.runtime.toml /app/
RUN uv venv --python /usr/local/bin/python .venv \
    && uv pip sync --preview-features pylock --require-hashes --strict --python .venv/bin/python pylock.runtime.toml
COPY scripts/slack_incident_api.py /app/scripts/slack_incident_api.py
COPY ingestion/__init__.py /app/ingestion/__init__.py
COPY ingestion/common/__init__.py /app/ingestion/common/__init__.py
COPY ingestion/common/decision_events.py /app/ingestion/common/decision_events.py
COPY services/monitoring_slack /app/services/monitoring_slack
CMD ["/app/.venv/bin/python", "-m", "services.monitoring_slack.run"]

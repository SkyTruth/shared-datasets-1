FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/api/python/src:/app

WORKDIR /app

RUN python -m pip install --no-cache-dir \
    "google-cloud-storage>=2.19.0,<3" "flatgeobuf==0.3.1"

COPY api/python/src /app/api/python/src
COPY scripts/compare_releases.py /app/scripts/
COPY ingestion/__init__.py /app/ingestion/__init__.py
COPY ingestion/common/__init__.py ingestion/common/release_feature_model.py ingestion/common/decision_events.py ingestion/common/identity_index.py ingestion/common/publication.py ingestion/common/runtime.py ingestion/common/http.py ingestion/common/translation_source.py /app/ingestion/common/
COPY ingestion/wdpa_monthly/__init__.py ingestion/wdpa_monthly/identity_review.py /app/ingestion/wdpa_monthly/
COPY services/__init__.py services/http_base.py /app/services/
COPY services/catalog_viewer /app/services/catalog_viewer
COPY services/feature_preview_service /app/services/feature_preview_service

CMD ["python", "-m", "services.catalog_viewer.run"]

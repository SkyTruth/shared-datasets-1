FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app
RUN python -m pip install --no-cache-dir "google-cloud-storage>=2.19.0,<3"
COPY ingestion/dataset_usage /app/ingestion/dataset_usage
COPY scripts/catalog_csv.py /app/scripts/catalog_csv.py
COPY catalog/shared-datasets-catalog.csv catalog/dataset-usage.json catalog/dataset-usage-activation.json /app/catalog/
ENTRYPOINT ["python", "-m", "ingestion.dataset_usage.run"]

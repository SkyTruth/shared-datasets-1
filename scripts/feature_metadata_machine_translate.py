#!/usr/bin/env python3
"""Generate feature metadata translation-source CSV rows with deep-translator."""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import re
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ingestion.common import translation_source as translation_csv
from ingestion.common import release_feature_model
from scripts import feature_metadata_localization, translation_local_io


TRANSLATION_COLUMNS = feature_metadata_localization.REQUIRED_TRANSLATION_COLUMNS + feature_metadata_localization.OPTIONAL_TRANSLATION_COLUMNS
DEFAULT_TARGET_OVERRIDES = {
    "es_419": "es",
    "pt_br": "pt",
    "pt_pt": "pt",
    "zh_hans": "zh-CN",
    "zh_hant": "zh-TW",
}
DEFAULT_TRANSLATION_WORKERS = 8
DEFAULT_MAX_REQUESTS_PER_SECOND = 4.0
DEFAULT_RETRY_ATTEMPTS = 2
DEFAULT_RETRY_BASE_SECONDS = 15.0
DEFAULT_CIRCUIT_BREAKER_FAILURES = 100
NUMERIC_STRING_RE = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)*|\d*\.\d+)$")


class FeatureMetadataMachineTranslateError(ValueError):
    """Raised when machine translation rows cannot be generated."""


class Translator(Protocol):
    def translate(self, text: str) -> str:
        """Return translated text."""


class RateLimiter:
    """Token-spaced limiter shared across worker threads."""

    def __init__(self, max_requests_per_second: float) -> None:
        self._interval = 1.0 / max_requests_per_second if max_requests_per_second > 0 else 0.0
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        if self._interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = self._next_at - now
            self._next_at = max(now, self._next_at) + self._interval
        if delay > 0:
            time.sleep(delay)


class CircuitBreaker:
    """Open after too many consecutive failures so a provider ban fails fast."""

    def __init__(self, failure_threshold: int) -> None:
        self._threshold = failure_threshold
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._open = False

    @property
    def open(self) -> bool:
        return self._open

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0

    def record_failure(self) -> None:
        if self._threshold <= 0:
            return
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._open = True


@dataclass(frozen=True)
class TranslationTask:
    feature_id: str
    field: str
    locale: str
    source_value_hash: str
    source_text: str
    target: str

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.feature_id, self.field, self.locale, self.source_value_hash)


def parse_csv_argument(values: Sequence[str]) -> list[str]:
    parsed: list[str] = []
    seen: set[str] = set()
    for value in values:
        for part in str(value or "").split(","):
            normalized = part.strip()
            if not normalized or normalized in seen:
                continue
            parsed.append(normalized)
            seen.add(normalized)
    return parsed


def parse_mapping_arguments(values: Sequence[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in values:
        if "=" not in raw:
            raise FeatureMetadataMachineTranslateError(
                "--translator-target values must use locale=target_code, for example pt_br=pt"
            )
        locale, target = raw.split("=", 1)
        normalized_locale = feature_metadata_localization.normalize_locale(locale)
        normalized_target = target.strip()
        if not normalized_target:
            raise FeatureMetadataMachineTranslateError("--translator-target target code must be non-empty")
        mapping[normalized_locale] = normalized_target
    return mapping


def translator_target_for_locale(locale: str, overrides: Mapping[str, str]) -> str:
    normalized = feature_metadata_localization.normalize_locale(locale)
    if normalized in overrides:
        return overrides[normalized]
    if normalized in DEFAULT_TARGET_OVERRIDES:
        return DEFAULT_TARGET_OVERRIDES[normalized]
    if "_" in normalized:
        return normalized.split("_", 1)[0]
    return normalized


def import_deep_translator_google() -> type[Translator]:
    try:
        from deep_translator import GoogleTranslator
    except ImportError as exc:
        raise FeatureMetadataMachineTranslateError(
            "deep-translator is not installed. Run through uv, for example: "
            "UV_CACHE_DIR=.uv-cache uv run --with deep-translator --with tqdm "
            "python scripts/feature_metadata_machine_translate.py ..."
        ) from exc
    return GoogleTranslator


def deep_translator_factory(provider: str) -> Callable[[str], Translator]:
    normalized = provider.strip().lower()
    if normalized != "google":
        raise FeatureMetadataMachineTranslateError("only the google provider is currently supported")
    translator_class = import_deep_translator_google()

    def factory(target: str) -> Translator:
        return translator_class(source="auto", target=target)

    return factory


def emit_progress(
    *,
    current: int,
    total: int,
    started_at: float,
    label: str,
) -> None:
    percent = 100.0 if total == 0 else (current / total) * 100.0
    elapsed = max(0.0, time.monotonic() - started_at)
    rate = 0.0 if elapsed == 0 else current / elapsed
    remaining = "" if rate <= 0 or current >= total else f", eta_seconds={int((total - current) / rate)}"
    print(
        f"{label}: {current}/{total} ({percent:.1f}%), elapsed_seconds={int(elapsed)}{remaining}",
        file=sys.stderr,
        flush=True,
    )


def translation_key(row: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(row.get("feature_id") or "").strip(),
        str(row.get("field") or "").strip(),
        feature_metadata_localization.normalize_locale(row.get("locale")),
        feature_metadata_localization.normalize_source_value_hash(
            row.get("source_value_hash"),
            context="existing translation row",
        ),
    )


def read_existing_rows(path: Path | None) -> list[dict[str, str]]:
    if path is None or not path.exists():
        return []
    rows = feature_metadata_localization.read_translation_source(path)
    return [{name: getattr(row, name) for name in TRANSLATION_COLUMNS} for row in rows]


def completed_keys(
    rows: Sequence[Mapping[str, Any]], records: Sequence[Mapping[str, Any]]
) -> set[tuple[str, str, str, str]]:
    properties = {str(record["feature_id"]): record["properties"] for record in records}
    return {
        translation_key(row) for row in rows
        if not feature_metadata_localization.translation_failed(
            row, properties.get(str(row["feature_id"]), {}).get(str(row["field"]))
        )
    }


def source_text_for_translation(value: Any, *, stringify_non_string: bool) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value if value.strip() else None
    if not stringify_non_string:
        return None
    return str(value)


def collect_tasks(
    *,
    records: Sequence[Mapping[str, Any]],
    fields: Sequence[str],
    locales: Sequence[str],
    target_by_locale: Mapping[str, str],
    existing_keys: set[tuple[str, str, str, str]],
    stringify_non_string: bool,
    skip_numeric_strings: bool,
) -> tuple[list[TranslationTask], dict[str, Any]]:
    stats: dict[str, Any] = {
        "field_record_counts": {field: 0 for field in fields},
        "missing_field_count": 0,
        "empty_value_count": 0,
        "non_string_value_count": 0,
        "numeric_string_skip_count": 0,
        "existing_current_row_count": 0,
    }
    tasks: list[TranslationTask] = []
    fields_seen: set[str] = set()
    for record_number, record in enumerate(records, start=1):
        feature_id = str(record.get("feature_id") or "").strip()
        properties = record.get("properties")
        if not isinstance(properties, Mapping):
            raise FeatureMetadataMachineTranslateError(f"record {record_number}: properties must be an object")
        for field in fields:
            if field not in properties:
                stats["missing_field_count"] += 1
                continue
            fields_seen.add(field)
            stats["field_record_counts"][field] += 1
            raw_value = properties.get(field)
            if raw_value is not None and not isinstance(raw_value, str) and not stringify_non_string:
                stats["non_string_value_count"] += 1
                continue
            source_text = source_text_for_translation(raw_value, stringify_non_string=stringify_non_string)
            if source_text is None:
                stats["empty_value_count"] += 1
                continue
            if skip_numeric_strings and NUMERIC_STRING_RE.fullmatch(source_text.strip()):
                stats["numeric_string_skip_count"] += 1
                continue
            source_hash = feature_metadata_localization.source_value_hash(raw_value)
            for locale in locales:
                key = (feature_id, field, locale, source_hash)
                if key in existing_keys:
                    stats["existing_current_row_count"] += 1
                    continue
                tasks.append(
                    TranslationTask(
                        feature_id=feature_id,
                        field=field,
                        locale=locale,
                        source_value_hash=source_hash,
                        source_text=source_text,
                        target=target_by_locale[locale],
                    )
                )
    absent_fields = sorted(set(fields) - fields_seen)
    if absent_fields and records:
        raise FeatureMetadataMachineTranslateError(
            "requested field(s) were not present in any metadata record: " + ", ".join(absent_fields)
        )
    return tasks, stats


def translate_unique_values(
    tasks: Sequence[TranslationTask],
    *,
    translator_factory: Callable[[str], Translator],
    sleep_seconds: float,
    on_error: str,
    progress: bool,
    progress_interval_seconds: float,
    workers: int = DEFAULT_TRANSLATION_WORKERS,
    max_requests_per_second: float = DEFAULT_MAX_REQUESTS_PER_SECOND,
    retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
    circuit_breaker_failures: int = DEFAULT_CIRCUIT_BREAKER_FAILURES,
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    if workers < 1:
        raise FeatureMetadataMachineTranslateError("--workers must be at least 1")
    if on_error not in {"fail", "source", "skip"}:
        raise FeatureMetadataMachineTranslateError("--on-error must be fail, source, or skip")

    rate_limiter = RateLimiter(max_requests_per_second)
    circuit_breaker = CircuitBreaker(circuit_breaker_failures)
    unique_pairs = sorted({(task.target, task.source_text) for task in tasks})
    translations: dict[tuple[str, str], str] = {}
    failures: dict[tuple[str, str], str] = {}
    total = len(unique_pairs)
    started_at = time.monotonic()
    last_progress_at = started_at
    completed = 0
    progress_lock = threading.Lock()
    translator_state = threading.local()
    if progress:
        emit_progress(current=0, total=total, started_at=started_at, label="translation-progress")

    def translator_for_target(target: str) -> Translator:
        translators = getattr(translator_state, "translators", None)
        if translators is None:
            translators = {}
            translator_state.translators = translators
        translator = translators.get(target)
        if translator is None:
            translator = translator_factory(target)
            translators[target] = translator
        return translator

    def translate_pair(pair: tuple[str, str]) -> tuple[tuple[str, str], str | None, str | None]:
        target, source_text = pair
        try:
            last_exc: Exception | None = None
            translated = ""
            for attempt in range(retry_attempts + 1):
                if circuit_breaker.open:
                    raise FeatureMetadataMachineTranslateError(
                        "circuit breaker open after repeated consecutive translation failures"
                    )
                if attempt > 0:
                    time.sleep(retry_base_seconds * (2 ** (attempt - 1)))
                rate_limiter.wait()
                try:
                    translator = translator_for_target(target)
                    translated = str(translator.translate(source_text) or "")
                    if not translated.strip():
                        raise FeatureMetadataMachineTranslateError("translator returned an empty value")
                except Exception as exc:  # noqa: BLE001 - retried, then controlled by --on-error.
                    last_exc = exc
                    continue
                last_exc = None
                break
            if last_exc is not None:
                raise last_exc
            circuit_breaker.record_success()
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)
        except Exception as exc:  # noqa: BLE001 - controlled by --on-error.
            circuit_breaker.record_failure()
            if on_error == "fail":
                raise FeatureMetadataMachineTranslateError(
                    f"translation failed for target {target!r}, value {source_text!r}: {exc}"
                ) from exc
            return pair, None, f"{type(exc).__name__}: {exc}"
        return pair, translated, None

    def record_result(pair: tuple[str, str], translated: str | None, failure: str | None) -> None:
        nonlocal completed, last_progress_at
        with progress_lock:
            if failure is not None:
                failures[pair] = failure
            if translated is not None:
                translations[pair] = translated
            completed += 1
            now = time.monotonic()
            if progress and (completed == total or now - last_progress_at >= progress_interval_seconds):
                emit_progress(
                    current=completed,
                    total=total,
                    started_at=started_at,
                    label="translation-progress",
                )
                last_progress_at = now

    if workers == 1:
        for pair in unique_pairs:
            record_result(*translate_pair(pair))
        return translations, failures

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    futures = [executor.submit(translate_pair, pair) for pair in unique_pairs]
    try:
        for future in concurrent.futures.as_completed(futures):
            record_result(*future.result())
    except Exception:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)
    return translations, failures


def write_translation_source(
    path: Path, rows: Sequence[Mapping[str, str]], *,
    expected: Sequence[translation_local_io.FileSnapshot] = (), protected: Sequence[Path] = (),
) -> None:
    with translation_local_io.candidate_output(path, expected=expected, protected=protected) as candidate:
        with translation_csv.write_csv(candidate) as handle:
            writer = csv.DictWriter(handle, fieldnames=list(TRANSLATION_COLUMNS), lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({name: str(row.get(name) or "") for name in TRANSLATION_COLUMNS})
        feature_metadata_localization.read_translation_source(candidate)


def generate_translation_source(
    *,
    canonical_sidecar: Path,
    translation_source: Path,
    locales: Sequence[str],
    fields: Sequence[str],
    schema: Path | None = None,
    existing_translation_source: Path | None = None,
    preserve_existing: bool = True,
    refresh_current: bool = False,
    provider: str = "google",
    target_overrides: Mapping[str, str] | None = None,
    translator_factory: Callable[[str], Translator] | None = None,
    sleep_seconds: float = 0.05,
    review_state: str = "machine_translated",
    on_error: str = "source",
    stringify_non_string: bool = False,
    skip_numeric_strings: bool = False,
    expected_asset_slug: str | None = None,
    expected_release: str | None = None,
    progress: bool = False,
    progress_interval_seconds: float = 30.0,
    workers: int = DEFAULT_TRANSLATION_WORKERS,
    max_requests_per_second: float = DEFAULT_MAX_REQUESTS_PER_SECOND,
    retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
    circuit_breaker_failures: int = DEFAULT_CIRCUIT_BREAKER_FAILURES,
) -> dict[str, Any]:
    if workers < 1:
        raise FeatureMetadataMachineTranslateError("--workers must be at least 1")
    if review_state == feature_metadata_localization.FAILED_REVIEW_STATE:
        raise FeatureMetadataMachineTranslateError("successful --review-state cannot be translation_failed")
    protected = [canonical_sidecar, *([schema] if schema else [])]
    if existing_translation_source and existing_translation_source.absolute() != translation_source.absolute():
        protected.append(existing_translation_source)
    translation_local_io.validate_paths(inputs=protected, outputs=[translation_source])
    expected = translation_local_io.snapshots([*protected, translation_source])
    normalized_locales = feature_metadata_localization.parse_locale_arguments(locales)
    if not normalized_locales:
        raise FeatureMetadataMachineTranslateError("at least one --locale is required")
    normalized_fields = parse_csv_argument(fields)
    if not normalized_fields:
        raise FeatureMetadataMachineTranslateError("at least one --field is required")
    if schema:
        feature_metadata_localization.resolved_translatable_fields(schema=schema, fields=normalized_fields)
    records = list(release_feature_model.read_metadata_sidecar(canonical_sidecar))
    validation = release_feature_model.validate_sidecar_records(
        records,
        expected_asset_slug=expected_asset_slug,
        expected_release=expected_release,
    )
    if not validation.valid:
        raise FeatureMetadataMachineTranslateError("canonical sidecar validation failed: " + "; ".join(validation.errors))

    existing_path = existing_translation_source
    if existing_path is None and translation_source.exists():
        existing_path = translation_source
    existing_rows = read_existing_rows(existing_path) if preserve_existing else []
    target_by_locale = {
        locale: translator_target_for_locale(locale, target_overrides or {})
        for locale in normalized_locales
    }
    existing_keys = completed_keys(existing_rows, records)
    keys_to_skip = set() if refresh_current else existing_keys
    tasks, stats = collect_tasks(
        records=records,
        fields=normalized_fields,
        locales=normalized_locales,
        target_by_locale=target_by_locale,
        existing_keys=keys_to_skip,
        stringify_non_string=stringify_non_string,
        skip_numeric_strings=skip_numeric_strings,
    )
    current_keys = {task.key for task in tasks}
    existing_rows = [row for row in existing_rows if translation_key(row) not in current_keys]

    factory = translator_factory or (deep_translator_factory(provider) if tasks else None)
    translations, failures = translate_unique_values(
        tasks,
        translator_factory=factory,
        sleep_seconds=sleep_seconds,
        on_error=on_error,
        progress=progress,
        progress_interval_seconds=progress_interval_seconds,
        workers=workers,
        max_requests_per_second=max_requests_per_second,
        retry_attempts=retry_attempts,
        retry_base_seconds=retry_base_seconds,
        circuit_breaker_failures=circuit_breaker_failures,
    )

    generated_rows: list[dict[str, str]] = []
    skipped_error_rows = 0
    for task in tasks:
        pair = (task.target, task.source_text)
        translated = translations.get(pair)
        failed = failures.get(pair)
        if failed and on_error == "skip":
            skipped_error_rows += 1
            continue
        generated_rows.append(
            {
                "feature_id": task.feature_id,
                "field": task.field,
                "locale": task.locale,
                "source_value_hash": task.source_value_hash,
                "value": "" if failed else translated,
                "review_state": feature_metadata_localization.FAILED_REVIEW_STATE if failed else review_state,
                "notes": (
                    f"machine translation failed; provider={provider}; target={task.target}"
                    if failed
                    else f"provider={provider}; target={task.target}"
                ),
            }
        )

    output_rows = [*existing_rows, *generated_rows]
    write_translation_source(translation_source, output_rows, expected=expected, protected=protected)
    failed_keys = [list(task.key) for task in tasks if (task.target, task.source_text) in failures]

    return {
        "valid": True,
        "complete": not failed_keys,
        "successful_task_count": len(tasks) - len(failed_keys),
        "failed_task_count": len(failed_keys),
        "failed_task_keys": failed_keys,
        "outstanding_current_task_count": len(failed_keys),
        "translation_source_schema": feature_metadata_localization.TRANSLATION_SOURCE_SCHEMA,
        "provider": provider,
        "canonical_sidecar": str(canonical_sidecar),
        "translation_source": str(translation_source),
        "existing_translation_source": str(existing_path) if existing_path else "",
        "locales": normalized_locales,
        "fields": normalized_fields,
        "target_by_locale": target_by_locale,
        "workers": workers,
        "max_requests_per_second": max_requests_per_second,
        "retry_attempts": retry_attempts,
        "feature_count": validation.feature_count,
        "existing_row_count": len(existing_rows),
        "generated_row_count": len(generated_rows),
        "output_row_count": len(output_rows),
        "requested_task_count": len(tasks),
        "translated_unique_value_count": len(translations),
        "translation_failure_count": len(failures),
        "skipped_error_row_count": skipped_error_rows,
        **stats,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--canonical-sidecar", required=True, type=Path)
    parser.add_argument("--translation-source", required=True, type=Path)
    parser.add_argument("--existing-translation-source", type=Path)
    parser.add_argument("--schema", type=Path, help="Optional release schema used to validate requested fields.")
    parser.add_argument("--locale", action="append", default=[], help="Locale to generate. May be repeated or comma-separated.")
    parser.add_argument("--field", action="append", default=[], help="Metadata property field to translate. May be repeated.")
    parser.add_argument("--asset-slug", help="Expected asset slug for sidecar validation.")
    parser.add_argument("--release", help="Expected release date for sidecar validation.")
    parser.add_argument("--provider", default="google", help="deep-translator provider. Currently only google is supported.")
    parser.add_argument(
        "--translator-target",
        action="append",
        default=[],
        help="Override translator target code for a locale, for example pt_br=pt. May be repeated.",
    )
    parser.add_argument("--sleep-seconds", type=float, default=0.05)
    parser.add_argument("--workers", type=int, default=DEFAULT_TRANSLATION_WORKERS)
    parser.add_argument(
        "--max-rps",
        type=float,
        default=DEFAULT_MAX_REQUESTS_PER_SECOND,
        help="Global translator request rate cap shared by all workers. 0 disables the limiter.",
    )
    parser.add_argument(
        "--retry-attempts",
        type=int,
        default=DEFAULT_RETRY_ATTEMPTS,
        help="Retries per unique value with exponential backoff before --on-error applies.",
    )
    parser.add_argument("--retry-base-seconds", type=float, default=DEFAULT_RETRY_BASE_SECONDS)
    parser.add_argument(
        "--circuit-breaker-failures",
        type=int,
        default=DEFAULT_CIRCUIT_BREAKER_FAILURES,
        help="Consecutive failures before remaining values fail fast. 0 disables the breaker.",
    )
    parser.add_argument("--review-state", default="machine_translated")
    parser.add_argument("--on-error", choices=("fail", "source", "skip"), default="source", help="source: persist failed tasks for canonical fallback; skip: omit failed tasks; fail: preserve CSV and abort. Partial work exits 1.")
    parser.add_argument("--no-preserve-existing", action="store_true")
    parser.add_argument("--refresh-current", action="store_true")
    parser.add_argument("--stringify-non-string", action="store_true")
    parser.add_argument("--skip-numeric-strings", action="store_true")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument(
        "--progress-interval-seconds",
        type=float,
        default=30.0,
        help="When --progress is set, emit one compact stderr progress line at this interval.",
    )
    parser.add_argument("--report", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        report_expected = translation_local_io.snapshots([args.report]) if args.report else ()
        if args.report:
            translation_local_io.validate_paths(
                inputs=[args.canonical_sidecar, args.translation_source, *([args.schema] if args.schema else []), *([args.existing_translation_source] if args.existing_translation_source else [])],
                outputs=[args.report],
            )
        report = generate_translation_source(
            canonical_sidecar=args.canonical_sidecar,
            translation_source=args.translation_source,
            existing_translation_source=args.existing_translation_source,
            locales=args.locale,
            fields=args.field,
            schema=args.schema,
            preserve_existing=not args.no_preserve_existing,
            refresh_current=args.refresh_current,
            provider=args.provider,
            target_overrides=parse_mapping_arguments(args.translator_target),
            sleep_seconds=args.sleep_seconds,
            workers=args.workers,
            max_requests_per_second=args.max_rps,
            retry_attempts=args.retry_attempts,
            retry_base_seconds=args.retry_base_seconds,
            circuit_breaker_failures=args.circuit_breaker_failures,
            review_state=args.review_state,
            on_error=args.on_error,
            stringify_non_string=args.stringify_non_string,
            skip_numeric_strings=args.skip_numeric_strings,
            expected_asset_slug=args.asset_slug,
            expected_release=args.release,
            progress=args.progress,
            progress_interval_seconds=args.progress_interval_seconds,
        )
        if args.report:
            translation_local_io.write_json(args.report, report, expected=report_expected, protected=[args.canonical_sidecar, args.translation_source, *([args.schema] if args.schema else []), *([args.existing_translation_source] if args.existing_translation_source else [])])
    except (
        FeatureMetadataMachineTranslateError,
        feature_metadata_localization.FeatureMetadataLocalizationError,
        release_feature_model.ReleaseFeatureModelError,
        OSError,
        csv.Error,
        json.JSONDecodeError,
    ) as exc:
        print(f"feature-metadata-machine-translate failed: {exc}; earlier per-file commits may remain", file=sys.stderr)
        return 2
    payload = json.dumps(report, indent=2, sort_keys=True) + "\n"
    print(payload, end="")
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

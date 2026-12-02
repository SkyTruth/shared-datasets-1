"""Release-oriented vector feature model helpers.

The release feature model has one addressable feature identity:
``feature_id``. Source-backed IDs are used directly when a source field is
unique, nonblank, index-like, and URL-friendly. Otherwise shared-datasets
assigns monotonic decimal-string IDs from a persisted release mapping.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field as dataclass_field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Iterable, Iterator, Mapping, Sequence


RELEASE_FEATURE_MODEL_SCHEMA_VERSION = 2
RELEASE_MANIFEST_SCHEMA_VERSION = 2
METADATA_SIDECAR_SCHEMA_VERSION = 2
RELEASE_SCHEMA_SCHEMA_VERSION = 2
FEATURE_IDENTITY_SCHEMA_VERSION = 1
GENERATED_SEQUENCE_STATE_VERSION = 1
IDENTITY_CONTRACT_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
GENERATED_SEQUENCE_EXHAUSTED = 10**64
GENERATED_FEATURE_ID_RE = re.compile(r"^[1-9][0-9]{0,63}$")
IDENTITY_DECISIONS_SCHEMA_VERSION = 1
IDENTITY_DECISION_POLICY = "identity_key_corroboration_v1"
FEATURE_IDENTITY_RESOLUTION_SCHEMA_VERSION = 1
FEATURE_ID_ALGORITHM = "shared-datasets-feature-identity:v2"
HASH_ALGORITHM = "sha256"
GEOMETRY_HASH_ALGORITHM = "sha256:canonical-geometry:v1"
GEOMETRY_HASH_ALGORITHM_V2 = "sha256:canonical-geometry:v2"
GEOMETRY_HASH_ALGORITHMS = frozenset({GEOMETRY_HASH_ALGORITHM, GEOMETRY_HASH_ALGORITHM_V2})
# Historical source-blob declarations remain readable without making them
# computable by geometry_hash(), buildable, or eligible for release comparison.
MANIFEST_GEOMETRY_HASH_ALGORITHMS = GEOMETRY_HASH_ALGORITHMS | {"sha256:source-gpkg-geometry-blob:v1"}
PROPERTIES_HASH_ALGORITHM = "sha256:canonical-feature-properties:v1"
FEATURE_ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")
SHA256_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ARTIFACT_HASH_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
REQUIRED_VECTOR_ARTIFACT_ROLES = ("fgb", "pmtiles", "metadata", "schema", "manifest")
IDENTITY_RESOLUTION_ACTIONS = frozenset(
    {
        # Give this release's record the feature_id of a feature it matched.
        "reuse_previous_feature_id",
        # Deliberately break continuity: this is not the feature it resembles.
        "assign_new_feature_id",
        # The identity key already owns a feature_id and keeps it. Use when the
        # source kept a record's key but changed its content enough to trip the
        # gate: the key settles identity, so the record keeps the ID it has.
        # Reusing a *matched* feature's ID here would merge two distinct
        # records, and assigning a new one would abandon a live ID.
        "keep_previous_key_mapping",
    }
)
IDENTITY_AMBIGUITY_TYPE_UNKNOWN = "unknown"
IDENTITY_AMBIGUITY_TYPES = frozenset(
    {
        "same_geometry_changed_properties",
        "same_properties_changed_geometry",
        "conflicting_partial_matches",
    }
)
REQUIRED_VECTOR_FGB_PROPERTIES = (
    "feature_id",
    "geometry_hash",
    "properties_hash",
)
EXACT_VECTOR_PMTILES_PROPERTIES = ("feature_id",)
DEFAULT_MAX_SIDECAR_RECORD_BYTES = 900 * 1024
HASH_EXCLUDED_PROPERTIES = frozenset(
    {
        "feature_id",
        "geometry_hash",
        "properties_hash",
        "provenance",
        "run_id",
        "run_timestamp",
        "updated_at",
        "created_at",
    }
)


class ReleaseFeatureModelError(ValueError):
    """Raised when release feature model payloads are invalid."""


@dataclass(frozen=True)
class FeatureRecord:
    feature_id: str
    geometry_hash: str
    properties_hash: str
    geometry: Mapping[str, Any] | None
    properties: Mapping[str, Any]
    provenance: Mapping[str, Any]


@dataclass(frozen=True)
class SidecarRecord:
    schema_version: int
    asset_slug: str
    release: str
    feature_id: str
    geometry_hash: str
    properties_hash: str
    properties: Mapping[str, Any]
    provenance: Mapping[str, Any]
    identity_key: Sequence[str] | None = None


@dataclass(frozen=True)
class IdentityAmbiguity:
    ambiguity_type: str
    identity_key: tuple[str, ...]
    geometry_hash: str
    properties_hash: str
    matching_geometry_feature_ids: tuple[str, ...]
    matching_properties_feature_ids: tuple[str, ...]
    matching_geometry_properties_hashes: tuple[str, ...] = ()
    matching_properties_geometry_hashes: tuple[str, ...] = ()


@dataclass(frozen=True)
class IdentityAmbiguityScan:
    """Outcome of comparing a release against its previous-release baseline."""

    ambiguities: tuple[IdentityAmbiguity, ...]
    key_corroborated_count: int = 0

    def __iter__(self):
        return iter(self.ambiguities)

    def __len__(self) -> int:
        return len(self.ambiguities)

    def __getitem__(self, index):
        return self.ambiguities[index]


@dataclass(frozen=True)
class IdentityResolution:
    action: str
    release: str
    identity_key: tuple[str, ...]
    geometry_hash: str
    properties_hash: str
    matching_geometry_feature_ids: tuple[str, ...]
    matching_properties_feature_ids: tuple[str, ...]
    matching_geometry_properties_hashes: tuple[str, ...]
    matching_properties_geometry_hashes: tuple[str, ...]
    rationale: str
    reviewer: str
    pr_reference: str
    reuse_feature_id: str | None = None


@dataclass(frozen=True)
class ValidationResult:
    valid: bool
    feature_count: int
    duplicate_feature_ids: tuple[str, ...]
    duplicate_identity_keys: tuple[tuple[str, ...], ...]
    oversized_feature_ids: tuple[str, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class ReleaseSchemaField:
    name: str
    type: str
    nullable: bool = True
    projectable: bool = True


def canonical_json(value: Any) -> str:
    """Serialize a value into stable, compact JSON for hashing and manifests."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(value: bytes | str) -> str:
    payload = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(payload).hexdigest()


def normalize_number(value: int | float) -> int | float:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if value == 0:
        return 0
    return float(format(value, ".15g"))


def normalize_geometry(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): normalize_geometry(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [normalize_geometry(item) for item in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return normalize_number(value)
    return value


def normalize_geometry_exact(value: Any) -> Any:
    """Collapse integer/decimal spelling without rounding coordinate values."""
    if isinstance(value, Mapping):
        return {key: normalize_geometry_exact(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_geometry_exact(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def geometry_hash(geometry: Mapping[str, Any] | None, *, algorithm: str = GEOMETRY_HASH_ALGORITHM) -> str:
    if not isinstance(algorithm, str) or algorithm not in GEOMETRY_HASH_ALGORITHMS:
        raise ReleaseFeatureModelError("unsupported geometry hash algorithm")
    # V1 is persisted identity evidence for other datasets; never change its bytes.
    normalized = normalize_geometry(geometry) if algorithm == GEOMETRY_HASH_ALGORITHM else normalize_geometry_exact(geometry)
    return "sha256:" + sha256_hex(canonical_json(normalized))


def properties_hash(properties: Mapping[str, Any], *, exclude_properties: Sequence[str] = ()) -> str:
    excluded = HASH_EXCLUDED_PROPERTIES | set(exclude_properties)
    payload = {key: properties[key] for key in sorted(properties) if key not in excluded}
    return "sha256:" + sha256_hex(canonical_json(payload))


def validate_feature_id(feature_id: str) -> None:
    if not FEATURE_ID_RE.fullmatch(feature_id):
        raise ReleaseFeatureModelError("feature_id must be 1-64 alphanumeric characters")


def validate_hash(value: str, *, label: str) -> None:
    if not SHA256_HASH_RE.fullmatch(value):
        raise ReleaseFeatureModelError(f"{label} must be sha256: followed by 64 lowercase hex characters")


def source_field_feature_id(*, source_field: str, source_value: Any) -> str:
    """Return a feature ID copied directly from a source field value."""
    if source_field is None or not str(source_field).strip():
        raise ReleaseFeatureModelError("source field must be non-empty")
    if source_value is None:
        raise ReleaseFeatureModelError("feature_id must be 1-64 alphanumeric characters")
    feature_id = str(source_value).strip()
    validate_feature_id(feature_id)
    return feature_id


def source_fields_identity_key(properties: Mapping[str, Any], source_fields: Sequence[str]) -> tuple[str, ...]:
    fields = tuple(str(field).strip() for field in source_fields if str(field).strip())
    if not fields:
        raise ReleaseFeatureModelError("source-field identity requires at least one source field")
    if len(fields) > 2:
        raise ReleaseFeatureModelError("source-field identity accepts at most two source fields")
    values: list[str] = []
    for field in fields:
        raw_value = properties.get(field)
        value = "" if raw_value is None else str(raw_value).strip()
        if not value:
            raise ReleaseFeatureModelError(f"source identity field {field!r} is blank")
        values.append(value)
    return tuple(values)


def content_identity_key(*, geometry_hash_value: str, properties_hash_value: str) -> tuple[str, str]:
    validate_hash(geometry_hash_value, label="geometry_hash")
    validate_hash(properties_hash_value, label="properties_hash")
    return (geometry_hash_value, properties_hash_value)


def identity_key_from_record(record: Mapping[str, Any]) -> tuple[str, ...]:
    raw_key = record.get("identity_key")
    if isinstance(raw_key, Sequence) and not isinstance(raw_key, (str, bytes, bytearray)):
        key = tuple(str(part) for part in raw_key)
        if key:
            return key
    geometry_hash_value = str(record.get("geometry_hash") or "")
    properties_hash_value = str(record.get("properties_hash") or "")
    if geometry_hash_value and properties_hash_value:
        return content_identity_key(
            geometry_hash_value=geometry_hash_value,
            properties_hash_value=properties_hash_value,
        )
    feature_id = str(record.get("feature_id") or "")
    if feature_id:
        return (feature_id,)
    raise ReleaseFeatureModelError("record does not contain an identity key")


def previous_feature_id_mapping(
    records: Iterable[SidecarRecord | Mapping[str, Any]],
) -> Mapping[tuple[str, ...], str]:
    if isinstance(records, IdentityRecordIndex):
        return records.mapping()
    mapping: dict[tuple[str, ...], str] = {}
    for index, record in enumerate(records, start=1):
        payload = asdict(record) if isinstance(record, SidecarRecord) else dict(record)
        feature_id = str(payload.get("feature_id") or "").strip()
        validate_feature_id(feature_id)
        key = identity_key_from_record(payload)
        if key in mapping and mapping[key] != feature_id:
            raise ReleaseFeatureModelError(
                f"duplicate previous identity key at record {index}: {key}"
            )
        mapping[key] = feature_id
    return mapping


def normalize_identity_key(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ReleaseFeatureModelError(f"{label} must be a non-empty array")
    key = tuple(str(part).strip() for part in value)
    if not key or any(not part for part in key):
        raise ReleaseFeatureModelError(f"{label} must contain non-empty strings")
    return key


def normalize_feature_id_tuple(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ReleaseFeatureModelError(f"{label} must be an array")
    feature_ids = tuple(sorted({str(part).strip() for part in value if str(part).strip()}))
    for feature_id in feature_ids:
        validate_feature_id(feature_id)
    return feature_ids


def normalize_hash_tuple(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ReleaseFeatureModelError(f"{label} must be an array")
    hashes = tuple(sorted({str(part).strip() for part in value if str(part).strip()}))
    for hash_value in hashes:
        validate_hash(hash_value, label=label)
    return hashes


def project_identity_records(
    records: Iterable[Mapping[str, Any]], *, exclude_properties: Sequence[str] = (),
) -> Iterable[dict[str, Any]]:
    """Discard payloads at the boundary after applying the declared hash policy."""
    for record in records:
        payload = {field: getattr(record, field) for field in ("feature_id", "geometry_hash", "properties_hash", "identity_key", "properties")} if isinstance(record, SidecarRecord) else record
        projected = {field: payload[field] for field in ("feature_id", "geometry_hash", "properties_hash", "identity_key") if field in payload}
        properties = payload.get("properties")
        if exclude_properties and isinstance(properties, Mapping):
            projected["properties_hash"] = properties_hash(properties, exclude_properties=exclude_properties)
            if projected.get("geometry_hash"):
                projected["identity_key"] = list(content_identity_key(
                    geometry_hash_value=projected["geometry_hash"], properties_hash_value=projected["properties_hash"],
                ))
        yield projected


def validate_generated_sequence(value: Any, *, label: str = "next generated feature ID") -> int:
    if type(value) is not int or not 1 <= value <= GENERATED_SEQUENCE_EXHAUSTED:
        raise ReleaseFeatureModelError(f"{label} must be an integer between 1 and 10**64 (not bool)")
    return value


def validate_identity_contract(value: Any) -> str:
    """An identity namespace is distinct from a manifest serialization version."""
    if not isinstance(value, str) or len(value) > 64 or not IDENTITY_CONTRACT_RE.fullmatch(value):
        raise ReleaseFeatureModelError("identity contract must be a lowercase slug of at most 64 characters")
    return value


@dataclass(frozen=True)
class GeneratedIdentitySnapshot:
    """Exact latest manifest observed before a generated release was built."""

    path: str
    generation: int
    sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.path, str) or not self.path.startswith("gs://"):
            raise ReleaseFeatureModelError("identity snapshot path must be a gs:// URI")
        if type(self.generation) is not int or self.generation <= 0:
            raise ReleaseFeatureModelError("identity snapshot generation must be a positive integer")
        if not isinstance(self.sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise ReleaseFeatureModelError("identity snapshot sha256 must be a lowercase SHA-256 digest")


class IdentityRecordIndex(ABC):
    """Validated, repeatable identity records whose indexes live outside RAM."""

    @abstractmethod
    def __iter__(self): ...

    @abstractmethod
    def __len__(self): ...

    @abstractmethod
    def add(self, record: Mapping[str, Any]) -> None: ...

    @abstractmethod
    def mapping(self) -> Mapping[tuple[str, ...], str]: ...

    @abstractmethod
    def validate_baseline(self, next_feature_id: int) -> None: ...

    @property
    @abstractmethod
    def excluded_properties(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class GeneratedIdentityBaseline:
    """Allocation authority kept together with the previous identity records.

    Local callers explicitly establish provenance. Remote adapters must verify a
    versioned manifest and its exact sidecar before constructing this value.
    """

    records: tuple[Mapping[str, Any], ...] | IdentityRecordIndex
    next_feature_id: int
    release: str | None
    snapshot: GeneratedIdentitySnapshot | None = None
    contract_id: str = dataclass_field(kw_only=True)

    def __post_init__(self) -> None:
        validate_identity_contract(self.contract_id)
        validate_generated_sequence(self.next_feature_id)
        if self.snapshot is not None and not isinstance(
            self.snapshot, GeneratedIdentitySnapshot
        ):
            raise ReleaseFeatureModelError(
                "generated baseline snapshot must be a validated snapshot reference"
            )
        if isinstance(self.records, IdentityRecordIndex):
            self.records.validate_baseline(self.next_feature_id)
            if self.release is None and (
                len(self.records)
                or self.next_feature_id != 1
                or self.snapshot is not None
            ):
                raise ReleaseFeatureModelError(
                    "genesis requires no records, next-ID 1, and no previous snapshot"
                )
            if self.release is not None and (
                not isinstance(self.release, str) or not self.release.strip()
            ):
                raise ReleaseFeatureModelError(
                    "generated baseline release must be a nonempty string"
                )
            return
        records = tuple(
            MappingProxyType(
                {
                    field: normalize_identity_key(
                        record[field], label="baseline identity key"
                    )
                    if field == "identity_key" and record[field] is not None
                    else record[field]
                    for field in (
                        "feature_id",
                        "geometry_hash",
                        "properties_hash",
                        "identity_key",
                    )
                    if field in record
                }
            )
            for record in self.records
        )
        mapping = previous_feature_id_mapping(records)
        if len(mapping) != len(records) or len(set(mapping.values())) != len(mapping):
            raise ReleaseFeatureModelError(
                "generated baseline has duplicate feature IDs or identity keys"
            )
        for feature_id in mapping.values():
            if not GENERATED_FEATURE_ID_RE.fullmatch(feature_id):
                raise ReleaseFeatureModelError(
                    "generated baseline IDs must be canonical positive decimal strings"
                )
            if int(feature_id) >= self.next_feature_id:
                raise ReleaseFeatureModelError(
                    "next generated feature ID must exceed every previous allocation"
                )
        if self.release is None:
            if records or self.next_feature_id != 1 or self.snapshot is not None:
                raise ReleaseFeatureModelError(
                    "genesis requires no records, next-ID 1, and no previous snapshot"
                )
        elif not isinstance(self.release, str) or not self.release.strip():
            raise ReleaseFeatureModelError(
                "generated baseline release must be a nonempty string"
            )
        object.__setattr__(self, "records", records)

    @classmethod
    def genesis(cls, *, contract_id: str) -> GeneratedIdentityBaseline:
        return cls(records=(), next_feature_id=1, release=None, contract_id=contract_id)


@dataclass(frozen=True)
class GeneratedFeatureAllocation:
    ids_by_key: Mapping[tuple[str, ...], str]
    next_feature_id: int


def allocate_generated_feature_id(
    *,
    previous_feature_id: str | None,
    override: str | None,
    force_new: bool,
    next_sequence: int,
) -> tuple[str, int]:
    """One allocation rule; callers establish uniqueness and legal overrides."""
    if override is not None:
        return override, next_sequence
    if previous_feature_id is not None and not force_new:
        return previous_feature_id, next_sequence
    if next_sequence == GENERATED_SEQUENCE_EXHAUSTED:
        raise ReleaseFeatureModelError("generated feature ID sequence is exhausted")
    return str(next_sequence), next_sequence + 1


def assign_generated_feature_ids(
    identity_keys: Iterable[Sequence[str]],
    *,
    baseline: GeneratedIdentityBaseline,
    feature_id_overrides: Mapping[Sequence[str], str] | None = None,
    force_new_identity_keys: Iterable[Sequence[str]] = (),
) -> GeneratedFeatureAllocation:
    """Continue verified sequence state; deleted IDs never become available."""
    previous = previous_feature_id_mapping(baseline.records)
    overrides: dict[tuple[str, ...], str] = {}
    for raw_key, raw_feature_id in (feature_id_overrides or {}).items():
        key = tuple(str(part) for part in raw_key)
        feature_id = str(raw_feature_id).strip()
        if key in previous and previous[key] != feature_id:
            raise ReleaseFeatureModelError(
                f"feature_id override conflicts with previous mapping for identity key: {key}"
            )
        if feature_id not in previous.values():
            raise ReleaseFeatureModelError(
                "feature_id override must reuse an existing baseline allocation"
            )
        if key in overrides and overrides[key] != feature_id:
            raise ReleaseFeatureModelError(
                f"duplicate feature_id override for identity key: {key}"
            )
        overrides[key] = feature_id
    force_new = {
        tuple(str(part) for part in raw_key) for raw_key in force_new_identity_keys
    }
    if force_new & overrides.keys():
        raise ReleaseFeatureModelError(
            "identity cannot both reuse and force a new feature ID"
        )
    assigned: dict[tuple[str, ...], str] = {}
    next_sequence = baseline.next_feature_id
    for raw_key in identity_keys:
        key = normalize_identity_key(raw_key, label="generated identity key")
        if key in assigned:
            raise ReleaseFeatureModelError(
                f"duplicate identity key while assigning feature_id: {key}"
            )
        assigned[key], next_sequence = allocate_generated_feature_id(
            previous_feature_id=previous.get(key),
            override=overrides.get(key),
            force_new=key in force_new,
            next_sequence=next_sequence,
        )
    if len(set(assigned.values())) != len(assigned):
        raise ReleaseFeatureModelError(
            "generated allocation would assign the same feature ID to multiple identities"
        )
    return GeneratedFeatureAllocation(MappingProxyType(assigned), next_sequence)


def generated_baseline_from_manifest(
    manifest: Mapping[str, Any],
    records: Iterable[Mapping[str, Any]],
    *,
    expected_contract_id: str,
    snapshot: GeneratedIdentitySnapshot | None = None,
) -> GeneratedIdentityBaseline:
    identity = manifest.get("identity")
    validate_identity_metadata(identity)
    if not identity["strategy"].startswith("generated_sequence"):
        raise ReleaseFeatureModelError(
            "allocation baseline requires generated sequence identity"
        )
    if identity.get("sequence_state_version") != GENERATED_SEQUENCE_STATE_VERSION:
        raise ReleaseFeatureModelError(
            "legacy generated sequence is unverified; reviewed historical sequence migration required"
        )
    validate_identity_contract(expected_contract_id)
    if identity.get("contract_id") != expected_contract_id:
        raise ReleaseFeatureModelError(
            "retired or different identity contract cannot seed new allocations"
        )
    if isinstance(records, IdentityRecordIndex) and set(records.excluded_properties) != set(identity.get("properties_hash_excluded_properties", ())):
        raise ReleaseFeatureModelError("indexed baseline does not apply the manifest's property exclusion policy")
    return GeneratedIdentityBaseline(
        records=records
        if isinstance(records, IdentityRecordIndex)
        else tuple(
            project_identity_records(
                records,
                exclude_properties=identity.get(
                    "properties_hash_excluded_properties", ()
                ),
            )
        ),
        next_feature_id=identity["next_generated_feature_id_after_release"],
        release=manifest.get("release"),
        snapshot=snapshot,
        contract_id=expected_contract_id,
    )


def classify_identity_matches(
    record: Mapping[str, Any],
    *,
    geometry_records: Iterable[tuple[str, str]],
    properties_records: Iterable[tuple[str, str]],
    baseline_geometry: str | None,
    match_properties: bool = True,
) -> tuple[IdentityAmbiguity | None, bool]:
    """Classify one record using identical rules for every index implementation."""
    geometry_hash_value = str(record.get("geometry_hash") or "").strip()
    properties_hash_value = str(record.get("properties_hash") or "").strip()
    geometry_records, properties_records = (
        tuple(geometry_records),
        tuple(properties_records),
    )
    corroborated = (
        baseline_geometry is not None and baseline_geometry == geometry_hash_value
    )
    geometry_matches = tuple(
        sorted({feature_id for feature_id, _hash in geometry_records})
    )
    properties_matches = tuple(
        sorted({feature_id for feature_id, _hash in properties_records})
    )
    geometry_properties_hashes = tuple(
        sorted({_hash for _feature_id, _hash in geometry_records if _hash})
    )
    properties_geometry_hashes = tuple(
        sorted({_hash for _feature_id, _hash in properties_records if _hash})
    )
    if not match_properties:
        if not geometry_matches:
            return None, False
        if len(geometry_matches) == 1 and geometry_properties_hashes == (
            properties_hash_value,
        ):
            return None, False
        if corroborated:
            return None, True
        return IdentityAmbiguity(
            ambiguity_type="same_geometry_changed_properties",
            identity_key=identity_key_from_record(record),
            geometry_hash=geometry_hash_value,
            properties_hash=properties_hash_value,
            matching_geometry_feature_ids=geometry_matches,
            matching_properties_feature_ids=(),
            matching_geometry_properties_hashes=geometry_properties_hashes,
            matching_properties_geometry_hashes=(),
        ), False
    if not geometry_matches and not properties_matches:
        return None, False
    if geometry_matches == properties_matches and len(geometry_matches) == 1:
        return None, False
    if corroborated:
        return None, True
    if geometry_matches and not properties_matches:
        ambiguity_type = "same_geometry_changed_properties"
    elif properties_matches and not geometry_matches:
        ambiguity_type = "same_properties_changed_geometry"
    else:
        ambiguity_type = "conflicting_partial_matches"
    return IdentityAmbiguity(
        ambiguity_type=ambiguity_type,
        identity_key=identity_key_from_record(record),
        geometry_hash=geometry_hash_value,
        properties_hash=properties_hash_value,
        matching_geometry_feature_ids=geometry_matches,
        matching_properties_feature_ids=properties_matches,
        matching_geometry_properties_hashes=geometry_properties_hashes,
        matching_properties_geometry_hashes=properties_geometry_hashes,
    ), False


def find_identity_ambiguities(
    new_records: Iterable[Mapping[str, Any]],
    *,
    previous_records: Iterable[SidecarRecord | Mapping[str, Any]],
    match_properties: bool = True,
) -> IdentityAmbiguityScan:
    """Find partial hash matches that require maintainer resolution.

    Hash matching alone is not a reliable identity signal for sources that file
    several records on one footprint, so a record is not escalated when its
    identity key is unchanged **and** the previous feature carrying that same
    key has the same geometry hash. The content corroborates the key, so
    identity is not in question and there is nothing for a maintainer to
    decide. Both halves are load-bearing: the key alone would miss a recycled
    or reassigned source key, and the geometry alone is what makes duplicate
    footprints look ambiguous in the first place.

    Suppressions are counted and reported so the volume of automatically
    resolved ambiguity stays visible in release provenance.
    """
    by_geometry: dict[str, list[tuple[str, str]]] = {}
    by_properties: dict[str, list[tuple[str, str]]] = {}
    baseline_geometry_by_key: dict[tuple[str, ...], str | None] = {}
    for record in previous_records:
        payload = asdict(record) if isinstance(record, SidecarRecord) else dict(record)
        feature_id = str(payload.get("feature_id") or "").strip()
        geometry_hash_value = str(payload.get("geometry_hash") or "").strip()
        properties_hash_value = str(payload.get("properties_hash") or "").strip()
        if feature_id and geometry_hash_value:
            by_geometry.setdefault(geometry_hash_value, []).append(
                (feature_id, properties_hash_value)
            )
        if match_properties and feature_id and properties_hash_value:
            by_properties.setdefault(properties_hash_value, []).append(
                (feature_id, geometry_hash_value)
            )
        baseline_key = identity_key_from_record(payload)
        if baseline_key and geometry_hash_value:
            if (
                baseline_key in baseline_geometry_by_key
                and baseline_geometry_by_key[baseline_key] != geometry_hash_value
            ):
                # A key that mapped to more than one footprint cannot corroborate.
                baseline_geometry_by_key[baseline_key] = None
            else:
                baseline_geometry_by_key[baseline_key] = geometry_hash_value

    ambiguities: list[IdentityAmbiguity] = []
    key_corroborated = 0
    for record in new_records:
        geometry_hash_value = str(record.get("geometry_hash") or "").strip()
        properties_hash_value = str(record.get("properties_hash") or "").strip()
        baseline_geometry = baseline_geometry_by_key.get(
            identity_key_from_record(record)
        )
        ambiguity, corroborated = classify_identity_matches(
            record,
            geometry_records=by_geometry.get(geometry_hash_value, ()),
            properties_records=by_properties.get(properties_hash_value, ()),
            baseline_geometry=baseline_geometry,
            match_properties=match_properties,
        )
        key_corroborated += int(corroborated)
        if ambiguity is not None:
            ambiguities.append(ambiguity)
    return IdentityAmbiguityScan(
        ambiguities=tuple(ambiguities),
        key_corroborated_count=key_corroborated,
    )


def identity_ambiguity_to_dict(ambiguity: IdentityAmbiguity) -> dict[str, Any]:
    return {
        "ambiguity_type": ambiguity.ambiguity_type,
        "new_identity_key": list(ambiguity.identity_key),
        "new_geometry_hash": ambiguity.geometry_hash,
        "new_properties_hash": ambiguity.properties_hash,
        "matching_geometry_feature_ids": list(ambiguity.matching_geometry_feature_ids),
        "matching_properties_feature_ids": list(ambiguity.matching_properties_feature_ids),
        "matching_geometry_properties_hashes": list(ambiguity.matching_geometry_properties_hashes),
        "matching_properties_geometry_hashes": list(ambiguity.matching_properties_geometry_hashes),
    }


def identity_ambiguities_to_dicts(ambiguities: Iterable[IdentityAmbiguity]) -> list[dict[str, Any]]:
    return [identity_ambiguity_to_dict(ambiguity) for ambiguity in ambiguities]


def matching_feature_ids_for_ambiguity(ambiguity: IdentityAmbiguity) -> tuple[str, ...]:
    return tuple(
        sorted(
            set(ambiguity.matching_geometry_feature_ids)
            | set(ambiguity.matching_properties_feature_ids)
        )
    )


def load_identity_resolution_file(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReleaseFeatureModelError(f"{path}: feature identity resolution JSON is invalid: {exc}") from exc
    if not isinstance(payload, dict):
        raise ReleaseFeatureModelError(f"{path}: feature identity resolution file must be a JSON object")
    return payload


def load_identity_resolution_decisions(
    *,
    asset_slug: str,
    release: str,
    repo_root: Path = Path("."),
) -> tuple[dict[str, Any], ...]:
    path = repo_root / "catalog" / "feature-identity-resolutions" / f"{asset_slug}.json"
    return read_identity_resolution_decisions(path, asset_slug=asset_slug, release=release)


def read_identity_resolution_decisions(
    path: Path, *, asset_slug: str, release: str,
) -> tuple[dict[str, Any], ...]:
    """Read the standard decision document, selecting only this release's decisions."""
    payload = load_identity_resolution_file(path)
    if payload is None:
        return ()
    if payload.get("schema_version") != FEATURE_IDENTITY_RESOLUTION_SCHEMA_VERSION:
        raise ReleaseFeatureModelError(f"{path}: unsupported feature identity resolution schema_version")
    if payload.get("asset_slug") != asset_slug:
        raise ReleaseFeatureModelError(f"{path}: asset_slug does not match {asset_slug!r}")
    raw_decisions = payload.get("decisions")
    if not isinstance(raw_decisions, list):
        raise ReleaseFeatureModelError(f"{path}: decisions must be an array")
    decisions: list[dict[str, Any]] = []
    for index, decision in enumerate(raw_decisions, start=1):
        if not isinstance(decision, Mapping):
            raise ReleaseFeatureModelError(f"{path}: decisions[{index}] must be an object")
        decision_release = str(decision.get("release") or "").strip()
        if not decision_release:
            raise ReleaseFeatureModelError(f"{path}: decisions[{index}].release is required")
        if decision_release == release:
            decisions.append(dict(decision))
    return tuple(decisions)


def identity_decision_legality(
    *,
    action: str,
    identity_key: tuple[str, ...],
    reuse_feature_id: str | None,
    ambiguity: IdentityAmbiguity,
    previous_feature_ids: Mapping[tuple[str, ...], str],
) -> str:
    """Decide whether an action is legal for this key's baseline state.

    The mechanism is not a judgement call. Given the identity key and the
    previous release, exactly one thing can be true of the key -- either it
    already owns a feature_id or it does not -- and that fact rules out actions
    on its own:

    - The key already owns a feature_id: ``reuse_previous_feature_id`` would
      hand this record a *different* feature's ID and merge two records. Only
      keeping the existing mapping, or deliberately issuing a new ID, is
      coherent.
    - The key is new: there is no mapping to keep, so
      ``keep_previous_key_mapping`` is meaningless.

    Returns "" when legal, otherwise an error that names the action to use
    instead. The remaining choice is semantic (is this the same feature?), never
    mechanical.
    """

    own_feature_id = previous_feature_ids.get(identity_key)
    if action == "reuse_previous_feature_id":
        if own_feature_id is not None and own_feature_id != reuse_feature_id:
            return (
                f"identity key {list(identity_key)} already owns feature_id {own_feature_id} in the "
                f"previous release, so reuse_previous_feature_id would move it to "
                f"{reuse_feature_id!r} and merge two records. Use keep_previous_key_mapping to keep "
                f"feature_id {own_feature_id}, or assign_new_feature_id to break continuity on purpose."
            )
        return ""
    if action == "keep_previous_key_mapping":
        if own_feature_id is None:
            matched = ", ".join(matching_feature_ids_for_ambiguity(ambiguity)) or "none"
            return (
                f"identity key {list(identity_key)} has no feature_id in the previous release, so "
                f"there is no mapping to keep. Use reuse_previous_feature_id with one of the matched "
                f"feature IDs ({matched}), or assign_new_feature_id."
            )
        return ""
    return ""


def check_identity_resolution_actions(
    resolutions: Iterable[IdentityResolution],
    *,
    previous_records: Iterable[SidecarRecord | Mapping[str, Any]] | None = None,
    previous_feature_ids: Mapping[tuple[str, ...], str] | None = None,
    ambiguities: Iterable[IdentityAmbiguity] = (),
) -> tuple[str, ...]:
    """Return every action that its key's baseline state forbids.

    Pure and deterministic: needs only the decisions and the previous release,
    never the built release, so it can run before any expensive work.
    """

    if previous_feature_ids is None:
        previous_feature_ids = previous_feature_id_mapping(previous_records or ())
    by_key = {ambiguity.identity_key: ambiguity for ambiguity in ambiguities}
    errors: list[str] = []
    for resolution in resolutions:
        ambiguity = by_key.get(resolution.identity_key) or IdentityAmbiguity(
            ambiguity_type=IDENTITY_AMBIGUITY_TYPE_UNKNOWN,
            identity_key=resolution.identity_key,
            geometry_hash=resolution.geometry_hash,
            properties_hash=resolution.properties_hash,
            matching_geometry_feature_ids=resolution.matching_geometry_feature_ids,
            matching_properties_feature_ids=resolution.matching_properties_feature_ids,
        )
        problem = identity_decision_legality(
            action=resolution.action,
            identity_key=resolution.identity_key,
            reuse_feature_id=resolution.reuse_feature_id,
            ambiguity=ambiguity,
            previous_feature_ids=previous_feature_ids,
        )
        if problem:
            errors.append(problem)
    return tuple(errors)


DECLARED_PREVIOUS_FEATURE_ID_FIELD = "previous_feature_id_for_key"


def declared_previous_feature_ids(
    decisions: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, ...], str]:
    """Build a baseline mapping from what each decision declares about its key.

    Decisions record the fact that determined their action: the feature_id the
    identity key already owned, or null for a new key. Reviewers and CI can then
    apply the same legality rule with no access to the bucket, and the job checks
    the declarations against the real previous release before using them.
    """

    mapping: dict[tuple[str, ...], str] = {}
    for decision in decisions:
        key = normalize_identity_key(decision.get("new_identity_key"), label="new_identity_key")
        declared = decision.get(DECLARED_PREVIOUS_FEATURE_ID_FIELD)
        if declared not in (None, ""):
            mapping[key] = str(declared).strip()
    return mapping


def check_declared_previous_feature_ids(
    decisions: Iterable[Mapping[str, Any]],
    *,
    previous_feature_ids: Mapping[tuple[str, ...], str],
) -> tuple[str, ...]:
    """Reject declarations that disagree with the actual previous release."""

    errors: list[str] = []
    for index, decision in enumerate(decisions, start=1):
        if DECLARED_PREVIOUS_FEATURE_ID_FIELD not in decision:
            continue
        key = normalize_identity_key(decision.get("new_identity_key"), label="new_identity_key")
        declared = decision.get(DECLARED_PREVIOUS_FEATURE_ID_FIELD)
        declared_value = None if declared in (None, "") else str(declared).strip()
        actual = previous_feature_ids.get(key)
        if declared_value != actual:
            errors.append(
                f"decision {index} for identity key {list(key)} declares "
                f"{DECLARED_PREVIOUS_FEATURE_ID_FIELD}={declared_value!r} but the previous release "
                f"says {actual!r}"
            )
    return tuple(errors)


def check_reuse_target_collisions(
    resolutions: Iterable[IdentityResolution],
    *,
    release_identity_keys: Iterable[Sequence[str]],
    previous_feature_ids: Mapping[tuple[str, ...], str],
) -> tuple[str, ...]:
    """Reject a reuse whose target is still held by a key in this release.

    Deterministic from the planned key set: if the feature being reused is
    retained by another key that is also publishing, both records would claim
    one feature_id. Sidecar validation would catch the duplicate afterwards;
    catching it here names the conflict instead of reporting a duplicate ID.
    """

    keys_in_release = {tuple(str(part) for part in key) for key in release_identity_keys}
    holder_by_feature_id: dict[str, tuple[str, ...]] = {}
    for key, feature_id in previous_feature_ids.items():
        if key in keys_in_release:
            holder_by_feature_id[feature_id] = key
    errors: list[str] = []
    for resolution in resolutions:
        if resolution.action != "reuse_previous_feature_id" or resolution.reuse_feature_id is None:
            continue
        holder = holder_by_feature_id.get(resolution.reuse_feature_id)
        if holder is not None and holder != resolution.identity_key:
            errors.append(
                f"identity key {list(resolution.identity_key)} cannot reuse feature_id "
                f"{resolution.reuse_feature_id}: identity key {list(holder)} still holds it in this "
                f"release, so both records would claim one feature_id. Use assign_new_feature_id, or "
                f"confirm the other record has genuinely left the source."
            )
    return tuple(errors)


def validate_identity_resolution_decision(
    decision: Mapping[str, Any],
    *,
    release: str,
    ambiguity: IdentityAmbiguity,
) -> IdentityResolution:
    action = str(decision.get("action") or "").strip()
    if action not in IDENTITY_RESOLUTION_ACTIONS:
        raise ReleaseFeatureModelError("feature identity resolution action is unsupported")
    decision_release = str(decision.get("release") or "").strip()
    if decision_release != release:
        raise ReleaseFeatureModelError("feature identity resolution release does not match")
    identity_key = normalize_identity_key(decision.get("new_identity_key"), label="new_identity_key")
    geometry_hash_value = str(decision.get("new_geometry_hash") or "").strip()
    properties_hash_value = str(decision.get("new_properties_hash") or "").strip()
    validate_hash(geometry_hash_value, label="new_geometry_hash")
    validate_hash(properties_hash_value, label="new_properties_hash")
    matching_geometry = normalize_feature_id_tuple(
        decision.get("matching_geometry_feature_ids"),
        label="matching_geometry_feature_ids",
    )
    matching_properties = normalize_feature_id_tuple(
        decision.get("matching_properties_feature_ids"),
        label="matching_properties_feature_ids",
    )
    matching_geometry_properties_hashes = normalize_hash_tuple(
        decision.get("matching_geometry_properties_hashes"),
        label="matching_geometry_properties_hashes",
    )
    matching_properties_geometry_hashes = normalize_hash_tuple(
        decision.get("matching_properties_geometry_hashes"),
        label="matching_properties_geometry_hashes",
    )
    if identity_key != ambiguity.identity_key:
        raise ReleaseFeatureModelError("feature identity resolution new_identity_key does not match ambiguity")
    if geometry_hash_value != ambiguity.geometry_hash:
        raise ReleaseFeatureModelError("feature identity resolution new_geometry_hash does not match ambiguity")
    if properties_hash_value != ambiguity.properties_hash:
        raise ReleaseFeatureModelError("feature identity resolution new_properties_hash does not match ambiguity")
    if matching_geometry != ambiguity.matching_geometry_feature_ids:
        raise ReleaseFeatureModelError("feature identity resolution matching_geometry_feature_ids do not match ambiguity")
    if matching_properties != ambiguity.matching_properties_feature_ids:
        raise ReleaseFeatureModelError("feature identity resolution matching_properties_feature_ids do not match ambiguity")
    if matching_geometry_properties_hashes != ambiguity.matching_geometry_properties_hashes:
        raise ReleaseFeatureModelError("feature identity resolution matching_geometry_properties_hashes do not match ambiguity")
    if matching_properties_geometry_hashes != ambiguity.matching_properties_geometry_hashes:
        raise ReleaseFeatureModelError("feature identity resolution matching_properties_geometry_hashes do not match ambiguity")
    normalized: dict[str, Any] = {}
    for key in ("rationale", "reviewer", "pr_reference"):
        value = str(decision.get(key) or "").strip()
        if not value:
            raise ReleaseFeatureModelError(f"feature identity resolution is missing required field {key!r}")
        normalized[key] = value
    reuse_feature_id = None
    if action == "reuse_previous_feature_id":
        reuse_feature_id = str(decision.get("reuse_feature_id") or "").strip()
        validate_feature_id(reuse_feature_id)
        if reuse_feature_id not in matching_feature_ids_for_ambiguity(ambiguity):
            raise ReleaseFeatureModelError("reuse_feature_id must be one of the matching previous feature IDs")
    elif decision.get("reuse_feature_id") not in (None, ""):
        raise ReleaseFeatureModelError("reuse_feature_id is only valid with reuse_previous_feature_id")
    return IdentityResolution(
        action=action,
        release=release,
        identity_key=identity_key,
        geometry_hash=geometry_hash_value,
        properties_hash=properties_hash_value,
        matching_geometry_feature_ids=matching_geometry,
        matching_properties_feature_ids=matching_properties,
        matching_geometry_properties_hashes=matching_geometry_properties_hashes,
        matching_properties_geometry_hashes=matching_properties_geometry_hashes,
        rationale=normalized["rationale"],
        reviewer=normalized["reviewer"],
        pr_reference=normalized["pr_reference"],
        reuse_feature_id=reuse_feature_id,
    )


def validate_identity_resolutions(
    *,
    release: str,
    ambiguities: Iterable[IdentityAmbiguity],
    decisions: Iterable[Mapping[str, Any]],
    previous_records: Iterable[SidecarRecord | Mapping[str, Any]] | None = None,
    previous_feature_ids: Mapping[tuple[str, ...], str] | None = None,
) -> tuple[IdentityResolution, ...]:
    """Validate reviewed decisions, including against the previous release.

    Pass `previous_records` or `previous_feature_ids` so actions the key's
    baseline state forbids are refused here, with the correct action named,
    rather than surfacing later as a feature_id override conflict.
    """
    ambiguities_by_key = {ambiguity.identity_key: ambiguity for ambiguity in ambiguities}
    resolutions: list[IdentityResolution] = []
    seen_keys: set[tuple[str, ...]] = set()
    for index, decision in enumerate(decisions, start=1):
        if not isinstance(decision, Mapping):
            raise ReleaseFeatureModelError(f"feature identity resolution decision {index} must be an object")
        identity_key = normalize_identity_key(decision.get("new_identity_key"), label="new_identity_key")
        ambiguity = ambiguities_by_key.get(identity_key)
        if ambiguity is None:
            raise ReleaseFeatureModelError(f"stale feature identity resolution does not match a current ambiguity: {identity_key}")
        if identity_key in seen_keys:
            raise ReleaseFeatureModelError(f"duplicate feature identity resolution for ambiguity: {identity_key}")
        seen_keys.add(identity_key)
        resolutions.append(
            validate_identity_resolution_decision(
                decision,
                release=release,
                ambiguity=ambiguity,
            )
        )
    if previous_records is not None or previous_feature_ids is not None:
        problems = check_identity_resolution_actions(
            resolutions,
            previous_records=previous_records,
            previous_feature_ids=previous_feature_ids,
            ambiguities=ambiguities_by_key.values(),
        )
        if problems:
            raise ReleaseFeatureModelError("; ".join(problems))
    return tuple(resolutions)


def unresolved_identity_ambiguities(
    ambiguities: Iterable[IdentityAmbiguity],
    resolutions: Iterable[IdentityResolution],
) -> tuple[IdentityAmbiguity, ...]:
    resolved_keys = {resolution.identity_key for resolution in resolutions}
    return tuple(ambiguity for ambiguity in ambiguities if ambiguity.identity_key not in resolved_keys)


def resolved_feature_id_overrides(resolutions: Iterable[IdentityResolution]) -> dict[tuple[str, ...], str]:
    return {
        resolution.identity_key: resolution.reuse_feature_id
        for resolution in resolutions
        if resolution.action == "reuse_previous_feature_id" and resolution.reuse_feature_id is not None
    }


def resolved_force_new_identity_keys(resolutions: Iterable[IdentityResolution]) -> tuple[tuple[str, ...], ...]:
    return tuple(
        resolution.identity_key
        for resolution in resolutions
        if resolution.action == "assign_new_feature_id"
    )


def content_hashes(
    *,
    geometry: Mapping[str, Any] | None,
    properties: Mapping[str, Any],
    exclude_properties: Sequence[str] = (),
) -> tuple[str, str]:
    return (
        geometry_hash(geometry),
        properties_hash(properties, exclude_properties=exclude_properties),
    )


def sidecar_record(
    *,
    asset_slug: str,
    release: str,
    feature: FeatureRecord,
    identity_key: Sequence[str] | None = None,
) -> SidecarRecord:
    validate_feature_id(feature.feature_id)
    validate_hash(feature.geometry_hash, label="geometry_hash")
    validate_hash(feature.properties_hash, label="properties_hash")
    return SidecarRecord(
        schema_version=METADATA_SIDECAR_SCHEMA_VERSION,
        asset_slug=asset_slug,
        release=release,
        feature_id=feature.feature_id,
        geometry_hash=feature.geometry_hash,
        properties_hash=feature.properties_hash,
        properties=dict(feature.properties),
        provenance=dict(feature.provenance),
        identity_key=tuple(identity_key) if identity_key else None,
    )


def sidecar_record_bytes(record: SidecarRecord | Mapping[str, Any]) -> bytes:
    payload = asdict(record) if isinstance(record, SidecarRecord) else dict(record)
    return (canonical_json(payload) + "\n").encode("utf-8")


def validate_translation_record(value: Any, properties: Mapping[str, Any]) -> None:
    """Optional localization provenance; legacy/canonical records omit it."""
    if not isinstance(value, Mapping) or not re.fullmatch(r"[a-z]{2,3}(?:_[a-z0-9]{2,8})*", str(value.get("locale", ""))):
        raise ReleaseFeatureModelError("translation must contain a field-safe locale")
    groups = {}
    for key in ("translated_fields", "fallback_fields", "machine_fields", "human_reviewed_fields"):
        fields = value.get(key)
        if not isinstance(fields, list) or any(not isinstance(name, str) or name not in properties for name in fields) or len(set(fields)) != len(fields):
            raise ReleaseFeatureModelError(f"translation.{key} must contain unique existing fields")
        groups[key] = set(fields)
    translated, fallback = groups["translated_fields"], groups["fallback_fields"]
    if translated & fallback or not groups["machine_fields"] <= translated or not groups["human_reviewed_fields"] <= translated or groups["machine_fields"] & groups["human_reviewed_fields"]:
        raise ReleaseFeatureModelError("translation field partitions/provenance disagree")
    state = "complete" if not fallback else "partial" if translated else "fallback"
    if value.get("state") != state:
        raise ReleaseFeatureModelError("translation state disagrees with field coverage")


def validate_translation_coverage(value: Any) -> None:
    if not isinstance(value, Mapping) or type(value.get("schema_version")) is not int or value["schema_version"] != 1 or not isinstance(value.get("locales"), Mapping):
        raise ReleaseFeatureModelError("invalid translations coverage block")
    for locale, counts in value["locales"].items():
        if not isinstance(locale, str) or not re.fullmatch(r"[a-z]{2,3}(?:_[a-z0-9]{2,8})*", locale) or not isinstance(counts, Mapping):
            raise ReleaseFeatureModelError("invalid translations locale")
        for key in ("translatable_values", "current", "stale", "missing", "orphan", "removed_fields"):
            if type(counts.get(key)) is not int or counts[key] < 0:
                raise ReleaseFeatureModelError(f"translations.{locale}.{key} must be a nonnegative integer")
        total = counts["translatable_values"]
        expected = counts["current"] / total if total else None
        reviews = counts.get("review_states")
        if ("coverage" not in counts or counts["current"] + counts["stale"] + counts["missing"] != total
                or counts["coverage"] != expected or total and type(counts["coverage"]) not in (int, float)):
            raise ReleaseFeatureModelError("translation coverage counts disagree")
        if not isinstance(reviews, Mapping) or any(not isinstance(key, str) or not key or type(count) is not int or count < 0 for key, count in reviews.items()) or sum(reviews.values()) != counts["current"]:
            raise ReleaseFeatureModelError("translation review counts disagree with current values")


def validate_sidecar_records(
    records: Iterable[SidecarRecord | Mapping[str, Any]],
    *,
    expected_asset_slug: str | None = None,
    expected_release: str | None = None,
    max_record_bytes: int = DEFAULT_MAX_SIDECAR_RECORD_BYTES,
    identity_index: IdentityRecordIndex | None = None,
) -> ValidationResult:
    seen: set[str] = set()
    duplicates: set[str] = set()
    identity_keys: dict[tuple[str, ...], str] = {}
    duplicate_identity_keys: set[tuple[str, ...]] = set()
    oversized: list[str] = []
    errors: list[str] = []
    count = 0
    for record in records:
        payload = asdict(record) if isinstance(record, SidecarRecord) else dict(record)
        count += 1
        feature_id = str(payload.get("feature_id") or "")
        geometry_hash_value = str(payload.get("geometry_hash") or "")
        properties_hash_value = str(payload.get("properties_hash") or "")
        try:
            validate_feature_id(feature_id)
        except ReleaseFeatureModelError as exc:
            errors.append(f"invalid feature_id at record {count}: {exc}")
        try:
            validate_hash(geometry_hash_value, label="geometry_hash")
        except ReleaseFeatureModelError as exc:
            errors.append(f"invalid geometry_hash at record {count}: {exc}")
        try:
            validate_hash(properties_hash_value, label="properties_hash")
        except ReleaseFeatureModelError as exc:
            errors.append(f"invalid properties_hash at record {count}: {exc}")
        if identity_index is None:
            if feature_id in seen:
                duplicates.add(feature_id)
            seen.add(feature_id)
        try:
            identity_key = identity_key_from_record(payload)
            if identity_index is None:
                if (
                    identity_key in identity_keys
                    and identity_keys[identity_key] != feature_id
                ):
                    duplicate_identity_keys.add(identity_key)
                else:
                    identity_keys[identity_key] = feature_id
            else:
                identity_index.add(payload)
        except ReleaseFeatureModelError as exc:
            errors.append(f"invalid identity key at record {count}: {exc}")
        if len(sidecar_record_bytes(payload)) > max_record_bytes:
            oversized.append(feature_id or f"record-{count}")
        if payload.get("schema_version") != METADATA_SIDECAR_SCHEMA_VERSION:
            errors.append(f"record {count} has unsupported schema_version")
        if (
            expected_asset_slug is not None
            and payload.get("asset_slug") != expected_asset_slug
        ):
            errors.append(
                f"record {count} asset_slug does not match {expected_asset_slug!r}"
            )
        if expected_release is not None and payload.get("release") != expected_release:
            errors.append(f"record {count} release does not match {expected_release!r}")
        if not isinstance(payload.get("properties"), Mapping):
            errors.append(f"record {count} properties must be an object")
        if not isinstance(payload.get("provenance"), Mapping):
            errors.append(f"record {count} provenance must be an object")
        if "translation" in payload and isinstance(payload.get("properties"), Mapping):
            try:
                validate_translation_record(payload["translation"], payload["properties"])
            except ReleaseFeatureModelError as exc:
                errors.append(f"record {count}: {exc}")
    if duplicates:
        errors.append("duplicate feature_id values: " + ", ".join(sorted(duplicates)))
    if duplicate_identity_keys:
        errors.append(
            "duplicate identity keys: "
            + ", ".join(str(key) for key in sorted(duplicate_identity_keys))
        )
    if oversized:
        errors.append(
            "metadata sidecar record(s) exceed the configured serving document size: "
            + ", ".join(sorted(oversized))
        )
    return ValidationResult(
        valid=not errors,
        feature_count=count,
        duplicate_feature_ids=tuple(sorted(duplicates)),
        duplicate_identity_keys=tuple(sorted(duplicate_identity_keys)),
        oversized_feature_ids=tuple(sorted(oversized)),
        errors=tuple(errors),
    )


def write_metadata_sidecar(records: Iterable[SidecarRecord | Mapping[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw_file:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_file, mtime=0) as gzip_file:
            with io.TextIOWrapper(gzip_file, encoding="utf-8", newline="\n") as handle:
                for record in records:
                    payload = asdict(record) if isinstance(record, SidecarRecord) else dict(record)
                    handle.write(canonical_json(payload) + "\n")


def read_metadata_sidecar(path: Path) -> Iterator[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ReleaseFeatureModelError(f"{path}:{line_number}: invalid JSON") from exc
            if not isinstance(payload, dict):
                raise ReleaseFeatureModelError(f"{path}:{line_number}: sidecar row must be a JSON object")
            yield payload


def read_metadata_sidecar_bytes(payload: bytes, *, label: str = "<sidecar>") -> Iterator[dict[str, Any]]:
    try:
        text = gzip.decompress(payload).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReleaseFeatureModelError(f"{label}: sidecar is not valid gzip NDJSON") from exc
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReleaseFeatureModelError(f"{label}:{line_number}: invalid JSON") from exc
        if not isinstance(record, dict):
            raise ReleaseFeatureModelError(f"{label}:{line_number}: sidecar row must be a JSON object")
        yield record


def build_release_schema(
    *,
    asset_slug: str,
    release: str,
    fields: Sequence[ReleaseSchemaField | Mapping[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": RELEASE_SCHEMA_SCHEMA_VERSION,
        "asset_slug": asset_slug,
        "release": release,
        "fields": [asdict(field) if isinstance(field, ReleaseSchemaField) else dict(field) for field in fields],
    }


def validate_release_schema(
    schema: Mapping[str, Any],
    *,
    expected_asset_slug: str | None = None,
    expected_release: str | None = None,
) -> dict[str, ReleaseSchemaField]:
    errors: list[str] = []
    if schema.get("schema_version") != RELEASE_SCHEMA_SCHEMA_VERSION:
        errors.append("schema has unsupported schema_version")
    if expected_asset_slug is not None and schema.get("asset_slug") != expected_asset_slug:
        errors.append(f"schema asset_slug does not match {expected_asset_slug!r}")
    if expected_release is not None and schema.get("release") != expected_release:
        errors.append(f"schema release does not match {expected_release!r}")
    raw_fields = schema.get("fields")
    if not isinstance(raw_fields, Sequence) or isinstance(raw_fields, (str, bytes, bytearray)):
        errors.append("schema fields must be an array")
        raw_fields = []
    fields: dict[str, ReleaseSchemaField] = {}
    for index, raw_field in enumerate(raw_fields, start=1):
        if not isinstance(raw_field, Mapping):
            errors.append(f"schema fields[{index}] must be an object")
            continue
        name = raw_field.get("name")
        field_type = raw_field.get("type")
        if not isinstance(name, str) or not name:
            errors.append(f"schema fields[{index}].name must be a non-empty string")
            continue
        if name in fields:
            errors.append(f"schema has duplicate field name: {name}")
            continue
        if not isinstance(field_type, str) or not field_type:
            errors.append(f"schema field {name!r} type must be a non-empty string")
            continue
        nullable = raw_field.get("nullable", True)
        projectable = raw_field.get("projectable", True)
        if not isinstance(nullable, bool) or not isinstance(projectable, bool):
            errors.append(f"schema field {name!r} nullable/projectable must be boolean")
            continue
        if projectable:
            fields[name] = ReleaseSchemaField(name=name, type=field_type, nullable=nullable, projectable=projectable)
    if errors:
        raise ReleaseFeatureModelError("; ".join(errors))
    return fields


def validate_artifact_hash(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not ARTIFACT_HASH_RE.fullmatch(value):
        raise ReleaseFeatureModelError(f"{label} sha256 must be 64 lowercase hex characters, optionally prefixed by sha256:")
    return value.split(":", 1)[1] if value.startswith("sha256:") else value


def build_identity_decisions(
    *,
    ambiguities_detected: int,
    key_corroborated: int,
    resolutions: Sequence[IdentityResolution] = (),
) -> dict[str, Any]:
    """Summarize how this release's identity questions were settled.

    Published inside the release manifest so a consumer reading the data can
    see what decided its feature_ids without access to this repository:
    how many identity questions arose, how many the corroboration policy
    settled automatically, how many required a reviewed human decision, and
    where those decisions were reviewed.
    """

    reviewed = list(resolutions)
    decisions: dict[str, Any] = {
        "schema_version": IDENTITY_DECISIONS_SCHEMA_VERSION,
        "policy": IDENTITY_DECISION_POLICY,
        "ambiguities_detected": int(ambiguities_detected) + int(key_corroborated),
        "auto_resolved_key_corroborated": int(key_corroborated),
        "escalated_for_review": int(ambiguities_detected),
        "reviewed_decisions_applied": len(reviewed),
    }
    if reviewed:
        decisions["reviewed_decision_actions"] = {
            action: sum(1 for resolution in reviewed if resolution.action == action)
            for action in sorted({resolution.action for resolution in reviewed})
        }
        decisions["reviewed_decision_references"] = sorted(
            {resolution.pr_reference for resolution in reviewed if resolution.pr_reference}
        )
        decisions["reviewers"] = sorted(
            {resolution.reviewer for resolution in reviewed if resolution.reviewer}
        )
    return decisions


def validate_identity_decisions(decisions: Any) -> None:
    if not isinstance(decisions, Mapping):
        raise ReleaseFeatureModelError("manifest identity decisions must be an object")
    if decisions.get("schema_version") != IDENTITY_DECISIONS_SCHEMA_VERSION:
        raise ReleaseFeatureModelError("manifest identity decisions has unsupported schema_version")
    if not decisions.get("policy"):
        raise ReleaseFeatureModelError("manifest identity decisions must name a policy")
    for field in (
        "ambiguities_detected",
        "auto_resolved_key_corroborated",
        "escalated_for_review",
        "reviewed_decisions_applied",
    ):
        value = decisions.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ReleaseFeatureModelError(f"manifest identity decisions {field} must be a non-negative integer")
    if decisions["escalated_for_review"] != decisions["reviewed_decisions_applied"]:
        raise ReleaseFeatureModelError(
            "manifest identity decisions must account for every escalated ambiguity with a reviewed decision"
        )
    if (
        decisions["auto_resolved_key_corroborated"] + decisions["escalated_for_review"]
        != decisions["ambiguities_detected"]
    ):
        raise ReleaseFeatureModelError("manifest identity decisions counts must sum to ambiguities_detected")


def build_identity_metadata(
    *,
    strategy: str,
    source_fields: Sequence[str] = (),
    assignment_key: Sequence[str] = (),
    properties_hash_excluded_properties: Sequence[str] = (),
    previous_release: str | None = None,
    next_generated_feature_id_after_release: int | None = None,
    next_generated_feature_id_before_release: int | None = None,
    decisions: Mapping[str, Any] | None = None,
    contract_id: str | None = None,
) -> dict[str, Any]:
    clean_source_fields = [str(field) for field in source_fields]
    clean_assignment_key = [str(part) for part in assignment_key]
    clean_excluded_properties = [str(field) for field in properties_hash_excluded_properties]
    if strategy == "generated_sequence_source_fields" and clean_source_fields and not clean_assignment_key:
        clean_assignment_key = list(clean_source_fields)
    if strategy == "generated_sequence_content_hash" and not clean_assignment_key:
        clean_assignment_key = ["geometry_hash", "properties_hash"]
    identity: dict[str, Any] = {
        "schema_version": FEATURE_IDENTITY_SCHEMA_VERSION,
        "strategy": strategy,
        "source_fields": clean_source_fields,
        "feature_id_regex": FEATURE_ID_RE.pattern,
        "hash_algorithm": HASH_ALGORITHM,
        "canonicalization": FEATURE_ID_ALGORITHM,
    }
    if strategy.startswith("generated_sequence"):
        identity["contract_id"] = validate_identity_contract(contract_id)
        validate_generated_sequence(next_generated_feature_id_before_release, label="sequence before release")
        validate_generated_sequence(next_generated_feature_id_after_release, label="sequence after release")
        identity["sequence_state_version"] = GENERATED_SEQUENCE_STATE_VERSION
        identity["next_generated_feature_id_before_release"] = next_generated_feature_id_before_release
        identity["generated_id_type"] = "monotonic_integer_string"
        identity["assignment_key"] = clean_assignment_key
        if clean_excluded_properties:
            identity["properties_hash_excluded_properties"] = clean_excluded_properties
        identity["previous_release"] = previous_release
        identity["next_generated_feature_id_after_release"] = next_generated_feature_id_after_release
    elif contract_id is not None:
        raise ReleaseFeatureModelError("source-field identity does not use a generated identity contract")
    if decisions is not None:
        identity["decisions"] = dict(decisions)
    validate_identity_metadata(identity)
    return identity


def validate_identity_metadata(identity: Any) -> None:
    if not isinstance(identity, Mapping):
        raise ReleaseFeatureModelError("manifest identity must be an object")
    if identity.get("schema_version") != FEATURE_IDENTITY_SCHEMA_VERSION:
        raise ReleaseFeatureModelError("manifest identity has unsupported schema_version")
    strategy = identity.get("strategy")
    if strategy not in {"source_field", "generated_sequence_source_fields", "generated_sequence_content_hash"}:
        raise ReleaseFeatureModelError("manifest identity strategy is unsupported")
    source_fields = identity.get("source_fields")
    if not isinstance(source_fields, Sequence) or isinstance(source_fields, (str, bytes, bytearray)):
        raise ReleaseFeatureModelError("manifest identity source_fields must be an array")
    clean_source_fields = [str(field).strip() for field in source_fields if str(field).strip()]
    if clean_source_fields != list(source_fields):
        raise ReleaseFeatureModelError("manifest identity source_fields must be non-empty strings")
    if strategy == "source_field" and len(clean_source_fields) != 1:
        raise ReleaseFeatureModelError("source_field identity requires exactly one source field")
    if strategy == "generated_sequence_source_fields" and not (1 <= len(clean_source_fields) <= 2):
        raise ReleaseFeatureModelError("generated_sequence_source_fields identity requires one or two source fields")
    if strategy == "generated_sequence_content_hash" and clean_source_fields:
        raise ReleaseFeatureModelError("generated_sequence_content_hash identity must not include source fields")
    if strategy.startswith("generated_sequence"):
        if "contract_id" in identity:
            validate_identity_contract(identity["contract_id"])
            if identity.get("sequence_state_version") is None:
                raise ReleaseFeatureModelError("an identity contract requires versioned sequence state")
        state_version = identity.get("sequence_state_version")
        before = identity.get("next_generated_feature_id_before_release")
        after = identity.get("next_generated_feature_id_after_release")
        if state_version is not None:
            if type(state_version) is not int or state_version != GENERATED_SEQUENCE_STATE_VERSION:
                raise ReleaseFeatureModelError("unsupported generated sequence state version")
            validate_generated_sequence(before, label="sequence before release")
            validate_generated_sequence(after, label="sequence after release")
            if after < before:
                raise ReleaseFeatureModelError("generated sequence after release must not regress below before release")
        else:
            # Historical manifests remain readable; they are never allocation authority.
            for value in (before, after):
                if value is not None:
                    validate_generated_sequence(value)
    elif "contract_id" in identity:
        raise ReleaseFeatureModelError("source-field identity does not use a generated identity contract")
    assignment_key = identity.get("assignment_key", [])
    if strategy.startswith("generated_sequence"):
        if not isinstance(assignment_key, Sequence) or isinstance(assignment_key, (str, bytes, bytearray)):
            raise ReleaseFeatureModelError("manifest identity assignment_key must be an array")
        clean_assignment_key = [str(part).strip() for part in assignment_key if str(part).strip()]
        if clean_assignment_key != list(assignment_key):
            raise ReleaseFeatureModelError("manifest identity assignment_key must contain non-empty strings")
        if strategy == "generated_sequence_source_fields" and clean_assignment_key != clean_source_fields:
            raise ReleaseFeatureModelError("generated_sequence_source_fields assignment_key must match source_fields")
        if strategy == "generated_sequence_content_hash" and clean_assignment_key != ["geometry_hash", "properties_hash"]:
            raise ReleaseFeatureModelError("generated_sequence_content_hash assignment_key must be geometry_hash and properties_hash")
    if identity.get("feature_id_regex") != FEATURE_ID_RE.pattern:
        raise ReleaseFeatureModelError("manifest identity feature_id_regex is unsupported")
    if identity.get("hash_algorithm") != HASH_ALGORITHM:
        raise ReleaseFeatureModelError("manifest identity hash_algorithm is unsupported")
    if identity.get("canonicalization") != FEATURE_ID_ALGORITHM:
        raise ReleaseFeatureModelError("manifest identity canonicalization is unsupported")
    excluded_properties = identity.get("properties_hash_excluded_properties", [])
    if not isinstance(excluded_properties, Sequence) or isinstance(excluded_properties, (str, bytes, bytearray)):
        raise ReleaseFeatureModelError("manifest identity properties_hash_excluded_properties must be an array")
    clean_excluded_properties = [str(field).strip() for field in excluded_properties if str(field).strip()]
    if clean_excluded_properties != list(excluded_properties):
        raise ReleaseFeatureModelError("manifest identity properties_hash_excluded_properties must contain non-empty strings")
    # Optional so manifests published before decision provenance stay valid.
    if "decisions" in identity:
        validate_identity_decisions(identity["decisions"])


def validate_release_manifest(
    manifest: Mapping[str, Any],
    *,
    expected_asset_slug: str | None = None,
    expected_release: str | None = None,
    require_generations: bool = False,
    validate_identity: bool = True,
) -> dict[str, Mapping[str, Any]]:
    errors: list[str] = []
    if "hashes" in manifest:
        hashes = manifest["hashes"]
        if (not isinstance(hashes, Mapping)
                or not isinstance(hashes.get("geometry_hash_algorithm"), str)
                or hashes["geometry_hash_algorithm"] not in MANIFEST_GEOMETRY_HASH_ALGORITHMS
                or hashes.get("properties_hash_algorithm") != PROPERTIES_HASH_ALGORITHM):
            errors.append("manifest has unsupported hash algorithms")
    if "translations" in manifest:
        try:
            validate_translation_coverage(manifest["translations"])
        except ReleaseFeatureModelError as exc:
            errors.append(str(exc))
    if manifest.get("schema_version") != RELEASE_MANIFEST_SCHEMA_VERSION:
        errors.append("manifest has unsupported schema_version")
    if expected_asset_slug is not None and manifest.get("asset_slug") != expected_asset_slug:
        errors.append(f"manifest asset_slug does not match {expected_asset_slug!r}")
    if expected_release is not None and manifest.get("release") != expected_release:
        errors.append(f"manifest release does not match {expected_release!r}")
    if manifest.get("release_feature_model_schema_version") != RELEASE_FEATURE_MODEL_SCHEMA_VERSION:
        errors.append("manifest release_feature_model_schema_version is unsupported")
    if validate_identity:
        try:
            validate_identity_metadata(manifest.get("identity"))
        except ReleaseFeatureModelError as exc:
            errors.append(str(exc))
    raw_artifacts = manifest.get("artifacts")
    if not isinstance(raw_artifacts, Sequence) or isinstance(raw_artifacts, (str, bytes, bytearray)):
        errors.append("manifest artifacts must be an array")
        raw_artifacts = []
    artifacts_by_role: dict[str, Mapping[str, Any]] = {}
    for index, artifact in enumerate(raw_artifacts, start=1):
        if not isinstance(artifact, Mapping):
            errors.append(f"manifest artifacts[{index}] must be an object")
            continue
        role = str(artifact.get("role") or artifact.get("format") or "")
        if not role:
            errors.append(f"manifest artifacts[{index}] is missing role")
            continue
        if role in artifacts_by_role:
            errors.append(f"manifest has duplicate artifact role: {role}")
            continue
        artifacts_by_role[role] = artifact
        path = artifact.get("path")
        if not isinstance(path, str) or not path.startswith("gs://"):
            errors.append(f"manifest artifact {role!r} path must be a gs:// URI")
        if role != "manifest":
            try:
                validate_artifact_hash(artifact.get("sha256"), label=f"manifest artifact {role!r}")
            except ReleaseFeatureModelError as exc:
                errors.append(str(exc))
        generation = artifact.get("generation")
        if role == "manifest" and generation is not None:
            errors.append("manifest artifact must not embed its own object generation")
        elif require_generations and role != "manifest" and not isinstance(generation, int):
            errors.append(f"manifest artifact {role!r} must include destination generation")
    missing = [role for role in REQUIRED_VECTOR_ARTIFACT_ROLES if role not in artifacts_by_role]
    if missing:
        errors.append("manifest is missing required vector artifact role(s): " + ", ".join(missing))
    if manifest.get("index_load_status") != "Firestore metadata serving is inactive":
        errors.append("manifest index_load_status must mark Firestore serving inactive")
    policy = manifest.get("index_status_policy")
    if (
        not isinstance(policy, Mapping)
        or policy.get("mode") != "inactive_firestore_serving"
        or policy.get("path") is not None
    ):
        errors.append("manifest index_status_policy must mark Firestore serving inactive with a null path")
    try:
        validate_release_schema(
            manifest.get("schema") if isinstance(manifest.get("schema"), Mapping) else {},
            expected_asset_slug=expected_asset_slug,
            expected_release=expected_release,
        )
    except ReleaseFeatureModelError as exc:
        errors.append(f"manifest schema is invalid: {exc}")
    if errors:
        raise ReleaseFeatureModelError("; ".join(errors))
    return artifacts_by_role


def validate_translation_bundle_manifest(manifest: Mapping[str, Any], locales: Sequence[str]) -> None:
    """A maintained release inventories one CSV and exactly its declared locales."""
    artifacts = validate_release_manifest(manifest)
    if set(manifest.get("translations", {}).get("locales", {})) != set(locales):
        raise ReleaseFeatureModelError("manifest coverage must include exactly the declared locales")
    prefix = str(artifacts["metadata"]["path"])
    if not prefix.endswith(".metadata.ndjson.gz"):
        raise ReleaseFeatureModelError("invalid canonical metadata artifact path")
    prefix = prefix.removesuffix(".metadata.ndjson.gz")
    translation_suffixes = (".metadata-translations.csv.gz", ".metadata-translations.csv")
    expected = {prefix + f".metadata.{locale}.ndjson.gz" for locale in locales}
    language_paths = [entry["path"] for entry in manifest["artifacts"]
                      if entry["path"].endswith(translation_suffixes)
                      or re.search(r"\.metadata\.[a-z]{2,3}(?:_[a-z0-9]{2,8})*\.ndjson\.gz$", entry["path"])]
    if len(language_paths) != len(expected) + 1 or not any(
        set(language_paths) == expected | {prefix + suffix} for suffix in translation_suffixes
    ):
        raise ReleaseFeatureModelError("manifest must inventory exactly the maintained language artifacts")


def build_release_manifest(
    *,
    asset_slug: str,
    release: str,
    source_inputs: Sequence[Mapping[str, Any]],
    artifacts: Sequence[Mapping[str, Any]],
    schema: Mapping[str, Any],
    identity: Mapping[str, Any],
    validation: Mapping[str, Any],
    translations: Mapping[str, Any] | None = None,
    geometry_hash_algorithm: str = GEOMETRY_HASH_ALGORITHM,
) -> dict[str, Any]:
    if not isinstance(geometry_hash_algorithm, str) or geometry_hash_algorithm not in GEOMETRY_HASH_ALGORITHMS:
        raise ReleaseFeatureModelError("unsupported geometry hash algorithm")
    if translations is not None:
        validate_translation_coverage(translations)
    return {
        **({"translations": dict(translations)} if translations is not None else {}),
        "schema_version": RELEASE_MANIFEST_SCHEMA_VERSION,
        "asset_slug": asset_slug,
        "release": release,
        "release_feature_model_schema_version": RELEASE_FEATURE_MODEL_SCHEMA_VERSION,
        "source_inputs": list(source_inputs),
        "artifacts": list(artifacts),
        "schema": dict(schema),
        "identity": dict(identity),
        "hashes": {
            "geometry_hash_algorithm": geometry_hash_algorithm,
            "properties_hash_algorithm": PROPERTIES_HASH_ALGORITHM,
        },
        "validation": dict(validation),
        "index_load_status": "Firestore metadata serving is inactive",
        "index_status_policy": {
            "mode": "inactive_firestore_serving",
            "path": None,
        },
    }

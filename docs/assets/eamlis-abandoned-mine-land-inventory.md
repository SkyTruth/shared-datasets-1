---
schema_version: 1
asset_slug: eamlis-abandoned-mine-land-inventory
title: OSMRE e-AMLIS Abandoned Mine Land Inventory
category: 300-infrastructure-industrial
subcategory: 320-mining
status: active
access_tier: public
owner: SkyTruth
update_cadence: monthly
canonical_format: fgb
canonical_file: latest/eamlis-abandoned-mine-land-inventory.fgb
available_formats:
- fgb
- pmtiles
metadata_paths:
- README.md
- runs/YYYY-MM-DD.json
source: U.S. Department of the Interior OSMRE e-AMLIS
license: Creative Commons Attribution per EDX listing; cite OSMRE e-AMLIS
citation: U.S. Department of the Interior, Office of Surface Mining Reclamation and Enforcement. Enhanced Abandoned Mine Land
  Inventory System (e-AMLIS). https://amlis.osmre.gov/.
notes: Monthly job publishes FGB plus PMTiles. From the 2026-10-29 release, eamlis-problem-key-v1 assigns permanent decimal
  feature_id values using eamlis_record_kind and eamlis_identity_key; legacy OBJECTID IDs belong to a different contract.
  Canonical metadata/schema/manifest artifacts include geometry_hash and properties_hash, and Spanish PA_NAME metadata is
  generated from the metadata-translations CSV. PMTiles are lightweight metadata-lookup tiles with feature_id only. Release
  history, source fingerprints, row counts, and file hashes are recorded in the bucket release index and per-run records.
  Stale initial GeoJSON remains only under source/provenance paths and is not advertised as an active data-plane format.
admission:
  steward: Jonathan Raphael (@jonaraphael), SkyTruth
row_count: 63168
data_profile:
  field_count: 57
  identity_candidates:
  - field: AMLIS_KEY
    distinct_values: 24427
    duplicate_value_count: 13141
    duplicate_row_count: 51826
    status: non_unique
    notes: Expected grouping key, not row-unique
  - field: OBJECTID
    distinct_values: 63112
    duplicate_value_count: 0
    duplicate_row_count: 0
    status: unique
    notes: Unique
  - field: PROBLEM_KEY
    distinct_values: 63087
    duplicate_value_count: 0
    duplicate_row_count: 0
    status: unique
    notes: Unique among non-empty values; 25 null/empty
feature_identity:
  strategy: generated_sequence_source_fields
  source_fields:
  - eamlis_record_kind
  - eamlis_identity_key
  generated_id_type: monotonic_integer_string
  assignment_key:
  - eamlis_record_kind
  - eamlis_identity_key
  contract_id: eamlis-problem-key-v1
feature_metadata:
  storage: metadata_sidecar_v1
  feature_id_column: feature_id
  geometry_hash_column: geometry_hash
  properties_hash_column: properties_hash
  sidecar_file: latest/eamlis-abandoned-mine-land-inventory.metadata.ndjson.gz
  schema_file: latest/eamlis-abandoned-mine-land-inventory.schema.json
  manifest_file: latest/eamlis-abandoned-mine-land-inventory.manifest.json
  provenance_default: true
translation_locales:
- es
translation_fields:
- PA_NAME
files:
- path: latest/eamlis-abandoned-mine-land-inventory.fgb
  format: fgb
  role: canonical
  purpose: Canonical WGS84 point dataset
- path: latest/eamlis-abandoned-mine-land-inventory.pmtiles
  format: pmtiles
  role: companion
  purpose: Web map tiles generated from the same point features
- path: latest/eamlis-abandoned-mine-land-inventory.metadata.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Canonical feature metadata sidecar keyed by feature_id
- path: latest/eamlis-abandoned-mine-land-inventory.metadata.es.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Generated Spanish metadata sidecar materialized from PA_NAME translations
- path: latest/eamlis-abandoned-mine-land-inventory.metadata-translations.csv.gz
  format: csv_gzip
  role: metadata
  purpose: Editable Spanish translation source keyed by feature_id, field, locale, and source-value hash
- path: latest/eamlis-abandoned-mine-land-inventory.schema.json
  format: json
  role: metadata
  purpose: Release feature metadata schema for field projection
- path: latest/eamlis-abandoned-mine-land-inventory.manifest.json
  format: json
  role: metadata
  purpose: Release manifest tying source inputs, artifacts, checksums, IDs, validation, and index-load policy
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.fgb
  format: fgb
  role: release
  purpose: Dated canonical releases
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.pmtiles
  format: pmtiles
  role: release
  purpose: Dated map-tile releases
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Dated canonical metadata sidecar
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata.es.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Dated generated Spanish metadata sidecar
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata-translations.csv.gz
  format: csv_gzip
  role: release
  purpose: Dated editable Spanish translation source
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.schema.json
  format: json
  role: release
  purpose: Dated release feature schema
- path: releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.manifest.json
  format: json
  role: release
  purpose: Dated release manifest with artifact checksums and index-load policy
- path: runs/YYYY-MM-DD.json
  format: json
  role: run-record
  purpose: Scheduled ingestion run records
- path: sources/eamlis-data-accessed-2025-10-24-4326.geojson
  format: geojson
  role: source
  purpose: Initial source GeoJSON supplied for the first upload; noncanonical because it is large and less efficient for analysis
---

# OSMRE e-AMLIS Abandoned Mine Land Inventory

<!-- BEGIN GENERATED asset-summary -->
- **Status:** active
- **Access tier:** public
- **Owner:** SkyTruth
- **Steward:** Jonathan Raphael (@jonaraphael), SkyTruth
- **Next stewardship review:** Automated freshness checks
- **Update cadence:** monthly
- **Canonical file:** `latest/eamlis-abandoned-mine-land-inventory.fgb`
- **Available formats:** `fgb`, `pmtiles`
- **Source:** U.S. Department of the Interior OSMRE e-AMLIS
- **License / terms:** Creative Commons Attribution per EDX listing; cite OSMRE e-AMLIS
- **Citation:** U.S. Department of the Interior, Office of Surface Mining Reclamation and Enforcement. Enhanced Abandoned Mine Land Inventory System (e-AMLIS). https://amlis.osmre.gov/.
<!-- END GENERATED asset-summary -->

## What this is

This asset is a point snapshot of the Office of Surface Mining Reclamation and Enforcement enhanced Abandoned Mine Land Inventory System, or e-AMLIS. OSMRE describes e-AMLIS as an inventory of land and water impacted by legacy coal mining operations, including location, type, extent, and direct reclamation construction cost information for identified abandoned mine land problems.

The initial 2026-04-30 bucket release was converted from a supplied GeoJSON file named `eAMLIS_data_accessed_2025-10-24_4326.geojson`. Scheduled refreshes use the public ArcGIS hosted feature layer behind the e-AMLIS application, filtered with `LAT_DEG > 0` to match the public current map layer.

## When to use it

- Use this as a reusable national point layer for OSMRE abandoned mine land problem features.
- Use `AMLIS_KEY` to group multiple problem-type records that share a problem area.
- Use the FlatGeobuf file for analytical work and the PMTiles file for web-map display.
- Do not treat this as a complete inventory of every abandoned mine, active mine, post-1982 mine, responsible operator, or underground mine footprint.
- Do not use the source GeoJSON as the analytical default; it is preserved for provenance.

## Files

<!-- BEGIN GENERATED files-table -->
| File | Format | Role | Purpose |
|---|---|---|---|
| `latest/eamlis-abandoned-mine-land-inventory.fgb` | `fgb` | `canonical` | Canonical WGS84 point dataset |
| `latest/eamlis-abandoned-mine-land-inventory.pmtiles` | `pmtiles` | `companion` | Web map tiles generated from the same point features |
| `latest/eamlis-abandoned-mine-land-inventory.metadata.ndjson.gz` | `ndjson_gzip` | `metadata` | Canonical feature metadata sidecar keyed by feature_id |
| `latest/eamlis-abandoned-mine-land-inventory.metadata.es.ndjson.gz` | `ndjson_gzip` | `metadata` | Generated Spanish metadata sidecar materialized from PA_NAME translations |
| `latest/eamlis-abandoned-mine-land-inventory.metadata-translations.csv.gz` | `csv_gzip` | `metadata` | Editable Spanish translation source keyed by feature_id, field, locale, and source-value hash |
| `latest/eamlis-abandoned-mine-land-inventory.schema.json` | `json` | `metadata` | Release feature metadata schema for field projection |
| `latest/eamlis-abandoned-mine-land-inventory.manifest.json` | `json` | `metadata` | Release manifest tying source inputs, artifacts, checksums, IDs, validation, and index-load policy |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.fgb` | `fgb` | `release` | Dated canonical releases |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.pmtiles` | `pmtiles` | `release` | Dated map-tile releases |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata.ndjson.gz` | `ndjson_gzip` | `release` | Dated canonical metadata sidecar |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata.es.ndjson.gz` | `ndjson_gzip` | `release` | Dated generated Spanish metadata sidecar |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.metadata-translations.csv.gz` | `csv_gzip` | `release` | Dated editable Spanish translation source |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.schema.json` | `json` | `release` | Dated release feature schema |
| `releases/YYYY-MM-DD/eamlis-abandoned-mine-land-inventory.manifest.json` | `json` | `release` | Dated release manifest with artifact checksums and index-load policy |
| `runs/YYYY-MM-DD.json` | `json` | `run-record` | Scheduled ingestion run records |
| `sources/eamlis-data-accessed-2025-10-24-4326.geojson` | `geojson` | `source` | Initial source GeoJSON supplied for the first upload; noncanonical because it is large and less efficient for analysis |
<!-- END GENERATED files-table -->

## Schema notes

Geometry is WGS84 point geometry derived from the public ArcGIS hosted feature layer. The public service also exposes `EST_LATITUDE` and `EST_LONGITUDE` display fields that may be less precise than the feature geometry; use the geometry column for geospatial analysis.

Multiple records can share the same `AMLIS_KEY` and point geometry because rows represent individual abandoned mine land problem types within a problem area. The reviewed 2026-06-05 metadata-contract release contains 63,168 features. Scheduled run records document the current public source count for each refresh attempt.

The row count and candidate profile above describe that captured legacy review;
use the release index for current counts. Keyed output adds the two derived
assignment columns documented below to the hosted source fields.

Scheduled refreshes preserve the public ArcGIS hosted layer fields. ArcGIS date fields are normalized to ISO `YYYY-MM-DD` values during ingestion; unit and cost fields are numeric where the hosted layer exposes numeric types.

The 2026-06-05 PMTiles artifact is a lightweight metadata-lookup tile archive with only `feature_id` properties. The canonical FGB and metadata sidecar preserve full feature attributes.

From the **2026-10-29 release**, `feature_id` uses the activated
`eamlis-problem-key-v1` contract. A permanent ledger assigns decimal IDs to
the pair `eamlis_record_kind`, `eamlis_identity_key`. Problem rows use
`problem`, `PROBLEM_KEY`; the 25 area-only rows with no problem fields use
`area`, `AMLIS_KEY`. Colocated problems stay separate. Absent keys keep their
allocations, and their IDs are never recycled. `OBJECTID` remains a source
attribute and is excluded from `properties_hash` because upstream renumbers it.

Legacy releases use `OBJECTID` IDs. Equal numeric IDs across the cutover do
not establish continuity: rebuild cached lookups for the keyed contract and
pin a concrete release for historical citations. The
[identity evidence and runbook](../eamlis-feature-identity.md) explains the migration
and the lack of an upstream guarantee against source-key reuse.

Use each release manifest's `hashes.geometry_hash_algorithm` when recomputing
geometry fingerprints. `sha256:canonical-geometry:v1` distinguishes some whole
integer/decimal representations and rounds to 15 significant digits. The updated
producer uses `sha256:canonical-geometry:v2` for keyed releases: `38` and `38.0`
hash equally, and real coordinate changes are preserved without rounding.
Previously published releases retain their original bytes and algorithms;
comparisons across hash algorithm versions require separate interpretation.

## Properties / columns

| Name | Type | Description |
|---|---|---|
| `eamlis_record_kind` | string | Derived assignment kind: `problem` or `area`; separates problem records from area-only records. |
| `eamlis_identity_key` | string | Exact source `PROBLEM_KEY` for a problem, or `AMLIS_KEY` for an area-only record; paired with the kind to select a permanent feature ID. |
| `AMLIS_KEY` | string | OSMRE problem area identifier, generally a state or Tribal abbreviation followed by six digits. |
| `STATE_KEY` | string | Source state or Tribal account abbreviation. |
| `PA_NUMBER` | integer | Problem area number. |
| `PA_NAME` | string | Problem area name assigned by a state or Tribe. |
| `PU_NUMBER` | string | Planning unit number. |
| `PU_NAME` | string | Planning unit name. |
| `UPDATE_CODE` | string | Source update code; definitions need source confirmation. |
| `EST_LATITUDE` | real | Source latitude value in decimal degrees. |
| `EST_LONGITUDE` | real | Source longitude value in decimal degrees. |
| `LAT_DEG` | integer | Latitude degree component from the source coordinate fields. |
| `LAT_MIN` | integer | Latitude minute component from the source coordinate fields. |
| `LON_DEG` | integer | Longitude degree component from the source coordinate fields. |
| `LON_MIN` | integer | Longitude minute component from the source coordinate fields. |
| `COUNTY` | string | County name generated from the source problem-area location. |
| `FIPS_CODE` | string | Federal Information Processing Standards geography code from the source. |
| `CONG_DIST` | integer | Congressional district generated from the source problem-area location. |
| `QUAD_NAME` | string | USGS quadrangle name generated from the source problem-area location. |
| `HUC_CODE` | string | Hydrologic unit code generated from the source problem-area location. |
| `WATERSHED` | string | Watershed name generated from the source problem-area location. |
| `MINE_TYPE` | string | Mining type code. The OSMRE data dictionary describes values for surface, underground, or both; additional codes in this export need source confirmation. |
| `ORE_TYPES` | string | Ore type for non-coal reclamation sites, where supplied. |
| `OWNER_PRIVATE` | integer | Percent private ownership for the problem area. |
| `OWNER_STATE` | integer | Percent state ownership for the problem area. |
| `OWNER_INDIAN` | integer | Percent Tribal ownership for the problem area. |
| `OWNER_BLM` | integer | Percent Bureau of Land Management ownership for the problem area. |
| `OWNER_FOREST` | integer | Percent Forest Service ownership for the problem area. |
| `OWNER_NATIONAL` | integer | Percent National Park Service ownership for the problem area. |
| `OWNER_OTHER` | integer | Percent other federal ownership for the problem area. |
| `POPULATION` | integer | Census population or risk population value from the source. |
| `SQUARE_MILES` | real | Source area value in square miles. |
| `DATE_PREPARED` | date | Source prepared date for the problem area description. |
| `DATE_REVISED` | date | Source revised date for the problem area description or problem-type record. |
| `CERTIFIED_STATE` | integer | Certified-state indicator; definitions need source confirmation. |
| `PROBLEM_KEY` | string | Source problem-feature key associated with the problem area and problem type. |
| `NUMBER` | integer | Source problem-feature number. |
| `PRIORITY` | string | AML priority or category code. Numeric and nonnumeric codes are preserved as source text. |
| `PROB_TY_CD` | string | Abbreviated abandoned mine land problem type code. |
| `PROB_TY_NAME` | string | Abandoned mine land problem type name. |
| `PROGRAM` | string | Source program or funding-source code. |
| `FUND_SRC` | integer | Funding-source code; definitions need source confirmation. |
| `UNFD_UNITS` | real | Unfunded units for the problem-type feature, in source English units. |
| `UNFD_METERS` | real | Unfunded metric conversion for the problem-type feature. |
| `UNFD_COST` | real | Estimated direct construction cost for future reclamation. |
| `UNFD_GPRA` | real | Unfunded GPRA acre-equivalent conversion. |
| `FUND_UNITS` | real | Funded units for the problem-type feature, in source English units. |
| `FUND_METERS` | real | Funded metric conversion for the problem-type feature. |
| `FUND_COST` | real | Actual direct construction cost obligated for reclamation. |
| `FUND_GPRA` | real | Funded GPRA acre-equivalent conversion. |
| `COMP_UNITS` | real | Completed units for the problem-type feature, in source English units. |
| `COMP_METERS` | real | Completed metric conversion for the problem-type feature. |
| `COMP_COST` | real | Final direct construction cost expended for reclamation. |
| `COMP_GPRA` | real | Completed GPRA acre-equivalent conversion. |
| `TOTAL_UNITS` | real | Source total units for the problem-type feature. |
| `TOTAL_COST` | real | Source total direct construction cost for the problem-type feature. |
| `RECLAMATION` | string | Reclamation status text. |
| `STATUS0` | string | Problem status text used by the public e-AMLIS application. |
| `OBJECTID` | integer | Volatile source object identifier; retained for provenance, excluded from `properties_hash`, and not the keyed contract's feature ID. |

## Update notes

The current metadata-contract release was prepared for reviewed promotion on 2026-06-05 from the public ArcGIS hosted feature layer.

Output summary:

- Source features: 63,168
- Published FGB features: 63,168
- PMTiles zoom 0 decoded point features: 63,168
- Unique `AMLIS_KEY` values: 24,427
- Null geometries: 0
- Extent: -161.234444, 28.503843 to -71.249444, 70.500000
- FGB SHA-256: `0997e6f7aaaa1233f86ccfb85fac18be3a69d6001c7db6919598e2d371c3491b`
- PMTiles SHA-256: `26bbea96e5bd941b2fd77735b6163b760ea91034929f2ace97256d6d9b2bca19`
- Metadata sidecar SHA-256: `84e91b6af7a5ef9ce93afb7f5abccc31d79ae0fa0b7df50a159e5a82e5bf7c46`
- Spanish metadata sidecar SHA-256: `84e91b6af7a5ef9ce93afb7f5abccc31d79ae0fa0b7df50a159e5a82e5bf7c46`
- Metadata translations CSV SHA-256: `94ec30bdbe93bf5cb7e94c580f80f816e8b2a06ec3845bc05c742eab132a2b59`
- Translation field: `PA_NAME`
- Translation locale: `es`
- Translation rows: 63,168
- Translation review state: `needs_review`; the initial Spanish sidecar preserves source proper-name values pending human review.
- PMTiles validation used PMTiles v3 magic bytes, `pmtiles verify`, `pmtiles show`, and zoom 0 decode checks for `feature_id`.

The reviewed promotion also refreshes the schema snapshot from the initial
manual-upload snapshot to the current hosted-layer FGB schema that was already
present in `latest/` before the metadata-contract release.

Monthly scheduled ingestion was added after the initial manual upload. For an
unused run date, the job downloads the complete selected source and pins the
translation CSV before comparing content fingerprints. An unchanged fingerprint
skips artifact generation and publication. Completed run dates return their
recorded outcome. Source counts and edit timestamps alone cannot prove equality.

## Known caveats

OSMRE says e-AMLIS is dynamic and is modified as new problems are identified and existing problems are reclaimed. Scheduled refreshes publish only when the public source changes.

OSMRE notes that the inventory does not include all land and water damaged by past mining, does not include responsible mine or company information, and tracks only direct construction costs for identified AML features.

Field descriptions are based on the OSMRE e-AMLIS data dictionary where fields could be matched. Some export-specific fields and coded values still need source confirmation before being used for formal reporting.

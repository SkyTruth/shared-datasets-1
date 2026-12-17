---
schema_version: 1
asset_slug: gisis-ports
title: IMO GISIS Ports and Oily Waste Reception
category: 300-infrastructure-industrial
subcategory: 340-transportation
status: active
access_tier: internal
owner: SkyTruth
update_cadence: manual
canonical_format: fgb
canonical_file: latest/gisis-ports.fgb
available_formats:
- fgb
- pmtiles
metadata_paths:
- README.md
source: International Maritime Organization (IMO), GISIS Port Reception Facility Database
source_url: https://www.imo.org/en/ourwork/environment/pages/port-reception-facilities-database.aspx
license: SkyTruth use only under the internal access policy, including authorized temporary guests. No public access or external
  redistribution.
citation: International Maritime Organization. Global Integrated Shipping Information System (GISIS), Port Reception Facility
  Database. https://www.imo.org/en/ourwork/environment/pages/port-reception-facilities-database.aspx
notes: One location per port code and five oily waste reception fields. The 2026-12-17 release records the SkyTruth intake
  date. The upstream observation date and counting method are unknown.
admission:
  intended_consumers:
  - SkyTruth analysts mapping ports and studying ship-generated oily waste reception
  shared_rationale: A dated port layer gives internal analyses a common spatial reference and stable port codes for joins.
    The supplied extract cannot be reconstructed from a dated upstream link.
  steward: Jonathan Raphael (@jonaraphael), SkyTruth
  alternatives_considered: Individual project copies can diverge. Scratch storage expires. Live GISIS queries cannot reproduce
    this particular snapshot.
  deprecation_policy: Deprecate the layer if the extract becomes unsuitable or the terms change. Direct consumers to GISIS
    or a reviewed successor and retain dated releases where permitted.
  source_license_citation_status: The maintainer confirmed IMO GISIS as the source and authorized internal use of this extract.
    No public redistribution rights are asserted.
  update_expectations: Manual replacement on receipt of a new authorized extract, with annual stewardship review.
  estimated_published_size_gb: 0.007
review_by: '2027-12-17'
bounds:
- -166.533333
- -54.816667
- 178.416667
- 71.0
geometry_type: MultiPoint
row_count: 1895
data_profile:
  field_count: 13
  identity_candidates:
  - field: Port code
    distinct_values: 1895
    duplicate_value_count: 0
    duplicate_row_count: 0
    status: unique
    notes: Every port code is a nonblank five-character alphanumeric string in the full extract.
search_fields:
- Port code
- City
- Country
feature_identity:
  strategy: source_field
  source_fields:
  - Port code
feature_metadata:
  storage: metadata_sidecar_v1
  feature_id_column: feature_id
  geometry_hash_column: geometry_hash
  properties_hash_column: properties_hash
  sidecar_file: latest/gisis-ports.metadata.ndjson.gz
  schema_file: latest/gisis-ports.schema.json
  manifest_file: latest/gisis-ports.manifest.json
  provenance_default: true
translation_locales:
- es
- fr
- id
- pt
- pt_br
- sw
translation_fields:
- Country
- City
files:
- path: latest/gisis-ports.fgb
  format: fgb
  role: canonical
  purpose: Port locations with source attributes and identity fields
- path: latest/gisis-ports.pmtiles
  format: pmtiles
  role: companion
  purpose: Map tiles with feature_id for metadata lookup
- path: latest/gisis-ports.metadata.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Original port attributes and provenance by feature_id
- path: latest/gisis-ports.metadata-translations.csv.gz
  format: csv_gzip
  role: metadata
  purpose: Editable Country and City translations keyed by feature, field, locale and source hash
- path: latest/gisis-ports.metadata.es.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Spanish display names for Country and City
- path: latest/gisis-ports.metadata.fr.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: French display names for Country and City
- path: latest/gisis-ports.metadata.id.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Indonesian display names for Country and City
- path: latest/gisis-ports.metadata.pt.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Portuguese display names for Country and City
- path: latest/gisis-ports.metadata.pt_br.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Brazilian Portuguese display names for Country and City
- path: latest/gisis-ports.metadata.sw.ndjson.gz
  format: ndjson_gzip
  role: metadata
  purpose: Swahili display names for Country and City
- path: latest/gisis-ports.schema.json
  format: json
  role: metadata
  purpose: Field names, types and projection rules
- path: latest/gisis-ports.manifest.json
  format: json
  role: metadata
  purpose: Source, identity rules, file checksums and translation coverage
- path: releases/YYYY-MM-DD/gisis-ports.fgb
  format: fgb
  role: release
  purpose: Port locations with source attributes and identity fields
- path: releases/YYYY-MM-DD/gisis-ports.pmtiles
  format: pmtiles
  role: release
  purpose: Map tiles with feature_id for metadata lookup
- path: releases/YYYY-MM-DD/gisis-ports.metadata.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Original port attributes and provenance by feature_id
- path: releases/YYYY-MM-DD/gisis-ports.metadata-translations.csv.gz
  format: csv_gzip
  role: release
  purpose: Editable Country and City translations keyed by feature, field, locale and source hash
- path: releases/YYYY-MM-DD/gisis-ports.metadata.es.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Spanish display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.metadata.fr.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: French display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.metadata.id.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Indonesian display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.metadata.pt.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Portuguese display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.metadata.pt_br.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Brazilian Portuguese display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.metadata.sw.ndjson.gz
  format: ndjson_gzip
  role: release
  purpose: Swahili display names for Country and City
- path: releases/YYYY-MM-DD/gisis-ports.schema.json
  format: json
  role: release
  purpose: Field names, types and projection rules
- path: releases/YYYY-MM-DD/gisis-ports.manifest.json
  format: json
  role: release
  purpose: Source, identity rules, file checksums and translation coverage
---

# IMO GISIS Ports and Oily Waste Reception

<!-- BEGIN GENERATED asset-summary -->
- **Status:** active
- **Access tier:** internal
- **Owner:** SkyTruth
- **Steward:** Jonathan Raphael (@jonaraphael), SkyTruth
- **Next stewardship review:** 2027-12-17
- **Update cadence:** manual
- **Canonical file:** `latest/gisis-ports.fgb`
- **Available formats:** `fgb`, `pmtiles`
- **Source:** International Maritime Organization (IMO), GISIS Port Reception Facility Database
- **License / terms:** SkyTruth use only under the internal access policy, including authorized temporary guests. No public access or external redistribution.
- **Citation:** International Maritime Organization. Global Integrated Shipping Information System (GISIS), Port Reception Facility Database. https://www.imo.org/en/ourwork/environment/pages/port-reception-facilities-database.aspx
<!-- END GENERATED asset-summary -->

## What this is

This extract covers 1,895 port codes across 108 country and territory labels.
Each feature locates a port and carries five numeric values for oily waste reception.
Use the FlatGeobuf file for spatial analysis and join on `feature_id`, which copies
`Port code` exactly. City names repeat, and 97 port codes share 47 locations.
Keep those records separate when grouping by location.

The source does not define the counting method or units. A zero alone cannot
establish that a service is unavailable. Check current arrangements in the
[IMO GISIS Port Reception Facilities module](https://gisis.imo.org/Public/PRF/Default.aspx)
before relying on a port's capabilities.

## Files

<!-- BEGIN GENERATED files-table -->
| File | Format | Role | Purpose |
|---|---|---|---|
| `latest/gisis-ports.fgb` | `fgb` | `canonical` | Port locations with source attributes and identity fields |
| `latest/gisis-ports.pmtiles` | `pmtiles` | `companion` | Map tiles with feature_id for metadata lookup |
| `latest/gisis-ports.metadata.ndjson.gz` | `ndjson_gzip` | `metadata` | Original port attributes and provenance by feature_id |
| `latest/gisis-ports.metadata-translations.csv.gz` | `csv_gzip` | `metadata` | Editable Country and City translations keyed by feature, field, locale and source hash |
| `latest/gisis-ports.metadata.es.ndjson.gz` | `ndjson_gzip` | `metadata` | Spanish display names for Country and City |
| `latest/gisis-ports.metadata.fr.ndjson.gz` | `ndjson_gzip` | `metadata` | French display names for Country and City |
| `latest/gisis-ports.metadata.id.ndjson.gz` | `ndjson_gzip` | `metadata` | Indonesian display names for Country and City |
| `latest/gisis-ports.metadata.pt.ndjson.gz` | `ndjson_gzip` | `metadata` | Portuguese display names for Country and City |
| `latest/gisis-ports.metadata.pt_br.ndjson.gz` | `ndjson_gzip` | `metadata` | Brazilian Portuguese display names for Country and City |
| `latest/gisis-ports.metadata.sw.ndjson.gz` | `ndjson_gzip` | `metadata` | Swahili display names for Country and City |
| `latest/gisis-ports.schema.json` | `json` | `metadata` | Field names, types and projection rules |
| `latest/gisis-ports.manifest.json` | `json` | `metadata` | Source, identity rules, file checksums and translation coverage |
| `releases/YYYY-MM-DD/gisis-ports.fgb` | `fgb` | `release` | Port locations with source attributes and identity fields |
| `releases/YYYY-MM-DD/gisis-ports.pmtiles` | `pmtiles` | `release` | Map tiles with feature_id for metadata lookup |
| `releases/YYYY-MM-DD/gisis-ports.metadata.ndjson.gz` | `ndjson_gzip` | `release` | Original port attributes and provenance by feature_id |
| `releases/YYYY-MM-DD/gisis-ports.metadata-translations.csv.gz` | `csv_gzip` | `release` | Editable Country and City translations keyed by feature, field, locale and source hash |
| `releases/YYYY-MM-DD/gisis-ports.metadata.es.ndjson.gz` | `ndjson_gzip` | `release` | Spanish display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.metadata.fr.ndjson.gz` | `ndjson_gzip` | `release` | French display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.metadata.id.ndjson.gz` | `ndjson_gzip` | `release` | Indonesian display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.metadata.pt.ndjson.gz` | `ndjson_gzip` | `release` | Portuguese display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.metadata.pt_br.ndjson.gz` | `ndjson_gzip` | `release` | Brazilian Portuguese display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.metadata.sw.ndjson.gz` | `ndjson_gzip` | `release` | Swahili display names for Country and City |
| `releases/YYYY-MM-DD/gisis-ports.schema.json` | `json` | `release` | Field names, types and projection rules |
| `releases/YYYY-MM-DD/gisis-ports.manifest.json` | `json` | `release` | Source, identity rules, file checksums and translation coverage |
<!-- END GENERATED files-table -->

## Schema notes

The conversion treats `lon` and `Lat` as WGS84 decimal degrees (EPSG:4326).
Each FlatGeobuf `MultiPoint` contains one longitude–latitude pair. The map layer
`gisis_ports` carries only `feature_id` alongside geometry. Look up that ID in
the metadata file from the same release for full attributes.

## Properties / columns

| Field | Type | Meaning |
|---|---|---|
| `Country` | String | Source country or territory label, including any qualifier |
| `City` | String | Port, city or terminal name as supplied |
| `Port code` | String | Source identifier for the port record |
| `Lat` | Real | Latitude in decimal degrees |
| `lon` | Real | Longitude in decimal degrees |
| `Oily bilge water` | Integer | Reported value for oily bilge water |
| `Oily residues (sludge)` | Integer | Reported value for oily residues |
| `Oily tank washings (slops)` | Integer | Reported value for oily tank washings |
| `Dirty ballast water` | Integer | Reported value for dirty ballast water |
| `Scale and sludge from tanker cleaning` | Integer | Reported value for tanker cleaning residues |
| `feature_id` | String | Unmodified port code used for feature lookup |
| `geometry_hash` | String | SHA-256 digest of the normalized geometry |
| `properties_hash` | String | SHA-256 digest of the ten original attributes after type conversion |

## Localized names

The canonical file and metadata retain the supplied spellings. Six machine-generated
views localize `Country` and `City` for display. Use the original port code for joins
across languages. Names without a reliable local equivalent keep their original
spelling. The translations have not received human language review.

Country labels use [Unicode CLDR](https://cldr.unicode.org/) via Babel 2.17.0
and a glossary for qualified names. City labels adapt the
[GeoNames](https://www.geonames.org/export/) city and alternate-name extracts
of 2026-12-17 under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/),
with local spelling and terminology adjustments. These reference sources supply
display labels only. IMO GISIS supplies the underlying port data.

## Update notes

SkyTruth received `gisis-ports.csv` on 2026-12-17. The file has no upstream
snapshot date. Its SHA-256 is
`0bc405629e87a89993886f8ccdb3303758009fe084d9537a68c4460de43a5559`.

For a new authorized extract, recheck code uniqueness, coordinate ranges and
field definitions. Compare codes with the preceding release, refresh translations
against the new source values and verify the complete map layer before proposing
a dated release and matching latest files.

The initial build used GDAL 3.6.2, Tippecanoe 2.79.0 and the PMTiles CLI
(Homebrew 1.30.3). The point profile selected zoom 12. Decoding zoom 0 verified
all 1,895 port codes.

| Initial artifact | Bytes | SHA-256 |
|---|---:|---|
| `gisis-ports.fgb` | 703,296 | `4cf6a59e8fbf0541a1ffb359cd0c1e42f415579c33e701f9d26502da3b56c094` |
| `gisis-ports.pmtiles` | 862,018 | `e09dbd8b869b1f0ed5694236efc587fcce700ad86c515028195b4df65b2c267e` |

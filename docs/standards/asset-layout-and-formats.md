# Asset Layout And Formats

Use this document for shared dataset object layout, naming, approved formats,
and asset README requirements.

## Approved Formats

Only these canonical or supported formats are approved by default:

| Format identifier | Extension/path | Use |
|---|---|---|
| `fgb` | `.fgb` | Canonical geographic vector data |
| `cog` | `.tif` | Canonical raster data as Cloud Optimized GeoTIFF |
| `zarr` | `.zarr/` prefix | Canonical multidimensional/chunked array products |
| `pmtiles` | `.pmtiles` | Web map tiles and visualization artifacts |
| `geojson` | `.geojson` | Small previews, small interchange files, debugging |
| `ndgeojson` | `.ndgeojson` | Streamable vector interchange/debugging |
| `csv_gzip` | `.metadata-translations.csv.gz` | Feature metadata translation sources only |
| `csv` | `.csv` | Non-geometry tables only |
| `metadata_sidecar_v1` | `.metadata.ndjson.gz` | Canonical feature metadata sidecar keyed by stable `feature_id` |
| `search` | `.search.json.gz` | Optional supporting file for grouped search on public vector releases |
| `release_schema_v1` | `.schema.json` | Release feature schema for sidecar/API field validation |
| `release_manifest_v1` | `.manifest.json` | Release manifest tying source inputs, artifacts, checksums, IDs, validation, and index status policy |

Rules:

- CSV must not contain geometry columns such as WKT, WKB, GeoJSON geometry
  blobs, latitude/longitude pairs intended as geometry, or encoded geometries
  unless clearly documented as noncanonical source/debug content.
- `.fgb` is the preferred canonical vector format.
- `.pmtiles` is a serving/display artifact, not the canonical analytical source.
- For release-oriented vector assets, the conceptual source of truth is the
  reproducible release feature model plus release manifest. The FGB remains the
  canonical vector artifact for consumers, but do not treat FGB alone as the
  only release truth.
- Release-oriented PMTiles should be intentionally lightweight: geometry plus
  stable `feature_id` properties only. Full attributes, hashes, and display
  labels belong in the FGB and metadata sidecar/API.
- The generated web `catalog.json` declares `colorizer_metadata` for every
  asset. Release-oriented feature metadata assets use
  `source: metadata_sidecar_schema`, ordinary PMTiles assets use
  `source: pmtiles_vector_layers`, and non-PMTiles assets use `source: none`.
  Do not rely on browser-side tile sampling or whole-sidecar hydration to
  discover color fields.
- Shared vector `.pmtiles` display artifacts should use the repo vector
  helper's auto maxzoom policy: generate the canonical FGB first, profile the
  FGB, then choose maxzoom from source scale/resolution metadata and measured
  geometry detail. The policy biases toward detailed presentation and caps at
  zoom 12 by default. Lower than zoom 8 requires source/profile evidence or a
  documented override.
- `.geojson` should stay small enough to inspect or transfer easily.
- PNG, JPEG, and WebP files are allowed only under `previews/` or as tile
  encodings inside `.pmtiles`.
- NetCDF, GRIB, HDF, raw non-COG GeoTIFF, and similar source rasters are allowed
  only under `source/`, `sources/`, or `archive/` by documented README
  exception.
- Analyst-friendly source exports such as `.xlsx` are not canonical dataset
  formats. For a publish request, convert them into an approved canonical format
  and stage the original source export under `_scratch/pending-publishes/` as
  review evidence unless a documented source/archive exception and path
  validation explicitly allow promotion.
- Adding a new canonical format requires explicit approval and updates to this
  doc, templates, catalog schema/validation, and review guidance.

## Raster Rules

Cloud Optimized GeoTIFF is the preferred canonical raster format. Publish COGs
as `.tif`, not raw GeoTIFFs.

COGs must be:

- internally tiled,
- internally overviewed,
- georeferenced,
- self-contained with no required `.aux.xml`, `.ovr`, `.tfw`, or similar
  sidecars.

COG defaults are:

- object content type: `image/tiff; application=geotiff; profile=cloud-optimized`
- `BIGTIFF=IF_SAFER`
- 512 pixel blocks
- internal overviews
- lossless compression

Use nearest-neighbor overviews for categorical/class/mask rasters. Use average
or documented continuous resampling for measured continuous grids.

Zarr is approved only for true multidimensional, time-series, variable-rich, or
chunked array products where COG would be a poor access pattern.

## Default Asset Layout

```text
{category}/{subcategory}/{asset-slug}/
  README.md
  latest/
    {asset-slug}.{ext}
    {asset-slug}.metadata.ndjson.gz # release-oriented vector metadata sidecar
    {asset-slug}.metadata.es.ndjson.gz # generated localized metadata view
    {asset-slug}.schema.json        # release-oriented vector schema
    {asset-slug}.manifest.json      # release-oriented vector manifest
    {asset-slug}.metadata-translations.csv.gz # optional editable translation source
    manifest.json        # only for multi-object assets such as Zarr
  releases/
    YYYY-MM-DD/
      {asset-slug}.{ext}
      {asset-slug}.metadata.ndjson.gz # release-oriented vector metadata sidecar
      {asset-slug}.metadata.es.ndjson.gz # generated localized metadata view
      {asset-slug}.schema.json        # release-oriented vector schema
      {asset-slug}.manifest.json      # release-oriented vector manifest
      {asset-slug}.metadata-translations.csv.gz # optional editable translation source
      {asset-slug}.zarr/ # only for Zarr and other approved prefix formats
  previews/
    {asset-slug}-preview.png
  runs/
    YYYY-MM-DD.json
    YYYY-MM-DD.translation-notice.json # translation notification delivery claim
  index-loads/
    YYYY-MM-DD/
      {load-id}.json
  publications/                     # publisher control records
    reset.json                      # reviewed one-time reset installation journal
    state.json                      # current owner and reserved ID counter
    receipts/{sha256}.json           # immutable intent and durable progress
    inputs/{sha256}/{ordinal}.{ext}  # generation-pinned checkpoint inputs
    identity-installation.json      # EAMLIS reviewed identity installation only
    identity-ledgers/{sha256}.json   # EAMLIS permanent identity allocations only
```

Superseded publication checkpoints follow the [publication input retention contract](../../.claude/skills/gcp-shared-datasets/references/publication-input-retention.md).

Minimum valid asset:

```text
{category}/{subcategory}/{asset-slug}/
  README.md
  latest/
    {asset-slug}.{ext}
```

Use `releases/YYYY-MM-DD/` when the asset is cron-updated, used by more than one
major project, difficult to recreate, expensive to recreate, or needed for
reproducible downstream model/analysis snapshots.

Use `runs/YYYY-MM-DD.json` when a scheduled job generated/refreshed the asset, a
failed run needs documentation, or a backfill occurred.

The shared translation completion hook uses
`runs/YYYY-MM-DD.translation-notice.json` to claim a notification attempt and
record its delivery outcome. This is a notification record, not a dataset run
result. Only this additional suffix is allowed; arbitrary named records under
`runs/` remain invalid. See [translation maintenance notices](../feature-metadata-api.md#translation-maintenance-notices)
for the create-only claim and uncertain-delivery behavior.

Use `index-loads/YYYY-MM-DD/{load-id}.json` when a release metadata sidecar is
loaded into a NoSQL serving index. These records are operational status for the
rebuildable serving copy; do not rewrite release manifests just to update index
load state.

For assets with owned publication, these independent status records may still
be uploaded with `ifGenerationMatch=0` through the approved loader. Generic
replacement/deletion of their existing records is refused. They do not confer
publication ownership or authorize an identity reset.

`publications/` stores operational ownership, reservations, and recovery inputs.
It is not a consumer dataset format or an alternative release endpoint. Only the
owned publisher or a separately reviewed adoption workflow may write it; generic
promotion/deletion tools refuse these paths. Checkpoint suffixes are explicitly
validated by `ingestion/common/publication.py`; the layout does not authorize
arbitrary extensions or objects.

Only `300-infrastructure-industrial/320-mining/eamlis-abandoned-mine-land-inventory/`
uses `publications/identity-installation.json` and
`publications/identity-ledgers/{sha256}.json`. Ledger filenames contain exactly
64 lowercase hexadecimal characters. The shared path classifier recognizes these
records for read-only audits and path validation; generic mutation tools still
reject them. Their writes remain owned by the reviewed installer and EAMLIS
publisher described in the [identity runbook](../eamlis-feature-identity.md).

For the three approved pre-launch identity retirements, the protected
[reset installer](../feature-id-reset-installation.md) creates `reset.json` and
advances it with generation preconditions. Publishers require its completed
phase before using reset state. It cannot be deleted or recreated as a way to
restart the counter; a missing allocation state requires reviewed recovery.

Single-object assets, including COGs, may use standard `latest/` and
`releases/YYYY-MM-DD/` file copies.

## Release-Oriented Vector Metadata

Every vector release must be built from a normalized release feature model
before publication. That model must assign:

- `feature_id`: always-present row-level ID, stable and unique per feature
  within an asset release, and stable across releases within the same identity
  contract whenever the source identity remains stable. It may be generated from
  a verified source field ID or generated by SkyTruth when no source field ID is
  selected. An explicitly approved contract retirement ends cross-contract
  identity continuity; matching decimal IDs do not establish a relationship.
- `geometry_hash`: content fingerprint over canonical geometry and the stable
  geometry-equivalence key. Consumers may use it after loading the metadata
  sidecar to group or de-duplicate footprints that carry equivalent geometry,
  even when their `feature_id` or non-geometry properties differ.
- `properties_hash`: content fingerprint over published non-geometry
  attributes, excluding explicitly documented volatile fields that are not
  identity evidence, such as release timestamps on daily generated assets.
  Hashes change when feature identity content changes and must not be used as
  the feature lookup ID.

Manifest readers retain `sha256:source-gpkg-geometry-blob:v1`, declared by the
World Polygons release dated `2026-06-26`. Those geometry hashes describe source
GeoPackage blobs. Current geometry hashing and manifest builders support only
`sha256:canonical-geometry:v1` and `sha256:canonical-geometry:v2`; accepting the
historical declaration does not make it computable from canonical GeoJSON or
eligible for release comparison. Historical manifest bytes remain unchanged.

Identity strategy priority:

1. Verified source/source field ID field with uniqueness, non-emptiness, stability,
   datatype, duplicate, skew, and top-value evidence.
2. Curator-approved composite source-field key with the same evidence.
3. Curator-approved generated per-feature ID. The approving curator is the
   maintainer uploading the file the first time or setting up the cron job.

`feature_id` is the public/user-facing URL handle. It must be unique,
nonblank, and match
`^[A-Za-z0-9]{1,64}$`; do not publish colon, underscore, slash, dot, hyphen,
space, or other punctuation in `feature_id`. Source fields may be used only
when every value is unique, nonblank, and matches that regex. When maintainers
choose generated IDs, publish generated decimal sequence handles (`1`, `2`,
`3`, ...), preserving prior-release identity-key to `feature_id` mappings on
refreshes and never reusing retired sequence values.

`geometry_hash` and `properties_hash` are stored identity evidence, not lookup
handles. `geometry_hash` is the stable geometry-equivalence key for footprint
grouping/de-duplication after consumers load the metadata sidecar.
`properties_hash` supports generated-ID assignment, duplicate collapse, and
maintainer review of ambiguous refreshes. If a generated-ID refresh partially
matches prior identity evidence, such as the same `geometry_hash` with a changed
`properties_hash`, automated jobs must alert maintainers and stop before
publishing until the resolution is reviewed in
`catalog/feature-identity-resolutions/{asset-slug}.json`.

Required release artifacts for vector releases:

| File | Role |
|---|---|
| `{asset-slug}.fgb` | Truth-preserving canonical vector artifact with full attributes, `feature_id`, `geometry_hash`, and `properties_hash`. |
| `{asset-slug}.pmtiles` | Lightweight display artifact with geometry and `feature_id` only. |
| `{asset-slug}.metadata.ndjson.gz` | Canonical durable metadata sidecar, one JSON object per `feature_id`, with top-level `feature_id`, `geometry_hash`, and `properties_hash`. |
| `{asset-slug}.search.json.gz` | Optional derived groups, member IDs and search terms. Each canonical feature occurs in exactly one group. |
| `{asset-slug}.metadata.{locale}.ndjson.gz` | Optional generated locale-specific metadata view. Same row shape as the canonical sidecar, with translated display values already materialized into `properties`. |
| `{asset-slug}.metadata-translations.csv.gz` | Optional editable translation source keyed by `feature_id`, field name, locale, and source-value hash. |
| `{asset-slug}.schema.json` | Field names, types, nullable fields, reserved fields, and projection allowlist. |
| `{asset-slug}.manifest.json` | Source inputs, artifact paths, checksums, destination generations for non-manifest artifacts, schema version, identity policy, validation, and dormant-index status. The manifest does not embed its own object generation. |

The metadata sidecar is canonical and durable in GCS. Current catalog and
feature-preview lookups read the selected release sidecar directly. Firestore
serving and index loaders are retired. Persisted inactive-index policy fields
remain compatible with historical releases. Follow the sidecar serving contract in
[Feature Metadata API operations](../feature-metadata-api.md#operations).

Locale-specific metadata sidecars are derived artifacts, not translation
sources of truth. Maintain translations in a compact CSV source named
`{asset-slug}.metadata-translations.csv.gz` with the columns below. New sources use
deterministic gzip (level 6, zero timestamp, and empty filename) and
`application/gzip`. Omit `Content-Encoding` so GCS serves the original bytes
for checksum verification. Existing plain `.csv` sources remain readable.

```csv
feature_id,field,locale,source_value_hash,value,review_state,notes
```

`feature_id`, `field`, `locale`, `source_value_hash`, and `value` columns are required.
`review_state` and `notes` are optional. `source_value_hash` is the SHA-256 hash
of the canonical source property value serialized with the release feature
model's stable JSON rules. During publish/build preparation, generate
`{asset-slug}.metadata.{locale}.ndjson.gz` with
`scripts/feature_metadata_localization.py`; translations apply only when the
current canonical property hash matches the translation row. Stale rows are
reported and skipped, untranslated values remain canonical, duplicate
translation keys fail validation, and the localized sidecar must preserve the
canonical sidecar's row count, `feature_id`, and `properties_hash` values.
Successful rows have a nonblank `value`; `review_state` records provenance such
as `source_provided`, `machine_translated`, `document_translated`, or
`human_reviewed`. A failed task has `review_state=translation_failed` and an
empty `value`, is retried by default by machine/document tools, and is never
applied to a localized sidecar. Genuine source-provided and human work remains
complete. The old Google failure fallback is recognized only when its exact
producer notes and value still match the current source hash/value; edited
values are preserved. Non-string tasks retain their explicit stringification
policy. Older local helpers reject failed rows, so update the helpers together.

Local generation validates candidate files before atomically replacing each
final path. It rejects input/output/report aliases, preserves an existing final
on that file's preparation/validation/replacement failure, and permits validated
empty canonical sidecars. Atomicity is per file: a later locale/report failure
can leave earlier files committed. Local fingerprints detect changes observed
before commit but provide neither an editor lock nor remote-generation safety.
`--fail-on-stale` refuses replacement; a valid canonical fallback is not proof
of completed translation work. Machine reports separate `valid`, `complete`
and outstanding task counts; exit 1 means a valid partial CSV was committed and
can be retried without replacing successful rows. Localization reports
`requested_rows_complete` only for translation rows supplied, not whole-asset
coverage. See the translation skill for retry and report checkpoints.

Document import requires v2 manifests containing canonical/schema hashes,
complete task identity, pending/completed exclusions and collection options.
Rows and shards match by intact hashes with exact membership, never by position.
V1 manifests require re-export; preserve translations by verified hashes only,
and restore damaged hashes or retranslate. Manifest and in-memory task size
grow with feature/field/locale combinations; workbook sharding does not bound
the current pipeline's total memory use.

During publish/build preparation, explicitly materialize every maintained
`translation_locales` entry using only the declared `translation_fields`.
A locale with no CSV rows still produces a source-text fallback sidecar.
`--all-locales` only discovers locales already present in a CSV and is insufficient
for maintained releases. Use `--manifest` to include coverage and language artifact
hashes, then stage the CSV, all locale sidecars, and the manifest together. The
approved mutation workflow rejects incomplete bundles and finalizes the release
index before catalog deployment. There is no subsequent localization writer.

Catalog and app consumers must not fetch or merge a translation overlay. A
browser or resolver requests one metadata sidecar for the active locale; if the
localized sidecar is absent, the resolver returns the canonical
`{asset-slug}.metadata.ndjson.gz` fallback.

### Optional grouped search

The producer reads `feature_metadata.group_search` in the asset document.
EEZ and IHO use `MRGID`, WDPA Marine uses `SITE_ID` and exact member
`SITE_PID`, and coral uses `METADATA_I`. This declaration does not enable
publication automatically. A group uses its members' consistent primary
name or a stable label based on the group ID. Alternate names remain
searchable. The declarations exclude the placeholder names `Unnamed` for
WDPA and `Not Reported` and `0` for coral.
EEZ sovereign and territory names stay paired with their codes
by numbered slot. The catalog's general search fields are independent.

To build locally, set `BUNDLE` to the prepared vector bundle, `release` to
the bundle date and `OUT` to a working directory. Omit both optional flags
on the last line to generate only the search file.

```bash
slug=global-coral-reefs
uv run python -m ingestion.common.group_search \
  --metadata "$BUNDLE/$slug.metadata.ndjson.gz" \
  --manifest "$BUNDLE/$slug.manifest.json" --output-dir "$OUT" \
  --prepare --run-record "$BUNDLE/$release.json"
```

Start with a local success record for this release, before adding search.
Set `schema_version` to 1, `asset_slug`, `status` to `success`, `run_date` to
the preparation day (UTC), `release_date` to the bundle date and `row_count`
to the validated feature count. List the ordinary dated objects in
`release_paths` with their paths and SHA-256 values, including the canonical
metadata digest. The finalizer supplies generations and the manifest digest.
`--prepare` writes a manifest copy with the search entry. With `--run-record`
it also writes `{release}.json` with the search path and digest. Include
the prepared manifest, dated search, canonical metadata and run record in the
same reviewed manual release along with the ordinary bundle. Any latest
search copy must match the dated bytes. Use `application/gzip` without
`Content-Encoding`. No search file is required for existing releases.

The compressed UTF-8 JSON object contains `schema_version: 1`, `asset_slug`,
`release`, `group_by`, `kind`, `metadata_sha256`, optional `identity_contract`
and sorted `groups`. The digest covers the compressed canonical metadata.
The finalized run records both storage generations. The release index
publishes the search path, size, SHA-256, generation and `metadata_generation`
only for a public asset with a matching pair. Rebuilds withhold unpaired
files and those whose generations have changed. Consumers use the dated
entry via the [TypeScript SDK](../../api/typescript/README.md#group-search).

## Reviewed Publish Plan Retries

A merged PR publish plan is a reviewed mutation contract. If the approved
mutation workflow fails after partially promoting objects, retry recovery may
update the merged PR body only to refresh generation preconditions for the same
source and destination URIs, remove compatibility waivers that are stale because
the partial run already advanced the schema snapshot, and document the retry.

Retry recovery must not add new sources, new destinations, delete operations,
format changes, metadata semantics, or data bytes after merge. Before refreshing
a destination generation, verify that the approved staged source still exists at
the recorded generation and that any already-existing destination matches the
staged source by CRC32C. Leave still-absent destinations with an empty
`destination_generation` so the publisher workflow uses the normal no-clobber
create path.

Schema snapshot advancement is a canonical mutation. Local `check-schema` runs
are read-only by default and must not be used to advance
`_catalog/schema-snapshots/`; only the approved publisher workflow should pass
`--upload-snapshot` with `SHARED_DATASETS_ALLOW_CANONICAL_MUTATION=1`.

Multi-object assets, including Zarr, must write immutable data under
`releases/YYYY-MM-DD/{asset-slug}.zarr/` and update only
`latest/manifest.json`. Do not mirror thousands of mutable Zarr chunk objects
under `latest/`.

Required Zarr latest manifest shape:

```json
{
  "asset_slug": "example-asset",
  "canonical_format": "zarr",
  "updated": "YYYY-MM-DD",
  "release_path": "gs://skytruth-shared-datasets-1/category/subcategory/example-asset/releases/YYYY-MM-DD/example-asset.zarr/"
}
```

## Naming

Use lowercase kebab-case for asset slugs:

```text
wdpa
offshore-platforms
natural-earth-admin0
iso-country-codes
cerulean-slick-labels
```

Avoid names like:

```text
WDPA_latest_FINAL
JonaUpload
UseThisOne
platforms_v2_FINAL_really
```

File naming:

```text
{asset-slug}.{ext}
{asset-slug}-{layer}.{ext}
```

Avoid dates in filenames when the date is already encoded in
`releases/YYYY-MM-DD/`.

## README Requirements

Every asset must have a `README.md`. In this repo, `docs/assets/{asset-slug}.md`
is the local source used to generate catalog metadata and upload-ready bucket
README content.

Required fields:

- Title.
- Status.
- Owner.
- Named steward with a GitHub handle or email in `admission.steward`.
- Explicit `review_by` deadline for active assets without daily/monthly automated
  freshness checks; see [dataset stewardship](dataset-stewardship.md).
- Update cadence.
- Canonical file.
- Source.
- License / terms.
- Citation for the original source publication or authoritative dataset
  release.
- Short explanation of what the asset is.
- File table.
- Schema notes or field notes.
- Property/column table with names, types, and short explanations where these
  can be derived from the source data or source documentation.
- For vector and table assets, frontmatter `row_count` and `data_profile`
  summary metadata used by the browser catalog cards.
- Raster metadata table for canonical COG or Zarr assets, including CRS,
  resolution, dimensions, band semantics, dtype, nodata, units, scale/offset,
  and sampling where applicable.
- Update notes.

If property explanations are unknown, still list names/types and say definitions
need source confirmation.

### Dataset lifecycle

Asset `status` is consumer guidance, not a deletion pathway:

| Status | Meaning |
|---|---|
| `active` | Recommended for new use and maintained according to the documented cadence |
| `deprecated` | Readable and citable, but discouraged for new work |
| `superseded` | Readable and citable, with a required successor asset |
| `retired` | Historical only, without expected updates or endorsement for new analysis |

Non-active assets retain their catalog row, README, citation, and release paths.
They require `lifecycle_reason`, `lifecycle_date`, and `consumer_guidance`;
`superseded` additionally requires `successor_asset_slug`. Use this metadata to
steer consumers without breaking existing paths.

### Data Profile Frontmatter

For canonical vector and table assets, include compact profile metadata in the
asset-doc frontmatter after the canonical artifact is built:

```yaml
row_count: 12345
data_profile:
  field_count: 8
  identity_candidates:
  - field: source_id
    distinct_values: 12345
    duplicate_value_count: 0
    duplicate_row_count: 0
    status: unique
    notes: Unique
```

Use the canonical artifact, not a source file or PMTiles display artifact, for
these counts. `field_count` is required whenever `data_profile` is present and
is the number of published non-geometry columns.
For identifier candidates, prefer stable source IDs, registry IDs, or fields
documented as identifiers. Count distinct and duplicate values after excluding
null/blank candidate values. `duplicate_value_count` is the number of distinct
candidate values appearing more than once; `duplicate_row_count` is the total
number of rows carrying those repeated values. If no credible identifier field
exists, use:

```yaml
data_profile:
  field_count: 3
  identity_candidates: []
  notes: No documented feature_id candidate
```

Keep source identifiers in `data_profile.identity_candidates` only when they
come from the source and have been checked for uniqueness, non-emptiness, and
URL-safety. Use `search_fields` for high-value search/filter fields such as
names, labels, sites, regions, or source grouping labels; these fields do not
need to be unique.

For vector assets, add `feature_metadata` frontmatter:

```yaml
feature_metadata:
  storage: metadata_sidecar_v1
  feature_id_column: feature_id
  geometry_hash_column: geometry_hash
  properties_hash_column: properties_hash
  sidecar_file: latest/example-asset.metadata.ndjson.gz
  schema_file: latest/example-asset.schema.json
  manifest_file: latest/example-asset.manifest.json
  provenance_default: true
```

Current viewers use GCS sidecars. Release manifests/indexes retain the serialized
`inactive_firestore_serving` policy for persisted-format compatibility. Historical
`index-loads/` records remain valid archival evidence; no loader produces new ones.

### Metadata Translation Sidecars

Release-oriented metadata sidecar assets use the
`{asset-slug}.metadata-translations.csv.gz` source and generated
`{asset-slug}.metadata.{locale}.ndjson.gz` views described above. Datasets
without localized display metadata omit this metadata. Release-oriented PMTiles
do not carry `name` or `name_*` properties; they carry only `feature_id`, and
feature inspectors or apps resolve display labels through one materialized
locale-specific metadata sidecar, or through the viewer’s same-origin sidecar metadata API. Any dataset that publishes localized display metadata must
stage a translation CSV at
`latest/{asset-slug}.metadata-translations.csv.gz` and list it with the generated
locale-specific metadata sidecars in the release metadata files.

```yaml
files:
  - path: latest/example-asset.metadata-translations.csv.gz
    format: csv_gzip
    role: metadata_translation_source
  - path: latest/example-asset.metadata.es.ndjson.gz
    format: ndjson_gzip
    role: metadata_localized
```

The translation CSV uses the `source_value_hash,value,review_state,notes`
contract described under the metadata sidecar bundle above, not a separate
source-value/translated-value schema. `feature_id`, `field`, `locale`, and
`source_value_hash` form its row key. Locale codes are lower-case, ASCII,
field-safe BCP 47 tags with hyphens normalized to underscores, such as `es`,
`pt_br`, `es_419`, and `zh_hans`. Asset-doc aggregate review state describes
successful translation provenance and may be `mixed`; failed task state is not
successful provenance.

The canonical FGB must contain unique nonblank URL-safe `feature_id` values, and
PMTiles must carry the same `feature_id` value as a feature property. For
release-oriented assets that do not use a URL-safe source field ID as
`feature_id`, this column is the generated decimal sequence handle.

Translation-only updates publish the updated translation source and regenerated
localized metadata sidecars, then reload or refresh any serving metadata index
that uses those localized views. For versioned assets, a translation-only
release should copy byte-identical current FGB and PMTiles objects into the new
release directory when a new release is needed, publish the updated translation
source under release and `latest/`, publish regenerated localized metadata
sidecars under release and `latest/`, and rebuild the release index after
promotion. For first uploads of release-oriented vector assets, maintainers
must choose which locales and which metadata fields, if any, the agent should
autogenerate before publish artifacts are considered complete; requested rows
belong in `{asset-slug}.metadata-translations.csv.gz`, not in the canonical
metadata sidecar.

Use `feature_identity` to document the selected identity policy:

```yaml
feature_identity:
  column: feature_id
  strategy: source_field
  source_fields:
  - MRGID
```

Generated-ID assets instead record:

```yaml
feature_identity:
  column: feature_id
  strategy: generated_sequence_source_fields
  contract_id: example-generated-v1
  source_fields:
  - SITE_PID
  hash_algorithm: sha256
  canonicalization_version: release-feature-model-v1
  generated_id_type: monotonic_integer_string
  assignment_key:
  - SITE_PID
  previous_release: 2026-06-05
  sequence_state_version: 1
  next_generated_feature_id_before_release: 18400
  next_generated_feature_id_after_release: 18430
```

Generated IDs are monotonically increasing decimal strings within an asset's
identity contract. Refreshes reuse a prior `feature_id` when the same assignment
key is seen, never reuse retired IDs, collapse exact duplicate generated-ID rows,
and emit an ambiguity report
for partial hash matches that require maintainer review. The
`generated_sequence_source_fields` strategy accepts one or two source fields.
Use one field when a single source column is unique and non-null but not
URL-safe; use two only when the pair is the reviewed stable identity key. If no
source-field identity key is valid, use `generated_sequence_content_hash` with
`assignment_key: [geometry_hash, properties_hash]`. Use the standard decision
table from `scripts/publishing_concierge.py` or an equivalent profile before
publishing a new vector/table asset. It must show file row and column counts,
likely URL-safe source field candidates, the generated sequence fallback, and
likely search/filter fields.

Use `templates/dataset_README.template.md` for important assets and
`templates/dataset_README.minimal.template.md` for small/simple assets.

Generated allocation consumes a verified persisted sequence, not the maximum ID
in the immediately previous live records. New generated manifests record an
explicit `contract_id`, `sequence_state_version: 1`,
`next_generated_feature_id_before_release`, and
`next_generated_feature_id_after_release`; the latter never decreases, including
for empty generic metadata releases. Scheduled jobs still reject unexpected
empty source data. A returning key absent from the immediate baseline receives a
new ID; this sequence contract does not provide historical identity resurrection.
The next-ID value `10**64` represents exhaustion: existing IDs remain readable
and reusable, but no further ID can be allocated under the 64-character contract.

The contract identifier names the identity history. The sequence state version
names its serialization; changing that version does not authorize renumbering.
Readers must retain release or contract context when joining IDs across data,
metadata, translations, and caches.

Legacy manifests remain readable, but an old numeric next-ID is not verified
allocation state. Generated refreshes require an explicit matching contract.
Preserving an existing contract requires verified historical allocation evidence;
a current object listing or arbitrary seed is insufficient. The three pre-launch
generated assets use the [reviewed identity reset](../feature-id-reset-installation.md)
to start `generated-2026-v1` while retaining historical releases. Missing state
never authorizes a reset of an established asset.
Source-field IDs and the hash canonicalization algorithms are unchanged.
Publication also needs exclusive ownership of the captured baseline; a successful
GCS read or a generation preflight alone does not serialize concurrent writers.

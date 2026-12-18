---
title: SkyTruth Shared Datasets Consumer Guide
description: Routing guide for choosing the Python or TypeScript shared-datasets API, catalog access surface, and PMTiles access pattern.
last_updated: 2026-11-15
audience: SkyTruth application developers, data pipeline owners, map frontend maintainers, and consumer-integration agents
---

# SkyTruth Shared Datasets Consumer Guide

SkyTruth Shared Datasets is the common access layer for reusable datasets that
multiple SkyTruth projects need to discover, cite, fetch, or display. This guide
routes consumers to the correct API and access surface. The detailed SDK
contracts live in the focused SDK READMEs:

- [Python SDK](../api/python/README.md): backend catalog resolution,
  authenticated GCS downloads, CLI diagnostics, and lineage.
- [TypeScript SDK](../api/typescript/README.md): browser-safe PMTiles helpers,
  catalog JSON resolution, restricted PMTiles session handshakes, fetch
  credential selection, and server-only Cloud CDN signed-cookie helpers.

Maintainer-only publishing and infrastructure procedures live in
[GCP asset operations](./gcp-asset-operations.md),
[PMTiles browser access](./pmtiles-cdn.md), and
[catalog web preview](./catalog-web-preview.md).

## Choose The API

| Consumer need | Use | Why |
|---|---|---|
| Backend Python code needs a local data file | Python SDK `fetch_dataset(...)` | Downloads canonical bytes with ADC and returns `DatasetRef.cache_path` plus lineage. |
| Backend Python code needs a URI or browser URL but not bytes | Python SDK `resolve_dataset(...)` or `Catalog.resolve(...)` | Maps catalog metadata to URLs and access tiers; latest resolve is an unpinned alias, not byte lineage. |
| Backend service needs to list/search assets | Python SDK `Catalog.load_gcs()` or catalog CSV | Good for batch jobs, service config generation, and CI checks. |
| Browser displays public PMTiles | TypeScript SDK or direct tiered CDN URL | No cookie or GCS credential is required. |
| Browser may display private or internal PMTiles | TypeScript SDK plus app-owned backend session route | Restricted PMTiles require app authentication, authorization, signed cookies, and credentialed range requests. |
| Backend route issues restricted PMTiles cookies | TypeScript server entrypoint | Cookie signing uses Node crypto and should stay behind the app backend. |
| App needs layer/search config | Catalog JSON plus either SDK | Preserve `access_tier`, `pmtiles_url`, citation, license, and freshness metadata. |
| Browser needs public feature attributes | TypeScript `resolveSharedDatasetLayer` plus `fetchSharedDatasetMetadataRecords` | Resolve the layer and its release metadata sidecar together, then join clicked features by `feature_id`. |
| Browser needs area or site selection | TypeScript `loadGroupSearch(layer)` | Search names or IDs and look up map clicks within one public release. |
| Browser needs private or internal feature attributes | App-owned backend signed metadata URL route or metadata API proxy | The backend authenticates, authorizes, validates the catalog sidecar, and returns app-approved metadata access. |
| Backend has PMTiles feature IDs and needs full attributes | Release metadata sidecar, or Feature metadata API when serving is enabled | PMTiles intentionally carry only geometry plus `feature_id`; full metadata is release-scoped and keyed by feature ID. |

Do not build browser integrations on anonymous
`https://storage.googleapis.com/skytruth-shared-datasets-1/...` reads. Direct
public bucket access is transitional. Browser PMTiles should use
`tiles.skytruth.org`; backend data access should use ADC and managed service
accounts.

## Canonical Consumer Surfaces

Use catalog metadata as the source of truth. Do not infer dataset location,
format, access tier, citation, or freshness from hand-built paths.

```text
https://tiles.skytruth.org/_catalog/shared-datasets-catalog.csv
https://tiles.skytruth.org/_catalog/web/catalog.json
https://tiles.skytruth.org/_catalog/web/index.html
https://tiles.skytruth.org/_catalog/web/docs/assets/{asset-slug}.md
https://tiles.skytruth.org/_catalog/releases/{asset-slug}.json
gs://skytruth-shared-datasets-1/_catalog/shared-datasets-catalog.csv
catalog/shared-datasets-catalog.csv
docs/assets/{asset-slug}.md
```

Important fields to preserve in consumer config, logs, lineage tables, and UI
where relevant:

| Field | Use |
|---|---|
| `slug` | Stable asset identifier for SDK calls and PMTiles URLs. |
| `status` and `consumer_guidance` | Whether the asset should be shown by default and any migration guidance. |
| `access_tier` | Required for PMTiles URLs, authorization decisions, and restricted-cookie behavior. |
| `canonical_path` and `canonical_format` | Primary analytical data object and format. |
| `available_formats` | Whether requested formats such as `fgb`, `pmtiles`, or `csv` exist. |
| `pmtiles_url` | Browser-facing PMTiles URL in the catalog JSON. |
| `citation`, `license`, and `source_url` | Provenance for UI, reports, and downstream outputs. |
| `latest_release` or `last_updated` | Freshness metadata. |
| `feature_metadata` | Metadata sidecar, schema, manifest, and optional localized metadata sidecars for assets that publish feature-level metadata. Viewers provide bounded lookups from generation-pinned release sidecars. |
| `colorizer_metadata` | Declared source of browser color fields: release metadata schema, PMTiles vector-layer metadata, or none. |

Localized display-name consumers should resolve labels through a materialized
locale-specific metadata sidecar such as
`{asset-slug}.metadata.es.ndjson.gz`. The browser-facing catalog resolver
accepts one active locale and returns either that localized sidecar or the
canonical `{asset-slug}.metadata.ndjson.gz` fallback. Browser apps should not
fetch a separate translation overlay or merge translations over canonical
metadata client-side. Canonical FGB consumers should rely on `feature_id` for joins
and should not expect localized name columns in the FGB.
Public sidecars should be fetched from
`https://tiles.skytruth.org/artifacts/{bucket-object-path}`. Private sidecars
should be returned by a consumer backend as one short-lived signed artifact URL
only after slug, release, locale, tier, and user entitlement checks pass.

Release-oriented vector PMTiles carry geometry plus `feature_id` only. Use the
release metadata sidecar, or the viewer’s same-origin metadata API,
for full attributes, display labels, hashes, and provenance instead of
expecting source columns in PMTiles. After loading the sidecar, use
`geometry_hash` as the stable geometry-equivalence key for grouping or
de-duplicating footprints; do not use hashes as URL lookup handles.

## How a release decided its feature IDs

Within an identity contract, refreshes preserve IDs for matched features.
Each release publishes how it assigned IDs. Retain the release context
when joining data and metadata; the same numeric ID across different contracts
has no implied relationship. Read
`identity` in the release manifest, `{asset-slug}.manifest.json`, which sits
beside the data in `releases/{date}/` and `latest/`:

- `strategy` and `assignment_key` — whether IDs are copied from a source field
  or assigned as a monotonic sequence, and what key they are assigned from.
- `contract_id` — the generated identity history this release belongs to.
  Historical manifests may omit it; they remain readable in their original
  release context and must not be joined to a new contract by numeric ID alone.
- `previous_release` and `next_generated_feature_id_after_release` — the
  baseline this release continued from, and where the sequence stands after it.
  New generated releases also include `sequence_state_version: 1` and
  `next_generated_feature_id_before_release`. Deleting features does not lower
  the sequence. Historical manifests without this marker remain readable, but
  their next-ID values are not sufficient authority for allocating new IDs.
  A key returning after absence from the immediately prior release receives a
  new ID; automatic resurrection of its old identity is not provided.
- `decisions` — the identity questions this release raised and how each was
  settled: `ambiguities_detected`, how many the corroboration policy resolved
  automatically (`auto_resolved_key_corroborated`), how many were
  `escalated_for_review`, and how many `reviewed_decisions_applied`. When
  humans decided, `reviewed_decision_references` links the PRs holding each
  decision's written rationale and reviewer.

A release cannot publish with an escalated ambiguity that no reviewed decision
accounts for, so the counts always describe the data you are reading. If
`reviewed_decisions_applied` is non-zero, some `feature_id`s in that release
were assigned by a human judgement call rather than by the ordinary rule —
follow the linked references before treating those IDs as machine-derived.

Default production layer lists should use `status="active"`. If a UI
intentionally shows deprecated, superseded, or retired assets, display
`consumer_guidance`.

## Python Backend API

Use the [Python SDK](../api/python/README.md) for backend and batch workflows.

Install from GitHub because the package is not distributed on PyPI:

```bash
pip install "skytruth-shared-datasets[gcs] @ git+https://github.com/SkyTruth/shared-datasets-1.git@<tag-or-sha>#subdirectory=api/python"
```

Runtime requirements:

- Use Application Default Credentials with a runtime service account.
- Grant the runtime identity `roles/storage.objectViewer` on
  `gs://skytruth-shared-datasets-1`.
- Do not create service account JSON keys.
- Record the fetched `DatasetRef.gs_uri` and generation-bearing `resolved_id`
  together when a run requests `version="latest"` and needs artifact lineage.
  Latest `resolve_dataset`/`Catalog.resolve` results remain unpinned aliases.

Typical backend fetch:

```python
from skytruth_shared_datasets import fetch_dataset

ref = fetch_dataset("wdpa-marine", "fgb")
path = ref.cache_path
resolved_id = ref.resolved_id
canonical_uri = ref.gs_uri
```

Python fetches use one release-index snapshot and cache verified bytes by exact
object generation, including same-date corrections. Latest-only assets with no
index keep an unknown release date and expose the observed generation. See the
[Python SDK cache contract](../api/python/README.md#cache-behavior) for legacy,
integrity and offline/error behavior.

The Python SDK does not sign Cloud CDN cookies. Use the TypeScript server
helpers for restricted PMTiles cookie issuance.

## TypeScript Browser And Session API

Use the [TypeScript SDK](../api/typescript/README.md) for browser PMTiles and
backend PMTiles session routes.

The package is published on npm:

```bash
npm install @skytruth/shared-datasets
```

Use a local path only for development against unreleased local changes. Do not
commit local-path installs to production consumers:

```bash
npm install ../shared-datasets-1/api/typescript
```

Browser-safe entrypoint:

```ts
import {
  ensurePmtilesCdnSession,
  fetchSharedDatasetMetadataRecords,
  getPmtilesFetchCredentials,
  resolvePublicSharedDatasetMetadataSidecarUrl,
  resolveSharedDatasetLayer,
  resolveSharedDatasetPmtilesRef
} from "@skytruth/shared-datasets";
```

Server-only entrypoint for the consumer app's backend route:

```ts
import {
  decodePmtilesCdnSigningKey,
  getSignedSharedDatasetArtifactUrl,
  getExpiredPmtilesCookies,
  getPrivatePmtilesSessionCookies
} from "@skytruth/shared-datasets/server";
```

Do not import the server entrypoint from browser bundles.

For coherent tiles and feature attributes, `resolveSharedDatasetLayer` captures a
concrete release and object generations for both artifacts. `version` selects
both tiles and metadata; a missing date fails. Optional sidecar absence preserves
the selected date. Cache by path and generation, because a date can be replaced.
Public indexed URLs include `generation`; indexed restricted layers return a
nullable `ref.url` plus the exact `pmtiles` descriptor. Transition those callers
to an app-owned authorized URL route that reselects the catalog artifact, checks
the expected generation, and signs it with the existing server helper's
`generation` option. Verify the returned identity before mounting. The catalog
viewer implements this flow for its own IAP policy.

Catalog-only `resolveSharedDatasetPmtilesRef(s)` and the tiered session flow below
remain latest-alias helpers. A coherent resolver can return a map-only alias
when an index is definitively absent, but it returns no dated lineage or metadata
join. Invalid/unavailable indexes and explicit missing releases fail rather than
silently changing to latest. See the [TypeScript layer contract](../api/typescript/README.md#layer-and-metadata-resolution)
for nullable URL migration and exact signing examples.

## Choose areas by name or map click

Resolve the layer once. For a release with a `search` file, the SDK downloads
that file on demand. You can use the same groups for text results and map
clicks without downloading all the attributes. Your application chooses which
groups to select.

```ts
import {loadGroupSearch, resolveSharedDatasetLayer} from '@skytruth/shared-datasets'

const layer = await resolveSharedDatasetLayer('marine-regions-eez')
const search = await loadGroupSearch(layer)
if (search) {
  const france = search.query('France').find(
    choice => choice.kind === 'sovereign' && choice.code === 'FRA'
  )
  const groups = france?.groups ?? []
  const counts = new Map<string, number>()
  for (const group of groups) {
    const type = group.polygon_type ?? 'Unspecified'
    counts.set(type, (counts.get(type) ?? 0) + 1)
  }

  // The user chose just the French EEZ and Réunion.
  const selected = groups.filter(g => ['5677', '8338'].includes(g.group_id))
  const group_ids = [...new Set(selected.map(g => g.group_id))]
  if (group_ids.length) console.log({asset_slug: search.assetSlug, group_ids})
}
```

With the 2026-06-09 EEZ data, the sovereign choice covers 24 distinct groups,
including France in the second slot of area 48945. The counts are 18 `200NM`,
2 `Joint regime` and 4 `Overlapping claim`. To select a category, filter
`groups` by its exact `polygon_type`. The separate territory choice covers
3 groups and 6 area names contain “France”. Those sets overlap. The two
selections above give `{"asset_slug":"marine-regions-eez","group_ids":["5677","8338"]}`.
Skip a downstream request when the selection is empty.

For a map click, use `search.byFeatureId(String(featureId))`. In the
2026-12-01 WDPA Marine data, feature `2` belongs to site `2067`. Typing site
ID `2` finds a different place. For coral, show the matching member name,
group label and `feature_ids.length`. “Aldabra Atoll” selects all 7,203
members of Coral group 80 in the 2026-06-10 data. These metadata groups can
span disconnected locations and include points and polygons.

These examples describe projections of the indicated inputs. Older releases
can lack the file. In that case `loadGroupSearch` returns `null` and the map
still works. A query with no matches returns `[]`, an unknown click returns
`undefined`, and access or integrity failures throw. See the
[SDK search contract](../api/typescript/README.md#group-search) for saved selections.

## PMTiles Browser Access

Latest PMTiles use a tiered CDN URL:

```text
https://tiles.skytruth.org/pmtiles/public/{slug}.pmtiles
https://tiles.skytruth.org/pmtiles/private/{slug}.pmtiles
https://tiles.skytruth.org/pmtiles/internal/{slug}.pmtiles
```

Public PMTiles can be loaded directly. Private and internal PMTiles require a
browser cookie issued by the consuming application's backend after
authentication and authorization.

Minimum restricted PMTiles flow:

1. Resolve `pmtiles_url` and `access_tier` from catalog JSON.
2. Add a backend endpoint such as `/api/pmtiles/session`.
3. For `tier=private` or `tier=internal`, authenticate and authorize the user.
4. Load the PMTiles CDN signing key from the consumer backend's secret store.
5. Set `Cloud-CDN-Cookie` with `Domain=.skytruth.org`, the tier-specific path
   (`/pmtiles/private` or `/pmtiles/internal`), `Secure`, `HttpOnly`, and
   `SameSite=None`.
6. Return `Cache-Control: no-store`.
7. Before mounting a restricted layer, call the session endpoint with
   `credentials: "include"`.
8. Ensure every PMTiles header, directory, and tile range request also uses
   `credentials: "include"`.

Exact CORS origins and signer IAM grants are infrastructure concerns. Request a
shared-datasets infrastructure PR before relying on restricted PMTiles from a
new deployed frontend origin.

Private metadata should use a separate backend route, for example:

```text
GET /api/shared-datasets/metadata-url?slug=&version=&locale=
```

The route should return `Cache-Control: no-store`, validate the requested asset
against catalog and release-index data, apply app-owned authorization, and sign
only the exact metadata sidecar path selected by the release index. Do not sign
caller-provided bucket object paths.

## Feature Metadata API

The IAP-protected catalog and preview viewers serve bounded metadata lookups
from GCS sidecars on the same origin. The separate Firestore metadata service
is retired. SDK consumers continue to read release sidecars. A `409
index_not_ready` from a viewer indicates unavailable or invalid sidecar data.

Lookup endpoint:

```http
POST /v1/assets/{slug}/releases/{release}:lookup
```

Use `release=latest` for convenience; every response includes the concrete
`resolved_release`. Persist that resolved release in downstream lineage when a
result must be reproducible.

Request:

```json
{
  "ids": ["1", "2"],
  "fields": ["name", "source_id"]
}
```

`fields` omitted or `null` returns all properties. `fields: []` returns only
identifiers, hashes, and provenance. Provenance is included by default; pass
`"include_provenance": false` only when a caller explicitly wants a smaller
response.

Limits:

- 500 feature IDs per request.
- 500 projected fields per request.
- 10 MiB maximum JSON response.

If a response would exceed the size limit, the service returns
`413 response_too_large`; request fewer IDs or explicit fields. Missing feature
IDs are item-level `"found": false` items in a `200` response. Unknown assets or
releases return `404`; unloaded indexes return `409 index_not_ready`; invalid
fields return `400`.

## Migration Checklist

When moving an existing app to shared-datasets:

1. Search for direct shared bucket URLs, hardcoded PMTiles paths, catalog reads,
   `access_tier`, `Cloud-CDN-Cookie`, and existing PMTiles session routes.
2. Replace browser PMTiles URLs with catalog-derived `pmtiles_url` or the
   tiered `tiles.skytruth.org` URL shape.
3. Replace public metadata sidecar fetches with release-index-derived
   `/artifacts/{bucket-object-path}` URLs.
4. Add an authorized backend metadata URL route before exposing private
   metadata sidecars.
5. Use the TypeScript SDK for browser/restricted PMTiles work and the Python SDK
   for backend data downloads.
6. Preserve citation, license, access tier, and freshness metadata in consumer
   config where the UI or outputs show provenance.
7. Bump any layer/config cache key that may contain old direct GCS URLs.
8. Run the consumer repo's lint, type, test, and production build checks.
9. Record old path, new path, changed files, and validation results in the PR.

## Testing Checklist

Use the checks that match the integration surface.

Frontend PMTiles:

- Public PMTiles URLs use `https://tiles.skytruth.org/pmtiles/public/...`.
- Private PMTiles URLs use `https://tiles.skytruth.org/pmtiles/private/...`.
- Internal PMTiles URLs use `https://tiles.skytruth.org/pmtiles/internal/...`.
- Catalog-derived PMTiles URLs preserve catalog `access_tier`.
- Direct shared-dataset browser PMTiles URLs do not point at
  `storage.googleapis.com`.
- Restricted layers call the session endpoint before mounting.
- PMTiles range requests include `credentials: "include"` for restricted layers.
- Public metadata sidecars use `https://tiles.skytruth.org/artifacts/...`.
- Private metadata URL routes return `Cache-Control: no-store` and never sign
  caller-provided object paths.

Backend data:

- The Python dependency installs in the actual production build path.
- Runtime identity has bucket `roles/storage.objectViewer`.
- Code uses ADC or managed identity, not JSON keys.
- Jobs that fetch `latest` persist `ref.gs_uri` and the generation-bearing `ref.resolved_id`.
- Cache paths are writable in the runtime environment.

Restricted cookie signing:

- The signer runtime has access to the configured signing-key secret.
- The secret value is decoded before HMAC use.
- The signed prefix is exactly the requested restricted tier prefix:
  `https://tiles.skytruth.org/pmtiles/private/` or
  `https://tiles.skytruth.org/pmtiles/internal/`.
- The policy fields are ordered `URLPrefix`, `Expires`, `KeyName`,
  `Signature`.
- Secret material and cookie values are not logged.
- Deployed browser origins are exactly allowlisted for credentialed CORS.

## Security Rules

Do not:

- Expose GCS credentials to browser code.
- Store service account JSON keys in repositories, images, CI variables, or
  frontend config.
- Sign Cloud CDN cookies in frontend code.
- Log signing secrets, decoded key bytes, HMAC inputs, HMAC outputs, signed
  cookie values, or signed URLs.
- Treat `_scratch/` bucket objects as canonical dataset contracts.
- Mirror shared PMTiles into consuming projects.
- Assume `public` when catalog `access_tier` is missing or malformed.

Do:

- Use catalog metadata as the source of truth.
- Use runtime service accounts and ADC.
- Pin SDK dependencies for production.
- Record fetched `DatasetRef.gs_uri` and generation-bearing `resolved_id` for reproducible backend runs.
- Keep PMTiles browser access on `tiles.skytruth.org`.
- Scope restricted cookies to their tier path and the current SDK default TTL.

## Compare published releases

The authenticated catalog viewer compares generation-pinned canonical release
sidecars, schemas and manifests through `scripts/compare_releases.py` and the
same-origin `/api/comparisons` job routes. The catalog offers release selection,
complete change counts, a searchable table, source property inspection, a union
map (green additions/new positions, red removals/old positions, yellow stationary
metadata edits, faint unchanged objects) in the primary map and complete
report export. Comparable IDs retain their own statuses and field highlights,
even when multiple objects share exact geometry. Before/After selections rerun
automatically; Close comparison restores ordinary browsing. Summaries use compact
tables. Incompatible identity contracts allow an explicitly labeled geometry-only
comparison: yellow means contents differ here, without object pairing or
changed-field highlights. Localization
is excluded from source changes. Identity incompatibility withholds authoritative
feature classification; static catalogs retain visual inspection and a local CLI
route. See [comparison semantics, authorization, budgets and CLI](compare-releases.md).

## Use this dataset

Choose a Version, then copy the Python or TypeScript example in **Use this dataset**
immediately below it. Each example is 3–5 lines. Python fetches the selected
file into a verified local cache and opens it with the appropriate reader.
TypeScript creates a MapLibre map, fits the dataset, and shows matching feature
attributes on click. References include the selected object generations; no
catalog refresh or latest substitution occurs when the code runs.

Install the SDK once in your project:

```bash
uv pip install "skytruth-shared-datasets[gcs] @ https://github.com/SkyTruth/shared-datasets-1/archive/refs/tags/python-sdk-v0.3.1.zip#subdirectory=api/python"
# Add the reader used by your example, e.g. geopandas for FGB or rasterio for COG.
npm install @skytruth/shared-datasets maplibre-gl@5.9.0 pmtiles@4.3.0
```

Python uses Application Default Credentials from your runtime identity. For local
work, run `gcloud auth application-default login`. For TypeScript, import
`maplibre-gl/dist/maplibre-gl.css` once in your app and give the `map` container
an explicit height. Restricted examples use your application's authenticated
`POST /api/snapshot-artifact` endpoint, implemented with
[`authorizeSnapshotArtifact`](../api/typescript/README.md#exact-portable-snapshots).
The server checks current entitlement and indexed artifact identity before signing.

Full citation, license, lifecycle guidance, and source caveats remain in the dataset's Source
section and documentation. Follow any additional attribution required by those terms.

Advanced snapshot APIs remain available for programmatic workflows; the catalog
uses inline integration examples and does not import workspace files.

Pinned references do not archive remote bytes or guarantee retention. Preserve
local files if your analysis requires independent retention. See the
[Python API](../api/python/README.md#fetch-an-exact-artifact),
[MapLibre helper](../api/typescript/README.md#show-a-dataset-on-a-map), and
[portable contract](standards/workspace-snapshot-v1.md).

## Passive usage visibility

The shared tracker observes native bucket requests and transferred bytes.
Consumers keep their existing dataset access, SDK versions and application caches;
they do not send telemetry, expose reporting endpoints or obtain tracking write
permissions. No downstream tracking integration is required.

Referrer attribution, when available, is inferred. Cached/offline use and CDN
cache hits are outside this source’s coverage. Missing observations never mean
zero use. See [the collector](../ingestion/dataset_usage/README.md) for retention,
source health and the private dashboard.

import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { gzipSync } from 'node:zlib';

import {
  DEFAULT_ACCESS_TIER_CACHE_TTL_MS,
  DEFAULT_SHARED_DATASETS_ARTIFACTS_URL_BASE,
  DEFAULT_PMTILES_PRIVATE_PATH_PREFIX,
  DEFAULT_PMTILES_URL_BASE,
  DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL,
  SharedDatasetCatalogResolutionError,
  clearPmtilesCdnSession,
  createCatalogSharedDatasetAccessTierLookup,
  createSharedDatasetAccessTierLookup,
  fetchSharedDatasetCatalogJson,
  filterPrivateSharedDatasetRows,
  fetchSharedDatasetMetadataRecords,
  getAccessTiersFromSharedDatasetPmtilesRefs,
  getPmtilesFetchCredentials,
  getPmtilesTier,
  getSharedDatasetAccessTier,
  isPrivatePmtilesUrl,
  loadGroupSearch,
  normalizeSharedDatasetMetadataLocale,
  normalizeSharedDatasetAssetSlug,
  parseSharedDatasetMetadataRecords,
  parseSharedDatasetsCatalogJson,
  resolveAllSharedDatasetPmtilesRefs,
  resolvePublicSharedDatasetMetadataSidecarUrl,
  resolveSharedDatasetLayer,
  resolveSharedDatasetPmtilesRef,
  resolveSharedDatasetPmtilesRefs,
  resolveSharedDatasetPmtilesRefsFromCatalogJson,
  resolveSharedDatasetMetadataSidecar,
  sharedDatasetArtifactUrlFromGsUri,
  ensurePmtilesCdnSession
} from '@skytruth/shared-datasets';
import {
  DEFAULT_SHARED_DATASETS_ARTIFACT_SIGNED_URL_CONFIG,
  DEFAULT_SHARED_DATASETS_PRIVATE_ARTIFACTS_URL_BASE,
  DEFAULT_PMTILES_CDN_SESSION_CONFIG,
  decodePmtilesCdnSigningKey,
  getSignedSharedDatasetArtifactUrl,
  getExpiredPmtilesCookies,
  getPrivatePmtilesSessionCookies
} from '@skytruth/shared-datasets/server';
import * as mainEntrypoint from '@skytruth/shared-datasets';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const packageRoot = path.resolve(__dirname, '..');

const toUrlSafeBase64 = value =>
  Buffer.from(value).toString('base64').replace(/\+/g, '-').replace(/\//g, '_');

const catalogFixture = {
  assets: [
    {
      access_tier: ' public ',
      citation: ' Example citation ',
      consumer_guidance: ' Keep this layer visible by default. ',
      description: ' Example description ',
      docs_url: ' docs/assets/example-public-layer.md ',
      available_formats: [' fgb ', ' PMTiles '],
      has_csv: false,
      has_geojson: false,
      has_pmtiles: true,
      last_updated: ' 2026-01-15 ',
      latest_release: { date: '2026-01-15' },
      localized_names: {
        storage: 'localization_csv_v1',
        join_key: 'feature_id',
        localization_file: 'latest/example-public-layer-localizations.csv',
        property_template: 'name_{locale_code}',
        locale_code_format: 'bcp47_field_safe',
        fallback_field: 'name',
        available_locales: ['en', 'es'],
        translations: [
          {
            locale_code: 'en',
            field: 'name_en',
            review_state_field: 'name_en_review_state',
            label: 'English',
            review_state: 'source_provided'
          },
          {
            locale_code: 'es',
            field: 'name_es',
            review_state_field: 'name_es_review_state',
            label: 'Spanish',
            review_state: 'mixed'
          }
        ]
      },
      license: ' Example license ',
      pmtiles_url: ' https://tiles.skytruth.org/pmtiles/public/example-public-layer.pmtiles ',
      release_index_url: ' ../releases/example-public-layer.json ',
      slug: ' Example-Public-Layer ',
      source: ' Example source ',
      source_url: ' https://example.test/source ',
      status: ' active ',
      title: ' Example public layer '
    },
    {
      access_tier: 'private',
      available_formats: ['fgb', 'pmtiles'],
      has_csv: false,
      has_geojson: false,
      has_pmtiles: true,
      pmtiles_url:
        'https://tiles.skytruth.org/pmtiles/private/example-private-layer.pmtiles',
      slug: 'example-private-layer',
      title: ''
    },
    {
      access_tier: 'public',
      available_formats: ['csv'],
      has_csv: true,
      has_geojson: false,
      has_pmtiles: false,
      pmtiles_url: null,
      slug: 'example-table'
    },
    {
      access_tier: 'internal',
      available_formats: ['pmtiles'],
      has_csv: false,
      has_geojson: false,
      has_pmtiles: true,
      pmtiles_url:
        'https://tiles.skytruth.org/pmtiles/internal/example-internal-layer.pmtiles',
      slug: 'example-internal-layer'
    },
    {
      access_tier: 'secret',
      available_formats: ['pmtiles'],
      has_csv: false,
      has_geojson: false,
      has_pmtiles: true,
      pmtiles_url:
        'https://tiles.skytruth.org/pmtiles/private/invalid-tier-layer.pmtiles',
      slug: 'invalid-tier-layer'
    }
  ]
};

const releaseIndexFixture = {
  schema_version: 1,
  asset_slug: 'example-public-layer',
  latest_release: {
    date: '2026-01-15',
    files: [
      {
        format: 'metadata',
        path: 'gs://example-bucket/example-public-layer/latest/example-public-layer.metadata.ndjson.gz'
      }
    ]
  },
  releases: [
    {
      date: '2026-01-01',
      files: [
        {
          format: 'metadata',
          path: 'gs://example-bucket/example-public-layer/releases/2026-01-01/example-public-layer.metadata.ndjson.gz'
        }
      ]
    },
    {
      date: '2026-01-15',
      files: [
        {
          format: 'metadata',
          path: 'gs://example-bucket/example-public-layer/releases/2026-01-15/example-public-layer.metadata.ndjson.gz'
        },
        {
          format: 'metadata',
          locale: 'es',
          path: 'gs://example-bucket/example-public-layer/releases/2026-01-15/example-public-layer.metadata.es.ndjson.gz'
        },
        {
          format: 'feature_index',
          path: 'gs://example-bucket/example-public-layer/releases/2026-01-15/example-public-layer.legacy.metadata.ndjson.gz'
        }
      ]
    }
  ]
};

// Exact release fixtures include every tile/sidecar identity, not just dates.
for (const release of releaseIndexFixture.releases) {
  release.files.forEach(file => { file.generation = 102; });
  release.files.push({format: 'pmtiles', path: `gs://example-bucket/example-public-layer/releases/${release.date}/example-public-layer.pmtiles`, generation: 101});
}

test('keeps SkyTruth PMTiles CDN and catalog defaults', () => {
  assert.equal(
    DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL,
    'https://tiles.skytruth.org/_catalog/web/catalog.json'
  );
  assert.equal(DEFAULT_PMTILES_URL_BASE, 'https://tiles.skytruth.org');
  assert.equal(DEFAULT_PMTILES_PRIVATE_PATH_PREFIX, '/pmtiles/private/');
  assert.equal(DEFAULT_ACCESS_TIER_CACHE_TTL_MS, 5 * 60 * 1000);
  assert.deepEqual(DEFAULT_PMTILES_CDN_SESSION_CONFIG, {
    cookieDomain: '.skytruth.org',
    cookieName: 'Cloud-CDN-Cookie',
    now: DEFAULT_PMTILES_CDN_SESSION_CONFIG.now,
    privatePath: '/pmtiles/private',
    privateUrlPrefix: 'https://tiles.skytruth.org/pmtiles/private/',
    signingKeyName: 'shared-datasets-pmtiles-v1',
    tierPaths: {
      private: {
        path: '/pmtiles/private',
        urlPrefix: 'https://tiles.skytruth.org/pmtiles/private/'
      },
      internal: {
        path: '/pmtiles/internal',
        urlPrefix: 'https://tiles.skytruth.org/pmtiles/internal/'
      }
    },
    ttlSeconds: 30 * 24 * 60 * 60
  });
  assert.deepEqual(getExpiredPmtilesCookies(), [
    'Cloud-CDN-Cookie=; Domain=.skytruth.org; Path=/pmtiles/private; Secure; HttpOnly; SameSite=None; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT',
    'Cloud-CDN-Cookie=; Domain=.skytruth.org; Path=/pmtiles/internal; Secure; HttpOnly; SameSite=None; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT'
  ]);

  const privateCookie = getPrivatePmtilesSessionCookies(Buffer.alloc(16, 1), {
    now: () => 1_700_000_000_000
  })[0];
  assert.match(privateCookie, /^Cloud-CDN-Cookie=/);
  assert.match(privateCookie, /Path=\/pmtiles\/private/);
  assert.match(privateCookie, /Max-Age=2592000/);
  assert.match(privateCookie, /KeyName=shared-datasets-pmtiles-v1/);
});

test('creates signed private PMTiles CDN cookies and clears private cookies', () => {
  const signingKey = Buffer.alloc(16, 7);
  const config = {
    cookieName: 'Test-CDN-Cookie',
    cookieDomain: '.example.org',
    privatePath: '/pmtiles/private',
    ttlSeconds: 60,
    privateUrlPrefix: 'https://tiles.example.org/pmtiles/private/',
    signingKeyName: 'test-key',
    now: () => 1_700_000_000_000
  };

  assert.deepEqual(getExpiredPmtilesCookies(config), [
    'Test-CDN-Cookie=; Domain=.example.org; Path=/pmtiles/private; Secure; HttpOnly; SameSite=None; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT',
    'Test-CDN-Cookie=; Domain=.example.org; Path=/pmtiles/internal; Secure; HttpOnly; SameSite=None; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT'
  ]);

  const cookies = getPrivatePmtilesSessionCookies(signingKey, config);
  assert.equal(cookies.length, 1);

  const privateCookie = cookies[0];
  const cookieValue = privateCookie.match(/^Test-CDN-Cookie=([^;]+);/)?.[1];
  assert.ok(cookieValue);

  const encodedPrefix = toUrlSafeBase64(config.privateUrlPrefix);
  const expectedPolicy = `URLPrefix=${encodedPrefix}:Expires=1700000060:KeyName=test-key`;
  const expectedSignature = toUrlSafeBase64(
    crypto.createHmac('sha1', signingKey).update(expectedPolicy).digest()
  );
  assert.equal(
    cookieValue,
    `${expectedPolicy}:Signature=${expectedSignature}`
  );
  assert.match(privateCookie, /Path=\/pmtiles\/private/);
  assert.match(privateCookie, /Max-Age=60/);
  assert.match(
    privateCookie,
    new RegExp(`Expires=${new Date(1_700_000_060_000).toUTCString()}`)
  );
});

test('decodes and validates PMTiles CDN signing keys', () => {
  const expectedKey = Buffer.alloc(16, 3);
  const encodedKey = toUrlSafeBase64(expectedKey);

  assert.equal(Buffer.compare(decodePmtilesCdnSigningKey(encodedKey), expectedKey), 0);
  assert.throws(() => decodePmtilesCdnSigningKey(''), /secret version is empty/);
  assert.throws(
    () => decodePmtilesCdnSigningKey(toUrlSafeBase64(Buffer.alloc(15, 3))),
    /16 bytes/
  );
  assert.equal(
    Buffer.compare(
      decodePmtilesCdnSigningKey(toUrlSafeBase64(Buffer.alloc(8, 5)), {
        expectedBytes: 8
      }),
      Buffer.alloc(8, 5)
    ),
    0
  );
});

test('resolves metadata sidecars and public artifact URLs from release indexes', () => {
  assert.equal(
    DEFAULT_SHARED_DATASETS_ARTIFACTS_URL_BASE,
    'https://tiles.skytruth.org/artifacts'
  );
  assert.equal(normalizeSharedDatasetMetadataLocale('pt-BR'), 'pt_br');
  assert.throws(
    () => normalizeSharedDatasetMetadataLocale('../es'),
    SharedDatasetCatalogResolutionError
  );

  const latest = resolveSharedDatasetMetadataSidecar({
    releaseIndex: releaseIndexFixture,
    version: 'latest'
  });
  assert.equal(latest.resolvedVersion, '2026-01-15');
  assert.equal(
    latest.gsUri,
    'gs://example-bucket/example-public-layer/releases/2026-01-15/example-public-layer.metadata.ndjson.gz'
  );
  assert.equal(latest.metadataLocaleFallback, false);

  const historical = resolveSharedDatasetMetadataSidecar({
    releaseIndex: releaseIndexFixture,
    version: '2026-01-01'
  });
  assert.equal(historical.resolvedVersion, '2026-01-01');

  const localized = resolveSharedDatasetMetadataSidecar({
    releaseIndex: releaseIndexFixture,
    locale: 'es'
  });
  assert.equal(localized.resolvedLocale, 'es');
  assert.equal(localized.metadataLocaleFallback, false);
  assert.match(localized.filename, /\.metadata\.es\.ndjson\.gz$/);

  const fallback = resolveSharedDatasetMetadataSidecar({
    releaseIndex: releaseIndexFixture,
    locale: 'fr'
  });
  assert.equal(fallback.requestedLocale, 'fr');
  assert.equal(fallback.resolvedLocale, null);
  assert.equal(fallback.metadataLocaleFallback, true);

  assert.equal(
    resolveSharedDatasetMetadataSidecar({
      releaseIndex: {
        schema_version: 1,
        latest_release: { date: '2026-01-15', files: [] },
        releases: [{ date: '2026-01-15', files: [] }]
      }
    }),
    null
  );
  assert.throws(
    () =>
      resolveSharedDatasetMetadataSidecar({
        releaseIndex: releaseIndexFixture,
        version: 'yesterday'
      }),
    /latest or YYYY-MM-DD/
  );

  assert.equal(
    sharedDatasetArtifactUrlFromGsUri(
      'gs://example-bucket/a folder/file.metadata.ndjson.gz',
      { bucketName: 'example-bucket' }
    ),
    'https://tiles.skytruth.org/artifacts/a%20folder/file.metadata.ndjson.gz'
  );
  assert.throws(
    () =>
      sharedDatasetArtifactUrlFromGsUri(
        'gs://other-bucket/a/file.metadata.ndjson.gz',
        { bucketName: 'example-bucket' }
      ),
    /gs:\/\/example-bucket\//
  );

  const publicUrl = resolvePublicSharedDatasetMetadataSidecarUrl({
    releaseIndex: releaseIndexFixture,
    accessTier: 'public',
    locale: 'es',
    bucketName: 'example-bucket',
    artifactBaseUrl: 'https://tiles.example.test/artifacts'
  });
  assert.equal(
    publicUrl.url,
    'https://tiles.example.test/artifacts/example-public-layer/releases/2026-01-15/example-public-layer.metadata.es.ndjson.gz?generation=102'
  );
  assert.throws(
    () =>
      resolvePublicSharedDatasetMetadataSidecarUrl({
        releaseIndex: releaseIndexFixture,
        accessTier: 'private',
        bucketName: 'example-bucket'
      }),
    /public assets/
  );
});

test('resolves layers with release-pinned metadata sidecars', async () => {
  const releaseIndexUrl =
    'https://tiles.skytruth.org/_catalog/releases/example-public-layer.json';
  const fetchJson = async url => {
    if (url === DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL) return catalogFixture;
    if (url === releaseIndexUrl) return releaseIndexFixture;
    throw new Error(`Unexpected URL ${url}`);
  };

  const layer = await resolveSharedDatasetLayer('Example-Public-Layer', {
    fetchJson,
    locale: 'es',
    bucketName: 'example-bucket'
  });
  assert.equal(
    layer.ref.url,
    'https://tiles.skytruth.org/artifacts/example-public-layer/releases/2026-01-15/example-public-layer.pmtiles?generation=101'
  );
  assert.equal(layer.releaseIndexUrl, releaseIndexUrl);
  assert.equal(layer.resolvedRelease, '2026-01-15');
  assert.equal(layer.sidecar.resolvedLocale, 'es');
  assert.equal(layer.sidecar.metadataLocaleFallback, false);
  assert.equal(
    layer.sidecar.url,
    'https://tiles.skytruth.org/artifacts/example-public-layer/releases/2026-01-15/example-public-layer.metadata.es.ndjson.gz?generation=102'
  );

  const pinned = await resolveSharedDatasetLayer('example-public-layer', {
    fetchJson,
    version: '2026-01-01',
    bucketName: 'example-bucket'
  });
  assert.equal(pinned.resolvedRelease, '2026-01-01');
  assert.match(pinned.sidecar.url, /releases\/2026-01-01\//);

  const withoutIndex = await resolveSharedDatasetLayer('example-private-layer', {
    fetchJson
  });
  assert.equal(withoutIndex.releaseIndexUrl, null);
  assert.equal(withoutIndex.releaseIndex, null);
  assert.equal(withoutIndex.sidecar, null);

  const privateCatalog = {
    assets: [
      {
        access_tier: 'private',
        available_formats: ['fgb', 'pmtiles'],
        has_csv: false,
        has_geojson: false,
        has_pmtiles: true,
        pmtiles_url:
          'https://tiles.skytruth.org/pmtiles/private/example-private-layer.pmtiles',
        release_index_url: '../releases/example-private-layer.json',
        slug: 'example-private-layer'
      }
    ]
  };
  const privateLayer = await resolveSharedDatasetLayer('example-private-layer', {
    fetchJson: async url =>
      url === DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL
        ? privateCatalog
        : JSON.parse(JSON.stringify(releaseIndexFixture).replaceAll('example-public-layer', 'example-private-layer')),
    bucketName: 'example-bucket'
  });
  assert.equal(privateLayer.sidecar.url, null);
  assert.match(privateLayer.sidecar.gsUri, /^gs:\/\/example-bucket\//);

  await assert.rejects(
    resolveSharedDatasetLayer('example-public-layer', {
      fetchJson: async url =>
        url === DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL
          ? catalogFixture
          : { ...releaseIndexFixture, asset_slug: 'other-layer' },
      bucketName: 'example-bucket'
    }),
    /does not match example-public-layer/
  );

  await assert.rejects(
    resolveSharedDatasetLayer('example-public-layer', {
      fetchJson: async url => {
        if (url === DEFAULT_SHARED_DATASETS_CATALOG_JSON_URL) return catalogFixture;
        throw new Error('index unavailable');
      }
    }),
    /Unable to load shared dataset release index/
  );
});

test('fetches and parses gzip NDJSON metadata sidecars into feature_id maps', async () => {
  const ndjson = [
    JSON.stringify({
      schema_version: 2,
      asset_slug: 'example-public-layer',
      release: '2026-01-15',
      feature_id: '1',
      geometry_hash: `sha256:${'a'.repeat(64)}`,
      properties_hash: `sha256:${'b'.repeat(64)}`,
      properties: { name: 'Example feature' },
      provenance: { source: 'Example source' }
    }),
    '',
    JSON.stringify({ feature_id: '2', properties: { name: 'Second feature' } })
  ].join('\n');

  const toArrayBuffer = buffer =>
    buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);

  const gzipped = await fetchSharedDatasetMetadataRecords(
    'https://tiles.example.test/artifacts/example.metadata.ndjson.gz',
    { fetchBytes: async () => toArrayBuffer(gzipSync(Buffer.from(ndjson))) }
  );
  assert.equal(gzipped.size, 2);
  assert.equal(gzipped.get('1').properties.name, 'Example feature');
  assert.equal(gzipped.get('2').properties.name, 'Second feature');

  const plain = await fetchSharedDatasetMetadataRecords(
    'https://tiles.example.test/artifacts/example.metadata.ndjson.gz',
    { fetchBytes: async () => toArrayBuffer(Buffer.from(ndjson)) }
  );
  assert.equal(plain.size, 2);

  await assert.rejects(
    fetchSharedDatasetMetadataRecords('https://tiles.example.test/missing', {
      fetchBytes: async () => {
        throw new Error('HTTP 404');
      }
    }),
    /Unable to load shared dataset metadata sidecar/
  );

  assert.throws(
    () => parseSharedDatasetMetadataRecords('{"feature_id": "1"}\n{"feature_id": "1"}'),
    /duplicate feature_id 1/
  );
  assert.throws(
    () => parseSharedDatasetMetadataRecords('{"properties": {}}'),
    /missing feature_id/
  );
  assert.throws(
    () => parseSharedDatasetMetadataRecords('not json'),
    /Unable to parse metadata sidecar line 1/
  );
  assert.throws(
    () => parseSharedDatasetMetadataRecords('[1, 2]'),
    /must be a JSON object/
  );
});

test('creates signed shared dataset artifact URLs on the server entrypoint', () => {
  assert.equal(
    DEFAULT_SHARED_DATASETS_PRIVATE_ARTIFACTS_URL_BASE,
    'https://tiles.skytruth.org/private'
  );
  assert.equal(
    DEFAULT_SHARED_DATASETS_ARTIFACT_SIGNED_URL_CONFIG.artifactBaseUrl,
    DEFAULT_SHARED_DATASETS_PRIVATE_ARTIFACTS_URL_BASE
  );
  assert.equal(DEFAULT_SHARED_DATASETS_ARTIFACT_SIGNED_URL_CONFIG.ttlSeconds, 15 * 60);
  const signingKey = Buffer.alloc(16, 9);
  const config = {
    bucketName: 'example-bucket',
    artifactBaseUrl: 'https://tiles.example.test/artifacts',
    keyName: 'test key',
    ttlSeconds: 60,
    now: () => 1_700_000_000_000
  };
  const signedUrl = getSignedSharedDatasetArtifactUrl(
    'gs://example-bucket/example layer/file.metadata.ndjson.gz',
    signingKey,
    config
  );
  const unsignedUrl =
    'https://tiles.example.test/artifacts/example%20layer/file.metadata.ndjson.gz?Expires=1700000060&KeyName=test%20key';
  const expectedSignature = encodeURIComponent(
    toUrlSafeBase64(
      crypto.createHmac('sha1', signingKey).update(unsignedUrl).digest()
    )
  );
  assert.equal(signedUrl, `${unsignedUrl}&Signature=${expectedSignature}`);
  assert.throws(
    () =>
      getSignedSharedDatasetArtifactUrl(
        'gs://other-bucket/file.metadata.ndjson.gz',
        signingKey,
        config
      ),
    /gs:\/\/example-bucket\//
  );
});

test('detects private PMTiles URLs and fetch credential mode', () => {
  assert.equal(isPrivatePmtilesUrl('/pmtiles/private/a.pmtiles'), true);
  assert.equal(
    isPrivatePmtilesUrl(
      'https://tiles.skytruth.org/pmtiles/private/a.pmtiles'
    ),
    true
  );
  assert.equal(
    isPrivatePmtilesUrl('https://example.org/pmtiles/private/a.pmtiles'),
    false
  );
  assert.equal(isPrivatePmtilesUrl('/pmtiles/public/a.pmtiles'), false);
  assert.equal(isPrivatePmtilesUrl('https://tiles.skytruth.org/other'), false);
  assert.equal(isPrivatePmtilesUrl('http://['), false);
  assert.equal(getPmtilesFetchCredentials('/pmtiles/private/a.pmtiles'), 'include');
  assert.equal(getPmtilesFetchCredentials('/pmtiles/public/a.pmtiles'), 'same-origin');
  assert.equal(
    getPmtilesFetchCredentials('https://example.org/secure/a.pmtiles', {
      baseUrl: 'https://example.org',
      privatePathPrefix: '/secure/'
    }),
    'include'
  );
});

test('parses PMTiles access tiers', () => {
  assert.equal(getPmtilesTier('public'), 'public');
  assert.equal(getPmtilesTier(['private', 'public']), 'private');
  assert.equal(getPmtilesTier('internal'), 'internal');
  assert.equal(getPmtilesTier('PRIVATE'), null);
  assert.equal(getPmtilesTier('grants'), null);
  assert.equal(getPmtilesTier(undefined), null);
  assert.equal(getSharedDatasetAccessTier(' Public '), 'public');
  assert.equal(getSharedDatasetAccessTier(' Internal '), 'internal');
  assert.equal(getSharedDatasetAccessTier('secret'), null);
});

test('performs browser PMTiles CDN session handshakes', async () => {
  const calls = [];
  const okFetch = async (input, init) => {
    calls.push({ input: String(input), init });
    return new Response(null, { status: 204 });
  };

  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'public',
      endpoint: '/api/pmtiles/session',
      fetchImpl: okFetch
    }),
    { ok: true }
  );
  assert.equal(calls.length, 0);

  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session',
      fetchImpl: okFetch
    }),
    { ok: true, status: 204 }
  );
  assert.deepEqual(calls[0], {
    input: '/api/pmtiles/session?tier=private',
    init: {
      credentials: 'include',
      method: 'GET'
    }
  });

  calls.length = 0;
  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session?source=layer',
      fetchImpl: okFetch
    }),
    { ok: true, status: 204 }
  );
  assert.equal(calls[0].input, '/api/pmtiles/session?source=layer&tier=private');

  calls.length = 0;
  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session?tier=public&source=layer',
      fetchImpl: okFetch
    }),
    { ok: true, status: 204 }
  );
  assert.equal(calls[0].input, '/api/pmtiles/session?tier=private&source=layer');

  calls.length = 0;
  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session?source=layer#frag',
      fetchImpl: okFetch
    }),
    { ok: true, status: 204 }
  );
  assert.equal(calls[0].input, '/api/pmtiles/session?source=layer&tier=private#frag');

  assert.deepEqual(
    await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session',
      fetchImpl: async () => new Response(null, { status: 401 })
    }),
    { ok: false, status: 401 }
  );

  const invalidTier = await ensurePmtilesCdnSession({
    accessTier: null,
    endpoint: '/api/pmtiles/session',
    fetchImpl: okFetch
  });
  assert.equal(invalidTier.ok, false);
  assert.match(invalidTier.error.message, /Invalid PMTiles access tier/);

  const networkFailure = await ensurePmtilesCdnSession({
    accessTier: 'private',
    endpoint: '/api/pmtiles/session',
    fetchImpl: async () => {
      throw new Error('network failed');
    }
  });
  assert.equal(networkFailure.ok, false);
  assert.match(networkFailure.error.message, /network failed/);

  const originalFetch = globalThis.fetch;
  Object.defineProperty(globalThis, 'fetch', {
    configurable: true,
    value: undefined,
    writable: true
  });
  try {
    const missingFetch = await ensurePmtilesCdnSession({
      accessTier: 'private',
      endpoint: '/api/pmtiles/session'
    });
    assert.equal(missingFetch.ok, false);
    assert.match(missingFetch.error.message, /No fetch implementation/);
  } finally {
    Object.defineProperty(globalThis, 'fetch', {
      configurable: true,
      value: originalFetch,
      writable: true
    });
  }

  calls.length = 0;
  assert.deepEqual(
    await clearPmtilesCdnSession({
      endpoint: '/api/pmtiles/session',
      fetchImpl: okFetch
    }),
    { ok: true, status: 204 }
  );
  assert.deepEqual(calls[0], {
    input: '/api/pmtiles/session',
    init: {
      credentials: 'include',
      method: 'DELETE'
    }
  });
  const clearFailure = await clearPmtilesCdnSession({
    endpoint: '/api/pmtiles/session',
    fetchImpl: async () => {
      throw new Error('network failed');
    }
  });
  assert.equal(clearFailure.ok, false);
  assert.match(clearFailure.error.message, /network failed/);
});

test('resolves PMTiles refs from shared-datasets catalog JSON', async () => {
  assert.deepEqual(parseSharedDatasetsCatalogJson(catalogFixture), catalogFixture);
  assert.throws(
    () => parseSharedDatasetsCatalogJson({ rows: [] }),
    SharedDatasetCatalogResolutionError
  );
  assert.throws(
    () =>
      parseSharedDatasetsCatalogJson({
        assets: [
          {
            access_tier: 'public',
            asset_slug: 'legacy-layer',
            available_formats: ['fgb', 'pmtiles'],
            has_csv: false,
            has_geojson: false,
            has_pmtiles: true,
            pmtiles_url: 'https://tiles.skytruth.org/pmtiles/public/legacy-layer.pmtiles'
          }
        ]
      }),
    /slug/
  );
  assert.throws(
    () =>
      parseSharedDatasetsCatalogJson({
        assets: [
          {
            access_tier: 'public',
            available_formats: 'fgb;pmtiles',
            has_csv: false,
            has_geojson: false,
            has_pmtiles: true,
            pmtiles_url: 'https://tiles.skytruth.org/pmtiles/public/legacy-layer.pmtiles',
            slug: 'legacy-layer'
          }
        ]
      }),
    /available_formats/
  );
  assert.throws(
    () =>
      parseSharedDatasetsCatalogJson({
        assets: [
          {
            access_tier: 'public',
            available_formats: ['fgb', 'pmtiles'],
            has_csv: false,
            has_geojson: false,
            has_pmtiles: 'true',
            pmtiles_url: 'https://tiles.skytruth.org/pmtiles/public/legacy-layer.pmtiles',
            slug: 'legacy-layer'
          }
        ]
      }),
    /has_pmtiles/
  );
  assert.equal(
    normalizeSharedDatasetAssetSlug(' Example-Public-Layer '),
    'example-public-layer'
  );

  const refs = resolveSharedDatasetPmtilesRefsFromCatalogJson(catalogFixture);
  assert.deepEqual(Object.keys(refs).sort(), [
    'example-internal-layer',
    'example-private-layer',
    'example-public-layer'
  ]);
  assert.equal(refs['example-internal-layer'].accessTier, 'internal');
  assert.deepEqual(refs['example-public-layer'], {
    accessTier: 'public',
    citation: 'Example citation',
    consumerGuidance: 'Keep this layer visible by default.',
    description: 'Example description',
    docsUrl: 'docs/assets/example-public-layer.md',
    lastUpdated: '2026-01-15',
    latestRelease: { date: '2026-01-15' },
    license: 'Example license',
    localizedNames: {
      storage: 'localization_csv_v1',
      join_key: 'feature_id',
      localization_file: 'latest/example-public-layer-localizations.csv',
      property_template: 'name_{locale_code}',
      locale_code_format: 'bcp47_field_safe',
      fallback_field: 'name',
      available_locales: ['en', 'es'],
      translations: [
        {
          locale_code: 'en',
          field: 'name_en',
          review_state_field: 'name_en_review_state',
          label: 'English',
          review_state: 'source_provided'
        },
        {
          locale_code: 'es',
          field: 'name_es',
          review_state_field: 'name_es_review_state',
          label: 'Spanish',
          review_state: 'mixed'
        }
      ]
    },
    releaseIndexUrl: '../releases/example-public-layer.json',
    pmtilesPath: null,
    source: 'Example source',
    sourceUrl: 'https://example.test/source',
    status: 'active',
    title: 'Example public layer',
    url: 'https://tiles.skytruth.org/pmtiles/public/example-public-layer.pmtiles'
  });
  assert.equal(refs['example-private-layer'].title, null);

  assert.deepEqual(
    resolveSharedDatasetPmtilesRefsFromCatalogJson(catalogFixture, [
      ' example-private-layer '
    ]),
    {
      'example-private-layer': refs['example-private-layer']
    }
  );
  assert.deepEqual(
    resolveSharedDatasetPmtilesRefsFromCatalogJson(catalogFixture, [null, ' ']),
    {}
  );
  assert.throws(
    () =>
      resolveSharedDatasetPmtilesRefsFromCatalogJson(catalogFixture, [
        'missing-layer'
      ]),
    /missing-layer/
  );

  const fetched = await fetchSharedDatasetCatalogJson({
    catalogUrl: 'https://example.test/catalog.json',
    fetchJson: async url => {
      assert.equal(url, 'https://example.test/catalog.json');
      return catalogFixture;
    }
  });
  assert.equal(fetched, catalogFixture);
  await assert.rejects(
    () =>
      fetchSharedDatasetCatalogJson({
        fetchJson: async () => {
          throw new Error('offline');
        }
      }),
    /Unable to load shared datasets catalog: offline/
  );

  assert.deepEqual(
    await resolveSharedDatasetPmtilesRefs(['example-public-layer'], {
      fetchJson: async () => catalogFixture
    }),
    {
      'example-public-layer': refs['example-public-layer']
    }
  );
  assert.deepEqual(
    await resolveAllSharedDatasetPmtilesRefs({
      fetchJson: async () => catalogFixture
    }),
    refs
  );
  assert.deepEqual(
    await resolveSharedDatasetPmtilesRef('example-private-layer', {
      fetchJson: async () => catalogFixture
    }),
    refs['example-private-layer']
  );
  await assert.rejects(
    () => resolveSharedDatasetPmtilesRef('', { fetchJson: async () => catalogFixture }),
    /missing slug/
  );
});

test('caches shared dataset access-tier lookups', async () => {
  const refs = resolveSharedDatasetPmtilesRefsFromCatalogJson(catalogFixture);
  assert.deepEqual(getAccessTiersFromSharedDatasetPmtilesRefs(refs), {
    'example-internal-layer': 'internal',
    'example-private-layer': 'private',
    'example-public-layer': 'public'
  });

  let currentTime = 1_000;
  let loadCount = 0;
  const lookup = createSharedDatasetAccessTierLookup({
    loadAccessTiers: async () => {
      loadCount += 1;
      return loadCount === 1
        ? { 'example-public-layer': 'public' }
        : { 'example-public-layer': 'private' };
    },
    now: () => currentTime,
    ttlMs: 100
  });

  assert.equal(await lookup('example-public-layer'), 'public');
  assert.equal(await lookup('example-public-layer'), 'public');
  assert.equal(loadCount, 1);
  currentTime = 1_101;
  assert.equal(await lookup('example-public-layer'), 'private');
  assert.equal(loadCount, 2);
  await assert.rejects(() => lookup('missing-layer'), /missing-layer/);
});

test('creates a catalog-backed access-tier lookup', async () => {
  let fetchCount = 0;
  let currentTime = 1_000;
  const getAccessTier = createCatalogSharedDatasetAccessTierLookup({
    fetchJson: async () => {
      fetchCount += 1;
      return catalogFixture;
    },
    now: () => currentTime,
    ttlMs: 100
  });

  assert.equal(await getAccessTier('example-public-layer'), 'public');
  assert.equal(await getAccessTier('example-private-layer'), 'private');
  assert.equal(fetchCount, 1);
  currentTime = 1_101;
  assert.equal(await getAccessTier('example-public-layer'), 'public');
  assert.equal(fetchCount, 2);
  await assert.rejects(
    () => getAccessTier('missing-layer'),
    SharedDatasetCatalogResolutionError
  );
});

test('filters private shared-dataset rows fail closed', async () => {
  const getAccessTier = createCatalogSharedDatasetAccessTierLookup({
    fetchJson: async () => catalogFixture
  });

  const { rows, tierLookupFailed } = await filterPrivateSharedDatasetRows(
    [
      { assetSlug: ' Example-Public-Layer ', id: 1 },
      { assetSlug: 'example-private-layer', id: 2 },
      { assetSlug: null, id: 3 },
      { id: 4 }
    ],
    { getAccessTier }
  );

  assert.deepEqual(
    rows.map(row => row.id),
    [1, 3, 4]
  );
  assert.equal(tierLookupFailed, false);
});

test('reports tier-lookup failures while filtering shared-dataset rows', async () => {
  const failingLookup = filterPrivateSharedDatasetRows(
    [
      { id: 1, layer: 'example-public-layer' },
      { id: 2, layer: 'not-in-catalog' },
      { id: 3, layer: null }
    ],
    {
      getAccessTier: createCatalogSharedDatasetAccessTierLookup({
        fetchJson: async () => catalogFixture
      }),
      getAssetSlug: row => row.layer
    }
  );

  const { rows, tierLookupFailed } = await failingLookup;
  assert.deepEqual(
    rows.map(row => row.id),
    [1, 3]
  );
  assert.equal(tierLookupFailed, true);

  const { rows: catalogDownRows, tierLookupFailed: catalogDownFailed } =
    await filterPrivateSharedDatasetRows(
      [{ assetSlug: 'example-public-layer', id: 1 }, { id: 2 }],
      {
        getAccessTier: createCatalogSharedDatasetAccessTierLookup({
          fetchJson: async () => {
            throw new Error('catalog unavailable');
          }
        })
      }
    );
  assert.deepEqual(
    catalogDownRows.map(row => row.id),
    [2]
  );
  assert.equal(catalogDownFailed, true);
});

test('main package entrypoint stays browser safe', async () => {
  assert.equal('decodePmtilesCdnSigningKey' in mainEntrypoint, false);
  assert.equal('getSignedSharedDatasetArtifactUrl' in mainEntrypoint, false);
  assert.equal('getPrivatePmtilesSessionCookies' in mainEntrypoint, false);

  const distIndex = await readFile(path.join(packageRoot, 'dist/index.js'), 'utf8');
  assert.doesNotMatch(distIndex, /node:crypto/);
  assert.doesNotMatch(distIndex, /artifact-url-server/);
  assert.doesNotMatch(distIndex, /pmtiles-cdn-session-server/);
});

test('coherent release selections never combine aliases, dates or generations', async () => {
  const fixture = JSON.parse(await readFile(path.resolve(packageRoot, '../../tests/fixtures/historical-consumers.json'), 'utf8'));
  const resolve = (index, version = '2026-01-01', tier = 'public') => resolveSharedDatasetLayer('example-layer', {
    version, bucketName: 'example-bucket',
    fetchJson: async () => ({assets: [{...fixture.asset, access_tier: tier}]}),
    fetchReleaseIndexJson: async () => index
  });
  const old = await resolve(fixture.index);
  assert.equal(await loadGroupSearch(old), null);
  assert.equal(old.resolvedRelease, '2026-01-01');
  assert.match(old.ref.url, /releases\/2026-01-01\/example-layer.pmtiles\?generation=101$/);
  assert.match(old.sidecar.url, /generation=102$/);
  await assert.rejects(resolve(fixture.index, '2020-01-01'), /not found/);
  const noSidecar = structuredClone(fixture.index);
  noSidecar.releases[1].files = noSidecar.releases[1].files.filter(f => f.format !== 'metadata');
  const bare = await resolve(noSidecar);
  assert.equal(bare.resolvedRelease, '2026-01-01');
  assert.equal(bare.sidecar, null);
  for (const tier of ['private', 'internal']) {
    const restricted = await resolve(fixture.index, '2026-01-01', tier);
    await assert.rejects(loadGroupSearch(restricted), /requires public access/);
    assert.equal(restricted.ref.url, null);
    assert.equal(restricted.pmtiles.generation, '101');
    assert.equal(restricted.sidecar.url, null);
  }
});

test('group search uses the captured canonical release and keeps country choices separate from direct hits', async () => {
  const {asset, index} = JSON.parse(await readFile(path.resolve(packageRoot, '../../tests/fixtures/historical-consumers.json')));
  const release = index.releases[1];
  release.rows = 3;
  const source = release.files[2];
  const france = {name: 'France', code: 'FRA'};
  const payload = {
    schema_version: 1, asset_slug: asset.slug, release: release.date, metadata_sha256: source.sha256,
    group_by: 'area_id', kind: 'area', groups: [
      {group_id: '02', label: 'Île de France', feature_ids: ['254', '255'], aliases: ['France East'],
        sovereigns: [france, france], territories: [france], polygon_type: 'Joint regime', member_ids: ['02_1', '02_2']},
      {group_id: '254', label: 'Other', feature_ids: ['02'], aliases: [], sovereigns: [france], territories: [{name: 'Réunion'}]}
    ]
  };
  const file = {format: 'search', generation: '9007199254740993', metadata_generation: '102',
    path: source.path.replace('.metadata.ndjson.gz', '.search.json.gz')};
  release.files.push({...source, generation: 105, locale: 'fr', path: source.path.replace('.ndjson', '.fr.ndjson')}, file);
  const options = {bucketName: 'example-bucket', locale: 'fr', version: release.date,
    fetchJson: async () => ({assets: [asset]}), fetchReleaseIndexJson: async () => index};
  let requests = 0;
  const load = async (overrides = {}) => {
    const bytes = gzipSync(JSON.stringify(payload));
    file.size = bytes.length;
    file.sha256 = crypto.createHash('sha256').update(bytes).digest('hex');
    const layer = await resolveSharedDatasetLayer(asset.slug, options);
    assert.equal(layer.sidecar.generation, '105');
    return loadGroupSearch(layer, {...options, fetchBytes: async url => {
      requests++;
      assert.match(url, /2026-01-01\/example-layer\.search\.json\.gz\?generation=9007199254740993$/);
      return Uint8Array.from(bytes).buffer;
    }, ...overrides});
  };
  const search = await load();
  assert.equal(search.searchGeneration, file.generation);
  assert.equal(search.metadataGeneration, '102');
  const [sovereign, territory, direct] = search.query(' FrAnCe ');
  assert.equal(sovereign.kind, 'sovereign');
  assert.deepEqual(sovereign.groups.map(g => g.group_id), ['02', '254']);
  assert.equal(territory.kind, 'territory');
  assert.equal(territory.groups.length, 1);
  assert.deepEqual(direct.matches.map(m => m.kind), ['label', 'alias']);
  assert.equal(search.byFeatureId('255'), direct.groups[0]);
  assert.equal(search.byFeatureId('254'), search.query('02_1')[0].groups[0]);
  assert.equal(search.byFeatureId('02'), search.query('254')[0].groups[0]);
  assert.equal(search.byFeatureId('absent'), undefined);
  assert.equal(search.query('fra')[0].value, 'FRA');
  assert.equal(search.query('réu')[0].value, 'Réunion');
  for (const query of ['2', '02_', 'reunion', '  ', '.*']) assert.deepEqual(search.query(query), []);
  file.metadata_generation = '105';
  await assert.rejects(load(), /generation mismatch/);
  assert.equal(requests, 1);
  file.metadata_generation = '102';
  await assert.rejects(load({maxExpandedBytes: 8}), /maxExpandedBytes/);
  await assert.rejects(load({fetchBytes: async () => new ArrayBuffer(file.size)}), /SHA-256 mismatch/);
  payload.metadata_sha256 = 'b'.repeat(64);
  await assert.rejects(load(), /metadata SHA-256 mismatch/);
  payload.metadata_sha256 = source.sha256;
  payload.groups[1].feature_ids = ['255'];
  await assert.rejects(load(), /duplicate feature ID/);
});

test('exact layers reject invalid identity and ambiguous variants while preserving optional metadata', async () => {
  const fixture = JSON.parse(await readFile(path.resolve(packageRoot, '../../tests/fixtures/historical-consumers.json'), 'utf8'));
  const resolve = (index, asset = fixture.asset) => resolveSharedDatasetLayer(asset.slug, {
    version:'2026-01-01', bucketName:'example-bucket', fetchJson:async()=>({assets:[asset]}), fetchReleaseIndexJson:async()=>index
  });
  const changed = structuredClone(fixture.index);
  changed.releases[1].files[1].generation = 999;
  const before = await resolve(fixture.index);
  const after = await resolve(changed);
  assert.notEqual(before.ref.url, after.ref.url);
  assert.equal(before.pmtiles.generation, '101');
  for (const value of [true, false, null, 0, -1, 1.5, '', '01', 9007199254740992, '18446744073709551616']) {
    const bad = structuredClone(fixture.index); bad.releases[1].files[1].generation = value;
    await assert.rejects(resolve(bad), /generation/);
  }
  for (const change of [
    index => {index.schema_version = true;},
    index => {delete index.releases;},
    index => {index.releases.push(index.releases[0]);},
    index => {index.latest_release = {date:'2026-08-01'};},
    index => {index.releases[1].files.push(null);},
    index => {index.releases[1].files[1].path = 'gs://example-bucket/secret.pmtiles';},
    index => {index.releases[1].files[2].path = index.releases[1].files[2].path.replace('example-bucket','other-bucket');},
    index => {index.releases[1].files[1].size = null;},
    index => {index.releases[1].files[1].sha256 = 'bad';},
    index => {delete index.releases[1].files[1].generation;}
  ]) {
    const bad = structuredClone(fixture.index); change(bad);
    await assert.rejects(resolve(bad), SharedDatasetCatalogResolutionError);
  }
  const multiple = structuredClone(fixture.index);
  const tile = multiple.releases[1].files[1];
  multiple.releases[1].files.unshift({...tile,path:tile.path.replace('.pmtiles','-points.pmtiles')});
  assert.equal((await resolve(multiple)).pmtiles.gsUri, before.pmtiles.gsUri);
  await assert.rejects(resolve(multiple,{...fixture.asset,pmtiles_path:fixture.asset.pmtiles_path.replace('.pmtiles','-absent.pmtiles')}),/Ambiguous/);
  const signed = getSignedSharedDatasetArtifactUrl(before.pmtiles.gsUri, Buffer.from('0123456789abcdef'), {
    bucketName:'example-bucket',generation:before.pmtiles.generation,now:()=>0
  });
  const [unsigned, signature] = signed.split('&Signature=');
  assert.match(unsigned,/generation=101&Expires=/);
  assert.equal(decodeURIComponent(signature),toUrlSafeBase64(crypto.createHmac('sha1',Buffer.from('0123456789abcdef')).update(unsigned).digest()));
});

test('definitive index absence preserves only an unpinned latest alias; errors are not absence', async () => {
  const fixture = JSON.parse(await readFile(path.resolve(packageRoot, '../../tests/fixtures/historical-consumers.json'), 'utf8'));
  const resolve = (version, error) => resolveSharedDatasetLayer(fixture.asset.slug, {
    version,bucketName:'example-bucket',fetchJson:async()=>({assets:[fixture.asset]}),fetchReleaseIndexJson:async()=>{throw error;}
  });
  const absent = Object.assign(new Error('HTTP 404'),{status:404});
  const latest = await resolve('latest',absent);
  assert.equal(latest.ref.url,fixture.asset.pmtiles_url);
  assert.equal(latest.resolvedRelease,null);
  assert.equal(latest.sidecar,null);
  await assert.rejects(resolve('2026-01-01',absent),/not found/);
  for(const error of [new Error('timeout'),Object.assign(new Error('denied'),{status:403})]) await assert.rejects(resolve('latest',error),/Unable to load/);
});

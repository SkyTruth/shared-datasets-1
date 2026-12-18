import {SharedDatasetCatalogResolutionError, getErrorMessage} from './catalog.js';
import {
  normalizeArtifactGeneration, resolveSharedDatasetMetadataSidecar, resolveSharedDatasetRelease,
  selectReleaseFile, sharedDatasetArtifactUrlFromGsUri, validateReleaseArtifact,
  type SharedDatasetArtifactUrlOptions
} from './artifact-url.js';
import {readArtifactText, type SharedDatasetLayer, type SharedDatasetMetadataRecordsOptions} from './metadata-records.js';

type Country = {name?: string; code?: string};
export type SearchGroup = {
  group_id: string;
  label: string;
  feature_ids: readonly string[];
  aliases: readonly string[];
  member_ids?: readonly string[];
  sovereigns?: readonly Country[];
  territories?: readonly Country[];
  polygon_type?: string;
};

type Match = {kind: 'group_id' | 'member_id' | 'label' | 'alias'; value: string};
type CountryChoice = Country & {kind: 'sovereign' | 'territory'; value: string; groups: SearchGroup[]};
export type GroupSearchChoice =
  | {kind: 'group'; matches: Match[]; groups: [SearchGroup]}
  | CountryChoice;

export type GroupSearch = {
  assetSlug: string;
  release: string;
  metadataGeneration: string;
  searchGeneration: string;
  identityContract: string | null;
  groupBy: string;
  kind: 'area' | 'site' | 'metadata_group';
  query(text: string): GroupSearchChoice[];
  byFeatureId(featureId: string): SearchGroup | undefined;
};

export type GroupSearchOptions = Pick<SharedDatasetArtifactUrlOptions, 'bucketName' | 'artifactBaseUrl'> &
  Pick<SharedDatasetMetadataRecordsOptions, 'fetchBytes' | 'signal' | 'maxCompressedBytes' | 'maxExpandedBytes'>;

const fold = (value: string) => value.trim().normalize('NFC').toLowerCase();
const text = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && value.trim() === value;
const strings = (value: unknown): value is string[] => Array.isArray(value) && value.every(text);

function check(condition: unknown, message: string): asserts condition {
  if (!condition) throw new SharedDatasetCatalogResolutionError('Invalid group search: ' + message);
}

function validateGroups(groups: unknown, rows: unknown) {
  check(Array.isArray(groups) && groups.length, 'missing groups');
  const byFeature = new Map<string, SearchGroup>();
  const groupIds = new Set<string>();
  const members = new Map<string, string>();
  for (const group of groups) {
    check(group && text(group.group_id) && text(group.label) && strings(group.aliases) &&
      strings(group.feature_ids) && group.feature_ids.length, 'malformed group');
    check(!groupIds.has(fold(group.group_id)), 'duplicate group ID');
    groupIds.add(fold(group.group_id));
    for (const id of group.feature_ids) {
      check(/^[A-Za-z0-9]{1,64}$/.test(id) && !byFeature.has(id), 'invalid or duplicate feature ID');
      byFeature.set(id, group);
    }
    if ('member_ids' in group) {
      check(strings(group.member_ids), 'invalid member IDs');
      for (const id of group.member_ids) {
        const key = fold(id);
        check(!members.has(key) || members.get(key) === group.group_id, 'conflicting member ID');
        members.set(key, group.group_id);
      }
    }
    if ('polygon_type' in group) check(text(group.polygon_type), 'invalid polygon type');
    for (const dimension of ['sovereigns', 'territories']) {
      if (!(dimension in group)) continue;
      check(Array.isArray(group[dimension]), 'invalid country list');
      for (const pair of group[dimension]) {
        check(pair && typeof pair === 'object' && ('name' in pair || 'code' in pair) &&
          (!('name' in pair) || text(pair.name)) && (!('code' in pair) || text(pair.code)), 'invalid country');
      }
    }
  }
  if (rows != null) check(byFeature.size === rows, 'incomplete feature membership');
  return byFeature;
}

function queryGroups(groups: SearchGroup[], input: string): GroupSearchChoice[] {
  const term = fold(input);
  if (!term) return [];
  const exact: GroupSearchChoice[] = [];
  const names: GroupSearchChoice[] = [];
  const countries = new Map<string, CountryChoice>();
  for (const group of groups) {
    const matches: Match[] = [];
    if (fold(group.group_id) === term) matches.push({kind: 'group_id', value: group.group_id});
    for (const value of group.member_ids ?? []) {
      if (fold(value) === term) matches.push({kind: 'member_id', value});
    }
    // Keep an exact site ID ahead of unrelated labels containing the same digits.
    const results = matches.length ? exact : names;
    if (fold(group.label).includes(term)) matches.push({kind: 'label', value: group.label});
    for (const value of group.aliases) {
      if (fold(value).includes(term)) matches.push({kind: 'alias', value});
    }
    if (matches.length) results.push({kind: 'group', groups: [group], matches});

    for (const [kind, pairs] of [['sovereign', group.sovereigns], ['territory', group.territories]] as const) {
      for (const {name, code} of pairs ?? []) {
        const value = code && fold(code) === term ? code : name && fold(name).includes(term) ? name : null;
        if (!value) continue;
        const key = JSON.stringify([kind, fold(name ?? ''), fold(code ?? '')]);
        let choice = countries.get(key);
        if (!choice) {
          choice = {kind, value, name, code, groups: []};
          countries.set(key, choice);
        }
        if (choice.groups.at(-1) !== group) choice.groups.push(group);
      }
    }
  }
  return [...exact, ...countries.values(), ...names];
}

/** Resolve only from the captured layer. Absence is distinct from an invalid advertised artifact. */
export async function loadGroupSearch(layer: SharedDatasetLayer, options: GroupSearchOptions = {}): Promise<GroupSearch | null> {
  if (layer.ref.accessTier !== 'public') throw new SharedDatasetCatalogResolutionError('Group search requires public access');
  const {releaseIndex: index, resolvedRelease: release, pmtiles} = layer;
  if (!index || !release) return null;
  const selected = resolveSharedDatasetRelease(index, release);
  const file = selectReleaseFile(selected.files!, 'search');
  if (!file) return null;
  const slug = index.asset_slug;
  check(text(slug) && pmtiles, 'missing layer identity');
  const source = resolveSharedDatasetMetadataSidecar({releaseIndex: index, version: release});
  check(source, 'missing canonical metadata');
  validateReleaseArtifact(source.file, slug, release, pmtiles.gsUri);
  validateReleaseArtifact(file, slug, release, pmtiles.gsUri);
  const base = source.gsUri.slice(0, -'.metadata.ndjson.gz'.length);
  check(base.endsWith('/' + slug) && file.path === base + '.search.json.gz', 'wrong search path');
  check(normalizeArtifactGeneration(file.metadata_generation) === source.generation, 'metadata generation mismatch');
  check(text(source.file.sha256) && text(file.sha256) && typeof file.size === 'number' && file.size > 0,
    'missing checksum or size');
  const searchGeneration = normalizeArtifactGeneration(file.generation);
  const url = sharedDatasetArtifactUrlFromGsUri(file.path, {...options, generation: searchGeneration});
  let content = '';
  let payload;
  try {
    await readArtifactText(url, {
      ...options, requireGzip: true, expectedSize: file.size, expectedSha256: file.sha256.toLowerCase()
    }, chunk => {content += chunk;}, 'Group search');
    payload = JSON.parse(content);
  } catch (error) {
    options.signal?.throwIfAborted();
    throw new SharedDatasetCatalogResolutionError('Unable to load group search: ' + getErrorMessage(error));
  }
  check(payload?.schema_version === 1 && payload.asset_slug === slug && payload.release === release,
    'schema or release mismatch');
  check(payload.metadata_sha256 === source.file.sha256.toLowerCase(), 'metadata SHA-256 mismatch');
  check((payload.identity_contract ?? null) === (selected.identity_contract ?? null) &&
    (payload.identity_contract === undefined || text(payload.identity_contract)), 'identity contract mismatch');
  check(text(payload.group_by) && ['area', 'site', 'metadata_group'].includes(payload.kind), 'invalid group declaration');
  const byFeature = validateGroups(payload.groups, selected.rows);
  return {
    assetSlug: slug, release, metadataGeneration: source.generation, searchGeneration,
    groupBy: payload.group_by, kind: payload.kind, identityContract: payload.identity_contract ?? null,
    query: input => queryGroups(payload.groups, input),
    byFeatureId: id => byFeature.get(id)
  };
}

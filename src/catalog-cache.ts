/**
 * 红果桌面片单快照。参考 1.5.40 公开片单缓存及季数合同。
 * 校验字段 → 独立保留有效季数或上新提示 → 按现有容量和隐私规则存取。
 * 依赖 localStorage 与 season-info，旧快照可读。
 */
import { listedSeasons } from './season-info';
import type { Series } from '../shared/contracts';
import { uniqueCatalogItems } from './catalog-pagination';

export interface CatalogFilterOption { id: string; name: string; }
export interface CatalogFilterGroup { type: string; name?: string; items: CatalogFilterOption[]; }
export type CatalogFilters = { themes?: string[]; themeOptions?: CatalogFilterOption[]; groups?: CatalogFilterGroup[] } | CatalogFilterGroup[];
export interface CatalogResult { items: Series[]; hasMore?: boolean; cursor?: string; resumable?: boolean; filters?: CatalogFilters; cached?: boolean; stale?: boolean; updating?: boolean; updatedAt?: number; warning?: string; }
interface Entry { at: number; data: CatalogResult; }
const memory = new Map<string, Entry>();
const STORAGE = 'hongguo:public-catalog-v2', MAX_ENTRIES = 12, MAX_AGE = 7 * 86400 * 1000;
const MAX_MEMORY_ITEMS = 1000, MAX_DISK_ITEMS = 160;
// Size-bounded LRU snapshot so recent 99-work boards fit inside localStorage.
const MAX_DISK_CHARS = 2_000_000;
let loaded = false;
const persistable = (key: string) => !key.includes('mode=recommend') && !key.startsWith('/catalog/search');

/** A transient or partial response cannot invalidate a previously successful search. */
export function isConfirmedEmptySearch(data: CatalogResult) {
  return Array.isArray(data.items) && data.items.length === 0 &&
    !data.warning && !data.cached && !data.updating && !data.stale && !data.hasMore && !data.cursor;
}

function series(value: Series): Series | null {
  if (!value || !/^\d+$/.test(String(value.id))) return null;
  const text = (value: unknown, max = 300) => typeof value === 'string' ? value.slice(0, max) : '';
  const names = (value: unknown) => Array.isArray(value) ? value.filter(i => typeof i === 'string').slice(0, 20).map(i => i.slice(0, 80)) : [];
  const positive = (value: unknown) => Number.isFinite(value) && Number(value) > 0 ? Math.max(0, Math.floor(Number(value))) : 0;
  const optionalText = (key: 'score' | 'recommendText' | 'heatText' | 'likeText' | 'favoriteText' | 'expectText' | 'reserveText' | 'copyright' | 'producer' | 'status' | 'premiere', max: number) => {
    const clean = text(value[key], max).trim();
    return clean ? { [key]: clean } : {};
  };
  const cast = Array.isArray(value.cast) ? value.cast.slice(0, 20).flatMap(item => {
    if (!item || typeof item !== 'object') return [];
    const name = text(item.name, 80).trim();
    if (!name) return [];
    const role = text(item.role, 80).trim(), kind = text(item.kind, 30).trim(), avatar = /^https?:\/\//.test(item.avatar || '') ? text(item.avatar, 3000) : '';
    return [{ name, ...(role ? { role } : {}), ...(kind ? { kind } : {}), ...(avatar ? { avatar } : {}) }];
  }) : [];
  const season = listedSeasons(value);
  const scoreCount = positive(value.scoreCount), playCount = positive(value.playCount), followCount = positive(value.followCount),
    diggCount = positive(value.diggCount), hotScore = positive(value.hotScore), commentCount = positive(value.commentCount);
  return { id: String(value.id), title: text(value.title), cover: /^https?:\/\//.test(value.cover || '') ? text(value.cover, 3000) : '', intro: text(value.intro, 3000), totalEpisodes: Number.isFinite(value.totalEpisodes) ? Math.max(0, value.totalEpisodes) : 0, tags: names(value.tags), actors: names(value.actors),
    ...(season ? season.kind === 'total' ? { seasonCount: season.count } : { seasonLabel: season.text }
      : value.multiSeason === true ? { multiSeason: true, ...(typeof value.seasonIndex === 'number' && Number.isInteger(value.seasonIndex) && value.seasonIndex > 1 && value.seasonIndex <= 999 ? { seasonIndex: value.seasonIndex } : {}) } : {}),
    ...optionalText('score', 30), ...optionalText('recommendText', 40), ...optionalText('heatText', 40), ...optionalText('likeText', 40), ...optionalText('favoriteText', 40),
    ...optionalText('expectText', 40), ...optionalText('reserveText', 40),
    ...(scoreCount ? { scoreCount } : {}), ...(playCount ? { playCount } : {}), ...(followCount ? { followCount } : {}),
    ...(diggCount ? { diggCount } : {}), ...(hotScore ? { hotScore } : {}), ...(commentCount ? { commentCount } : {}),
    ...optionalText('copyright', 120), ...optionalText('producer', 120), ...optionalText('status', 30), ...optionalText('premiere', 40), ...(cast.length ? { cast } : {}) };
}
function clean(data: CatalogResult, continuation = true): CatalogResult {
  const options = (rows: unknown) => Array.isArray(rows) ? rows.slice(0, 160).filter(row => row && typeof row.id === 'string' && typeof row.name === 'string').map(row => ({ id: row.id.slice(0, 80), name: row.name.slice(0, 80) })) : [];
  const groups = (rows: CatalogFilterGroup[] = []) => rows.slice(0, 20).filter(f => typeof f.type === 'string').map(f => ({ type: f.type.slice(0, 80), name: typeof f.name === 'string' ? f.name.slice(0, 80) : undefined, items: options(f.items) }));
  const filters: CatalogFilters | undefined = data.filters ? Array.isArray(data.filters) ? groups(data.filters) : { themeOptions: options(data.filters.themeOptions), themes: Array.isArray(data.filters.themes) ? data.filters.themes.filter(s => typeof s === 'string').slice(0, 80).map(s => s.slice(0, 80)) : [], groups: groups(data.filters.groups) } : undefined;
  const resumable = data.resumable === true;
  const keepCursor = continuation || resumable;
  return { items: uniqueCatalogItems((data.items || []).map(series).filter((item): item is Series => !!item)),
    // Persisted cursors are kept only when the service confirmed a durable
    // TTL-backed continuation; live in-memory pages keep their token.
    ...(keepCursor ? { hasMore: !!data.hasMore, cursor: typeof data.cursor === 'string' ? data.cursor.slice(0, 1024) : '' } : { hasMore: false, cursor: '' }),
    ...(resumable ? { resumable: true } : {}),
    filters, updatedAt: data.updatedAt };
}
function load() {
  if (loaded) return; loaded = true;
  try {
    const raw = localStorage.getItem(STORAGE); if (!raw || raw.length > MAX_DISK_CHARS * 2) return;
    const rows = JSON.parse(raw);
    if (!Array.isArray(rows)) return;
    for (const row of rows.slice(0, MAX_ENTRIES)) if (typeof row?.key === 'string' && persistable(row.key) && typeof row.at === 'number' && Date.now() - row.at < MAX_AGE && Array.isArray(row.data?.items) && row.data.items.length <= MAX_DISK_ITEMS) memory.set(row.key, { at: row.at, data: clean(row.data, false) });
  } catch { /* A damaged cache must never prevent browsing. */ }
}
function prune() {
  const ordered = [...memory.entries()].sort((a, b) => b[1].at - a[1].at);
  memory.clear(); for (const [key, entry] of ordered.slice(0, MAX_ENTRIES)) if (Date.now() - entry.at < MAX_AGE) memory.set(key, entry);
}
export function readCatalog(key: string): CatalogResult | null {
  load(); const entry = memory.get(key);
  if (!entry || Date.now() - entry.at >= MAX_AGE) return null;
  return structuredClone({ ...entry.data, cached: true, updatedAt: entry.data.updatedAt || entry.at / 1000 });
}
export function writeCatalog(key: string, data: CatalogResult) {
  load();
  if (!Array.isArray(data.items)) return;
  if (!data.items.length && key.startsWith('/catalog/search?')) {
    // Searches live only in memory, scoped by the full query and account key.
    if (isConfirmedEmptySearch(data)) memory.delete(key);
    return;
  }
  if (!data.items.length && !data.filters) return;
  // A cursor belongs to the entire loaded prefix. Never cache a truncated
  // prefix with a later cursor: restoring it would permanently skip results.
  if (data.items.length > MAX_MEMORY_ITEMS) memory.delete(key);
  else { const safe = clean(data); memory.set(key, { at: Date.now(), data: safe }); }
  prune();
  try {
    const ordered = [...memory.entries()].sort((a, b) => b[1].at - a[1].at);
    const persisted: { key: string; at: number; data: CatalogResult }[] = [];
    let chars = 0;
    for (const [name, entry] of ordered) {
      if (!persistable(name) || entry.data.items.length > MAX_DISK_ITEMS) continue;
      const record = { key: name, at: entry.at, data: clean(entry.data, false) };
      const serialized = JSON.stringify(record);
      if (persisted.length && chars + serialized.length > MAX_DISK_CHARS) continue;
      if (!persisted.length && serialized.length > MAX_DISK_CHARS) break;
      persisted.push(record); chars += serialized.length;
    }
    localStorage.setItem(STORAGE, JSON.stringify(persisted));
  } catch { /* Memory cache still serves navigation when disk storage is unavailable. */ }
}
export function clearPrivateCatalogs() { for (const key of memory.keys()) if (!persistable(key)) memory.delete(key); }

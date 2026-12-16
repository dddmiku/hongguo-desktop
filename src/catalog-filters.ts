import type { ContentGender, Genre } from '../shared/contracts';
import type { CatalogFilterGroup, CatalogFilterOption, CatalogFilters } from './catalog-cache';

export type CatalogPage = 'discover' | 'recommend' | 'rank' | 'browse' | 'search';
export type RankGenre = Genre | 'series';
export type RankBoardId = 'recommend' | 'hot' | 'new' | 'subscribe' | 'hot_search' | 'must_watch' | 'followed';
export interface RankBoard { id: RankBoardId; title: string; }
const seriesBoards: RankBoard[] = [{ id: 'recommend', title: '推荐榜' }, { id: 'new', title: '新季榜' }];
const comicBoards: RankBoard[] = [...seriesBoards.slice(0, 1), { id: 'hot', title: '热播榜' }, { id: 'new', title: '新剧榜' }, { id: 'subscribe', title: '预约榜' }, { id: 'hot_search', title: '热搜榜' }];
const fullBoards: RankBoard[] = [...comicBoards, { id: 'must_watch', title: '必看榜' }, { id: 'followed', title: '收藏榜' }];
export function rankBoards(genre: RankGenre): RankBoard[] {
  return genre === 'series' ? seriesBoards : genre === 'comic_series' ? comicBoards : fullBoards;
}
export interface CatalogSelection { board: string; sort: string; theme: string; setting: string; background: string; gender: string; genderManual?: boolean; days: string; status: string; style: string; rankPanel?: string; rankBackground?: string; expanded: boolean; }
export type CategoryKey = 'theme' | 'setting' | 'background' | 'gender' | 'days' | 'status' | 'style';
export const categoryKeys: Record<string, CategoryKey> = { category_dim_theme: 'theme', category_dim_role: 'setting', category_dim_epoch: 'background', gender: 'gender', online_time: 'days', creation_status: 'status', category_dim_art_style: 'style' };
const defaults: CatalogSelection = { board: 'hot', sort: 'hot_score', theme: '', setting: '', background: '', gender: '', days: '', status: '', style: '', expanded: false };
const scopeGenre = (scope: string): RankGenre => {
  const value = scope.startsWith('rank:') ? scope.slice(5) : 'short_play';
  return value === 'series' || value === 'comic_series' || value === 'ai_series' ? value : 'short_play';
};
const selectionDefaults = (scope: string): CatalogSelection => ({ ...defaults, board: scope.startsWith('rank:') ? 'recommend' : 'hot' });
/** 排行榜默认落第一个页签（系列剧）；已保存的选择仍然优先。 */
export const rankDefaultGenre: RankGenre = 'series';
const preferences = new Map<string, CatalogSelection>();
const STORAGE = 'hongguo:catalog-selection-v1';
const RANK_FILTER_ID = /^[A-Za-z0-9_/-]{1,80}$/;
let loaded = false;

/** 上游 selector id 只允许这些字符；空 id 在选项里代表“总榜”。 */
export function isRankFilterId(value: unknown): value is string {
  return typeof value === 'string' && RANK_FILTER_ID.test(value);
}

function cleanRankSelection(value: unknown): string {
  if (typeof value !== 'string') return '';
  const parts = value.split(',').map(part => part.trim()).filter(isRankFilterId);
  return [...new Set(parts)].slice(0, 12).join(',');
}

export function readCatalogSelection(scope: string): CatalogSelection {
  if (scope.startsWith('discover:')) return { ...defaults };
  if (!loaded) {
    loaded = true;
    try {
      const raw = localStorage.getItem(STORAGE);
      for (const [key, value] of raw && raw.length < 15000 ? JSON.parse(raw).slice(0, 16) : []) {
        if (typeof key !== 'string' || key.startsWith('discover:') || !value || typeof value !== 'object') continue;
        const clean = selectionDefaults(key);
        for (const field of ['theme', 'setting', 'background', 'gender', 'days', 'status', 'style'] as const) if (typeof value[field] === 'string' && /^[A-Za-z0-9_-]{0,80}$/.test(value[field])) clean[field] = value[field];
        for (const field of ['rankPanel', 'rankBackground'] as const) {
          const selection = cleanRankSelection(value[field]);
          if (selection) clean[field] = selection;
        }
        if (['hot_score', 'online_time', 'hot_collect'].includes(value.sort)) clean.sort = value.sort;
        if (rankBoards(scopeGenre(key)).some(board => board.id === value.board)) clean.board = value.board;
        if (value.genderManual === true) clean.genderManual = true;
        clean.expanded = value.expanded === true;
        preferences.set(key.slice(0, 80), clean);
      }
    } catch { /* Damaged public preferences never prevent browsing. */ }
  }
  return { ...(preferences.get(scope) || selectionDefaults(scope)) };
}

export function saveCatalogSelection(scope: string, value: CatalogSelection) {
  if (scope.startsWith('discover:')) return;
  const clean = { ...value };
  if (clean.genderManual !== true) delete clean.genderManual;
  preferences.delete(scope); preferences.set(scope, clean);
  while (preferences.size > 16) preferences.delete(preferences.keys().next().value!);
  try { localStorage.setItem(STORAGE, JSON.stringify([...preferences])); } catch { /* Navigation still retains in memory. */ }
}

export function contentGenderFilter(value: ContentGender | undefined): string {
  return value === 'male' ? '1' : value === 'female' ? '0' : '';
}

/** Manual audience selection wins; otherwise the library follows the global preference. */
export function resolveCatalogSelection(value: CatalogSelection, preference: ContentGender = 'all'): CatalogSelection {
  const manual = value.genderManual === true || (value.genderManual === undefined && !!value.gender);
  return manual ? value : { ...value, gender: contentGenderFilter(preference) };
}

/** Keep inherited audience out of stored filters; only an explicit audience click marks it manual. */
export function updateCatalogSelection(current: CatalogSelection, patch: Partial<CatalogSelection>): CatalogSelection {
  const value = { ...current, ...patch };
  if (Object.prototype.hasOwnProperty.call(patch, 'gender')) {
    if (patch.genderManual === false) delete value.genderManual;
    else value.genderManual = true;
  }
  return value;
}

export function catalogGroups(filters?: CatalogFilters): CatalogFilterGroup[] {
  const rows = Array.isArray(filters) ? filters : filters?.groups || (filters?.themeOptions?.length ? [{ type: 'category_dim_theme', items: filters.themeOptions }] : []);
  const labels: Record<string, string> = { category_dim_theme: '题材', category_dim_role: '设定', category_dim_epoch: '背景', gender: '受众', online_time: '上新', creation_status: '状态', category_dim_art_style: '画风' };
  const priority = ['动作', '爱情', '年代', '传奇'];
  return rows.filter(row => categoryKeys[row.type] && row.items?.length).map(row => ({
    type: row.type, name: row.name || labels[row.type],
    items: row.type === 'category_dim_theme' ? [...row.items.filter(option => priority.includes(option.name)).sort((a, b) => priority.indexOf(a.name) - priority.indexOf(b.name)), ...row.items.filter(option => !priority.includes(option.name))] : row.items,
  }));
}

export function categorySelected(value: CatalogSelection) { return Object.values(categoryKeys).some(key => !!value[key]); }

/** Keep every upstream option, but make an off-screen selected value immediately reachable. */
export function prioritizeCategoryOptions(options: CatalogFilterOption[], selected?: string): CatalogFilterOption[] {
  const current = options.find(option => option.id === selected);
  return current ? [current, ...options.filter(option => option !== current)] : [...options];
}

/** Keep one option per upstream selector row while preserving other rows' selections. */
export function toggleRankFilterValue(group: CatalogFilterGroup, id: string, current: string[]): string[] {
  const groupIds = new Set(group.items.map(item => item.id));
  if (group.type === 'rank_background') return id && !current.includes(id) ? [id] : [];
  const others = current.filter(value => !groupIds.has(value));
  const selectedInGroup = current.filter(value => groupIds.has(value));
  return id && !selectedInGroup.includes(id) ? [...others, id] : others;
}

/**
 * 全局内容偏好会由后端合并进榜单 panel；综合组真实提供该选项时，
 * 菜单选中态和标签也跟随它，避免界面显示“总榜”而实际请求了性别筛选。
 */
export function effectiveRankPanel(panel: string | undefined, groups: CatalogFilterGroup[], preference: ContentGender | undefined): string[] {
  const explicit = (panel || '').split(',').filter(Boolean);
  if (explicit.includes('gender_male') || explicit.includes('gender_female')) return explicit;
  const gender = contentGenderFilter(preference);
  const inherited = gender === '1' ? 'gender_male' : gender === '0' ? 'gender_female' : '';
  if (!inherited) return explicit;
  const supported = groups.some(group => (group.name === '综合' || group.type === 'other')
    && group.items.some(item => item.id === inherited));
  return supported && !explicit.includes(inherited) ? [...explicit, inherited] : explicit;
}

/** 榜单后续页缺少 filters 时只保留该榜单自己的菜单，绝不回退到探索片库分类。 */
export function catalogPageFilters(page: CatalogPage, incoming: CatalogFilters | undefined,
  rankGroups: CatalogFilterGroup[], browseGroups: CatalogFilterGroup[]): CatalogFilters | undefined {
  if (incoming) return incoming;
  if (page === 'rank') return rankGroups.length ? { groups: rankGroups } : undefined;
  if (page === 'browse') return browseGroups.length ? { groups: browseGroups } : undefined;
  return undefined;
}

export function catalogRoute(page: CatalogPage, query: string, genre: Genre, value: CatalogSelection, rankGenre: RankGenre = genre, gender = '') {
  if (page === 'search') return `/catalog/search?q=${encodeURIComponent(query)}`;
  if (page === 'rank') return catalogRankRoute(value.board, rankGenre, gender, value.rankPanel || '', value.rankBackground || '');
  if (page === 'browse') {
    const base = `/catalog/browse?genre=${genre}&sort=${value.sort}&theme=${encodeURIComponent(value.theme)}&setting=${encodeURIComponent(value.setting)}&background=${encodeURIComponent(value.background)}`;
    return base + (['gender', 'days', 'status', 'style'] as const).filter(key => !!value[key]).map(key => `&${key}=${encodeURIComponent(value[key])}`).join('');
  }
  return `/catalog/home?genre=${genre}&mode=${page === 'recommend' ? 'recommend' : 'discover'}` + (gender ? `&gender=${encodeURIComponent(gender)}` : '');
}

export function catalogRankRoute(board: string, genre: RankGenre, gender = '', panel = '', background = '') {
  const boards = rankBoards(genre);
  const valid = boards.some(item => item.id === board) ? board : boards[0].id;
  const safePanel = cleanRankSelection(panel);
  const safeBackground = cleanRankSelection(background);
  return `/catalog/rank?board=${valid}&genre=${genre}` + (gender && genre !== 'series' ? `&gender=${encodeURIComponent(gender)}` : '')
    + (safePanel ? `&panel=${encodeURIComponent(safePanel)}` : '') + (safeBackground ? `&background=${encodeURIComponent(safeBackground)}` : '');
}

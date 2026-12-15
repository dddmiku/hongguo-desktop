import type { ContentGender, Genre } from '../shared/contracts';
import type { CatalogFilterGroup, CatalogFilterOption, CatalogFilters } from './catalog-cache';

export type CatalogPage = 'discover' | 'recommend' | 'rank' | 'browse' | 'search';
export type RankGenre = Genre | 'series';
export function rankBoards(genre: RankGenre): { id: 'hot' | 'new' | 'recommend'; title: string }[] {
  return genre === 'series' ? [{ id: 'recommend', title: '推荐榜' }, { id: 'new', title: '新季榜' }] : [{ id: 'hot', title: '热播榜' }, { id: 'new', title: '新剧榜' }];
}
export interface CatalogSelection { board: string; sort: string; theme: string; setting: string; background: string; gender: string; genderManual?: boolean; days: string; status: string; style: string; expanded: boolean; }
export type CategoryKey = 'theme' | 'setting' | 'background' | 'gender' | 'days' | 'status' | 'style';
export const categoryKeys: Record<string, CategoryKey> = { category_dim_theme: 'theme', category_dim_role: 'setting', category_dim_epoch: 'background', gender: 'gender', online_time: 'days', creation_status: 'status', category_dim_art_style: 'style' };
const defaults: CatalogSelection = { board: 'hot', sort: 'hot_score', theme: '', setting: '', background: '', gender: '', days: '', status: '', style: '', expanded: false };
const selectionDefaults = (scope: string): CatalogSelection => ({ ...defaults, board: scope === 'rank:series' ? 'recommend' : 'hot' });
/** 排行榜默认落第一个页签（系列剧）；已保存的选择仍然优先。 */
export const rankDefaultGenre: RankGenre = 'series';
const preferences = new Map<string, CatalogSelection>();
const STORAGE = 'hongguo:catalog-selection-v1';
let loaded = false;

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
        if (['hot_score', 'online_time', 'hot_collect'].includes(value.sort)) clean.sort = value.sort;
        if (rankBoards(key === 'rank:series' ? 'series' : 'short_play').some(board => board.id === value.board)) clean.board = value.board;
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

export function catalogRoute(page: CatalogPage, query: string, genre: Genre, value: CatalogSelection, rankGenre: RankGenre = genre, gender = '') {
  if (page === 'search') return `/catalog/search?q=${encodeURIComponent(query)}`;
  if (page === 'rank') return catalogRankRoute(rankGenre === 'series' && value.board !== 'new' ? 'recommend' : value.board, rankGenre, gender);
  if (page === 'browse') {
    const base = `/catalog/browse?genre=${genre}&sort=${value.sort}&theme=${encodeURIComponent(value.theme)}&setting=${encodeURIComponent(value.setting)}&background=${encodeURIComponent(value.background)}`;
    return base + (['gender', 'days', 'status', 'style'] as const).filter(key => !!value[key]).map(key => `&${key}=${encodeURIComponent(value[key])}`).join('');
  }
  return `/catalog/home?genre=${genre}&mode=${page === 'recommend' ? 'recommend' : 'discover'}` + (gender ? `&gender=${encodeURIComponent(gender)}` : '');
}

export function catalogRankRoute(board: string, genre: RankGenre, gender = '') {
  return `/catalog/rank?board=${board}&genre=${genre}` + (gender && genre !== 'series' ? `&gender=${encodeURIComponent(gender)}` : '');
}

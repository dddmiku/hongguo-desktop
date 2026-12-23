/**
 * 红果桌面季数文案。参考系列剧推荐榜「更新至第 N 季」、新季榜和 SeasonOverview。
 * 读取结构化数量及旧版标签，校验同剧、季序及完整性；只把可核对的全集写为「共 N 季」。
 * 纯函数，输入公开 Series / SeasonOverview；依赖 shared/season-number，不使用观看记录。
 */
import type { SeasonOverview, SeasonSummary, Series } from '../shared/contracts';
import { seasonNumber } from '../shared/season-number';

export type SeasonInfo = { text: string; count: number; kind: 'total' | 'latest' | 'partial' | 'floor' | 'multi' };
export const validSeriesId = (id: unknown): id is string => typeof id === 'string' && /^[0-9]{8,24}$/.test(id);
const total = (count: number): SeasonInfo => ({ count, text: '共' + count + '季', kind: 'total' });
const normalized = (label: string) => label.normalize('NFKC').replace(/\s+/gu, '');

export function readSeasonLabel(value: unknown): SeasonInfo | undefined {
  if (typeof value !== 'string' || value.length > 80) return;
  const label = normalized(value);
  const match = /^(共|全|总计|(?:已)?更新[至到]第?|第)([1-9]\d{0,2}|[一二两三四五六七八九十]{1,3})季(上新)?$/u.exec(label);
  if (!match || (match[1] === '第') !== !!match[3]) return;
  const count = Number(match[2]) || seasonNumber(match[2]);
  if (!count) return;
  if (/^(共|全|总计)$/u.test(match[1])) return total(count);
  return { text: match[3] ? '第' + count + '季上新' : '更新至第' + count + '季', count, kind: 'latest' };
}

export function listedSeasons(series?: SeasonSummary & { tags?: string[] }): SeasonInfo | undefined {
  if (!series) return;
  const count = series.seasonCount;
  if (typeof count === 'number' && Number.isInteger(count) && count > 0 && count <= 999) return total(count);
  const label = readSeasonLabel(series.seasonLabel);
  if (label) return label;
  if (Array.isArray(series.tags)) for (const tag of series.tags) {
    const info = readSeasonLabel(tag);
    if (info) return info;
  }
}

/** Include official multi-season / season-index hints from batch summaries while full verification runs. */
export function summarySeasons(series?: SeasonSummary & { tags?: string[] }): SeasonInfo | undefined {
  const direct = listedSeasons(series);
  if (direct) return direct;
  if (!series) return;
  const idx = series.seasonIndex;
  if (typeof idx === 'number' && Number.isInteger(idx) && idx > 1 && idx <= 999) {
    return { kind: 'floor', count: idx, text: '至少' + idx + '季' };
  }
  if (series.multiSeason === true) return { kind: 'multi', count: 0, text: '多季' };
}

/** Keep update text out of genre rows and Discovery topic grouping, including old cached entries. */
export function genreTags(series: Pick<Series, 'tags'>): string[] {
  const tags = Array.isArray(series.tags) ? series.tags : [];
  return [...new Set(tags.filter(t => typeof t === 'string').map(t => t.trim()).filter(t => t && !readSeasonLabel(t)
    && !/^第[0-9一二两三四五六七八九十]+季$/u.test(normalized(t))))];
}

export function overviewSeasons(result: SeasonOverview): SeasonInfo | undefined {
  const rows = result.seasons;
  if (!['single', 'found'].includes(result.status) || !Array.isArray(rows) || !rows.length || rows.length > 999) return;
  const ids = new Set<string>(), indexes = new Set<number>();
  for (const row of rows) {
    if (!validSeriesId(row?.series?.id) || !Number.isInteger(row.season) || row.season < 1 || row.season > 999 ||
        ids.has(row.series.id) || indexes.has(row.season)) return;
    if (row.series.id === result.seriesId && result.currentSeason != null && result.currentSeason !== row.season) return;
    ids.add(row.series.id); indexes.add(row.season);
  }
  if (!ids.has(result.seriesId) || (result.status === 'single') !== (ids.size === 1)) return;
  if (result.complete === true && Math.max(...indexes) === ids.size) return total(ids.size);
  const highest = Math.max(...indexes);
  if (ids.size > 1 && highest === ids.size) return { kind: 'partial', count: ids.size, text: '已找到' + ids.size + '季' };
  if (highest > 1) return { kind: 'floor', count: highest, text: '至少' + highest + '季' };
  if (ids.size > 1) return { kind: 'partial', count: ids.size, text: '已找到' + ids.size + '季' };
}

const RANK: Record<SeasonInfo['kind'], number> = { total: 5, latest: 4, partial: 3, floor: 2, multi: 1 };

export function displaySeasonInfo(listed?: SeasonInfo, verified?: SeasonInfo): SeasonInfo | undefined {
  if (!listed) return verified;
  if (!verified) return listed;
  if (verified.kind === 'total') return verified.count >= listed.count ? verified : listed;
  if (listed.kind === 'total' || listed.kind === 'latest') {
    return verified.count > listed.count && RANK[verified.kind] >= RANK[listed.kind] ? verified : listed;
  }
  if (verified.count > listed.count) return verified;
  if (verified.count < listed.count) return listed;
  return RANK[verified.kind] >= RANK[listed.kind] ? verified : listed;
}

/** Compact pill text for narrow poster cards; full wording stays in tooltip/title. */
export function compactSeasonText(info?: SeasonInfo): string {
  if (!info) return '';
  if (info.kind === 'total') return info.text;
  if (info.kind === 'multi') return '多季';
  if (info.kind === 'partial' || info.kind === 'floor') return info.count + '季+';
  if (info.text.startsWith('更新至第')) return '更至' + info.count + '季';
  if (info.text.endsWith('季上新')) return info.count + '季上新';
  return info.text;
}

/** A newer listing can already advertise a season missing from an older overview. */
export function displaySeasonText(listed?: SeasonInfo, verified?: SeasonInfo): string {
  return displaySeasonInfo(listed, verified)?.text || '';
}

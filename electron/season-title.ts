/**
 * 标题里的季数解析（对齐 service/seasons.py 的 parse_season_title）。
 * 输入「某某第二季」→ 基础标题与本季序号 → 供本地观看记录分组，不推算总季数。
 * 依赖 shared/season-number，保留原有导出。
 */
import { seasonNumber } from '../shared/season-number';
export { seasonNumber } from '../shared/season-number';
export interface SeasonTitle { base: string; season: number; explicit: boolean; }

const NUMBER = '(?:[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})';
const NUMBER_ONLY = new RegExp(`^${NUMBER}$`);
const SUFFIX = new RegExp(`(?:第\\s*(${NUMBER})|(?<![0-9零〇一二两三四五六七八九十百千])(${NUMBER}))\\s*(?:季|部)$`);
const BRACKET = /\(([^()]*)\)$/;
const DIGIT_SUFFIX = /(?<![0-9])([1-9][0-9]?)$/;
const SPECIAL = /番外|合集|合辑|花絮|特辑|特别篇|总集篇|剪辑|精编|重制|新版|翻拍|剧场版|真人版|动漫版|漫剧版|AI版/i;
const TRAILING = /[\s\-—_:：·!！?？。.,，;；~～]+$/;

export function parseSeasonTitle(title: unknown): SeasonTitle {
  const text = String(title ?? '').normalize('NFKC').trim();
  const fallback = text.replace(TRAILING, '');
  if (!text || text.length > 200 || SPECIAL.test(text)) return { base: fallback, season: 1, explicit: false };
  let end = text.length, index = 0, matched = false;
  const bracket = BRACKET.exec(text);
  const marker = bracket ? bracket[1].trim() : text;
  const match = SUFFIX.exec(marker);
  if (match && (!bracket || match.index === 0)) {
    index = seasonNumber(match[1] || match[2]);
    end = bracket ? bracket.index : match.index;
    matched = index > 0;
  } else if (bracket && NUMBER_ONLY.test(marker)) {
    index = seasonNumber(marker);
    end = bracket.index;
    matched = index > 0;
  } else if (!bracket) {
    const digit = DIGIT_SUFFIX.exec(text);
    if (digit) { index = seasonNumber(digit[1]); end = digit.index; matched = index > 0; }
  }
  if (!matched) return { base: fallback, season: 1, explicit: false };
  const base = text.slice(0, end).replace(TRAILING, '');
  if (!base) return { base: fallback, season: 1, explicit: false };
  return { base, season: index, explicit: true };
}

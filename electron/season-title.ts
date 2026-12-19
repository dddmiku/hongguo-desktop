/**
 * 标题里的季数解析（对齐 service/seasons.py 的 parse_season_title）。
 * 用于卡片「第N季」「看过N季」：把「某某第二季」拆成基础标题「某某」+ 季数 2。
 */
export interface SeasonTitle { base: string; season: number; explicit: boolean; }

const NUMBER = '(?:[0-9]{1,2}|[零〇一二两三四五六七八九十]{1,3})';
const NUMBER_ONLY = new RegExp(`^${NUMBER}$`);
const SUFFIX = new RegExp(`(?:第\\s*(${NUMBER})|(?<![0-9零〇一二两三四五六七八九十百千])(${NUMBER}))\\s*(?:季|部)$`);
const BRACKET = /\(([^()]*)\)$/;
const DIGIT_SUFFIX = /(?<![0-9])([1-9][0-9]?)$/;
const SPECIAL = /番外|合集|合辑|花絮|特辑|特别篇|总集篇|剪辑|精编|重制|新版|翻拍|剧场版|真人版|动漫版|漫剧版|AI版/i;
const TRAILING = /[\s\-—_:：·!！?？。.,，;；~～]+$/;
const CN: Record<string, number> = { '零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '〇': 0 };

export function seasonNumber(text: string): number {
  const value = String(text ?? '').trim();
  let n = 0;
  if (/^[0-9]+$/.test(value)) n = parseInt(value, 10);
  else if (value.includes('十')) {
    if (value.split('十').length !== 2) return 0;
    const [tens, units] = value.split('十');
    if (tens.length > 1 || units.length > 1 || (tens && !(tens in CN)) || (units && !(units in CN))) return 0;
    n = (tens ? CN[tens] : 1) * 10 + (units ? CN[units] : 0);
  } else if (value.length === 1 && value in CN) n = CN[value];
  else return 0;
  return n >= 1 && n <= 99 ? n : 0;
}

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

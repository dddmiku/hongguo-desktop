/**
 * 红果桌面通用季数字。提取自 electron/season-title，供主进程及片单展示复用。
 * 输入中文或十进制文本 → 解析 1–99 → 无效返回 0。纯 TypeScript，无运行时依赖。
 */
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

/**
 * 红果桌面季数解析与展示文案单元测试。
 * 参考 shared/season-number.ts 与 src/season-info.ts 的季数合同（1.5.40）。
 * 流程：
 * 1) 校验中文/阿拉伯数字季号解析与边界拒识 → 2) 校验季数标签读写与优先级 →
 * 3) 校验题材标签过滤季数文案且保留普通题材 → 4) 校验概览完整度与展示优先级合并。
 * 参数与依赖：依赖 Vitest、shared/season-number 与 src/season-info，无网络或外部凭据依赖。
 */
import { describe, expect, it } from 'vitest';
import type { SeasonOverview, Series } from '../shared/contracts';
import { seasonNumber } from '../shared/season-number';
import { compactSeasonText, currentSeasonNumber, displaySeasonInfo, displaySeasonText, genreTags, listedSeasons, overviewSeasons, readSeasonLabel, summarySeasons, validSeriesId, visibleSeasonInfo } from './season-info';

const makeSeries = (id: string, title = '测试剧'): Series => ({
  id, title, cover: '', intro: '', totalEpisodes: 60, tags: [], actors: [],
});

describe('seasonNumber 中文与阿拉伯数字解析', () => {
  it('正确解析 1-99 的阿拉伯数字与中文数字', () => {
    expect(seasonNumber('1')).toBe(1);
    expect(seasonNumber(' 19 ')).toBe(19);
    expect(seasonNumber('99')).toBe(99);
    expect(seasonNumber('一')).toBe(1);
    expect(seasonNumber('二')).toBe(2);
    expect(seasonNumber('两')).toBe(2);
    expect(seasonNumber('九')).toBe(9);
    expect(seasonNumber('十')).toBe(10);
    expect(seasonNumber('十一')).toBe(11);
    expect(seasonNumber('二十')).toBe(20);
    expect(seasonNumber('二十三')).toBe(23);
    expect(seasonNumber('九十九')).toBe(99);
  });

  it('拒绝越界、年份标题、空值及异常中文组合', () => {
    for (const invalid of [
      '', '   ', '0', '100', '-1', '1998', '回到1998', '第3季',
      '零', '〇', '十十', '一百', '三十二一', '二两', 'abc',
    ]) {
      expect(seasonNumber(invalid)).toBe(0);
    }
  });
});

describe('validSeriesId 与 readSeasonLabel', () => {
  it('仅接受 8-24 位纯数字作品 ID', () => {
    expect(validSeriesId('12345678')).toBe(true);
    expect(validSeriesId('1'.repeat(24))).toBe(true);
    expect(validSeriesId('1234567')).toBe(false);
    expect(validSeriesId('1'.repeat(25))).toBe(false);
    expect(validSeriesId('1234567a')).toBe(false);
    expect(validSeriesId(12345678)).toBe(false);
  });

  it('解析总数、更新至与上新标签，支持 NFKC 规范化与中文数字', () => {
    expect(readSeasonLabel('共3季')).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(readSeasonLabel('全三季')).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(readSeasonLabel('总计 两 季')).toEqual({ count: 2, text: '共2季', kind: 'total' });
    expect(readSeasonLabel('共１２季')).toEqual({ count: 12, text: '共12季', kind: 'total' });
    expect(readSeasonLabel('共999季')).toEqual({ count: 999, text: '共999季', kind: 'total' });
    expect(readSeasonLabel('更新至第4季')).toEqual({ count: 4, text: '更新至第4季', kind: 'latest' });
    expect(readSeasonLabel('已更新至第十二季')).toEqual({ count: 12, text: '更新至第12季', kind: 'latest' });
    expect(readSeasonLabel('更新到5季')).toEqual({ count: 5, text: '更新至第5季', kind: 'latest' });
    expect(readSeasonLabel('第2季上新')).toEqual({ count: 2, text: '第2季上新', kind: 'latest' });
    expect(readSeasonLabel('第二季上新')).toEqual({ count: 2, text: '第2季上新', kind: 'latest' });
  });

  it('拒绝单独季序、错配后缀、年份剧名、超长及非法类型', () => {
    for (const invalid of [
      '第2季', '第二季', '共3季上新', '更新至第3季上新', '回到1998', '回到1998第2季',
      '共0季', '共1000季', '共一百季', '全112集', '共3季'.repeat(30), '', null, undefined, 3, {},
    ]) {
      expect(readSeasonLabel(invalid)).toBeUndefined();
    }
  });
});

describe('listedSeasons 与 genreTags', () => {
  it('按 seasonCount > seasonLabel > tags 顺序读取并过滤非法数值', () => {
    expect(listedSeasons(undefined)).toBeUndefined();
    expect(listedSeasons({ seasonCount: 4, seasonLabel: '更新至第2季', tags: ['共1季'] }))
      .toEqual({ count: 4, text: '共4季', kind: 'total' });
    expect(listedSeasons({ seasonCount: 0, seasonLabel: '第3季上新' }))
      .toEqual({ count: 3, text: '第3季上新', kind: 'latest' });
    expect(listedSeasons({ seasonCount: 1.5, tags: ['悬疑', '更新至第5季'] }))
      .toEqual({ count: 5, text: '更新至第5季', kind: 'latest' });
    expect(listedSeasons({ seasonCount: 1000, seasonLabel: '回到1998', tags: ['年代', '回到1998'] }))
      .toBeUndefined();
  });

  it('genreTags 去重并移除季数/季序标签，同时保留普通题材和含年份标签', () => {
    const tags = genreTags({
      tags: [
        ' 都市 ', '都市', '共3季', '更新至第4季', '第2季上新', '第2季', '第十二季', '第３季',
        '回到1998', '九零年代', '四季如春', '', '   ', 42 as unknown as string,
      ],
    });
    expect(tags).toEqual(['都市', '回到1998', '九零年代', '四季如春']);
    expect(genreTags({ tags: undefined as unknown as string[] })).toEqual([]);
  });
});

describe('overviewSeasons 与 displaySeasonText', () => {
  const s1 = makeSeries('10000001', '第一季');
  const s2 = makeSeries('10000002', '第二季');
  const s3 = makeSeries('10000003', '第三季');

  it('校验同剧、季序连续性与完整度，区分 total 和 partial', () => {
    const completeFound: SeasonOverview = {
      seriesId: s2.id, status: 'found', source: 'official', currentSeason: 2, complete: true,
      seasons: [{ season: 1, series: s1 }, { season: 2, series: s2 }, { season: 3, series: s3 }],
    };
    expect(overviewSeasons(completeFound)).toEqual({ count: 3, text: '共3季', kind: 'total' });

    const completeSingle: SeasonOverview = {
      seriesId: s1.id, status: 'single', source: null, currentSeason: 1, complete: true,
      seasons: [{ season: 1, series: s1 }],
    };
    expect(overviewSeasons(completeSingle)).toEqual({ count: 1, text: '共1季', kind: 'total' });

    const incompleteFound: SeasonOverview = {
      seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: false,
      seasons: [{ season: 1, series: s1 }, { season: 2, series: s2 }],
    };
    expect(overviewSeasons(incompleteFound)).toEqual({ count: 2, text: '已找到2季', kind: 'partial' });

    const gapFound: SeasonOverview = {
      seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: true,
      seasons: [{ season: 1, series: s1 }, { season: 3, series: s3 }],
    };
    expect(overviewSeasons(gapFound)).toEqual({ count: 2, text: '共2季', kind: 'total' });
    expect(compactSeasonText({ count: 9, text: '更新至第9季', kind: 'latest' })).toBe('更至9季');
    expect(compactSeasonText({ count: 11, text: '第11季上新', kind: 'latest' })).toBe('11季上新');
    expect(compactSeasonText({ count: 17, text: '至少17季', kind: 'floor' })).toBe('17季+');
    expect(compactSeasonText({ count: 4, text: '共4季', kind: 'total' })).toBe('共4季');
    expect(compactSeasonText({ count: 0, text: '多季', kind: 'multi' })).toBe('多季');
    expect(summarySeasons({ multiSeason: true, seasonIndex: 17 })).toBeUndefined();
    expect(summarySeasons({ multiSeason: true })).toBeUndefined();
    expect(displaySeasonInfo({ kind: 'floor', count: 17, text: '至少17季' }, { kind: 'total', count: 17, text: '共17季' })).toEqual({ kind: 'total', count: 17, text: '共17季' });
    expect(displaySeasonInfo({ kind: 'latest', count: 2, text: '更新至第2季' }, { kind: 'total', count: 1, text: '共1季' }))
      .toEqual({ kind: 'total', count: 1, text: '共1季' });
    expect(displaySeasonInfo({ kind: 'total', count: 10, text: '共10季' }, { kind: 'total', count: 9, text: '共9季' }))
      .toEqual({ kind: 'total', count: 9, text: '共9季' });
    expect(visibleSeasonInfo({ kind: 'total', count: 1, text: '共1季' })).toBeUndefined();
    expect(visibleSeasonInfo({ kind: 'total', count: 9, text: '共9季' })).toEqual({ kind: 'total', count: 9, text: '共9季' });
  });

  it('遇到模糊、缺当季、重号、错配或单季未补齐时返回 undefined', () => {
    const invalidCases: SeasonOverview[] = [
      { seriesId: s1.id, status: 'ambiguous', source: null, currentSeason: null, seasons: [{ season: 1, series: s1 }] },
      { seriesId: s1.id, status: 'single', source: null, currentSeason: 1, complete: false, seasons: [{ season: 1, series: s1 }] },
      { seriesId: s1.id, status: 'single', source: null, currentSeason: 1, complete: true, seasons: [] },
      { seriesId: s1.id, status: 'single', source: null, currentSeason: 1, complete: true, seasons: [{ season: 1, series: s1 }, { season: 2, series: s2 }] },
      { seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: true, seasons: [{ season: 1, series: s1 }] },
      { seriesId: s3.id, status: 'found', source: 'official', currentSeason: 3, complete: true, seasons: [{ season: 1, series: s1 }, { season: 2, series: s2 }] },
      { seriesId: s1.id, status: 'found', source: 'official', currentSeason: 2, complete: true, seasons: [{ season: 1, series: s1 }, { season: 2, series: s2 }] },
      { seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: true, seasons: [{ season: 1, series: s1 }, { season: 1, series: s2 }] },
      { seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: true, seasons: [{ season: 1, series: s1 }, { season: 2, series: s1 }] },
      { seriesId: s1.id, status: 'found', source: 'official', currentSeason: 1, complete: true, seasons: [{ season: 1, series: s1 }, { season: 2, series: makeSeries('bad-id') }] },
    ];
    for (const item of invalidCases) {
      expect(overviewSeasons(item)).toBeUndefined();
    }
  });

  it('displaySeasonText 优先采用排除预约季后的已核实全集，未核实完整时保留列表文案', () => {
    const listed3 = { count: 3, text: '更新至第3季', kind: 'latest' as const };
    const listed4 = { count: 4, text: '第4季上新', kind: 'latest' as const };
    const verified3 = { count: 3, text: '共3季', kind: 'total' as const };
    const partial3 = { count: 3, text: '已找到3季', kind: 'partial' as const };

    expect(displaySeasonText(undefined, undefined)).toBe('');
    expect(displaySeasonText(listed3, undefined)).toBe('更新至第3季');
    expect(displaySeasonText(undefined, partial3)).toBe('已找到3季');
    expect(displaySeasonText(listed3, verified3)).toBe('共3季');
    expect(displaySeasonText(listed3, partial3)).toBe('更新至第3季');
    expect(displaySeasonText(listed4, verified3)).toBe('共3季');
  });

  it('currentSeasonNumber 优先读取明确季序，其次解析标题，缺省为第一季', () => {
    expect(currentSeasonNumber({ title: '曲曲爆火，百万粉丝却求我别写了' })).toBe(1);
    expect(currentSeasonNumber({ title: '某部作品第二季' })).toBe(2);
    expect(currentSeasonNumber({ title: '某部作品（第12季）' })).toBe(12);
    expect(currentSeasonNumber({ title: '某部作品第2季', seasonIndex: 3 })).toBe(3);
    expect(currentSeasonNumber({ title: '回到1998' })).toBe(1);
  });
});

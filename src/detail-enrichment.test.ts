import { describe, expect, it } from 'vitest';
import type { Series } from '../shared/contracts';
import { applyDetailEnrichment } from './detail-metadata';

const listed: Series = {
  id: '12345678', title: '测试剧集', cover: 'https://example.invalid/cover.jpg', intro: '简介',
  totalEpisodes: 70, tags: ['都市'], actors: [], score: '8.3', heatText: '4550万',
};

describe('详情异步补全', () => {
  it('异步补全评分类字段时不覆盖已展示的片单信息', () => {
    const merged = applyDetailEnrichment(listed, {
      score: '8.4', scoreCount: 34, producer: '出品方', cast: [{ name: '主演甲', kind: '主演' }],
    });
    expect(merged.score).toBe('8.4');
    expect(merged.scoreCount).toBe(34);
    expect(merged.producer).toBe('出品方');
    expect(merged.cast).toEqual([{ name: '主演甲', kind: '主演' }]);
    expect(merged.title).toBe('测试剧集');
    expect(merged.cover).toBe(listed.cover);
    expect(merged.heatText).toBe('4550万');
  });

  it('不同作品的乱序补全结果被忽略', () => {
    expect(applyDetailEnrichment(listed, { id: '87654321', score: '9.9' })).toEqual(listed);
  });
});

import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { CatalogFilterGroup } from '../catalog-cache';
import type { CatalogSelection } from '../catalog-filters';
import CatalogCategories from './CatalogCategories';

const options = (prefix: string, name: string, count: number) => Array.from({ length: count }, (_, index) => ({
  id: `${prefix}_${index + 1}`, name: `${name}${String(index + 1).padStart(2, '0')}`,
}));
const groups: CatalogFilterGroup[] = [
  { type: 'category_dim_theme', name: '题材', items: options('theme', '合成题材', 36) },
  { type: 'category_dim_role', name: '设定', items: options('setting', '合成设定', 52) },
  { type: 'category_dim_epoch', name: '背景', items: options('background', '合成背景', 18) },
  { type: 'gender', name: '受众', items: [{ id: '1', name: '男频' }, { id: '0', name: '女频' }] },
  { type: 'online_time', name: '上新时间', items: options('days', '合成上新', 4) },
  { type: 'creation_status', name: '连载状态', items: [{ id: 'creation_status_0', name: '已完结' }, { id: 'creation_status_1', name: '连载中' }] },
  { type: 'category_dim_art_style', name: '画风', items: options('style', '合成画风', 3) },
];
const defaults: CatalogSelection = {
  board: 'hot', sort: 'hot_score', theme: '', setting: '', background: '',
  gender: '', days: '', status: '', style: '', expanded: false,
};
const render = (selection: Partial<CatalogSelection> = {}, source = groups, loading = false, error = '') =>
  renderToStaticMarkup(createElement(CatalogCategories, {
    groups: source, selected: { ...defaults, ...selection }, loading, error, onChange: vi.fn(), onRetry: vi.fn(),
  }));

/** Inspect rendered option markup only; browser QA covers focus, clicks and layout. */
function rowOptions(markup: string, name: string) {
  const start = markup.indexOf(`role="group" aria-label="${name}"`);
  expect(start, `missing dimension ${name}`).toBeGreaterThanOrEqual(0);
  const next = markup.indexOf('class="category-row ', start);
  const row = markup.slice(start, next < 0 ? undefined : next);
  const content = row.match(/<div class="category-options"[^>]*>([\s\S]*?)<\/div>/)?.[1];
  expect(content, `missing options for ${name}`).toBeDefined();
  return Array.from(content!.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g), match => ({
    attributes: match[1], text: match[2].replace(/<[^>]+>/g, ''),
  }));
}

describe('全量展开分类组件回归', () => {
  it.each([false, true])('旧 expanded=%s 也直接渲染七维及全部选项，无展开入口或浮窗', expanded => {
    const markup = render({ expanded });
    expect(markup).toContain('class="category-shelf expanded"');
    expect(markup.match(/role="group"/g)).toHaveLength(7);
    for (const group of groups) {
      expect(rowOptions(markup, group.name!).map(button => button.text)).toEqual(['全部', ...group.items.map(item => item.name)]);
    }
    expect(markup).not.toMatch(/category-expand|category-more|category-popover|role="dialog"|aria-haspopup|\bhidden(?:[=\s>])/);
    expect(markup).not.toContain('展开筛选');
    expect(markup).not.toContain('收起筛选');
  });

  it('选择长列表末项不重排任何源选项', () => {
    const before = rowOptions(render(), '设定').map(button => button.text);
    const after = rowOptions(render({ setting: 'setting_52' }), '设定');
    expect(after.map(button => button.text)).toEqual(before);
    expect(after.at(-1)?.attributes).toContain('aria-pressed="true"');
    expect(groups[1].items[0].id).toBe('setting_1');
  });

  it('七维分别保留单选状态，女频字符串零值不被当成未选', () => {
    const selection: Partial<CatalogSelection> = {
      theme: 'theme_36', setting: 'setting_52', background: 'background_18', gender: '0',
      days: 'days_4', status: 'creation_status_0', style: 'style_3',
    };
    const expected = ['合成题材36', '合成设定52', '合成背景18', '女频', '合成上新04', '已完结', '合成画风03'];
    const markup = render(selection);
    groups.forEach((group, index) => {
      const buttons = rowOptions(markup, group.name!);
      expect(buttons.filter(button => button.attributes.includes('aria-pressed="true"')).map(button => button.text)).toEqual([expected[index]]);
      expect(buttons[0].attributes).toContain('aria-pressed="false"');
      expect(buttons.find(button => button.text === expected[index])?.attributes).toContain('tabindex="0"');
    });
  });

  it('未选时每维全部选中，保留每维一个键盘入口', () => {
    const markup = render();
    for (const group of groups) {
      const buttons = rowOptions(markup, group.name!);
      expect(buttons.filter(button => button.attributes.includes('aria-pressed="true"')).map(button => button.text)).toEqual(['全部']);
      expect(buttons.filter(button => button.attributes.includes('tabindex="0"')).map(button => button.text)).toEqual(['全部']);
    }
  });

  it('仅渲染提供的五维，不给其他作品类型补造状态和画风', () => {
    const markup = render({}, groups.slice(0, 5));
    expect(markup.match(/role="group"/g)).toHaveLength(5);
    expect(markup).not.toContain('aria-label="连载状态"');
    expect(markup).not.toContain('aria-label="画风"');
  });

  it('已选摘要保留逐项移除和重置入口，无选择时不显示多余重置', () => {
    const markup = render({ setting: 'setting_52', gender: '0' });
    expect(markup).toContain('aria-label="已选分类"');
    expect(markup).toContain('aria-label="移除合成设定52筛选"');
    expect(markup).toContain('aria-label="移除女频筛选"');
    expect(markup).toContain('重置筛选');
    expect(render()).not.toContain('重置筛选');
  });

  it('加载和错误状态保持可见，已有分类遇错误不会丢失', () => {
    expect(render({}, [], true)).toContain('正在读取剧集分类…');
    expect(render({}, [], false)).toContain('当前类型暂未提供分类');
    const markup = render({}, groups, false, '合成接口错误');
    expect(markup).toContain('已保留最近分类。');
    expect(markup).toContain('合成接口错误');
    expect(markup).toContain('重试');
    expect(markup.match(/role="group"/g)).toHaveLength(7);
  });
});

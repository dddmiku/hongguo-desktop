import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Settings as Preferences } from '../../shared/contracts';
import Settings from './Settings';

const settings: Preferences = {
  theme: 'dark', quality: 'auto', rate: 1, autoplay: true, volume: .8,
  cacheGB: 4, closeToTray: true, bossKey: 'CommandOrControl+Shift+B',
  proxyMode: 'direct', contentGender: 'all',
};

function render(contentGender: Preferences['contentGender']) {
  return renderToStaticMarkup(createElement(Settings, {
    settings: { ...settings, contentGender }, onChange: vi.fn(), notify: vi.fn(),
  }));
}

describe('设置页内容偏好', () => {
  it('提供全部、男频、女频三选一，并准确标记当前选择', () => {
    for (const [selected, labels] of [
      ['all', [true, false, false]],
      ['male', [false, true, false]],
      ['female', [false, false, true]],
    ] as const) {
      const markup = render(selected);
      expect(markup).toContain('内容偏好');
      const start = markup.indexOf('aria-label="内容受众偏好"');
      expect(start).toBeGreaterThan(-1);
      const group = markup.slice(start, markup.indexOf('</section>', start));
      const radios = Array.from(group.matchAll(/<button\b([^>]*)>([\s\S]*?)<\/button>/g), match => ({
        attributes: match[1], text: match[2].replace(/<[^>]+>/g, ''),
      }));
      expect(radios).toHaveLength(3);
      ['全部', '男频', '女频'].forEach((label, index) => {
        expect(radios[index].text).toContain(label);
        expect(radios[index].attributes.includes('aria-checked="true"')).toBe(labels[index]);
      });
    }
  });

  it('默认选中全部时明确说明不限受众', () => {
    const markup = render('all');
    expect(markup).toContain('当前展示全部受众');
    expect(markup).toContain('探索片库仍可单独切换筛选');
  });
});

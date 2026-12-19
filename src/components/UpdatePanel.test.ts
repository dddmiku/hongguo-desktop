import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { UpdateInfo } from '../../shared/contracts';
import { UpdateCard, UpdateProgress } from './UpdatePanel';

const base: UpdateInfo = {
  available: true, version: '2.0.0', notes: '更新说明',
  url: 'https://github.com/ddmiku/hongguo-desktop/releases/download/v2.0.0/hongguo-2.0.0-setup.exe',
  sha256: 'a'.repeat(64), size: 268 * 1024 * 1024,
};
const hot = {
  protocol: 1, version: '2.0.0',
  url: 'https://github.com/ddmiku/hongguo-desktop/releases/download/v2.0.0/hongguo-hot-2.0.0.zip',
  sha256: 'b'.repeat(64), size: 8 * 1024 * 1024,
};

describe('更新卡片渲染', () => {
  it('可热更新时同时显示小体积热更新与完整安装包入口', () => {
    const markup = renderToStaticMarkup(createElement(UpdateCard, {
      update: { ...base, hot }, downloadMode: null, onDownload: vi.fn(),
    }));
    expect(markup).toContain('可热更新');
    expect(markup).toContain('8.0 MB');
    expect(markup).toContain('下载热更新');
    expect(markup).toContain('下载完整安装包');
    expect(markup.match(/<button/g)).toHaveLength(2);
  });

  it('运行组件不兼容时只给出完整安装包按钮并说明原因', () => {
    const markup = renderToStaticMarkup(createElement(UpdateCard, {
      update: { ...base, fullRequired: true, fullReason: '本次更新包含运行组件变化，必须下载完整安装包进行更新。' },
      downloadMode: null, onDownload: vi.fn(),
    }));
    expect(markup).toContain('必须下载完整安装包进行更新');
    expect(markup).not.toContain('下载热更新');
    expect(markup.match(/<button/g)).toHaveLength(1);
  });

  it('热更新任务显示重启提示与进度', () => {
    const markup = renderToStaticMarkup(createElement(UpdateProgress, {
      task: { phase: 'done', downloaded: 1, total: 1, hot: true },
    }));
    expect(markup).toContain('热更新已准备好，重启后生效');
    expect(markup).toContain('<progress');
  });
});

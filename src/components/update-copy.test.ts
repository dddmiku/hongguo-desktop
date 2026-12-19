import { describe, expect, it } from 'vitest';
import type { UpdateInfo } from '../../shared/contracts';
import { fullUpdateRequest, updateFullButtonLabel, updateMode, updateProgressLabel, updateSummary } from './update-copy';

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

describe('更新文案与下载模式', () => {
  it('可热更新时突出小体积增量包，并保留完整安装包入口', () => {
    const info = { ...base, hot };
    expect(updateMode(info)).toBe('hot');
    expect(updateSummary(info)).toContain('只需下载约 8.0 MB');
    expect(updateSummary(info)).toContain('重启即可生效');
    expect(updateFullButtonLabel(info)).toContain('下载完整安装包');
    expect(updateFullButtonLabel(info)).toContain('268.0 MB');
    expect(fullUpdateRequest(info).hot).toBeUndefined();
  });

  it('不能热更新时明确要求下载完整安装包', () => {
    const info = { ...base, fullRequired: true, fullReason: '本次更新包含运行组件变化，必须下载完整安装包进行更新。' };
    expect(updateMode(info)).toBe('full-required');
    expect(updateSummary(info)).toBe('本次更新包含运行组件变化，必须下载完整安装包进行更新。完整安装包约 268.0 MB。');
    expect(updateFullButtonLabel(info)).toBe('下载完整安装包');
    expect(fullUpdateRequest(info)).toBe(info);
  });

  it('旧更新清单没有体积信息时仍显示普通完整包文案', () => {
    const info = { ...base, size: undefined };
    expect(updateMode(info)).toBe('full');
    expect(updateSummary(info)).toBe('有新版本可供下载。');
  });

  it('区分热更新与完整包的任务状态', () => {
    expect(updateProgressLabel({ phase: 'downloading', downloaded: 1, total: 2, hot: true })).toBe('正在下载热更新');
    expect(updateProgressLabel({ phase: 'done', downloaded: 1, total: 1, hot: true })).toBe('热更新已准备好，重启后生效');
    expect(updateProgressLabel({ phase: 'error', downloaded: 0, total: 0, hot: true })).toBe('热更新失败');
    expect(updateProgressLabel({ phase: 'downloading', downloaded: 1, total: 2 })).toBe('正在下载更新');
    expect(updateProgressLabel({ phase: 'done', downloaded: 1, total: 1 })).toBe('下载完成');
  });
});

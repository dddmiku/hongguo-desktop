/**
 * PC 主界面渲染进程丢失后的恢复回归。参考 main.ts 的 boot:ready 和 Electron WebContents 事件。
 * 假窗口发送导航、启动确认和进程退出事件 → 验证只重载本地入口、限次、关闭和错误隔离。
 * 运行：node node_modules/vitest/vitest.mjs run electron/renderer-recovery.test.ts；仅 Node / Vitest，无设备或网络。
 */
import { EventEmitter } from 'node:events';
import path from 'node:path';
import type { BrowserWindow, RenderProcessGoneDetails } from 'electron';
import { describe, expect, it, vi } from 'vitest';
import { attachRendererRecovery, type RendererRecoveryEvent } from './renderer-recovery';

const entryFile = path.resolve('dist', 'index.html');
function fixture() {
  const state = { quitting: false, closed: false, destroyed: false, crashed: false, ms: 0 };
  const contents = Object.assign(new EventEmitter(), {
    isDestroyed: () => state.destroyed, isCrashed: () => state.crashed,
  });
  const loadFile = vi.fn(async (_file: string) => {});
  const owner = { webContents: contents, isDestroyed: () => state.closed, loadFile } as unknown as BrowserWindow;
  const onEvent = vi.fn<(event: RendererRecoveryEvent) => void>();
  const recovery = attachRendererRecovery(owner, {
    entryFile, isQuitting: () => state.quitting, onEvent, now: () => state.ms,
  });
  const ready = () => { state.crashed = false; recovery.markReady(); };
  const lost = (reason: RenderProcessGoneDetails['reason']) => {
    state.crashed = true;
    contents.emit('render-process-gone', {}, { reason, exitCode: 99, context: 'private' });
  };
  return { state, contents, loadFile, onEvent, recovery, ready, lost };
}

describe('主界面进程恢复', () => {
  it.each(['crashed', 'oom'] as const)('已启动界面 %s 后只打开固定入口，重新确认后才记录成功', async reason => {
    const f = fixture();
    f.ready(); f.lost(reason);
    await Promise.resolve();
    expect(f.loadFile).toHaveBeenCalledExactlyOnceWith(entryFile);
    f.contents.emit('did-finish-load');
    f.recovery.markReady(); // 进程仍是 crashed，旧确认不能被接受。
    expect(f.onEvent.mock.calls).toEqual([[reason], ['reload']]);
    f.ready(); f.ready();
    expect(f.onEvent.mock.calls).toEqual([[reason], ['reload'], ['recovered']]);
  });

  it('首次确认前的崩溃不自动重载、也不代替热启动确认', () => {
    const f = fixture();
    f.contents.emit('did-finish-load'); f.lost('crashed');
    expect(f.onEvent.mock.calls).toEqual([['crashed']]);
    expect(f.loadFile).not.toHaveBeenCalled();
  });

  it.each(['clean-exit', 'killed', 'abnormal-exit', 'memory-eviction', 'launch-failed', 'integrity-failure'] as const)(
    '非明确崩溃 %s 静默且作废上次启动确认', reason => {
      const f = fixture(); f.ready(); f.lost(reason);
      expect(f.onEvent).not.toHaveBeenCalled();
      f.lost('crashed'); expect(f.loadFile).not.toHaveBeenCalled();
    },
  );

  it('主文档导航作废确认，页内导航和子帧不影响恢复资格', () => {
    const f = fixture(); f.ready();
    f.contents.emit('did-start-navigation', { isMainFrame: true, isSameDocument: false });
    f.lost('oom'); expect(f.loadFile).not.toHaveBeenCalled();
    f.ready();
    f.contents.emit('did-start-navigation', { isMainFrame: false, isSameDocument: false });
    f.contents.emit('did-start-navigation', { isMainFrame: true, isSameDocument: true });
    f.lost('crashed'); expect(f.loadFile).toHaveBeenCalledOnce();
  });

  it('自动重载页再次崩溃时只提示一次，迟到的加载拒绝不重复告警', async () => {
    const f = fixture();
    let reject!: (reason: Error) => void;
    f.loadFile.mockImplementationOnce(() => new Promise<void>((_, fail) => { reject = fail; }));
    f.ready(); f.lost('oom'); f.lost('crashed'); f.lost('oom');
    reject(new Error('private'));
    await Promise.resolve();
    expect(f.loadFile).toHaveBeenCalledOnce();
    expect(f.onEvent.mock.calls).toEqual([['oom'], ['reload'], ['crashed'], ['blocked'], ['oom']]);
  });

  it('从恢复界面就绪起算五分钟，重复确认不延长冷却', () => {
    const f = fixture(); f.ready(); f.lost('crashed');
    f.state.ms = 9_000; f.ready();
    f.state.ms += 299_999; f.ready(); f.lost('oom');
    expect(f.loadFile).toHaveBeenCalledOnce();
    expect(f.onEvent).toHaveBeenLastCalledWith('blocked');
    f.ready(); f.state.ms++; f.lost('crashed');
    expect(f.loadFile).toHaveBeenCalledTimes(2);
  });

  it.each(['closed', 'destroyed', 'quitting'] as const)('%s 状态不重载，不回调', flag => {
    const f = fixture(); f.ready(); f.state[flag] = true; f.lost('crashed');
    expect(f.loadFile).not.toHaveBeenCalled(); expect(f.onEvent).not.toHaveBeenCalled();
  });

  it('已销毁窗口绑定时不再读取失效的 webContents', () => {
    const owner = {
      isDestroyed: () => true,
      get webContents(): never { throw new Error('window disposed'); },
      loadFile: vi.fn(),
    };
    const recovery = attachRendererRecovery(owner, { entryFile, isQuitting: () => false });
    recovery.markReady(); recovery.dispose();
    expect(owner.loadFile).not.toHaveBeenCalled();
  });

  it('新文档已确认时，旧加载的迟到异常不得覆盖恢复结果', async () => {
    const f = fixture(); f.ready();
    f.loadFile.mockRejectedValueOnce(new Error('private')); f.lost('oom');
    f.contents.emit('did-start-navigation', { isMainFrame: true, isSameDocument: false });
    f.ready(); await Promise.resolve();
    expect(f.onEvent.mock.calls).toEqual([['oom'], ['reload'], ['recovered']]);
  });

  it('恢复加载期间用户结束进程，不提示失败且不重启', async () => {
    const f = fixture(); f.ready();
    f.loadFile.mockRejectedValueOnce(new Error('private')); f.lost('oom'); f.lost('killed');
    await Promise.resolve();
    expect(f.loadFile).toHaveBeenCalledOnce();
    expect(f.onEvent.mock.calls).toEqual([['oom'], ['reload']]);
  });

  it.each(['throw', 'reject'])('加载 %s 后不重试、不泄漏异常内容', async failure => {
    const f = fixture();
    f.loadFile.mockImplementationOnce(() => {
      if (failure === 'throw') throw new Error('private');
      return Promise.reject(new Error('private'));
    });
    f.ready(); f.lost('oom'); await Promise.resolve(); f.ready();
    expect(f.loadFile).toHaveBeenCalledOnce();
    expect(f.onEvent.mock.calls).toEqual([['oom'], ['reload'], ['failed']]);
  });

  it('关闭时解绑监听，不处理已失效的加载失败', async () => {
    const f = fixture(); f.ready();
    f.loadFile.mockRejectedValueOnce(new Error('private')); f.lost('crashed');
    f.contents.emit('destroyed'); f.recovery.dispose(); f.ready(); f.lost('oom');
    await Promise.resolve();
    expect(f.contents.eventNames()).toEqual([]);
    expect(f.onEvent.mock.calls).toEqual([['crashed'], ['reload']]);
    expect(f.loadFile).toHaveBeenCalledOnce();
  });

  it('诊断回调异常不阻断恢复；回调中开始退出不能再加载', () => {
    const f = fixture(); f.onEvent.mockImplementation(() => { throw new Error('private'); });
    f.ready(); f.lost('oom'); expect(f.loadFile).toHaveBeenCalledOnce();
    const quitting = fixture(); quitting.onEvent.mockImplementation(() => { quitting.state.quitting = true; });
    quitting.ready(); quitting.lost('crashed'); expect(quitting.loadFile).not.toHaveBeenCalled();
  });
});

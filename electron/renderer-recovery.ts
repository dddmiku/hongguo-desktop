/**
 * 红果 PC 主界面进程丢失恢复。参考 main.ts 的 boot:ready 确认与 Electron WebContents 生命周期。
 * 确认主文档就绪 → 仅崩溃或内存不足时重开本地入口 → 等待新界面确认 → 短期内阻断再次重载。
 * 调用方提供主窗口、固定入口、退出标志及可选诊断和毫秒时钟；不保存地址、播放状态或原始异常。
 */
import type { BrowserWindow, RenderProcessGoneDetails, WebContentsDidStartNavigationEventParams } from 'electron';

export type RendererRecoveryEvent = 'crashed' | 'oom' | 'reload' | 'recovered' | 'blocked' | 'failed';
interface RecoveryOptions {
  entryFile: string;
  isQuitting: () => boolean;
  onEvent?: (event: RendererRecoveryEvent) => void;
  now?: () => number;
}

const STABLE_MS = 5 * 60_000;

/** Bind once to the main window; markReady must only be called for its validated boot:ready IPC. */
export function attachRendererRecovery(
  owner: Pick<BrowserWindow, 'webContents' | 'isDestroyed' | 'loadFile'>,
  { entryFile, isQuitting, onEvent, now = () => performance.now() }: RecoveryOptions,
) {
  const contents = owner.isDestroyed() ? undefined : owner.webContents;
  if (!contents || contents.isDestroyed()) return { markReady() {}, dispose() {} };
  let disposed = false, ready = false, warned = false;
  let retryAt = 0;
  let pending: object | undefined;
  const active = () => !disposed && !isQuitting() && !owner.isDestroyed()
    && !contents.isDestroyed() && owner.webContents === contents;
  const report = (event: RendererRecoveryEvent) => {
    try { void Promise.resolve(onEvent?.(event)).catch(() => {}); } catch { /* diagnostics only */ }
  };
  const warnOnce = (event: 'blocked' | 'failed') => {
    if (warned) return;
    warned = true;
    report(event);
  };
  const markReady = () => {
    if (!active() || ready || contents.isCrashed()) return;
    ready = true;
    if (pending) {
      pending = undefined;
      retryAt = now() + STABLE_MS;
      report('recovered');
    }
  };
  const navigating = ({ isMainFrame, isSameDocument }: WebContentsDidStartNavigationEventParams) => {
    if (isMainFrame && !isSameDocument) ready = false;
  };
  const gone = (_event: unknown, { reason }: RenderProcessGoneDetails) => {
    const wasReady = ready, wasRecovering = !!pending;
    ready = false;
    pending = undefined;
    if (!active() || (reason !== 'crashed' && reason !== 'oom')) return;
    report(reason);
    if (!active()) return;
    if (wasRecovering || (wasReady && now() < retryAt)) return warnOnce('blocked');
    if (!wasReady) return; // The loader, not this module, owns unconfirmed hot boots.

    const attempt = pending = {};
    warned = false;
    retryAt = now() + STABLE_MS;
    const failed = () => {
      // A later crash, successful boot or closed window supersedes this load.
      if (pending !== attempt || !active()) return;
      pending = undefined;
      warnOnce('failed');
    };
    report('reload');
    if (active() && pending === attempt) {
      try { void owner.loadFile(entryFile).catch(failed); } catch { failed(); }
    }
  };
  const dispose = () => {
    if (disposed) return;
    disposed = true;
    pending = undefined;
    contents.off('render-process-gone', gone);
    contents.off('did-start-navigation', navigating);
    contents.off('destroyed', dispose);
  };
  contents.on('render-process-gone', gone);
  contents.on('did-start-navigation', navigating);
  contents.once('destroyed', dispose);
  return { markReady, dispose };
}

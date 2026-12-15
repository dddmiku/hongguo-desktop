import { describe, expect, it, vi } from 'vitest';
import { applyProxyMode, proxyConfig } from './proxy';

describe('桌面网络模式', () => {
  it('直连模式不使用系统代理，系统模式保留本机回环直连', () => {
    expect(proxyConfig('direct')).toEqual({ mode: 'direct' });
    expect(proxyConfig('system')).toEqual({ mode: 'system', proxyBypassRules: '<local>' });
  });

  it('切换模式先更新代理，再关闭旧连接', async () => {
    const calls: string[] = [];
    const ses = {
      setProxy: vi.fn(async () => { calls.push('setProxy'); }),
      closeAllConnections: vi.fn(async () => { calls.push('close'); }),
    };
    await applyProxyMode(ses, 'system');
    expect(calls).toEqual(['setProxy', 'close']);
    expect(ses.setProxy).toHaveBeenCalledWith({ mode: 'system', proxyBypassRules: '<local>' });
  });
});

import type { ProxyConfig, Session } from 'electron';
import type { ProxyMode } from '../shared/contracts';

const LOCAL_BYPASS = '<local>';

/** Chromium's own network stack (renderer images, update checks, downloads). */
export function proxyConfig(mode: ProxyMode): ProxyConfig {
  return mode === 'system'
    ? { mode: 'system', proxyBypassRules: LOCAL_BYPASS }
    : { mode: 'direct' };
}

/** Apply the mode immediately and drop pooled sockets that used the old route. */
export async function applyProxyMode(
  ses: Pick<Session, 'setProxy' | 'closeAllConnections'>,
  mode: ProxyMode,
): Promise<void> {
  await ses.setProxy(proxyConfig(mode));
  await ses.closeAllConnections();
}

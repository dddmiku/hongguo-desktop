export const HOT_SCHEMA = 1;
export const HOT_PROTOCOL = 1;
export const HOT_MAX_BYTES = 64 * 1024 * 1024;
export const HOT_MAX_UNPACKED_BYTES = 256 * 1024 * 1024;
export const HOT_VERSION_PATTERN = /^\d+(?:\.\d+){1,3}$/;
export const HOT_SHA256_PATTERN = /^[a-f0-9]{64}$/i;
export const HOT_REQUIRED_FILES = ['out/main.cjs', 'out/preload.cjs', 'dist/index.html', 'service/gateway.py', 'assets/icon.png'] as const;

export function newerVersion(version: string, current: string) {
  const next = version.split('.').map(Number), previous = current.split('.').map(Number);
  for (let i = 0; i < Math.max(next.length, previous.length); i++) {
    const difference = (next[i] ?? 0) - (previous[i] ?? 0);
    if (difference) return difference > 0;
  }
  return false;
}

/** Paths are stored in the hot manifest with forward slashes and extracted on Windows. */
export function safeHotRelativePath(name: string) {
  if (typeof name !== 'string' || !name || name.length > 240 || name.includes('\\') || name.includes('\0')) return false;
  const parts = name.split('/');
  return parts.every(part => part.length > 0 && part !== '.' && part !== '..'
    && !/[. ]$/.test(part)
    && !/[<>:"|?*\u0000-\u001f]/.test(part)
    && !/^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(part));
}

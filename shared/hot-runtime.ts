import { createHash } from 'node:crypto';
import packageMetadata from '../package.json';
import runtimeManifest from '../runtime-manifest.json';

/** Identifies the non-hot-updatable runtime: Electron version plus the packaged runtime archive. */
export function hotRuntimeKey(electron: string, runtimeSha256: string) {
  const electronVersion = String(electron);
  const runtimeDigest = String(runtimeSha256).toLowerCase();
  if (!electronVersion || !/^[a-f0-9]{64}$/.test(runtimeDigest)) throw new Error('热更新运行组件标识无效');
  return createHash('sha256')
    .update(`hongguo-hot-runtime-v1\nelectron:${electronVersion}\nruntime:${runtimeDigest}`)
    .digest('hex');
}

export const HOT_RUNTIME_KEY = hotRuntimeKey(packageMetadata.devDependencies.electron, runtimeManifest.sha256);

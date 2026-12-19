import { describe, expect, it } from 'vitest';
import { HOT_RUNTIME_KEY, hotRuntimeKey } from './hot-runtime';
import packageMetadata from '../package.json';
import runtimeManifest from '../runtime-manifest.json';

describe('热更新运行组件标识', () => {
  it('与发布脚本使用同一规范字符串：Electron 版本加运行时归档摘要', () => {
    expect(hotRuntimeKey('45.4.1', '1f985684098dd688fd48bfb4438ee970a478a93f9e0381d735268afd306e91c5'))
      .toBe('9e692d9623a42db3ca0a4ae3477086294c57cd1eeffa947dc8b96045bf56c8d8');
    expect(HOT_RUNTIME_KEY).toBe(hotRuntimeKey(packageMetadata.devDependencies.electron, runtimeManifest.sha256));
  });

  it('拒绝不完整的运行组件摘要', () => {
    expect(() => hotRuntimeKey('45.4.1', 'not-a-digest')).toThrow('运行组件标识无效');
    expect(() => hotRuntimeKey('', 'a'.repeat(64))).toThrow('运行组件标识无效');
  });
});

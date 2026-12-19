/**
 * Electron 主进程构建脚本
 * 参考：hongguo-desktop 1.5.38 的 esbuild 构建入口（2026-12-19）。
 * 流程：
 * 1) 打包 electron/main.ts → out/main.cjs（基础版本主进程）
 * 2) 打包 electron/preload.ts → out/preload.cjs
 * 3) 打包 electron/loader.ts → out/loader.cjs（热更新启动入口）
 * 参数与依赖：需先执行 npm run typecheck 与 vite build；输出目录 out/。
 */
import { build } from 'esbuild';
await build({ entryPoints: ['electron/main.ts'], outfile: 'out/main.cjs', bundle: true, platform: 'node', target: 'node22', format: 'cjs', external: ['electron'], sourcemap: true });
await build({ entryPoints: ['electron/preload.ts'], outfile: 'out/preload.cjs', bundle: true, platform: 'node', target: 'node22', format: 'cjs', external: ['electron'], sourcemap: true });
await build({ entryPoints: ['electron/loader.ts'], outfile: 'out/loader.cjs', bundle: true, platform: 'node', target: 'node22', format: 'cjs', external: ['electron'], sourcemap: true });

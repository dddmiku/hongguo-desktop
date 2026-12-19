import { prepareHotBoot, rollbackHotBoot, type HotBootOptions } from './hot-state';

export interface HotBootRunnerOptions extends HotBootOptions {
  enabled: boolean;
  log?: (message: string, error?: unknown) => void;
}

/**
 * Tries the prepared hot entry and falls back to the previous hot release or
 * the bundled main process if loading throws synchronously.
 */
export function bootHotEntry(stateRoot: string, options: HotBootRunnerOptions,
  load: (activeRoot: string | null) => void) {
  if (!options.enabled) {
    load(null);
    return;
  }
  const log = options.log ?? ((message: string, error?: unknown) => {
    console.error(message, error instanceof Error ? error.message : error ?? '');
  });
  let plan;
  try {
    plan = prepareHotBoot(stateRoot, options);
  } catch (error) {
    log('热更新状态读取失败，使用基础版本', error);
    load(null);
    return;
  }
  let attempts = 0;
  while (plan.activeRoot && plan.pointer && attempts < 2) {
    attempts++;
    const failed = plan.pointer;
    try {
      load(plan.activeRoot);
      return;
    } catch (error) {
      log(`热更新 ${failed.version} 加载失败，正在回退`, error);
      try { rollbackHotBoot(stateRoot, failed, 'load-failed'); } catch {}
      try {
        plan = prepareHotBoot(stateRoot, options);
      } catch (nextError) {
        log('热更新回退状态读取失败，使用基础版本', nextError);
        plan = { stateRoot };
      }
    }
  }
  load(null);
}

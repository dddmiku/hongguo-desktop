import { app } from 'electron';
import path from 'node:path';
import { APP_VERSION } from '../shared/meta';
import { HOT_PROTOCOL } from '../shared/hot';
import { HOT_RUNTIME_KEY } from '../shared/hot-runtime';
import { bootHotEntry } from './hot-boot';

app.setName('红果桌面');
if (process.env.HG_TEST_DATA_DIR) app.setPath('userData', process.env.HG_TEST_DATA_DIR);

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  process.env.HG_SINGLE_INSTANCE_OWNED = '1';
  const baseMain = path.join(__dirname, 'main.cjs');
  if (!app.isPackaged && process.env.HG_HOT_DEV !== '1') {
    delete process.env.HG_HOT_ROOT;
    delete process.env.HG_HOT_STATE_DIR;
    require(baseMain);
  } else {
    const stateRoot = path.join(process.env.HG_TEST_DATA_DIR || app.getPath('userData'), 'hot');
    bootHotEntry(stateRoot, {
      enabled: true,
      baseVersion: APP_VERSION,
      runtimeKey: HOT_RUNTIME_KEY,
      protocol: HOT_PROTOCOL,
    }, activeRoot => {
      if (activeRoot) {
        process.env.HG_HOT_ROOT = activeRoot;
        process.env.HG_HOT_STATE_DIR = stateRoot;
        require(path.join(activeRoot, 'out', 'main.cjs'));
      } else {
        delete process.env.HG_HOT_ROOT;
        delete process.env.HG_HOT_STATE_DIR;
        require(baseMain);
      }
    });
  }
}

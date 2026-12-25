/**
 * 红果桌面预加载桥。参考 shared/contracts.ts 的 NativeBridge。
 * 将前端可见作品 ID 交给主进程校验，返回公开季数；其余 IPC 的参数和生命周期不变。
 * 在 Electron 隔离上下文中加载，依赖 contextBridge / ipcRenderer。
 */
import { contextBridge, ipcRenderer } from 'electron';
import type { NativeBridge, UpdateAnnouncement, UpdateCheckSnapshot, UpdateTask } from '../shared/contracts';
const shutdownCallbacks = new Set<() => Promise<void>>();
ipcRenderer.on('app:flush', () => {
  void Promise.allSettled(Array.from(shutdownCallbacks, callback => Promise.resolve().then(callback)))
    .then(() => ipcRenderer.send('app:flushed'));
});
const bridge:NativeBridge={
  bootReady:()=>ipcRenderer.send('boot:ready'),
  request:(path,options)=>ipcRenderer.invoke('api:request',path,options),
  mediaRequestResult:(path,options)=>ipcRenderer.invoke('media:request',path,options),
  getSettings:()=>ipcRenderer.invoke('settings:get'),saveSettings:value=>ipcRenderer.invoke('settings:save',value),
  getLibrary:()=>ipcRenderer.invoke('library:get'),saveProgress:value=>ipcRenderer.invoke('library:progress',value),
  getHistory:query=>ipcRenderer.invoke('history:query',query),
  historyBadges:items=>ipcRenderer.invoke('history:badges',items),
  seasonSummaries:ids=>ipcRenderer.invoke('catalog:season-summaries',ids),
  toggleFavorite:(series,desired)=>ipcRenderer.invoke('library:favorite',series,desired),removeHistory:id=>ipcRenderer.invoke('library:remove',id),syncLibrary:options=>ipcRenderer.invoke('library:sync',options),
  setOnline:online=>ipcRenderer.invoke('library:online',online),
  recordPlaybackDiagnostics:snapshot=>ipcRenderer.invoke('playback:diagnostics',snapshot),
  window:action=>ipcRenderer.invoke('window:action',action),openExternal:url=>ipcRenderer.invoke('external:open',url),exportDiagnostics:()=>ipcRenderer.invoke('diagnostics:export'),
  checkUpdate:()=>ipcRenderer.invoke('update:check'),downloadUpdate:info=>ipcRenderer.invoke('update:download',info),
  getUpdateState:()=>ipcRenderer.invoke('update:state'),
  onUpdate:callback=>{const listener=(_event:Electron.IpcRendererEvent,task:UpdateTask)=>callback(task);ipcRenderer.on('update:progress',listener);return()=>ipcRenderer.removeListener('update:progress',listener);},
  onUpdateState:callback=>{const listener=(_event:Electron.IpcRendererEvent,state:UpdateCheckSnapshot)=>callback(state);ipcRenderer.on('update:state-changed',listener);return()=>ipcRenderer.removeListener('update:state-changed',listener);},
  onUpdateAnnouncement:callback=>{const listener=(_event:Electron.IpcRendererEvent,announcement:UpdateAnnouncement)=>callback(announcement);ipcRenderer.on('update:announcement',listener);return()=>ipcRenderer.removeListener('update:announcement',listener);},
  onUpdateOpen:callback=>{const listener=()=>callback();ipcRenderer.on('update:open-settings',listener);return()=>ipcRenderer.removeListener('update:open-settings',listener);},
  onVisibility:callback=>{const listener=(_event:Electron.IpcRendererEvent,visible:boolean)=>callback(visible);ipcRenderer.on('window:visibility',listener);return()=>ipcRenderer.removeListener('window:visibility',listener);},
  onShutdown:callback=>{shutdownCallbacks.add(callback);return()=>{shutdownCallbacks.delete(callback);};},
  onLibrary:callback=>{const listener=(_event:Electron.IpcRendererEvent,library:Parameters<typeof callback>[0])=>callback(library);ipcRenderer.on('library:changed',listener);return()=>ipcRenderer.removeListener('library:changed',listener);},
  onSettings:callback=>{const listener=(_event:Electron.IpcRendererEvent,settings:Parameters<typeof callback>[0])=>callback(settings);ipcRenderer.on('settings:changed',listener);return()=>ipcRenderer.removeListener('settings:changed',listener);},
  onSession:callback=>{const listener=(_event:Electron.IpcRendererEvent,session:Parameters<typeof callback>[0])=>callback(session);ipcRenderer.on('session:changed',listener);return()=>ipcRenderer.removeListener('session:changed',listener);}
};
contextBridge.exposeInMainWorld('hongguo',bridge);

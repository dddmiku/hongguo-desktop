/**
 * 红果桌面 Electron 入口。参考既有 catalog / history IPC。
 * 启动本机服务并注册 IPC；季数仅接收 1–20 个数字 ID，去重后交给公开摘要路由；
 * 由 UpdateCheckScheduler 负责定时节流检测更新并向窗口同步状态。
 * 由 loader 加载，依赖 Electron、Supervisor 和现有应用配置。
 */
import { app, BrowserWindow, ipcMain, shell, Tray, Menu, nativeImage, globalShortcut, nativeTheme, dialog, screen, net, protocol, session, Notification } from 'electron';
import path from 'node:path';
import fs from 'node:fs/promises';
import { Store } from './store';
import { Supervisor } from './supervisor';
import { LibrarySyncController,type SyncContext } from './library-sync';
import {HistorySynchronizer,type HistoryCheckpoint,type RemoteHistoryPage} from './history-sync';
import {PlaybackDiagnostics} from './playback-diagnostics';
import {PlaybackTrace} from '../src/playback/PlaybackTrace';
import {sanitizePlaybackTraceSnapshot,type PlaybackTraceSnapshot} from '../shared/playback-diagnostics';
import {normalizeMediaRequestFailure,type MediaRequestResult} from '../shared/media-request';
import { readLegacy } from './migration';
import { createUpdateFetch, readUpdateInfoWithFallback, UpdateInstaller } from './updater';
import { UpdateCheckScheduler } from './update-scheduler';
import {PipWindow} from './pip-window';
import { applyProxyMode } from './proxy';
import type { HistoryItem, HistoryQuery, Library, PlaybackProgress, Series, Session, Settings, UpdateInfo, WatchBadgeQuery } from '../shared/contracts';
import { COVER_PROTOCOL, decodeCoverProxyUrl } from '../shared/cover-url';
import { APP_VERSION } from '../shared/meta';
import { markHotBootOkFromEnv } from './hot-state';
import { attachRendererRecovery,type RendererRecoveryEvent } from './renderer-recovery';

app.setName('红果桌面');
app.setAppUserModelId('dev.dddmiku.hongguo.desktop');
protocol.registerSchemesAsPrivileged([{
  scheme: COVER_PROTOCOL,
  privileges: { standard: true, secure: true, supportFetchAPI: true },
}]);
if(process.env.HG_TEST_DATA_DIR)app.setPath('userData',process.env.HG_TEST_DATA_DIR);
const backgroundQA=!!process.env.HG_TEST_DATA_DIR&&process.env.HG_TEST_BACKGROUND==='1';
const startHidden=backgroundQA||process.argv.includes('--start-hidden');
let window:BrowserWindow, tray:Tray, store:Store, supervisor:Supervisor, quitting=false,currentUid='local';
let coverProtocolInstalled=false;
let identityRevision = 0;
let librarySync:LibrarySyncController;
let historySync:HistorySynchronizer;
let pipWindow:PipWindow;
let playbackDiagnostics:PlaybackDiagnostics;
let updateScheduler:UpdateCheckScheduler;
let backendTrace:PlaybackTrace|undefined;
let rendererRecovery:ReturnType<typeof attachRendererRecovery>|undefined;
let settingsSaveQueue:Promise<unknown>=Promise.resolve();
const bootStartedAtMs=Date.now();let rendererContextGeneration=0;
const savePlaybackSnapshot=(snapshot:PlaybackTraceSnapshot,observer:'renderer'|'main')=>{
  const safe=sanitizePlaybackTraceSnapshot(snapshot);
  if(!safe||!playbackDiagnostics)return Promise.resolve(false);
  const receivedAtMs=Date.now();
  return playbackDiagnostics.appendSnapshot({v:1,events:safe.events.map(event=>({...event,observer,receivedAtMs,bootStartedAtMs,contextGeneration:observer==='renderer'?rendererContextGeneration:0}))});
};
const recordBackendDiagnostic=(input:unknown)=>{backendTrace?.record(input);void backendTrace?.flush().catch(()=>{});};
const favoriteWrites=new Map<string,Promise<Library>>();
const favoriteRevisions=new Map<string,number>();
let historyCheckpoints:Record<string,HistoryCheckpoint>=Object.create(null);
let historyCheckpointWrite=Promise.resolve();
const emitLibrary=()=>{if(window&&!window.isDestroyed())window.webContents.send('library:changed',store.library(currentUid));};
const localHistory=(uid:string)=>{
  const items:HistoryItem[]=[];let cursor:string|null=null;
  do{const page=store.historyPage(uid,{limit:100,...(cursor?{cursor}:{})});items.push(...page.items);cursor=page.nextCursor;}while(cursor);
  return items;
};
async function readHistoryCheckpoints(file:string){
  try{
    if((await fs.stat(file)).size>1024*1024)return;
    const value=JSON.parse(await fs.readFile(file,'utf8'));
    if(value?.schema!==1||!value.accounts||typeof value.accounts!=='object'||Array.isArray(value.accounts))return;
    for(const [uid,entry]of Object.entries(value.accounts)){
      const item=entry as Partial<HistoryCheckpoint>|null;
      if(item&&typeof item.complete==='boolean'&&Number.isSafeInteger(item.count)&&item.count!>=0&&Number.isSafeInteger(item.remoteTotal)&&item.remoteTotal!>=0){
        historyCheckpoints[uid]={complete:item.complete,count:item.count!,remoteTotal:item.remoteTotal!};
      }
    }
  }catch{} // A missing or invalid checkpoint requires a full baseline, never deletes history.
}
const retries=new Map<string,{attempt:number;next:number}>();
const liveWrites=new Map<string,number>();
let pumping=false;
let initializedLibraryRevision:number|undefined;
const ensureInitialLibrarySync=()=>{
  if(currentUid==='local'||quitting||initializedLibraryRevision===identityRevision)return;
  initializedLibraryRevision=identityRevision;void librarySync.request().catch(()=>{});
};
const activeAppRoot=()=>process.env.HG_HOT_ROOT||app.getAppPath();
function windowIcon(){return nativeImage.createFromPath(path.join(activeAppRoot(),'assets','icon.png'));}
function setBossKey(settings:Settings){globalShortcut.unregisterAll();if(settings.bossKey){const ok=globalShortcut.register(settings.bossKey,()=>{if(window.isVisible()&&window.isFocused())window.hide();else{window.show();window.focus();}});if(!ok)throw new Error('老板键已被其他程序占用，请换一组快捷键');}}
function assertSender(event:Electron.IpcMainInvokeEvent){if(event.sender!==window.webContents)throw new Error('无效请求来源');}
const allowed=/^\/(health|catalog\/(home|search(?:\/suggestions)?|rank|browse|filters|comments|danmaku|series\/\d+(?:\/(next-season|seasons|enrichment))?)|account\/(session|send-code|login|logout|history|favorites|progress|favorite|mfa\/(send|verify)|qr(?:\/[a-f0-9]{32})?)|media\/(session(?:\/[a-zA-Z0-9_-]+)?|cache(?:\/(clear|settings))?))(\?[^\r\n#]*)?$/;
function handle(channel:string,run:(...args:any[])=>unknown){ipcMain.handle(channel,(event,...args)=>{assertSender(event);return run(...args);});}
async function refreshIdentity(){try{const s=await supervisor.request<Session>('/account/session');const uid=s.loggedIn?s.uid:'local';if(uid!==currentUid){currentUid=uid;identityRevision++;historySync?.reset();librarySync.setAccount(uid);emitLibrary();}if(window&&!window.isDestroyed())window.webContents.send('session:changed',s);return s;}catch{return null;}}
async function migrateLegacy(data:string){
  if(process.env.HG_TEST_DATA_DIR)return;
  const marker=path.join(data,'migration.json');try{await fs.access(marker);return;}catch{}
  const old=await readLegacy(path.join(app.getPath('appData'),'cn.guoban.desktop-companion'),path.join(process.env.LOCALAPPDATA||path.join(app.getPath('home'),'AppData','Local'),'cn.guoban.desktop-companion'));
  if(!old.source)return;
  let uid='local';if(old.session){const result=await supervisor.request<Session>('/account/import',{method:'POST',body:{session:old.session}});if(result.loggedIn)uid=result.uid;}
  const existing=store.library(uid);await store.merge(uid,[...existing.history,...old.library.history.map(i=>({...i,uid}))],[...existing.favorites,...old.library.favorites]);
  if(old.settings)await store.saveSettings(old.settings);
  if(window&&!window.isDestroyed())window.webContents.send('settings:changed',store.settings());
  await fs.writeFile(marker,JSON.stringify({version:1,at:new Date().toISOString(),history:old.library.history.length,favorites:old.library.favorites.length}),'utf8');
}
async function loadLibrary({uid,isCurrent}:SyncContext){
  await refreshIdentity();const warnings:string[]=[];
  if(!isCurrent()||uid==='local')return {library:store.library(currentUid),warnings};
  const favoriteRevision=favoriteRevisions.get(uid)||0;
  const [history,favorites]=await Promise.allSettled([
    historySync.run({uid,isCurrent,canContinue:()=>librarySync.available&&!quitting}),
    supervisor.request<{items:Series[]}>('/account/favorites?expectedUid='+encodeURIComponent(uid)),
  ]);
  if(!isCurrent())return {library:store.library(currentUid),warnings:['账号已切换，已丢弃上次同步结果']};
  if(history.status==='fulfilled')warnings.push(...history.value);
  else warnings.push('云端历史暂时不可用，已保留本机记录');
  if(favorites.status==='rejected')warnings.push('云端收藏暂时不可用，已保留本机收藏');
  const library=await store.merge(uid,[],favorites.status==='fulfilled'&&(favoriteRevisions.get(uid)||0)===favoriteRevision?favorites.value.items:null);
  return isCurrent()?{library,warnings}:{library:store.library(currentUid),warnings:['账号已切换，已保留当前账号记录']};
}
async function pump(){
  if(pumping||quitting)return;pumping=true;
  try{for(const item of store.pending(currentUid)){
    const id=item.uid+':'+item.series.id,p=retries.get(id)||{attempt:0,next:0};
    if(item.uid!==currentUid||Date.now()<p.next)continue;
    const intent=liveWrites.get(id)===item.watchedAt?'active':'replay';liveWrites.delete(id);
    try{await supervisor.request('/account/progress',{method:'POST',body:{series:item.series,episode:item.episode,position:item.position,duration:item.duration,watchedAt:item.watchedAt,expectedUid:item.uid,intent}});await store.acknowledge(item);retries.delete(id);}
    catch{p.attempt++;p.next=Date.now()+Math.min(60000,5000*2**Math.min(p.attempt,4));retries.set(id,p);}
  }}finally{pumping=false;}
}
async function boot(){
  const appRoot=activeAppRoot();
  const root=process.env.HG_HOT_ROOT?path.join(appRoot,'service'):app.isPackaged?path.join(process.resourcesPath,'service'):path.join(appRoot,'service');
  const runtime=app.isPackaged?path.join(process.resourcesPath,'runtime'):path.join(app.getAppPath(),'runtime');
  const data=process.env.HG_TEST_DATA_DIR||app.getPath('userData');await fs.mkdir(data,{recursive:true});
  store=new Store(path.join(data,'library.json'));await store.load();
  playbackDiagnostics=new PlaybackDiagnostics(data);
  backendTrace=new PlaybackTrace({sink:snapshot=>savePlaybackSnapshot(snapshot,'main').then(()=>{})});
  supervisor=new Supervisor(root,runtime,data,{proxyMode:store.settings().proxyMode,diagnostic:event=>recordBackendDiagnostic({...event,observer:'main'})});
  await applyProxyMode(session.defaultSession, store.settings().proxyMode);
  if (!coverProtocolInstalled) {
    coverProtocolInstalled = true;
    protocol.handle(COVER_PROTOCOL, async request => {
      const source = decodeCoverProxyUrl(request.url);
      if (!source) return new Response(null, { status: 404 });
      try {
        const image = await supervisor.coverImage(source);
        return new Response(Buffer.from(image.body), {
          status: 200,
          headers: {
            'Content-Type': image.contentType,
            'Content-Length': String(image.body.byteLength),
            'Cache-Control': 'private, max-age=86400',
            'X-Content-Type-Options': 'nosniff',
          },
        });
      } catch {
        return new Response(null, { status: 502, headers: { 'Cache-Control': 'no-store' } });
      }
    });
  }
  librarySync=new LibrarySyncController({load:loadLibrary,library:()=>store.library(currentUid),publish:()=>emitLibrary()});
  const checkpointFile=path.join(data,'history-sync.json');await readHistoryCheckpoints(checkpointFile);
  historySync=new HistorySynchronizer({
    read:(uid,cursor)=>supervisor.request<RemoteHistoryPage>('/account/history?limit=100&refresh=true&expectedUid='+encodeURIComponent(uid)+(cursor?'&cursor='+encodeURIComponent(cursor):'')),
    local:localHistory,merge:(uid,items)=>store.merge(uid,items,null),publish:emitLibrary,
    checkpoint:uid=>historyCheckpoints[uid],
    saveCheckpoint:async(uid,value)=>{
      if(JSON.stringify(historyCheckpoints[uid])===JSON.stringify(value))return;
      historyCheckpoints[uid]=value;
      const raw=JSON.stringify({schema:1,accounts:historyCheckpoints});
      historyCheckpointWrite=historyCheckpointWrite.catch(()=>{}).then(async()=>{await fs.writeFile(checkpointFile+'.part',raw,'utf8');await fs.rename(checkpointFile+'.part',checkpointFile);});
      await historyCheckpointWrite;
    },
  });
  let serviceInitialized=false;
  let serviceInitialization:Promise<void>|undefined;
  function initializeServiceState():Promise<void>{
    if(serviceInitialized)return Promise.resolve();
    if(serviceInitialization)return serviceInitialization;
    const run=(async()=>{
      try{
        await migrateLegacy(data);
        await refreshIdentity();
        ensureInitialLibrarySync();
        serviceInitialized=true;
      }finally{
        serviceInitialization=undefined;
      }
    })();
    serviceInitialization=run;
    return run;
  }
  function reinitializeAfterRestart(){
    void (async()=>{
      if(serviceInitialization){
        try{await serviceInitialization;}catch{}
      }
      if(!serviceInitialized)await initializeServiceState();
    })().catch(()=>{});
  }
  window=new BrowserWindow({width:1440,height:960,minWidth:940,minHeight:640,show:!startHidden,frame:false,title:'红果桌面',backgroundColor:'#101014',icon:windowIcon(),webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true,webSecurity:true,...(backgroundQA?{backgroundThrottling:false,offscreen:true}:{})}});
  let rendererRecoveryNotice=false;
  const showRendererRecoveryNotice=()=>{
    if(!rendererRecoveryNotice||backgroundQA||quitting||!window||window.isDestroyed()||!window.isVisible())return;
    rendererRecoveryNotice=false;
    void dialog.showMessageBox(window,{type:'warning',title:'界面恢复已停止',message:'界面进程反复退出，已暂停自动恢复。请退出并重新打开红果桌面。',buttons:['知道了'],noLink:true}).catch(()=>{rendererRecoveryNotice=true;});
  };
  rendererRecovery=attachRendererRecovery(window,{entryFile:path.join(appRoot,'dist','index.html'),isQuitting:()=>quitting,onEvent:(event:RendererRecoveryEvent)=>{
    recordBackendDiagnostic({stage:'lifecycle',action:event==='recovered'?'recovered':event==='reload'?'retry':'failed',reason:event==='recovered'?'healthy':event==='blocked'?'recovery-budget':'unknown',observer:'main'});
    if(event==='recovered')rendererRecoveryNotice=false;
    else if(event==='blocked'||event==='failed'){rendererRecoveryNotice=true;showRendererRecoveryNotice();}
  }});
  pipWindow=new PipWindow(window,bounds=>screen.getDisplayMatching(bounds).workArea);
  window.webContents.on('did-start-navigation',(_event,_url,isInPlace,isMainFrame)=>{if(isMainFrame&&!isInPlace){rendererContextGeneration++;pipWindow.exit();}});
  if(backgroundQA)window.webContents.setFrameRate(60);
  window.webContents.setWindowOpenHandler(()=>({action:'deny'}));window.webContents.on('will-navigate',(e)=>e.preventDefault());
  window.on('close',event=>{if(!quitting&&store.settings().closeToTray){event.preventDefault();window.hide();}});
  const visibility=(visible:boolean)=>{window.webContents.send('window:visibility',visible);};
  window.on('hide',()=>visibility(false));window.on('show',()=>{visibility(true);showRendererRecoveryNotice();});
  window.on('minimize',()=>visibility(false));window.on('restore',()=>{visibility(true);showRendererRecoveryNotice();});
  if(!backgroundQA){tray=new Tray(windowIcon());tray.setToolTip('红果桌面');tray.setContextMenu(Menu.buildFromTemplate([{label:'打开红果桌面',click:()=>{window.show();window.focus();}},{type:'separator'},{label:'退出',click:()=>app.quit()}]));tray.on('double-click',()=>{window.show();window.focus();});}
  handle('api:request',async(route:string,options={})=>{if(typeof route!=='string'||!allowed.test(route)||route.length>3000)throw new Error('无效接口');if(JSON.stringify(options).length>100000)throw new Error('请求内容过大');const result=await supervisor.request(route,options);if(route==='/account/login'||route==='/account/logout'||route==='/account/mfa/verify'||(/^\/account\/qr\/[a-f0-9]{32}$/.test(route)&&(result as {status?:string})?.status==='confirmed')){await refreshIdentity();ensureInitialLibrarySync();}return result;});
  handle('settings:get',()=>store.settings());
  handle('settings:save',(value:Partial<Settings>)=>{
    if(quitting)return Promise.reject(new Error('客户端正在退出'));
    const run=async()=>{
      const old=store.settings();
      const settings=await store.saveSettings(value);
      if(value.bossKey!==undefined&&value.bossKey!==old.bossKey){try{setBossKey(settings);}catch(e){await store.saveSettings({bossKey:old.bossKey});try{setBossKey(old);}catch{}throw e;}}
      nativeTheme.themeSource=settings.theme;
      if(settings.proxyMode!==old.proxyMode){
        try{
          await applyProxyMode(session.defaultSession,settings.proxyMode);
          await supervisor.restart(settings.proxyMode);
        }catch(e){
          await store.saveSettings({proxyMode:old.proxyMode});
          await applyProxyMode(session.defaultSession,old.proxyMode).catch(()=>{});
          await supervisor.restart(old.proxyMode).catch(()=>{});
          reinitializeAfterRestart();
          throw new Error('网络模式切换失败，已恢复之前的设置');
        }
        reinitializeAfterRestart();
      }
      if(value.cacheGB!==undefined)await supervisor.request('/media/cache/settings',{method:'POST',body:{cacheGB:settings.cacheGB}}).catch(()=>{});
      if(value.autoCheckUpdate!==undefined)updateScheduler?.setEnabled(!backgroundQA&&settings.autoCheckUpdate!==false);
      return settings;
    };
    const result=settingsSaveQueue.catch(()=>{}).then(run);
    settingsSaveQueue=result.catch(()=>{});
    return result;
  });
  handle('library:get',()=>store.library(currentUid));
  handle('media:request',async(route:string,options:Record<string,unknown>={}):Promise<MediaRequestResult<unknown>>=>{
    try{
      if(typeof route!=='string'||!/^\/media\/session(?:\/[A-Za-z0-9_-]{1,128})?$/.test(route)||
        !options||typeof options!=='object'||Array.isArray(options)||
        options.method!==undefined&&(typeof options.method!=='string'||!['GET','POST','DELETE'].includes(options.method))||
        options.timeout!==undefined&&(typeof options.timeout!=='number'||!Number.isSafeInteger(options.timeout)||options.timeout<=0||options.timeout>180000)||
        JSON.stringify(options).length>100000)throw new Error('无效媒体接口参数');
      return {ok:true,data:await supervisor.request(route,options)};
    }catch(error){return {ok:false,error:normalizeMediaRequestFailure(error)};}
  });
  handle('playback:diagnostics',snapshot=>savePlaybackSnapshot(snapshot,'renderer').then(()=>{}));
  handle('library:progress',async(value:PlaybackProgress)=>{
    const uid=currentUid;
    if(value.expectedUid!==undefined&&value.expectedUid!==uid)throw new Error('账号已切换，已跳过旧播放记录');
    const item=await store.progress(uid,value);
    if(uid!=='local'){liveWrites.set(uid+':'+value.series.id,item.watchedAt);void pump();}
  });
  handle('history:query',(query:HistoryQuery={})=>store.historyPage(currentUid,query));
  handle('history:badges',(items:WatchBadgeQuery[])=>store.historyBadges(currentUid,Array.isArray(items)?items:[]));
  handle('catalog:season-summaries', (ids: unknown) => {
    if (!Array.isArray(ids) || !ids.length || ids.length > 20 ||
        !ids.every(id => typeof id === 'string' && /^[0-9]{8,24}$/.test(id))) throw new Error('季数查询参数不正确');
    return supervisor.request('/catalog/season-summaries?ids=' + [...new Set(ids)].join(','), { timeout: 20000 });
  });
  handle('library:favorite',async(series:Series,desired?:boolean)=>{
    if(!series||typeof series.id!=='string'||!/^\d{8,24}$/.test(series.id)||desired!==undefined&&typeof desired!=='boolean')throw new Error('收藏参数不正确');
    const uid=currentUid,revision=identityRevision,key=revision+':'+series.id;
    if(favoriteWrites.has(key))return favoriteWrites.get(key);
    favoriteRevisions.set(uid,(favoriteRevisions.get(uid)||0)+1);
    const action=(async()=>{
      const favorite=typeof desired==='boolean'?desired:!store.library(uid).favorites.some(item=>item.id===series.id);
      if(uid!=='local')await supervisor.request('/account/favorite',{method:'POST',body:{seriesId:series.id,favorite,expectedUid:uid}});
      if(identityRevision!==revision)throw new Error('账号已切换，请在当前账号重新操作');
      await store.favorite(uid,series,favorite);
      if(identityRevision!==revision)throw new Error('账号已切换，请在当前账号重新操作');
      emitLibrary();return store.library(uid);
    })();favoriteWrites.set(key,action);
    try{return await action;}finally{favoriteRevisions.set(uid,(favoriteRevisions.get(uid)||0)+1);if(favoriteWrites.get(key)===action)favoriteWrites.delete(key);}
  });
  handle('library:remove',async(id:string)=>{
    const revision=identityRevision;
    const result=await store.remove(currentUid,id);
    if(identityRevision!==revision)throw new Error('账号已切换，已保留当前账号记录');
    return result;
  });
  handle('library:sync',(options:{background?:boolean}={})=>{if(!options||typeof options!=='object'||options.background!==undefined&&typeof options.background!=='boolean')throw new Error('同步参数不正确');return librarySync.request(!options.background);});
  handle('library:online',(online:boolean)=>{if(typeof online!=='boolean')throw new Error('网络状态不正确');librarySync.setOnline(online);updateScheduler?.setOnline(online);});
  handle('window:action',(action:string)=>{
    if(action==='minimize')window.minimize();
    else if(action==='maximize')window.isMaximized()?window.unmaximize():window.maximize();
    else if(action==='close')window.close();
    else if(action==='quit')app.quit();
    else if(action==='fullscreen')window.setFullScreen(!window.isFullScreen());
    else if(action==='exitfullscreen'){const fullscreen=window.isFullScreen();if(fullscreen)window.setFullScreen(false);return fullscreen;}
    else if(action==='pip')return pipWindow.enter();
    else if(action==='exitpip')return pipWindow.exit();
  });
  handle('external:open',async(url:string)=>{const u=new URL(url);if(u.protocol!=='https:'||!['github.com','gh-proxy.com'].includes(u.hostname))throw new Error('不支持的链接');await shell.openExternal(url);});
  handle('diagnostics:export',async()=>{const source=await supervisor.diagnostics();const choice=await dialog.showSaveDialog(window,{title:'导出诊断',defaultPath:'红果桌面-诊断.jsonl'});if(choice.canceled||!choice.filePath)return '';const events=[...(await playbackDiagnostics.read()),...(await playbackDiagnostics.readLatestFailure())];await fs.writeFile(choice.filePath,(await fs.readFile(source,'utf8'))+'\n'+events.map(event=>JSON.stringify(event)).join('\n'),'utf8');return choice.filePath;});
  const updateFetch = createUpdateFetch(net);
  // 更新元数据先走当前网络设置；直连（或代理）不通时只换另一条线路补查一次，避免更新检测长期失效。
  const updateProxySession = session.fromPartition('update-check-system');
  await applyProxyMode(updateProxySession, 'system').catch(() => {});
  const updateProxyFetch = createUpdateFetch(net, { session: updateProxySession });
  const updateDirectSession = session.fromPartition('update-check-direct');
  await applyProxyMode(updateDirectSession, 'direct').catch(() => {});
  const updateDirectFetch = createUpdateFetch(net, { session: updateDirectSession });
  const updater = new UpdateInstaller(path.join(data, 'updates'), APP_VERSION, task => {
    if (!window.isDestroyed()) window.webContents.send('update:progress', task);
  }, async file => {
    if (window.isDestroyed()) return;
    const confirm = await dialog.showMessageBox(window, { type: 'question', buttons: ['安装并退出', '稍后安装'],
      defaultId: 0, cancelId: 1, title: '更新已准备好', message: '安装包已通过校验。安装时将退出红果桌面。' });
    if (confirm.response === 0 && !quitting) {
      const error = await shell.openPath(file);
      if (error) throw new Error('无法启动安装程序');
      app.quit();
    }
  }, updateFetch, {
    hotRoot: path.join(data, 'hot'),
    confirmRestart: async version => {
      if (window.isDestroyed()) return;
      const confirm = await dialog.showMessageBox(window, { type: 'question', buttons: ['立即重启', '稍后重启'],
        defaultId: 0, cancelId: 1, title: '热更新已准备好', message: `红果桌面 ${version} 的热更新包已通过校验，重启后生效。` });
      if (confirm.response === 0 && !quitting) {
        app.relaunch();
        app.quit();
      }
    },
  });
  let rendererReady = false;
  let pendingUpdateAnnouncement: { info: UpdateInfo; native: boolean } | null = null;
  const announceUpdate = (info: UpdateInfo) => {
    if (backgroundQA || !window || window.isDestroyed()) return;
    const foreground = window.isVisible() && !window.isMinimized() && window.isFocused();
    let nativeShown = false;
    if (!foreground && Notification.isSupported()) {
      try {
        const notice = new Notification({
          title: '红果桌面有新版本',
          body: `${info.version} 已发布，点击查看更新。`,
          icon: windowIcon(),
        });
        notice.on('click', () => {
          if (!window || window.isDestroyed()) return;
          window.show();
          window.focus();
          window.webContents.send('update:open-settings');
        });
        notice.show();
        nativeShown = true;
      } catch {}
    }
    const payload = { info, native: nativeShown };
    if (rendererReady) window.webContents.send('update:announcement', payload);
    else pendingUpdateAnnouncement = payload;
  };
  updateScheduler = new UpdateCheckScheduler({
    stateFile: path.join(data, 'update-check-state.json'),
    currentVersion: APP_VERSION,
    enabled: !backgroundQA && store.settings().autoCheckUpdate !== false,
    fetcher: (current, readOptions) => readUpdateInfoWithFallback(
      current,
      updateFetch,
      store.settings().proxyMode === 'system' ? updateDirectFetch : updateProxyFetch,
      readOptions,
    ),
    isDownloading: () => updater.isDownloading(),
    onChange: state => {
      if (window && !window.isDestroyed()) window.webContents.send('update:state-changed', state);
    },
    onAnnouncement: announceUpdate,
  });
  handle('update:check', () => updateScheduler.checkManual());
  handle('update:state', () => updateScheduler.snapshot());
  handle('update:download', info => updater.download(info));
  ipcMain.on('boot:ready', event => {
    if (window && !window.isDestroyed() && event.sender === window.webContents) {
      markHotBootOkFromEnv();
      rendererRecovery?.markReady();
      rendererReady = true;
      if (pendingUpdateAnnouncement) {
        const pending = pendingUpdateAnnouncement;
        pendingUpdateAnnouncement = null;
        window.webContents.send('update:announcement', pending);
      }
    }
  });
  nativeTheme.themeSource=store.settings().theme;if(!backgroundQA)try{setBossKey(store.settings());}catch{}
  await window.loadFile(path.join(appRoot,'dist','index.html'));
  await updateScheduler.start();
  void supervisor.start().then(()=>initializeServiceState()).catch(()=>{});
  const timer=setInterval(()=>void pump(),5000);timer.unref();
}
function startPrimaryInstance(){
  app.on('second-instance',()=>{if(window){window.show();window.focus();}});
  app.whenReady().then(boot).catch(async(error)=>{if(!startHidden)await dialog.showMessageBox({type:'error',message:'客户端启动失败',detail:String(error.message)});else console.error('客户端启动失败：',String(error.message));app.quit();});
  app.on('before-quit',event=>{if(quitting)return;event.preventDefault();quitting=true;rendererRecovery?.dispose();librarySync?.dispose();historySync?.reset();globalShortcut.unregisterAll();
    const flushRenderer=new Promise<void>(resolve=>{if(!window||window.isDestroyed()){resolve();return;}const listener=(e:Electron.IpcMainEvent)=>{if(e.sender===window.webContents){clearTimeout(timer);ipcMain.removeListener('app:flushed',listener);resolve();}};const timer=setTimeout(()=>{ipcMain.removeListener('app:flushed',listener);resolve();},1500);ipcMain.on('app:flushed',listener);window.webContents.send('app:flush');});
    void flushRenderer.then(()=>updateScheduler?.dispose()).catch(()=>{}).then(()=>store?.flush()).catch(()=>{}).then(()=>supervisor?.stop()).catch(()=>{}).then(()=>backendTrace?.flush()).catch(()=>{}).then(()=>playbackDiagnostics?.flush()).catch(()=>{}).then(()=>historyCheckpointWrite).catch(()=>{}).finally(()=>{
      try{store?.close();}finally{app.quit();}
    }).catch(()=>{});
  });
  app.on('window-all-closed',()=>{if(!store?.settings().closeToTray)app.quit();});
}
if(process.env.HG_SINGLE_INSTANCE_OWNED==='1')startPrimaryInstance();
else if(!app.requestSingleInstanceLock())app.quit();
else{process.env.HG_SINGLE_INSTANCE_OWNED='1';startPrimaryInstance();}

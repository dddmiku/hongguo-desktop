// Real Electron Main/preload/App/SQLite; only Supervisor is replaced with a synthetic cloud.
// No copied account state, real network service, cloud writes, or product build is used.
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {cp,mkdir,rm,writeFile,readFile,lstat,realpath} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import path from 'node:path';

const root=process.cwd(),base=path.join(root,'_work','history-event-sync');
const baseline=process.argv.includes('--baseline'),pagination=process.argv.includes('--pagination'),mode=baseline?'baseline':pagination?'pagination':'current';
const out=path.join(base,mode),fixture=path.join(out,'fixture'),profile=path.join(fixture,'profile');
const source=path.join(base,'baseline-source');
await mkdir(out,{recursive:true});
const existing=await lstat(fixture).catch(error=>{if(error.code==='ENOENT')return null;throw error;});
if(existing){
  if(!existing.isDirectory()||existing.isSymbolicLink()||path.dirname(await realpath(fixture))!==await realpath(out)||JSON.parse(await readFile(path.join(fixture,'qa-owner.json'),'utf8')).kind!=='history-event-sync')throw new Error('Unowned history QA fixture');
  await rm(fixture,{recursive:true,force:true});
}
await mkdir(fixture);await writeFile(path.join(fixture,'qa-owner.json'),JSON.stringify({kind:'history-event-sync'}));
await cp(path.join(baseline?source:root,'dist'),path.join(fixture,'dist'),{recursive:true});
await cp(path.join(root,'assets'),path.join(fixture,'assets'),{recursive:true});
await cp(path.join(baseline?source:path.join(root,'out'),'preload.cjs'),path.join(fixture,'preload.cjs'));
const version=JSON.parse(await readFile(path.join(root,'package.json'),'utf8')).version;
await writeFile(path.join(fixture,'package.json'),JSON.stringify({name:'history-event-sync-qa',version,main:'main.cjs'}));
const supervisor=String.raw`
const started=Date.now(),stamp=Date.now()/1000;
globalThis.__historyEventCloud={uid:'synthetic-event-user',revision:0,idBase:0,total:Number(process.env.HG_QA_HISTORY_TOTAL)||3,pageSize:Number(process.env.HG_QA_HISTORY_PAGE_SIZE)||100,reads:[],favorites:[],writes:[],hold:false,releases:[],failReads:0,failCursor:null,active:0,maxActive:0,catalogReads:0};
const rows=(uid,revision)=>Array.from({length:globalThis.__historyEventCloud.total},(_,index)=>({series:{id:String(99999101+globalThis.__historyEventCloud.idBase+index),title:'事件同步测试剧 '+String(index+1).padStart(3,'0'),cover:'',intro:'合成历史',totalEpisodes:100,tags:[],actors:[]},episode:index===0?revision+1:1,position:10,duration:163,watchedAt:stamp-index*60+(index===0?revision*1000:0),uid}));
export class Supervisor {
 async start(){} async stop(){} async diagnostics(){return '';}
 async request(route,options={}){
  const cloud=globalThis.__historyEventCloud;
  if(route==='/account/session')return{loggedIn:true,uid:cloud.uid,nickname:'隔离测试账号',avatar:'',mobile:''};
  if(route.startsWith('/account/history')){
   const url=new URL('http://synthetic.invalid'+route),uid=cloud.uid,revision=cloud.revision;
   if(url.searchParams.get('expectedUid')!==uid)throw new Error('Synthetic account fence missing');
   const entry={at:Date.now()-started,revision,cursor:url.searchParams.get('cursor'),failed:false,complete:false};cloud.reads.push(entry);cloud.active++;cloud.maxActive=Math.max(cloud.maxActive,cloud.active);
   try{
    if(cloud.hold)await new Promise(resolve=>cloud.releases.push(resolve));
    if(cloud.failReads>0||cloud.failCursor!==null&&entry.cursor===cloud.failCursor){if(cloud.failReads>0)cloud.failReads--;cloud.failCursor=null;entry.failed=true;throw new Error('Synthetic history outage');}
    const list=rows(uid,revision),offset=Number(entry.cursor)||0,end=Math.min(list.length,offset+cloud.pageSize),hasMore=end<list.length;
    entry.complete=true;return{items:list.slice(offset,end),hasMore,nextCursor:hasMore?String(end):null,complete:!hasMore,total:list.length};
   }finally{cloud.active--;entry.finishedAt=Date.now()-started;}
  }
  if(route.startsWith('/account/favorites')){cloud.favorites.push({at:Date.now()-started,revision:cloud.revision});return{items:[]};}
  if(route.startsWith('/account/progress')||route.startsWith('/account/favorite')||options.method&&options.method!=='GET'&&route.startsWith('/account/')){cloud.writes.push({kind:route.split('?')[0],method:options.method});throw new Error('No cloud mutation allowed in history QA');}
  if(route.startsWith('/catalog/')){cloud.catalogReads++;return{items:rows(cloud.uid,0).map(row=>row.series),hasMore:false,cursor:null,filters:{groups:[]}};}
  if(route==='/media/cache')return{bytes:0,entries:0,active:0,limit:4294967296};
  if(route==='/health')return{ok:true,signer:true,version:'fixture'};
  throw new Error('Unexpected isolated history fixture route');
 }
}
`;
await build({entryPoints:[path.join(root,'electron','main.ts')],outfile:path.join(fixture,'main.cjs'),bundle:true,platform:'node',target:'node22',format:'cjs',external:['electron'],plugins:[{name:'history-event-cloud',setup(builder){
  if(baseline){
    builder.onLoad({filter:/electron[\\/]main\.ts$/},async()=>({contents:await readFile(path.join(source,'main.ts'),'utf8'),loader:'ts',resolveDir:path.join(root,'electron')}));
    builder.onLoad({filter:/electron[\\/]library-sync\.ts$/},async()=>({contents:await readFile(path.join(source,'library-sync.ts'),'utf8'),loader:'ts',resolveDir:path.join(root,'electron')}));
  }
  builder.onResolve({filter:/^\.\/supervisor$/},()=>({path:'synthetic-supervisor',namespace:'event-cloud'}));
  builder.onLoad({filter:/.*/,namespace:'event-cloud'},()=>({contents:supervisor,loader:'ts'}));
}}]});
const sourceHash=createHash('sha256').update(await readFile(path.join(fixture,'main.cjs'))).digest('hex');
const rendererHash=createHash('sha256').update(await readFile(path.join(fixture,'dist','index.html'))).digest('hex');
const checks=[],samples=[],errors=[];let instance,page,stage='launch';
const check=(name,ok,detail={})=>{checks.push({name,ok,...detail});console.log(JSON.stringify(checks.at(-1)));if(!ok)process.exitCode=1;};
const cloud=()=>instance.evaluate(()=>{const c=globalThis.__historyEventCloud;return{reads:c.reads,favorites:c.favorites,writes:c.writes,active:c.active,maxActive:c.maxActive,held:c.releases.length,revision:c.revision,catalogReads:c.catalogReads};});
const snapshot=async(name)=>{const state=await cloud(),local=await page.evaluate(async()=>{const lib=await window.hongguo.getLibrary();return{firstEpisode:lib.history[0]?.episode,total:lib.historyTotal,accounts:[...new Set(lib.history.map(item=>item.uid))],home:[...document.querySelectorAll('.discovery-resume small,.continue-card small')].map(node=>node.textContent),history:document.querySelector('.history-card .history-info p')?.textContent,heading:document.querySelector('.content-scroll h1')?.textContent};});const value={name,...state,local};samples.push(value);return value;};
const setRevision=revision=>instance.evaluate((_electron,revision)=>{globalThis.__historyEventCloud.revision=revision;},revision);
const count=async()=>(await cloud()).reads.length;
const pause=async(ms,label)=>{console.log(JSON.stringify({phase:label,waitMs:ms}));await page.waitForTimeout(ms);};
const poll=async(test,timeout=4000)=>{const end=Date.now()+timeout;while(Date.now()<end){if(await test())return true;await page.waitForTimeout(50);}return false;};
const nav=title=>title==='观看历史'?page.locator('.header-tools').getByRole('button',{name:title,exact:true}):page.locator('.top-nav').getByRole('button',{name:title,exact:true});
async function clickSync(title,revision,label){
  await setRevision(revision);const before=await count();await nav(title).click();
  await poll(async()=>await count()>=before+1);await page.waitForTimeout(250);
  const state=await snapshot(label);
  check(`${label}：一次点击恰好一次云历史读取`,state.reads.length===before+1,{before,after:state.reads.length});
  check(`${label}：远端集数写入真实本机片库`,state.local.firstEpisode===revision+1,{expectedEpisode:revision+1,actualEpisode:state.local.firstEpisode});
  if(title==='发现'||title==='为你推荐')check(`${label}：接着看显示更新集数`,state.local.home.some(text=>text.includes(`第 ${revision+1} 集`)),{texts:state.local.home});
  if(title==='观看历史')check(`${label}：历史卡片显示更新集数`,state.local.history?.includes(`第 ${revision+1} 集`),{text:state.local.history});
}
try{
  instance=await electron.launch({args:[fixture],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:profile,HG_TEST_BACKGROUND:'1',HG_QA_HISTORY_TOTAL:pagination?'120':'3',HG_QA_HISTORY_PAGE_SIZE:pagination?'40':'100',TEMP:out,TMP:out},timeout:30000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  stage='startup';await page.waitForSelector('.app-shell');
  const ready=await poll(async()=>await page.evaluate(async expected=>(await window.hongguo.getLibrary()).historyTotal===expected,pagination?120:3),12000);
  if(!ready)throw new Error('Startup synthetic history did not reach local store');
  await page.waitForTimeout(1000);const startup=await snapshot('startup');
  check(pagination?'启动一次同步连续拉齐三页':'启动一次读取，不因首页回调重复同步',startup.reads.length===(pagination?3:1),{historyReads:startup.reads.length});
  check('启动历史进入真实接着看',startup.local.home.some(text=>text.includes('第 1 集')),{texts:startup.local.home});
  if(pagination){
    stage='pagination';
    check('分页不等待5秒计时，三页真实写入SQLite',startup.reads.at(-1).at-startup.reads[0].at<2000&&startup.local.total===120,{firstAt:startup.reads[0].at,lastAt:startup.reads.at(-1).at,total:startup.local.total});
    const before=await count();await instance.evaluate(()=>{const c=globalThis.__historyEventCloud;c.idBase=1000;c.revision=1;c.failCursor='40';});
    await nav('发现').click();await poll(async()=>await count()>=before+2&&(await cloud()).active===0);await page.waitForTimeout(250);
    const failed=await snapshot('pagination-second-page-failed');
    check('后续页失败后保留已收到首批记录',failed.reads.length===before+2&&failed.reads.at(-1).failed&&failed.local.total===160,{before,after:failed.reads.length,total:failed.local.total});
    await pause(35000,'pagination-failure-no-retry-35s');
    check('失败分页超过30秒也不自动重试',await count()===before+2,{before:before+2,after:await count()});
    const retryBefore=await count();await nav('发现').click();await poll(async()=>await page.evaluate(async()=>(await window.hongguo.getLibrary()).historyTotal===240));await page.waitForTimeout(200);
    const recovered=await snapshot('pagination-explicit-retry');
    check('下次点击重拉首批并连续补齐失败分页',recovered.reads.length===retryBefore+3&&recovered.local.total===240,{before:retryBefore,after:recovered.reads.length,total:recovered.local.total});
    const cachedBefore=await count();await nav('发现').click();await page.waitForTimeout(300);
    check('完整且未变化的历史再次点击只检查首批',await count()===cachedBefore+1,{before:cachedBefore,after:await count()});
  }else{
  stage='idle';await setRevision(1);const idleBefore=await count();
  await pause(baseline?18000:35000,baseline?'baseline-real-18s':'real-idle-35s');
  const idle=await snapshot('idle');
  check('停留页面不定时拉云历史',idle.reads.length===idleBefore,{before:idleBefore,after:idle.reads.length,readTimes:idle.reads.map(row=>row.at)});
  check('未点击时保留原本机数据',idle.local.firstEpisode===1,{episode:idle.local.firstEpisode});
  stage='navigation';
  if(baseline){
    await clickSync('发现',2,'已选发现页再次点击');
    await clickSync('发现',3,'紧接着重复点击发现页');
  }else{
    stage='non-user-triggers';const beforePassive=await count();
    await instance.evaluate(({BrowserWindow})=>{const w=BrowserWindow.getAllWindows()[0];w.emit('focus');w.emit('hide');w.emit('show');w.emit('focus');});
    await page.evaluate(()=>{window.__historyQaOnline=false;Object.defineProperty(navigator,'onLine',{configurable:true,get:()=>window.__historyQaOnline});window.dispatchEvent(new Event('offline'));});
    await page.waitForTimeout(150);
    await page.evaluate(()=>{window.__historyQaOnline=true;window.dispatchEvent(new Event('online'));});
    await page.waitForTimeout(500);check('聚焦、隐藏恢复、网络恢复不触发云历史',await count()===beforePassive,{before:beforePassive,after:await count()});
    stage='non-sync-navigation';
    for(const title of ['为你推荐','排行榜','探索片库']){
      const before=await count();await nav(title).click();await page.waitForTimeout(300);await nav(title).click();await page.waitForTimeout(200);
      check(`${title}首次与重复点击均不拉历史`,await count()===before,{before,after:await count()});
    }
    for(const title of ['我的收藏','设置','我的账号']){
      const before=await count();await page.locator('.header-tools').getByRole('button',{name:title,exact:true}).click();await page.waitForTimeout(250);
      check(`${title}不拉云端历史`,await count()===before,{before,after:await count()});
    }
    const beforeDrawer=await count();await page.locator('.header-tools').getByRole('button',{name:'我的片库',exact:true}).click();await page.waitForTimeout(250);
    check('片库抽屉读取本机记录，不拉云端历史',await count()===beforeDrawer,{before:beforeDrawer,after:await count()});
    await page.keyboard.press('Escape');
    const beforeSearch=await count();await page.getByLabel('搜索剧名、演员或关键词').fill('事件同步');await page.getByLabel('搜索剧名、演员或关键词').press('Enter');await page.waitForTimeout(350);
    check('搜索目录不拉云端历史',await count()===beforeSearch,{before:beforeSearch,after:await count()});
    stage='navigation';let revision=1;
    for(const title of ['发现','观看历史']){
      await clickSync(title,++revision,`${title}首次点击`);
      await clickSync(title,++revision,`${title}重复点击`);
    }
    stage='manual-refresh';await setRevision(++revision);const beforeRefresh=await count();await page.locator('.history-page').getByRole('button',{name:'刷新',exact:true}).click();
    await poll(async()=>await count()===beforeRefresh+1);await page.waitForTimeout(250);const manual=await snapshot('manual-refresh');
    check('手动刷新保留一次同步并更新历史卡片',manual.reads.length===beforeRefresh+1&&manual.local.firstEpisode===revision+1&&manual.local.history?.includes(`第 ${revision+1} 集`),{before:beforeRefresh,after:manual.reads.length,episode:manual.local.firstEpisode,text:manual.local.history});
    stage='inflight';const beforeFlight=await count();await setRevision(++revision);
    await instance.evaluate(()=>{globalThis.__historyEventCloud.hold=true;});
    await nav('发现').click();
    if(!await poll(async()=>(await cloud()).held>0))throw new Error('Inflight request was not started');
    for(const title of ['发现','观看历史','发现','观看历史'])await nav(title).click();
    await page.waitForTimeout(200);const held=await snapshot('inflight-held');
    check('在途同步合并连续导航点击',held.reads.length===beforeFlight+1&&held.active===1&&held.maxActive===1,{before:beforeFlight,after:held.reads.length,active:held.active,maxActive:held.maxActive});
    await instance.evaluate(()=>{const c=globalThis.__historyEventCloud;c.hold=false;c.releases.splice(0).forEach(resolve=>resolve());});
    await poll(async()=>await page.evaluate(async()=>(await window.hongguo.getLibrary()).history[0]?.episode)===revision+1);
    await page.waitForTimeout(300);const released=await snapshot('inflight-released');
    check('在途结束不补发重复请求且历史实际更新',released.reads.length===beforeFlight+1&&released.local.firstEpisode===revision+1&&released.local.history?.includes(`第 ${revision+1} 集`),{historyReads:released.reads.length,episode:released.local.firstEpisode,text:released.local.history});
    stage='failure';await instance.evaluate(()=>{globalThis.__historyEventCloud.failReads=1;});
    const beforeFail=await count(),preservedEpisode=revision+1;await setRevision(++revision);await nav('观看历史').click();
    await poll(async()=>await count()===beforeFail+1);await page.waitForTimeout(200);
    const failed=await snapshot('failed');
    check('一次失败仅发一次读取并保留本机记录',failed.reads.length===beforeFail+1&&failed.reads.at(-1)?.failed&&failed.local.firstEpisode===preservedEpisode,{before:beforeFail,after:failed.reads.length,episode:failed.local.firstEpisode});
    await pause(35000,'failed-no-retry-35s');const afterFailure=await snapshot('failure-after-35s');
    check('失败后超过30秒不自动重试',afterFailure.reads.length===beforeFail+1,{before:beforeFail+1,after:afterFailure.reads.length});
    await clickSync('观看历史',++revision,'失败后下一次历史点击');
    stage='immediate-retry';await instance.evaluate(()=>{globalThis.__historyEventCloud.failReads=1;});
    const beforeSecondFail=await count();await nav('观看历史').click();
    await poll(async()=>await count()===beforeSecondFail+1&&(await cloud()).active===0);
    await clickSync('观看历史',++revision,'失败后立即再次点击无需冷却');
  }
  }
  stage='isolation';const final=await snapshot('final');
  const runtime=await instance.evaluate(({app,BrowserWindow,webContents})=>({profile:app.getPath('userData'),hidden:BrowserWindow.getAllWindows().every(w=>!w.isVisible()),muted:webContents.getAllWebContents().every(c=>c.isAudioMuted())}));
  const stored=JSON.parse(await readFile(path.join(profile,'library.json'),'utf8'));
  check('测试档案隔离、窗口静音隐藏、无云端写入',path.resolve(runtime.profile)===path.resolve(profile)&&runtime.hidden&&runtime.muted&&final.writes.length===0&&Object.keys(stored.outbox||{}).length===0,{writes:final.writes.length,outbox:Object.keys(stored.outbox||{}).length});
  check('真实渲染过程无异常',errors.length===0,{errors});stage='complete';
}catch(error){check('事件历史同步验收中断',false,{stage,errorType:error.name,message:String(error.message).slice(0,180)});}
finally{
  const finalCloud=instance?await cloud().catch(()=>null):null;
  if(instance){await instance.evaluate(()=>{const c=globalThis.__historyEventCloud;if(c){c.hold=false;c.releases.splice(0).forEach(resolve=>resolve());}}).catch(()=>{});await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
  await writeFile(path.join(out,'result.json'),JSON.stringify({mode,version,stage,sourceHash,rendererHash,checks,errors,samples,cloud:finalCloud,syntheticCloud:true,realMainPreloadAppStore:true,noProductionAccount:true},null,2));
  if(checks.some(check=>!check.ok))process.exitCode=1;
}

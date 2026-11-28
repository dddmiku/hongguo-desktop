// Real Player/Main/preload with local HLS and an isolated, silent guest profile.
// Compare requests, actual TimeRanges and the UI bar; never read production data.
import {quietElectron as electron} from './quiet-electron.mjs';
import {mkdir,readFile,writeFile,access,readdir,stat} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {createHash} from 'node:crypto';
import {createServer} from 'node:http';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','paused-buffer');
const installed=process.argv.includes('--installed'),packaged=process.argv.includes('--packaged');
const mode=installed?'installed':packaged?'packaged':'source';
const option=(name,fallback)=>process.argv.find(arg=>arg.startsWith(`--${name}=`))?.slice(name.length+3)||fallback;
const rate=Number(option('rate','3')),duration=Number(option('duration','120')),scenario=option('scenario','basic');
const pauseAt=Number(option('pause-at','0.3')),pauseVia=option('pause-via','k'),observeSeconds=Number(option('observe-seconds','12'));
const mediaProfile=option('media-profile','360p');
const label=option('label',`${mode}-${scenario}-${rate}x-${duration}s-${pauseVia}`);
if(![1,3].includes(rate))throw new Error('rate must be 1 or 3');
if(![51,120,163].includes(duration))throw new Error('duration must be 51, 120 or 163');
if(!['basic','late','rate','quality','visibility','combined'].includes(scenario))throw new Error('unknown scenario');
if(!['360p','1080p-high'].includes(mediaProfile))throw new Error('unknown media-profile');
if(!['button','k','space'].includes(pauseVia))throw new Error('pause-via must be button, k or space');
if(!Number.isFinite(pauseAt)||pauseAt<0||pauseAt>=duration-10)throw new Error('invalid pause-at');
if(!Number.isFinite(observeSeconds)||observeSeconds<10||observeSeconds>60)throw new Error('observe-seconds must be between 10 and 60');
await mkdir(work,{recursive:true});
const media=path.join(work,`media-${duration}s${mediaProfile==='360p'?'':'-'+mediaProfile}`);await mkdir(media,{recursive:true});
try{await access(path.join(media,'index.m3u8'));}catch{
  execFileSync(path.join(root,'runtime','ffmpeg.exe'),['-hide_banner','-loglevel','error','-y','-f','lavfi','-i',`testsrc2=size=${mediaProfile==='360p'?'640x360':'1920x1080'}:rate=20`,'-t',String(duration),'-c:v','libx264','-threads','2','-preset','ultrafast','-crf',mediaProfile==='360p'?'23':'18','-pix_fmt','yuv420p','-g','40','-an','-f','hls','-hls_time','2','-hls_list_size','0','-hls_playlist_type','vod','-hls_segment_filename',path.join(media,'seg-%03d.ts'),path.join(media,'index.m3u8')],{windowsHide:true,timeout:120000});
}
const mediaFiles=(await readdir(media)).filter(file=>file.endsWith('.ts'));
const mediaBytes=(await Promise.all(mediaFiles.map(async file=>(await stat(path.join(media,file))).size))).reduce((n,size)=>n+size,0);
const fixture={profile:mediaProfile,duration,mediaBytes,averageMbps:mediaBytes*8/duration/1e6,segments:mediaFiles.length};
console.log(JSON.stringify({fixture}));
const requests=[],checks=[],errors=[],samples=[],gates=[];let instance,page,origin,gateFrom=Infinity,bundle=null,debuggerSession;
const playerScripts=[];
const started=Date.now();
const server=createServer(async(req,res)=>{
  const url=new URL(req.url,'http://fixture.invalid'),match=url.pathname.match(/^\/episode\/(\d+)\/session\/([a-z0-9-]+)\/(index\.m3u8|seg-\d+\.ts)$/);
  if(!match){res.writeHead(404).end();return;}
  const entry={at:Date.now()-started,episode:Number(match[1]),session:match[2],file:match[3],bytes:0,complete:false,aborted:false};requests.push(entry);
  res.on('close',()=>{if(!entry.complete)entry.aborted=true;});
  try{
    const body=await readFile(path.join(media,entry.file));
    if(entry.file.endsWith('.ts')){
      const segment=Number(entry.file.match(/\d+/)[0]);
      if(entry.episode===1&&segment>=gateFrom)await new Promise(resolve=>gates.push(resolve));
      await new Promise(resolve=>setTimeout(resolve,40));
    }
    if(res.destroyed)return;
    res.writeHead(200,{'Access-Control-Allow-Origin':'*','Cache-Control':'no-store','Content-Type':entry.file.endsWith('.ts')?'video/mp2t':'application/vnd.apple.mpegurl'}).end(body);
    entry.complete=true;entry.bytes=body.length;entry.completeAt=Date.now()-started;
  }catch{res.writeHead(404).end();}
});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));origin=`http://127.0.0.1:${server.address().port}`;
const check=(name,ok,detail)=>{checks.push({name,ok,...detail===undefined?{}:{detail}});console.log(JSON.stringify(checks.at(-1)));if(!ok)process.exitCode=1;};
const observe=async(name)=>{
  const state=await page.evaluate(()=>{
    const video=document.querySelector('video[data-active=true]'),bar=document.querySelector('.buffer-bar');
    const ranges=[];if(video)for(let i=0;i<video.buffered.length;i++)ranges.push({start:video.buffered.start(i),end:video.buffered.end(i)});
    return{episode:Number(video?.dataset.episode),time:video?.currentTime,duration:video?.duration,paused:video?.paused,seeking:video?.seeking,ended:video?.ended,width:video?.videoWidth,height:video?.videoHeight,rate:video?.playbackRate,ranges,barPercent:parseFloat(bar?.style.width||'0'),pending:!!document.querySelector('.switch-status'),terminal:!!document.querySelector('.player-error'),frames:window.__pausedBufferFrames||0,visibility:window.__pausedBufferVisibility||[],append:window.__pausedBufferAppend||null};
  });
  const activeRequests=requests.filter(r=>r.episode===state.episode&&r.file.endsWith('.ts'));
  const memory=await instance.evaluate(({app})=>app.getAppMetrics().filter(item=>['Tab','GPU'].includes(item.type)).map(item=>({pid:item.pid,type:item.type,workingSetKB:item.memory.workingSetSize,peakWorkingSetKB:item.memory.peakWorkingSetSize,privateKB:item.memory.privateBytes})));
  const result={name,at:Date.now()-started,...state,segments:activeRequests.length,bytes:activeRequests.reduce((n,r)=>n+r.bytes,0),memory};samples.push(result);return result;
};
try{
  instance=await electron.launch({...(installed||packaged?{executablePath:process.env.HG_QA_EXECUTABLE||path.join(installed?process.env.ProgramFiles:root,installed?'hongguo-desktop':'release/win-unpacked','红果桌面.exe'),args:[]}:{args:['.'],cwd:root}),env:{...process.env,HG_TEST_DATA_DIR:path.join(work,'profile-'+mode),HG_TEST_BACKGROUND:'1',TEMP:work,TMP:work},timeout:60000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  debuggerSession=await page.context().newCDPSession(page);
  debuggerSession.on('Debugger.scriptParsed',event=>{const name=event.url.split(/[\\/]/).at(-1);if(/^Player-[^/]+\.js$/.test(name||''))playerScripts.push({scriptId:event.scriptId,name});});
  await debuggerSession.send('Debugger.enable');
  await page.addInitScript(()=>{
    const assignments=window.__pausedBufferAssignments=[],ids=new WeakMap();let nextId=0;
    const original=Object.assign;
    Object.assign=function(target,...sources){
      const watched=target&&typeof target.maxBufferLength==='number'&&typeof target.maxMaxBufferLength==='number'&&typeof target.backBufferLength==='number';
      const before=watched?{maxBufferLength:target.maxBufferLength,maxMaxBufferLength:target.maxMaxBufferLength,maxBufferSize:target.maxBufferSize,backBufferLength:target.backBufferLength}:null;
      const result=original.call(Object,target,...sources);
      if(watched&&assignments.length<200){
        if(!ids.has(target))ids.set(target,++nextId);
        const video=document.querySelector('video[data-active=true]');
        assignments.push({at:performance.now(),objectId:ids.get(target),before,after:{maxBufferLength:target.maxBufferLength,maxMaxBufferLength:target.maxMaxBufferLength,maxBufferSize:target.maxBufferSize,backBufferLength:target.backBufferLength},paused:video?.paused??null,time:video?.currentTime??null,episode:Number(video?.dataset.episode)||null,quota:window.__pausedBufferAppend?.quota??0});
      }
      return result;
    };
  });
  const actualProfile=await instance.evaluate(({app})=>app.getPath('userData'));
  if(path.resolve(actualProfile)!==path.join(work,'profile-'+mode))throw new Error('QA profile is not isolated');
  await instance.evaluate(({ipcMain},{origin,duration})=>{
    const series={id:'9999999999999997801',title:'暂停缓冲测试剧',cover:'',intro:'合成本地 HLS',totalEpisodes:3,tags:[],actors:[]};
    const detail={series,episodes:[1,2,3].map(index=>({index,vid:String(99997800+index),title:`第 ${index} 集`,duration}))};
    let count=0;const sessions=new Map();globalThis.__pausedBufferAudit={creates:[],trace:[]};
    ipcMain.removeHandler('playback:diagnostics');ipcMain.handle('playback:diagnostics',(_e,snapshot)=>{globalThis.__pausedBufferAudit.trace=snapshot?.events||[];});
    const fixture=(route,options={})=>{
      if(route==='/account/session')return{loggedIn:false,uid:'',nickname:'',avatar:'',mobile:''};
      if(route===`/catalog/series/${series.id}`)return detail;
      if(route.endsWith('/next-season'))return{seriesId:series.id,status:'none'};
      if(route.endsWith('/seasons'))return{seriesId:series.id,status:'single',currentSeason:1,seasons:[],complete:true};
      if(route.startsWith('/catalog/comments'))return{items:[],total:0,cursor:0,hasMore:false};
      if(route.startsWith('/catalog/danmaku'))return{items:[],start:0,end:duration,hasMore:false,seriesId:series.id,vid:detail.episodes[0].vid,source:'mobile'};
      if(route.startsWith('/catalog/filters'))return{groups:[]};
      if(route.startsWith('/catalog/'))return{items:[series],hasMore:false,cursor:null};
      if(route.startsWith('/media/session')){
        if(options.method==='DELETE')return{};
        if(route==='/media/session'){
          globalThis.__pausedBufferAudit.creates.push({episode:options.body.episode,start:options.body.start||0,quality:options.body.quality});
          const id='paused-'+ ++count;
          const s={id,phase:'complete',url:`${origin}/episode/${options.body.episode}/session/${id}/index.m3u8`,duration};sessions.set(s.id,s);return s;
        }
        return sessions.get(route.split('/').at(-1));
      }
      if(route==='/media/cache/settings')return{};
      throw new Error('Unexpected pause-buffer fixture route');
    };
    for(const channel of ['api:request','media:request'])ipcMain.removeHandler(channel);
    ipcMain.handle('api:request',(_e,route,options)=>fixture(route,options));
    ipcMain.handle('media:request',async(_e,route,options)=>({ok:true,data:fixture(route,options)}));
  },{origin,duration});
  await page.waitForSelector('.app-shell');
  await page.evaluate(rate=>window.hongguo.saveSettings({rate,quality:'1080p',autoplay:true,volume:0,danmaku:{enabled:false}}),rate);
  await page.reload();await page.waitForSelector('.app-shell');
  await page.evaluate(()=>{
    const append=window.__pausedBufferAppend={calls:0,acceptedBytes:0,quota:0,errors:[]},original=SourceBuffer.prototype.appendBuffer;
    SourceBuffer.prototype.appendBuffer=function(data){
      append.calls++;
      try{const result=original.call(this,data);append.acceptedBytes+=data.byteLength;return result;}
      catch(error){if(error.name==='QuotaExceededError')append.quota++;if(append.errors.length<20)append.errors.push({name:error.name,bytes:data.byteLength,at:performance.now()});throw error;}
    };
  });
  await page.getByLabel('搜索剧名、演员或关键词').fill('暂停缓冲测试剧');
  await page.getByLabel('搜索剧名、演员或关键词').press('Enter');
  await page.locator('.series-poster-button').first().click();
  await page.getByRole('dialog').getByRole('button',{name:'播放第 1 集',exact:true}).click();
  await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=true]');return v?.videoWidth>0&&!v.paused&&v.currentTime>.3;},undefined,{timeout:20000});
  const loadedPlayer=playerScripts.at(-1);
  if(loadedPlayer){const {scriptSource}=await debuggerSession.send('Debugger.getScriptSource',{scriptId:loadedPlayer.scriptId});bundle={name:loadedPlayer.name,sha256:createHash('sha256').update(scriptSource).digest('hex'),from:'executed-script'};}
  console.log(JSON.stringify({bundle}));
  await page.evaluate(()=>{
    window.__pausedBufferFrames=0;window.__pausedBufferVisibility=[];
    window.hongguo.onVisibility(visible=>window.__pausedBufferVisibility.push(visible));
    for(const video of document.querySelectorAll('video')){
      const frame=()=>{if(video.dataset.active==='true')window.__pausedBufferFrames++;video.requestVideoFrameCallback(frame);};video.requestVideoFrameCallback(frame);
    }
  });
  const playing=await observe('playing');check('真实本地 HLS 已开始解码',playing.width>0&&!playing.paused,playing);
  if(scenario==='late'){
    await page.waitForFunction(rate=>{const v=document.querySelector('video[data-active=true]');return v?.buffered.length&&v.buffered.end(0)-v.currentTime>=Math.max(18,rate*8)-2;},rate,{timeout:10000});
    const normal=await observe('normal-budget-reached');
    check('先达到正常播放前向预算再暂停',normal.ranges.at(-1).end-normal.time>=Math.max(18,rate*8)-2,normal);
  }
  if(['visibility','combined'].includes(scenario)){
    const received=requests.filter(r=>r.episode===1&&r.file.endsWith('.ts')).map(r=>Number(r.file.match(/\d+/)[0]));
    gateFrom=Math.max(...received)+2;
  }
  if(pauseVia==='button')await page.locator('.video-stage').hover({position:{x:20,y:20}});
  await page.waitForFunction(at=>document.querySelector('video[data-active=true]')?.currentTime>=at,pauseAt,{timeout:20000});
  if(pauseVia==='button')await page.getByTitle('暂停（空格）',{exact:true}).click();
  else await page.keyboard.press(pauseVia==='k'?'k':'Space');
  await page.waitForFunction(()=>document.querySelector('video[data-active=true]')?.paused);
  let paused=await observe('paused');
  let expectedRate=rate;
  if(scenario==='rate'){
    expectedRate=rate===3?1:3;
    await page.locator('.video-stage').hover({position:{x:20,y:20}});await page.getByLabel('播放倍速').selectOption(String(expectedRate));
    await page.waitForFunction(value=>document.querySelector('video[data-active=true]')?.playbackRate===value,expectedRate);
    const changed=await observe('paused-rate-changed');check('暂停时改变倍速仍保持暂停',changed.paused&&Math.abs(changed.time-paused.time)<.05,changed);
  }
  if(['quality','combined'].includes(scenario)){
    await page.locator('video[data-active=true]').evaluate(video=>window.__pausedBufferOldVideo=video);
    await page.locator('.video-stage').hover({position:{x:20,y:20}});await page.getByLabel('播放画质').selectOption('720p');
    await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=true]');return v&&v!==window.__pausedBufferOldVideo&&v.videoWidth>0&&!document.querySelector('.switch-status');},undefined,{timeout:15000});
    const changed=await observe('paused-quality-changed');
    check('暂停换画质提交新解码槽后仍保持暂停',changed.paused&&changed.episode===paused.episode&&Math.abs(changed.time-paused.time)<.15,changed);
  }
  if(['visibility','combined'].includes(scenario)){
    const timeout=Date.now()+5000;while(!gates.length&&Date.now()<timeout)await page.waitForTimeout(25);
    check('隐藏前缓存未满且分片正在等待',gates.length>0,{gateFrom,waiting:gates.length});
    // Exercise the real main-process visibility bridge without showing a QA window.
    // qa-player-visibility.mjs independently covers actual native minimize/restore.
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].emit('hide'));
    await page.waitForFunction(()=>window.__pausedBufferVisibility.at(-1)===false);
    await page.waitForTimeout(250);gateFrom=Infinity;gates.splice(0).forEach(resolve=>resolve());
    await page.waitForTimeout(250);const hidden=await observe('hidden');
    await page.waitForTimeout(1200);const hiddenLater=await observe('hidden+1.2s');
    check('隐藏期间停止新分片请求且保持暂停',hiddenLater.segments===hidden.segments&&hiddenLater.paused&&Math.abs(hiddenLater.time-paused.time)<.05&&hidden.ranges.at(-1).end-hidden.time<60,{hidden,hiddenLater});
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].emit('show'));
    await page.waitForFunction(()=>window.__pausedBufferVisibility.at(-1)===true);
  }
  if(scenario==='combined'){
    const beforeSeek=await observe('paused-before-seek');await page.keyboard.press('ArrowRight');
    await page.waitForFunction(at=>{const v=document.querySelector('video[data-active=true]');return v?.currentTime>at+1&&!v.seeking;},beforeSeek.time);
    paused=await observe('paused-after-seek');
    check('暂停换画质及窗口恢复后快进仍保持暂停',paused.paused&&paused.episode===beforeSeek.episode&&!paused.pending&&!paused.terminal,{beforeSeek,paused});
  }
  let previous=0,filled;
  for(const seconds of [...new Set([1,4,7,10,observeSeconds])].sort((a,b)=>a-b)){
    if(seconds>observeSeconds)continue;
    await page.waitForTimeout((seconds-previous)*1000);filled=await observe(`paused+${seconds}s`);previous=seconds;
  }
  const target=duration;
  const reachedEnd=filled.ranges.some(r=>r.start<=paused.time+.2&&r.end>=target-.15);
  const quotaLimited=!reachedEnd&&filled.append?.quota>0;
  check('暂停后当前集继续预缓冲至整集结尾',reachedEnd&&filled.segments>paused.segments,{target,pauseVia,quotaLimited,paused,filled});
  check('缓冲增长同步显示在进度条',Math.abs(filled.barPercent-(filled.ranges.at(-1)?.end||0)/duration*100)<1,filled);
  check('暂停期间不播放不切集且无遗留任务',filled.paused&&filled.episode===paused.episode&&Math.abs(filled.time-paused.time)<.15&&filled.rate===expectedRate&&!filled.pending&&!filled.terminal,filled);
  if(duration===51)check('短片缓冲到结尾不会自动切集',filled.barPercent>=99.9&&!filled.ended&&filled.episode===1&&filled.paused,filled);
  const settledSegments=filled.segments;await page.waitForTimeout(1200);const settled=await observe('paused-budget-stable');
  check('缓存稳定后不重复预读已缓冲分片',settled.segments===settledSegments&&settled.ranges.at(-1).end<=duration+.15,settled);
  await page.keyboard.press('Space');await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=true]');return v&&!v.paused;});
  const resumed=await observe('resumed');await page.waitForTimeout(1300);const moving=await observe('resumed+1.3s');
  check('恢复后同集继续实际解码与推进',moving.episode===paused.episode&&!moving.paused&&moving.time-resumed.time>.5&&moving.frames-resumed.frames>=8&&!moving.terminal,{resumed,moving});
  if(duration===120&&settled.ranges.at(-1).end<duration-1){
    // Keep more than the normal 30 s ceiling but less than the paused 60 s budget.
    // A stale paused budget would request additional first-episode fragments here.
    await page.locator('video[data-active=true]').evaluate(video=>{video.currentTime=video.buffered.end(video.buffered.length-1)-35;});
    await page.waitForFunction(()=>!document.querySelector('video[data-active=true]')?.seeking);
    const normalAgain=await observe('resumed-normal-budget');await page.waitForTimeout(1000);const normalStable=await observe('resumed-normal-budget+1s');
    check('恢复播放后收回暂停额外预算',normalStable.time>normalAgain.time+.5&&!normalStable.paused&&normalStable.segments===settled.segments,{normalAgain,normalStable});
  }
  check('无渲染异常且实例静音隐藏',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(w=>!w.isVisible())&&webContents.getAllWebContents().every(c=>c.isAudioMuted())),errors);
}catch(error){check('执行暂停缓冲回归',false,{errorType:error.name,message:String(error.message).slice(0,300)});}
finally{
  gateFrom=Infinity;gates.splice(0).forEach(resolve=>resolve());
  let audit;
  const assignments=page?await page.evaluate(()=>window.__pausedBufferAssignments||[]).catch(()=>[]):[];
  if(instance){
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0]?.webContents.send('app:flush')).catch(()=>{});
    if(page)await page.waitForTimeout(100).catch(()=>{});
    audit=await instance.evaluate(()=>globalThis.__pausedBufferAudit).catch(()=>null);
    await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});
  }
  await new Promise(resolve=>server.close(resolve));
  await writeFile(path.join(work,label+'.json'),JSON.stringify({mode,rate,duration,scenario,pauseAt,pauseVia,observeSeconds,fixture,bundle,assignments,expectedPausedBuffer:'complete-episode',checks,errors,samples,requests,audit},null,2));
  if(checks.some(c=>!c.ok))process.exitCode=1;
}

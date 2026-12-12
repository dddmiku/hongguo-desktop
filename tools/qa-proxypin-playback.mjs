// Run with ProxyPin already configured/recording; this harness never controls it.
// QA_ELECTRON_EXE may select an unpacked or installed EXE. Otherwise use the source app.
// QA_PROXY_TRANSITION=enable-after-first waits for an external controller after first decode.
// No existing profile is read, no media is mocked, and no screenshots/URLs are recorded.
import {quietElectron as electron} from './quiet-electron.mjs';
import {execFile} from 'node:child_process';
import {lstat,mkdir,readFile,realpath,rm,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {promisify} from 'node:util';

const root=fileURLToPath(new URL('..',import.meta.url));
const out=path.join(root,'_work','pc-proxypin','ui-playback');
const run=path.join(out,'run'),profile=path.join(run,'profile');
const ownerKind='proxypin-playback-qa-v1',owner=path.join(run,'qa-owner.json');
const executable=process.env.QA_ELECTRON_EXE;
const transitionMode=process.env.QA_PROXY_TRANSITION||'';
const controlledTransition=transitionMode==='enable-after-first';
const transitionReady=path.join(out,'proxy-transition-ready.json');
const transitionContinue=path.join(out,'proxy-transition-continue.json');
const checks=[],resources={manifestResponses:0,initResponses:0,segmentResponses:0,failedMediaResponses:0};
const errorNames=new Set(['Error','TypeError','RangeError','SyntaxError','TimeoutError']);
const safeError=error=>errorNames.has(error?.name)?error.name:'other';
let instance,page,stage='prepare',version=null,proxyBefore=null,pageErrorCount=0,ownedRun=false;
let cacheDisabled=false,coldProfileVerified=false;
let initialFrames=null,switchedFrames=null,freshFrames=null,failureState=null;
let transitionReadyWritten=false,transitionAcknowledged=false,proxyAfterTransition=null;
const proxyEvidence={startFingerprintRecorded:false,endFingerprintRecorded:false,
  unchangedBeforeTransition:null,changedAtAcknowledgement:null,changedAtEnd:null,stableAfterAcknowledgement:null};
const freshMediaEvidence=controlledTransition?{observerInstalled:false,readySnapshotTaken:false,
  distinctFromCurrentAndNext:false,targetAtLeastSevenEpisodesAhead:false,
  targetNeverCreatedAtReady:false,targetNeverCreatedImmediatelyBeforeClick:false,
  targetNeverCreatedBeforeProxy:false,newTargetPostAfterAcknowledgement:false,
  firstTargetResponseObserved:false,firstTargetResponseSucceeded:false,firstTargetResponseUncached:false,
  targetPostCount:0,targetPostCountAfterAcknowledgement:0,
  observedMediaCreateCount:0,observedMediaCreateCountAfterAcknowledgement:0,
  firstUncreatedEpisodeAfterTransitionDecoded:false}:null;

function check(name,ok,detail={}){
  const row={name,ok:!!ok,...detail};checks.push(row);console.log(JSON.stringify(row));
  if(!ok)throw new Error('QA assertion failed');
}

async function ownedRunExists(){
  const info=await lstat(run).catch(error=>{if(error.code==='ENOENT')return null;throw error;});
  if(!info)return false;
  const [resolved,resolvedOut,marker]=await Promise.all([realpath(run),realpath(out),lstat(owner)]);
  if(info.isSymbolicLink()||!info.isDirectory()||path.dirname(resolved)!==resolvedOut||
     path.basename(resolved)!=='run'||!marker.isFile()||marker.isSymbolicLink()||marker.size>256)
    throw new Error('QA ownership check failed');
  if(JSON.parse(await readFile(owner,'utf8')).kind!==ownerKind)throw new Error('QA ownership check failed');
  return resolved;
}

async function removeOwnedRun(){
  const resolved=await ownedRunExists();
  if(resolved)await rm(resolved,{recursive:true,force:true,maxRetries:3,retryDelay:200});
}

// Read-only fingerprint: no proxy addresses, bypass entries or PAC contents leave PowerShell.
async function proxyFingerprint(){
  if(process.platform!=='win32')return null;
  const command=String.raw`
$ErrorActionPreference='Stop'
$root='HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$settings=Get-ItemProperty -LiteralPath $root
$connections=Get-ItemProperty -LiteralPath ($root+'\Connections') -ErrorAction SilentlyContinue
$values=[ordered]@{}
foreach($name in @('ProxyEnable','ProxyServer','ProxyOverride','AutoConfigURL','AutoDetect')){$values[$name]=$settings.$name}
foreach($name in @('DefaultConnectionSettings','SavedLegacySettings')){$values[$name]=$connections.$name}
$bytes=[Text.Encoding]::UTF8.GetBytes(($values|ConvertTo-Json -Compress -Depth 3))
$hash=[Security.Cryptography.SHA256]::Create()
try{[BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-','').ToLowerInvariant()}finally{$hash.Dispose()}
`;
  const result=await promisify(execFile)(path.join(process.env.SystemRoot,'System32','WindowsPowerShell','v1.0','powershell.exe'),
    ['-NoProfile','-NonInteractive','-Command',command],{windowsHide:true,timeout:15000,maxBuffer:8192});
  const digest=result.stdout.trim();
  if(!/^[a-f0-9]{64}$/.test(digest))throw new Error('Proxy fingerprint failed');
  return digest;
}

async function prepareTransitionMarkers(){
  for(const file of [transitionReady,transitionContinue]){
    const info=await lstat(file).catch(error=>{if(error.code==='ENOENT')return null;throw error;});
    if(!info)continue;
    if(!info.isFile()||info.isSymbolicLink()||info.size>64)throw new Error('Unexpected QA control marker');
    // These two fixed files are generated solely by this QA/controller protocol.
    await rm(file);
  }
}

async function installMediaCreateObserver(){
  await instance.evaluate(({ipcMain})=>{
    const original=ipcMain._invokeHandlers.get('media:request');
    if(typeof original!=='function'||globalThis.__proxyTransitionMedia)
      throw new Error('Media observation could not be installed');
    // This set deliberately also counts other candidate series and failed or
    // in-flight creates. That can only exclude extra targets, never permit a
    // previously created episode. No request bodies or response URLs are kept.
    const audit=globalThis.__proxyTransitionMedia={createdEpisodes:new Set(),readyEpisodes:null,
      posts:0,afterAcknowledgementPosts:0,acknowledged:false,freshProbe:null};
    ipcMain.removeHandler('media:request');
    ipcMain.handle('media:request',function(...args){
      const [_event,route,options]=args;
      let freshCall=null;
      if(route==='/media/session'&&options?.method==='POST'&&Number.isSafeInteger(options.body?.episode)){
        const episode=options.body.episode;
        audit.createdEpisodes.add(episode);audit.posts++;
        if(audit.acknowledged)audit.afterAcknowledgementPosts++;
        const probe=audit.freshProbe;
        if(probe&&episode===probe.episode&&options.body.seriesId===probe.series){
          probe.posts++;if(audit.acknowledged)probe.postsAfterAcknowledgement++;
          if(probe.posts===1)freshCall=probe;
        }
      }
      // Preserve the original result/Promise identity and synchronous failures.
      const result=Reflect.apply(original,this,args);
      if(freshCall)Promise.resolve(result).then(reply=>{
        freshCall.responseObserved=true;
        freshCall.responseSucceeded=reply?.ok===true;
        freshCall.responseUncached=reply?.ok===true&&reply.data?.cached===false&&
          ['preparing','ready','complete'].includes(reply.data?.phase);
      },()=>{freshCall.responseObserved=true;});
      return result;
    });
  });
  freshMediaEvidence.observerInstalled=true;
}

async function waitForControlledTransition(){
  const atReady=await proxyFingerprint();
  proxyEvidence.unchangedBeforeTransition=proxyBefore!==null&&atReady===proxyBefore;
  check('proxy remains unchanged before controlled transition',proxyEvidence.unchangedBeforeTransition,{controlledTransition:true});
  await instance.evaluate(()=>{
    const audit=globalThis.__proxyTransitionMedia;
    if(!audit)throw new Error('Media observation is absent');
    audit.readyEpisodes=new Set(audit.createdEpisodes);
  });
  freshMediaEvidence.readySnapshotTaken=true;
  // Discard a controller acknowledgement written before this run reaches ready.
  await rm(transitionContinue,{force:true});
  await writeFile(transitionReady,JSON.stringify({ready:true}));transitionReadyWritten=true;
  const readyMtime=(await lstat(transitionReady)).mtimeMs;
  console.log(JSON.stringify({name:'proxy transition ready',ready:true,controlledTransition:true}));
  const deadline=Date.now()+45000;
  while(Date.now()<deadline){
    const info=await lstat(transitionContinue).catch(error=>{if(error.code==='ENOENT')return null;throw error;});
    if(info){
      if(!info.isFile()||info.isSymbolicLink()||info.size>64)throw new Error('Unexpected QA control marker');
      // A controller write may be observed before its JSON is complete; wait for it.
      let value;try{value=JSON.parse(await readFile(transitionContinue,'utf8'));}catch{}
      if(value?.continue===true&&info.mtimeMs>=readyMtime){transitionAcknowledged=true;break;}
    }
    await page.waitForTimeout(Math.min(200,Math.max(1,deadline-Date.now())));
  }
  check('controlled proxy transition acknowledged within 45 seconds',transitionAcknowledged,{controlledTransition:true});
  proxyAfterTransition=await proxyFingerprint();
  proxyEvidence.changedAtAcknowledgement=proxyBefore!==null&&proxyAfterTransition!==null&&proxyAfterTransition!==proxyBefore;
  check('controlled Windows proxy transition observed',proxyEvidence.changedAtAcknowledgement,{controlledTransition:true});
  await instance.evaluate(()=>{globalThis.__proxyTransitionMedia.acknowledged=true;});
}

async function observePlayback(target){
  const began=Date.now();
  await page.waitForFunction(({series,episode})=>{
    const video=document.querySelector('video[data-active=true]');
    return !!document.querySelector('.player-error')||!!video&&video.dataset.seriesId===series&&
      Number(video.dataset.episode)===episode&&!video.paused&&video.videoWidth>0&&video.readyState>=2&&
      !document.querySelector('.player-startup-cover,.playback-placeholder,.player-status,.player-recovery-status');
  },target,{timeout:180000});
  const ready=await page.evaluate(({series,episode})=>{
    const video=document.querySelector('video[data-active=true]');
    return{terminalError:!!document.querySelector('.player-error'),
      targetMatches:!!video&&video.dataset.seriesId===series&&Number(video.dataset.episode)===episode,
      documentVisible:!document.hidden,frameCallbackSupported:typeof video?.requestVideoFrameCallback==='function'};
  },target);
  if(ready.terminalError||!ready.targetMatches||!ready.documentVisible||!ready.frameCallbackSupported)
    return{...ready,presented:false,frameCount:0,readyWaitMs:Date.now()-began};
  const sample=await page.locator('video[data-active=true]').evaluate((video,{series,episode})=>new Promise(resolve=>{
    let count=0,firstMediaTime=null,firstCurrentTime=null,firstWall=null,lastMediaTime=null;
    let callbackId=null,finished=false,allRendered=true,allTarget=true,allPlaying=true,terminalError=false;
    const finish=()=>{
      if(finished)return;finished=true;clearTimeout(timer);
      if(callbackId!==null)video.cancelVideoFrameCallback(callbackId);
      const elapsed=firstWall===null?0:(performance.now()-firstWall)/1000;
      const mediaAdvance=firstMediaTime===null?0:lastMediaTime-firstMediaTime;
      const currentAdvance=firstCurrentTime===null?0:video.currentTime-firstCurrentTime;
      resolve({presented:count>=3&&mediaAdvance>=1&&currentAdvance>=1&&allRendered&&allTarget&&allPlaying&&!terminalError,
        frameCount:count,mediaTimeAdvanceSeconds:Number(mediaAdvance.toFixed(3)),
        currentTimeAdvanceSeconds:Number(currentAdvance.toFixed(3)),observedSeconds:Number(elapsed.toFixed(3)),
        width:video.videoWidth,height:video.videoHeight,allRendered,allTarget,allPlaying,terminalError});
    };
    const timer=setTimeout(finish,12000);
    const frame=(_now,metadata)=>{
      if(finished)return;
      count++;firstMediaTime??=metadata.mediaTime;firstCurrentTime??=video.currentTime;
      firstWall??=performance.now();lastMediaTime=metadata.mediaTime;
      const css=getComputedStyle(video),rect=video.getBoundingClientRect();
      allRendered&&=!document.hidden&&video.isConnected&&css.display!=='none'&&css.visibility==='visible'&&
        Number(css.opacity)>0&&rect.width>0&&rect.height>0&&
        !document.querySelector('.player-startup-cover,.playback-placeholder,.player-status,.player-recovery-status');
      allTarget&&=video.dataset.active==='true'&&video.dataset.seriesId===series&&Number(video.dataset.episode)===episode;
      allPlaying&&=!video.paused&&!video.ended&&video.readyState>=2;
      terminalError||=!!document.querySelector('.player-error');
      if(terminalError||!allTarget||metadata.mediaTime-firstMediaTime>=1.25)finish();
      else callbackId=video.requestVideoFrameCallback(frame);
    };
    callbackId=video.requestVideoFrameCallback(frame);
  }),target);
  return{...ready,...sample,readyWaitMs:Date.now()-began};
}

async function verifyFreshEpisodeAfterTransition(target){
  const current=await page.locator('video[data-active=true]').evaluate(video=>({
    series:video.dataset.seriesId,episode:Number(video.dataset.episode)}));
  check('same series is active before the fresh episode probe',current.series===target.series&&current.episode===target.next);
  // Read the real rendered episode controls. Raw series/episode values remain
  // inside this process and the owned app; the report receives only booleans.
  const candidates=await page.locator('.player-page > .episode-grid button').evaluateAll(buttons=>
    buttons.map(button=>Number(button.getAttribute('aria-label')?.match(/^播放第(\d+)集$/)?.[1]))
      .filter(episode=>Number.isSafeInteger(episode)&&episode>0));
  const selected=await instance.evaluate((_electron,{candidates,current})=>{
    const audit=globalThis.__proxyTransitionMedia;
    if(!audit?.acknowledged||!audit.readyEpisodes)throw new Error('Controlled transition is incomplete');
    return candidates.find(episode=>episode-current>=7&&
      !audit.readyEpisodes.has(episode)&&!audit.createdEpisodes.has(episode))??null;
  },{candidates,current:current.episode});
  check('a distant target remains outside both prefetch snapshots',selected!==null);
  const button=page.locator('.player-page > .episode-grid').getByRole('button',{name:`播放第${selected}集`,exact:true});
  await button.scrollIntoViewIfNeeded();
  const baseline=await instance.evaluate((_electron,{series,episode})=>{
    const audit=globalThis.__proxyTransitionMedia;
    const neverAtReady=!audit.readyEpisodes.has(episode),neverBeforeClick=!audit.createdEpisodes.has(episode);
    if(!audit.acknowledged||!neverAtReady||!neverBeforeClick)return{neverAtReady,neverBeforeClick,armed:false};
    audit.freshProbe={series,episode,posts:0,postsAfterAcknowledgement:0,
      responseObserved:false,responseSucceeded:false,responseUncached:false};
    return{neverAtReady,neverBeforeClick,armed:true};
  },{series:target.series,episode:selected});
  Object.assign(freshMediaEvidence,{distinctFromCurrentAndNext:selected!==target.episode&&selected!==target.next,
    targetAtLeastSevenEpisodesAhead:selected-current.episode>=7,
    targetNeverCreatedAtReady:baseline.neverAtReady,targetNeverCreatedImmediatelyBeforeClick:baseline.neverBeforeClick,
    targetNeverCreatedBeforeProxy:baseline.neverAtReady&&baseline.neverBeforeClick});
  check('distant UI target has never had a media create before this click',baseline.armed&&
    freshMediaEvidence.distinctFromCurrentAndNext&&freshMediaEvidence.targetAtLeastSevenEpisodesAhead,
    {distinctFromCurrentAndNext:freshMediaEvidence.distinctFromCurrentAndNext,
      targetAtLeastSevenEpisodesAhead:freshMediaEvidence.targetAtLeastSevenEpisodesAhead,
      targetNeverCreatedBeforeProxy:freshMediaEvidence.targetNeverCreatedBeforeProxy});
  await button.click();
  const deadline=Date.now()+15000;
  while(Date.now()<deadline){
    const observed=await instance.evaluate(()=>{
      const audit=globalThis.__proxyTransitionMedia,probe=audit.freshProbe;
      return{newTargetPostAfterAcknowledgement:probe.posts>0&&probe.postsAfterAcknowledgement>0,
        firstTargetResponseObserved:probe.responseObserved,firstTargetResponseSucceeded:probe.responseSucceeded,
        firstTargetResponseUncached:probe.responseUncached,targetPostCount:probe.posts,
        targetPostCountAfterAcknowledgement:probe.postsAfterAcknowledgement,
        observedMediaCreateCount:audit.posts,observedMediaCreateCountAfterAcknowledgement:audit.afterAcknowledgementPosts};
    });
    Object.assign(freshMediaEvidence,observed);
    if(observed.newTargetPostAfterAcknowledgement&&observed.firstTargetResponseObserved)break;
    await page.waitForTimeout(100);
  }
  check('UI click created a new uncached target session after the proxy transition',
    freshMediaEvidence.newTargetPostAfterAcknowledgement&&freshMediaEvidence.firstTargetResponseObserved&&
    freshMediaEvidence.firstTargetResponseSucceeded&&freshMediaEvidence.firstTargetResponseUncached,
    {newTargetPostAfterAcknowledgement:freshMediaEvidence.newTargetPostAfterAcknowledgement,
      firstTargetResponseUncached:freshMediaEvidence.firstTargetResponseUncached,
      targetPostCountAfterAcknowledgement:freshMediaEvidence.targetPostCountAfterAcknowledgement});
  freshFrames=await observePlayback({series:target.series,episode:selected});
  check('first uncreated distant episode displays real advancing frames after transition',freshFrames.presented,freshFrames);
  freshMediaEvidence.firstUncreatedEpisodeAfterTransitionDecoded=freshFrames.presented;
}

try{
  await mkdir(out,{recursive:true});
  if(transitionMode&&!controlledTransition)throw new Error('Unknown QA proxy transition mode');
  if(controlledTransition&&process.platform!=='win32')throw new Error('Controlled proxy transition needs Windows');
  if(executable&&(!path.isAbsolute(executable)||!(await lstat(executable)).isFile()))
    throw new Error('QA executable must be an existing absolute path');
  // A live/leftover run is preserved: the caller must resolve it before rerunning.
  // This avoids deleting data belonging to another concurrent QA process.
  if(await ownedRunExists())throw new Error('An owned QA run already exists');
  await mkdir(run);ownedRun=true;await writeFile(owner,JSON.stringify({kind:ownerKind}));
  await mkdir(profile);
  if(controlledTransition)await prepareTransitionMarkers();
  proxyBefore=await proxyFingerprint();
  proxyEvidence.startFingerprintRecorded=proxyBefore!==null;
  stage='launch';
  instance=await electron.launch({...(executable?{executablePath:executable,args:[]}:{args:['.']}),cwd:root,
    env:{...process.env,HG_TEST_DATA_DIR:profile,HG_TEST_BACKGROUND:'1',TEMP:run,TMP:run},timeout:90000});
  page=await instance.firstWindow();
  page.setDefaultTimeout(30000);
  page.on('pageerror',()=>{pageErrorCount++;});
  page.on('response',response=>{
    // Do not keep the URL: it contains a capability even for local HLS resources.
    try{
      const address=new URL(response.url());
      if(address.hostname!=='127.0.0.1'||!/^\/media\/session\/[A-Za-z0-9_-]+\//.test(address.pathname))return;
      if(!response.ok())resources.failedMediaResponses++;
      else if(address.pathname.endsWith('/index.m3u8'))resources.manifestResponses++;
      else if(address.pathname.endsWith('/init.mp4'))resources.initResponses++;
      else if(/\/seg\d{6}\.m4s$/.test(address.pathname))resources.segmentResponses++;
    }catch{} // A non-URL response never produces an evidence record.
  });
  const cdp=await page.context().newCDPSession(page);
  await cdp.send('Network.enable');await cdp.send('Network.setCacheDisabled',{cacheDisabled:true});
  cacheDisabled=true;
  stage='isolation';
  await page.waitForSelector('.app-shell',{timeout:90000});
  const native=await instance.evaluate(({app,BrowserWindow,webContents})=>({
    profile:app.getPath('userData'),version:app.getVersion(),
    hidden:BrowserWindow.getAllWindows().every(window=>!window.isVisible()),
    muted:webContents.getAllWebContents().every(contents=>contents.isAudioMuted())}));
  version=/^\d+\.\d+\.\d+(?:[-.][A-Za-z0-9]+)*$/.test(native.version)?native.version:null;
  check('isolated hidden silent instance',path.resolve(native.profile)===path.resolve(profile)&&native.hidden&&native.muted);
  const before=await page.evaluate(async()=>{
    const [health,session,library,cache]=await Promise.all([window.hongguo.request('/health'),
      window.hongguo.request('/account/session'),window.hongguo.getLibrary(),window.hongguo.request('/media/cache')]);
    return{serviceReady:health.ok===true,signerReady:health.signer===true,anonymous:session.loggedIn===false,
      libraryEmpty:library.history.length===0&&library.favorites.length===0,
      coldMediaCache:cache.entries===0&&cache.bytes===0&&cache.active===0};
  });
  check('anonymous cold service and empty library',Object.values(before).every(value=>value===true),before);
  coldProfileVerified=true;
  if(controlledTransition)await installMediaCreateObserver();
  await page.evaluate(()=>window.hongguo.saveSettings({quality:'1080p',rate:1,autoplay:false,volume:0,danmaku:{enabled:false}}));
  // The bridge persists settings; a reload makes the React settings state adopt them.
  await page.reload();await page.waitForSelector('.app-shell',{timeout:90000});
  stage='catalog';
  await page.getByRole('navigation',{name:'主导航'}).getByRole('button',{name:'探索片库',exact:true}).click();
  await page.locator('.catalog-browse .series-card .series-poster-button').first().waitFor({timeout:120000});
  const catalogCount=await page.locator('.catalog-browse .series-card').count();
  check('live catalog is available without search',catalogCount>0);
  let target=null,candidatesExamined=0;
  for(let index=0;index<Math.min(catalogCount,8);index++){
    const card=page.locator('.catalog-browse .series-card').nth(index);
    const series=await card.getAttribute('data-series-id');
    await card.locator('.series-poster-button').click();
    const dialog=page.getByRole('dialog');
    await dialog.locator('.detail-hero').waitFor({timeout:120000});
    candidatesExamined++;
    const episodeButtons=dialog.locator('.detail-episodes .episode-grid button');
    if(await episodeButtons.count()>=(controlledTransition?12:2)){
      const indices=await episodeButtons.evaluateAll(buttons=>buttons.slice(0,2).map(button=>Number(button.textContent.trim())));
      if(/^\d+$/.test(series||'')&&indices.every(value=>Number.isSafeInteger(value)&&value>0)&&indices[1]>indices[0]){
        target={series,episode:indices[0],next:indices[1]};
        stage='first-playback';await episodeButtons.first().click();break;
      }
    }
    await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  }
  check('catalog candidate supports an actual next episode',!!target,{candidatesExamined});
  initialFrames=await observePlayback({series:target.series,episode:target.episode});
  check('first entry displays real decoded advancing frames',initialFrames.presented,initialFrames);
  if(controlledTransition){stage='proxy-transition';await waitForControlledTransition();}
  stage='episode-switch';
  await page.locator('.episode-actions button[aria-label="下一集"]').click();
  switchedFrames=await observePlayback({series:target.series,episode:target.next});
  check('UI next episode displays real decoded advancing frames',switchedFrames.presented,switchedFrames);
  if(controlledTransition){stage='fresh-episode-after-transition';await verifyFreshEpisodeAfterTransition(target);}
  check('real local HLS responses arrived',resources.manifestResponses>0&&resources.initResponses>0&&resources.segmentResponses>0,resources);
  check('local HLS responses have no HTTP failures',resources.failedMediaResponses===0,{failedMediaResponses:resources.failedMediaResponses});
  check('no renderer exceptions',pageErrorCount===0,{pageErrorCount});
  const after=await page.evaluate(async()=>({anonymous:(await window.hongguo.request('/account/session')).loggedIn===false}));
  check('instance remains anonymous',after.anonymous);
}catch(error){
  checks.push({name:'playback QA interrupted',ok:false,stage,errorType:safeError(error)});
  console.log(JSON.stringify(checks.at(-1)));process.exitCode=1;
}finally{
  if(page)failureState=await page.evaluate(()=>{
    const video=document.querySelector('video[data-active=true]');
    return{terminalPlaybackError:!!document.querySelector('.player-error'),
      startupCover:!!document.querySelector('.player-startup-cover,.playback-placeholder'),
      buffering:!!document.querySelector('.player-status,.player-recovery-status'),videoPresent:!!video,
      decodedDimensions:!!video&&video.videoWidth>0&&video.videoHeight>0,
      paused:video?.paused??null,documentVisible:!document.hidden};
  }).catch(()=>null);
  let closed=!instance;
  if(instance){
    await instance.evaluate(({app})=>app.quit()).catch(()=>{});
    try{await instance.close();closed=true;}catch{}
  }
  checks.push({name:'owned app closed',ok:closed});
  if(!closed)process.exitCode=1;
  try{
    const proxyAfter=await proxyFingerprint();
    proxyEvidence.endFingerprintRecorded=proxyAfter!==null;
    if(proxyBefore!==null){
      proxyEvidence.changedAtEnd=proxyBefore!==proxyAfter;
      if(controlledTransition){
        const stable=transitionAcknowledged&&proxyAfterTransition!==null&&proxyAfter===proxyAfterTransition;
        proxyEvidence.stableAfterAcknowledgement=stable;
        checks.push({name:'Windows proxy settings match controlled transition',ok:stable,controlledTransition:true});
        if(!stable)process.exitCode=1;
      }else{
        const unchanged=proxyBefore===proxyAfter;
        checks.push({name:'Windows proxy settings preserved',ok:unchanged});if(!unchanged)process.exitCode=1;
      }
    }
  }catch(error){checks.push({name:'proxy preservation check',ok:false,errorType:safeError(error)});process.exitCode=1;}
  let removed=!ownedRun;
  if(ownedRun&&closed){try{await removeOwnedRun();removed=true;}catch{}}
  checks.push({name:'anonymous profile media and history removed',ok:removed});
  if(!removed)process.exitCode=1;
  if(controlledTransition&&ownedRun){
    try{
      await prepareTransitionMarkers();
      checks.push({name:'controlled transition markers removed',ok:true,controlledTransition:true});
    }catch(error){checks.push({name:'controlled transition markers removed',ok:false,errorType:safeError(error),controlledTransition:true});process.exitCode=1;}
  }
  await mkdir(out,{recursive:true});
  await writeFile(path.join(out,'result.json'),JSON.stringify({version,launchKind:executable?'explicit-executable':'source',
    executionMode:'real-anonymous-upstream',browserCacheDisabled:cacheDisabled,coldProfileVerified,searchUsed:false,
    controlledTransition,transitionReadyWritten,transitionAcknowledged,proxyEvidence,
    transitionCoverage:controlledTransition?'existing-playback-next-and-first-uncreated-distant-episode':'not-requested',
    futureEpisodeMayBePrefetched:true,newUpstreamAfterTransitionVerified:false,
    freshMediaEvidence,newUncachedMediaSessionAfterTransitionVerified:!!freshMediaEvidence?.firstUncreatedEpisodeAfterTransitionDecoded,
    manualPlaybackRetries:0,syntheticSeeks:0,proxyControlActions:0,captureControlActions:0,
    screenshots:false,traces:false,checks,resources,pageErrorCount,initialFrames,switchedFrames,freshFrames,failureState},null,2));
  console.log(JSON.stringify({completed:!process.exitCode,report:'_work/pc-proxypin/ui-playback/result.json'}));
}

/**
 * 红果 PC 切集性能回归。参考 Player 双槽交接、HlsDeck 和浏览器 requestVideoFrameCallback。
 * 合成 HLS → 隐藏静音 Electron 跳集、多次拖动、暂停、故障续播 → 检查连续帧、最新断点、会话次数和切集间隔。
 * 运行 node tools/qa-playback-transitions.mjs [--jump-only]，依赖 runtime/ffmpeg.exe、esbuild 和 Playwright；无需账号。
 */
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {spawnSync} from 'node:child_process';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','playback-transitions-qa');
await mkdir(work,{recursive:true});
for(const duration of [6,24]){
 const folder=path.join(work,String(duration));await mkdir(folder,{recursive:true});
 const result=spawnSync(path.join(root,'runtime','ffmpeg.exe'),['-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=25','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t',String(duration),'-c:v','libx264','-preset','ultrafast','-pix_fmt','yuv420p','-g','25','-c:a','aac','-hls_time','1','-hls_list_size','0','-hls_playlist_type','vod','-hls_segment_type','fmp4','-hls_fmp4_init_filename','init.mp4','-hls_segment_filename',path.join(folder,'seg%03d.m4s'),path.join(folder,'index.m3u8')],{cwd:folder,windowsHide:true,encoding:'utf8'});
 if(result.status!==0)throw new Error('Local transition fixture generation failed');
}
await writeFile(path.join(work,'fixture.jsx'),String.raw`
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import Hls from 'hls.js';
import Player from '../../src/components/Player';
import '../../src/styles.css';
const query=new URLSearchParams(location.search),duration=Number(query.get('duration')||24),rate=Number(query.get('rate')||1);
const data=window.__qa={requests:[],engines:[],events:[],frames:[],samples:[],record:false,transient:query.has('transient')};
const attach=Hls.prototype.attachMedia;Hls.prototype.attachMedia=function(video){data.engines.push({engine:this,video});return attach.call(this,video);};
const detail={series:{id:'12345678',title:'Local transition QA',totalEpisodes:8,cover:'',intro:'',tags:[],actors:[]},episodes:Array.from({length:8},(_,i)=>({index:i+1,vid:String(12345671+i),title:'Episode '+(i+1),duration}))};
let counter=0;const sessions=new Map();
window.hongguo={
 async request(route,options={}){
  data.requests.push({route,method:options.method||'GET',body:options.body});
  if(route.endsWith('/seasons'))return{seriesId:'12345678',status:'single',currentSeason:1,seasons:[]};
  if(route.endsWith('/next-season'))return{seriesId:'12345678',status:'none',season:1,nextSeason:null,next:null,source:null,firstEpisode:null};
  if(route==='/media/session'&&options.method==='POST'){if(data.transient&&options.body.episode===2){data.transient=false;throw new TypeError('Failed to fetch');}const id=String(++counter),session={id,phase:'complete',duration,videoCodec:'h264',url:location.origin+'/media/'+duration+'/'+options.body.episode+'/'+id+'/index.m3u8'};sessions.set(id,session);return session;}
  if(route.startsWith('/media/session/')){const id=route.split('/').at(-1);if(options.method==='DELETE'){sessions.delete(id);return{};}return sessions.get(id);}
  if(route.startsWith('/catalog/danmaku'))return{seriesId:'12345678',vid:'12345671',source:'mobile',start:0,end:duration,items:[],hasMore:false};
  if(route.startsWith('/catalog/comments'))return{items:[],total:0,cursor:0,hasMore:false};
  throw new Error('Unexpected local transition route');
 },
 async getLibrary(){return{history:[],favorites:[]};},
 async saveProgress({episode,position}){if(data.record)data.saves.push({episode,position});},
 onLibrary(){return()=>{};},onShutdown(){return()=>{};},onVisibility(){return()=>{};},async window(){return false;}
};
function Fixture(){const [settings,update]=useState({theme:'dark',quality:'1080p',rate,autoplay:true,volume:0,cacheGB:4,danmaku:{enabled:false}});return <Player detail={detail} initialEpisode={1} settings={settings} isActive={true} accountKey='local' onSettings={patch=>update(old=>({...old,...patch}))} onClose={()=>{}} onLibrary={()=>{}}/>;}
createRoot(document.getElementById('root')).render(<Fixture/>);
const observed=new WeakSet();
function observe(){
 for(const video of document.querySelectorAll('video'))if(!observed.has(video)){
  observed.add(video);for(const name of ['waiting','playing','pause','ended','stalled','seeking','seeked'])video.addEventListener(name,()=>{if(data.record)data.events.push({at:performance.now(),name,active:video.dataset.active,episode:video.dataset.episode,time:video.currentTime});});
  const frame=(_now,metadata)=>{if(data.record&&video.dataset.active==='true')data.frames.push({at:performance.now(),episode:video.dataset.episode,time:metadata.mediaTime});video.requestVideoFrameCallback(frame);};video.requestVideoFrameCallback(frame);
 }
 if(data.record){const video=document.querySelector('video[data-active=true]');data.samples.push({at:performance.now(),episode:video?.dataset.episode,time:video?.currentTime,ready:video?.readyState,width:video?.videoWidth,status:document.querySelector('.player-recovery-status')?.textContent||'',pending:!!document.querySelector('.switch-status')});}
 requestAnimationFrame(observe);
}requestAnimationFrame(observe);
`);
await build({entryPoints:[path.join(work,'fixture.jsx')],outfile:path.join(work,'fixture.js'),bundle:true,format:'iife',platform:'browser',jsx:'automatic',define:{'process.env.NODE_ENV':'"production"'},logLevel:'silent',plugins:[{name:'local-emoji',setup(builder){builder.onLoad({filter:/emoji-painter\.ts$/},async args=>({contents:(await readFile(args.path,'utf8')).replace(/^const resources = .*$/m,'const resources: Record<string,string> = {};'),loader:'ts',resolveDir:path.dirname(args.path)}));}}]});
await writeFile(path.join(work,'index.html'),'<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script src="/fixture.js"></script></body></html>');
await writeFile(path.join(work,'main.cjs'),String.raw`const {app,BrowserWindow}=require('electron');app.setPath('userData',process.env.HG_TEST_DATA_DIR);app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required');app.whenReady().then(()=>{const window=new BrowserWindow({show:false,webPreferences:{backgroundThrottling:false,offscreen:true}});window.webContents.setAudioMuted(true);window.loadURL(process.env.HG_QA_ORIGIN);});app.on('window-all-closed',()=>app.quit());`);
let gate=null;const held=[];
const release=()=>{gate=null;for(const resolve of held.splice(0))resolve();};
const server=createServer(async(req,res)=>{try{
 let file=decodeURIComponent(new URL(req.url,'http://localhost').pathname).slice(1)||'index.html';if(file.includes('..'))throw new Error('Invalid fixture path');
 const match=file.match(/^media\/(6|24)\/(\d+)\/\d+\/(.+)$/);
 if(match){if(Number(match[2])===gate&&/^seg00[2-9]/.test(match[3]))await new Promise(resolve=>held.push(resolve));file=match[1]+'/'+match[3];}
 const body=await readFile(path.join(work,file));res.setHeader('Content-Type',file.endsWith('.m3u8')?'application/vnd.apple.mpegurl':file.endsWith('.m4s')||file.endsWith('.mp4')?'video/mp4':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(body);
}catch{res.writeHead(404);res.end();}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const origin='http://127.0.0.1:'+server.address().port;
let instance,page;const checks=[],errors=[],measurements=[];
const check=(name,ok,detail={})=>{checks.push({name,ok,detail});console.log(JSON.stringify(checks.at(-1)));if(!ok)throw new Error(name);};
const ready=async(episode=1)=>page.waitForFunction(episode=>{const v=document.querySelector('video[data-active=true]');return v?.dataset.episode===String(episode)&&v.currentTime>.15&&!v.paused&&v.videoWidth>0;},episode,{timeout:15000});
const warm=async(seconds)=>page.waitForFunction(seconds=>{const v=document.querySelector('video[data-active=false]');return v?.videoWidth>0&&v.paused&&v.buffered.length&&v.buffered.end(0)-v.currentTime>=seconds;},seconds,{timeout:10000});
const transition=async(name,from,mode='auto')=>{
 const slow=mode==='slow';
 if(mode!=='manual'){
  await page.evaluate(()=>{const v=document.querySelector('video[data-active=true]');v.currentTime=v.duration-.8;});
  await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=true]');return v?.readyState>=2&&!v.seeking;});
 }
 await page.evaluate(()=>{const d=window.__qa;d.events=[];d.frames=[];d.samples=[];d.saves=[];d.record=true;});
 if(mode==='manual'){
  await page.waitForFunction(()=>window.__qa.frames.length>=3,undefined,{timeout:3000});
  await page.locator('.player-controls button[title^="下一集"]').evaluate(button=>button.click());
 }
 if(slow){
  await page.waitForFunction(()=>document.querySelector('video[data-active=true]')?.ended,undefined,{timeout:4000});await page.waitForTimeout(900);
  check(name+' 保留旧画面直到下一集缓存可用',await page.evaluate(from=>{const v=document.querySelector('video[data-active=true]');return v.dataset.episode===String(from)&&v.readyState>=2&&v.videoWidth>0;},from));
  await page.locator('.video-stage').hover({position:{x:20,y:20}});await page.waitForTimeout(250);
  check(name+' 鼠标移动能唤出可操作控制栏',await page.locator('.player-controls').evaluate(el=>{const s=getComputedStyle(el),button=el.querySelector('button'),rect=button.getBoundingClientRect();return Number(s.opacity)>.9&&s.pointerEvents!=='none'&&button.contains(document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2));}));
  await page.getByTitle('静音（M）',{exact:true}).click();
  check(name+' 等待时鼠标点击静音生效',await page.locator('video[data-active=true]').evaluate(v=>v.muted));
  await page.getByTitle('全屏（F）',{exact:true}).click();await page.waitForFunction(()=>!!document.fullscreenElement);
  await page.locator('.video-stage').hover({position:{x:30,y:30}});await page.waitForTimeout(250);
  check(name+' 全屏等待时仍能唤出控制栏',await page.locator('.player-controls').evaluate(el=>Number(getComputedStyle(el).opacity)>.9&&getComputedStyle(el).pointerEvents!=='none'));
  await page.screenshot({path:path.join(work,'waiting-fullscreen-controls.png')});
  await page.locator('.fullscreen-toolbar button').click();await page.waitForFunction(()=>!document.fullscreenElement);release();
 }
 await ready(from+1);await page.waitForTimeout(1200);
 const result=await page.evaluate(({name,from})=>{
  const d=window.__qa;d.record=false;
  const sample=d.samples.find(s=>s.episode===String(from+1)),frame=d.frames.find(s=>s.episode===String(from+1));
  const last=d.frames.findLast(s=>s.episode===String(from)),ended=d.events.find(s=>s.name==='ended'&&s.episode===String(from));
  const writes=d.saves.filter(s=>s.episode===from);
  return{name,from,to:from+1,frameGapMs:last&&frame?frame.at-last.at:null,
   finalWrites:writes.filter(s=>s.position===writes.at(-1)?.position).length,
   presentToFrameMs:sample&&frame?frame.at-sample.at:null,endedToFrameMs:ended&&frame?frame.at-ended.at:null,
   newFrames:d.frames.filter(s=>s.episode===String(from+1)).length,invalid:d.samples.filter(s=>s.ready<2||!s.width).length,
   bufferingSamples:d.samples.filter(s=>s.status).length,events:d.events,frames:d.frames,samples:d.samples};
 },{name,from});
 measurements.push(result);
 const {frameGapMs,finalWrites,presentToFrameMs,endedToFrameMs,newFrames,invalid,bufferingSamples}=result;
 check(name+' 新集持续解码且无空画面/缓冲提示',newFrames>10&&invalid===0&&bufferingSamples===0,{presentToFrameMs,endedToFrameMs,newFrames,invalid,bufferingSamples});
 if(!slow)check(name+' 暖切跨集帧间隔小于 350ms 且结束位置只保存一次',frameGapMs>0&&frameGapMs<350&&finalWrites===1,{frameGapMs,finalWrites});
};
async function jumpChecks(){
 const grid=episode=>page.locator('.episode-grid button').nth(episode-1);
 const video=()=>page.locator('video[data-active=true]');
 const control=()=>page.locator('.controls-row button').first();
 const start=async()=>{
  await page.goto(origin+'/?rate=1.5');await ready();
  await grid(4).click();await ready(4);
 };
 const seek=async position=>{
  await page.getByLabel('播放进度',{exact:true}).fill(String(position));
  await page.waitForFunction(p=>{const v=document.querySelector('video[data-active=true]');
   return !v.seeking&&v.readyState>=2&&v.videoWidth>0&&Math.abs(v.currentTime-p)<.15;
  },position,{timeout:2000});
 };
 const progressed=async (ep,position,timeout=2500)=>{
  // One preview frame after a seek or a fulfilled play() isn't continuous playback.
  await page.evaluate(()=>{const d=window.__qa;d.frames=[];d.saves=[];d.record=true;});
  return page.waitForFunction(({ep,position})=>{
   const v=document.querySelector('video[data-active=true]');
   const frames=window.__qa.frames.filter(f=>f.episode===String(ep));
   return v.dataset.episode===String(ep)&&!v.paused&&!v.seeking&&v.currentTime>position+.35&&
    frames.length>=5&&frames.at(-1).time>frames[0].time+.2&&!document.querySelector('.player-error,.switch-status');
  },{ep,position},{timeout}).then(()=>true,()=>false);
 };
 const scenario=async(name,test)=>{
  try{await test();}
  catch(error){if(checks.at(-1)?.ok!==false||checks.at(-1)?.name!==name)checks.push({name,ok:false,detail:error.message.slice(0,300)});
   process.exitCode=1;console.error(name,error.message.slice(0,300));}
  finally{release();}
 };
 const attempts=()=>page.evaluate(()=>window.__qa.requests.filter(r=>r.method==='POST'&&r.body.episode===4&&!r.body.prefetch).map(r=>r.body.start));
 const focus='鼠标跳集后空格暂停和继续，键盘聚焦按钮时仍可操作按钮';
 await scenario(focus,async()=>{
  await start();await page.keyboard.press('Space');await page.waitForTimeout(150);
  const paused=await video().evaluate(v=>v.paused);
  await page.keyboard.press('Space');const resumed=await progressed(4,0);
  const mute=page.getByTitle('静音（M）',{exact:true});await mute.focus();await page.keyboard.press('Space');
  check(focus,paused&&resumed&&await video().evaluate(v=>v.muted&&!v.paused)&&await mute.evaluate(b=>b===document.activeElement),{paused,resumed});
 });
 const reselect='跳集尚未完成时点回正在显示的集，迟到的目标不再抢播';
 await scenario(reselect,async()=>{
  gate=5;await start();await warm(1);await grid(5).click();await page.waitForSelector('.switch-status',{timeout:2000});
  await seek(6);await grid(4).click();release();
  const resumed=await progressed(4,6,1400);const starts=await attempts();
  check(reselect,resumed&&starts.length===1,{resumed,starts});
 });
 const pausePending='慢切集期间按空格立即显示播放键，交接完成后保持主动暂停';
 await scenario(pausePending,async()=>{
  gate=5;await start();await warm(1);await grid(5).click();await page.waitForSelector('.switch-status',{timeout:2000});
  await page.waitForFunction(()=>document.querySelector('video[data-active=true]').paused);
  await page.waitForTimeout(100);await page.keyboard.press('Space');await page.waitForTimeout(120);
  const label=await control().getAttribute('title');release();
  await page.waitForFunction(()=>document.querySelector('video[data-active=true]')?.dataset.episode==='5'&&!document.querySelector('.switch-status'),null,{timeout:3000});
  await page.waitForTimeout(1900);
  const paused=await video().evaluate(v=>v.paused&&v.currentTime<.5);
  await control().click({timeout:1500});const resumed=await progressed(5,0);
  check(pausePending,label==='播放（空格）'&&paused&&resumed,{label,paused,resumed});
 });
 const failActive=async()=>{
  await video().evaluate(v=>{
   const h=window.__qa.engines.findLast(row=>row.video===v).engine;
   h.trigger(h.constructor.Events.ERROR,{type:'otherError',details:'internalException',fatal:true,error:new Error('local fixture')});
  });
  await page.waitForSelector('.player-error',{timeout:1500});
 };
 for(const via of ['播放键','空格','画面单击','重试按钮']){
  const name='跳集后解码报错仍可拖动，'+via+'从最后拖到的位置恢复本集';
  await scenario(name,async()=>{
   await start();await failActive();await seek(3);await seek(7);
   if(via==='空格')await page.keyboard.press('Space');
   else if(via==='画面单击')await video().click({position:{x:50,y:90},timeout:1500});
   else if(via==='重试按钮')await page.locator('.player-error button').click({timeout:1500});
   else await control().click({timeout:1500});
   const resumed=await progressed(4,7,1400);const starts=await attempts();
   check(name,resumed&&starts.length===2&&Math.abs(starts[1]-7)<.2,{resumed,starts});
  });
 }
 const lastSeek='本集重试期间再次拖动，迟到的解码槽不能把进度拉回旧断点';
 await scenario(lastSeek,async()=>{
  await start();await failActive();await seek(4);
  gate=4;await control().click();await page.waitForSelector('.switch-status',{timeout:1800});
  await seek(6);await seek(9);release();const resumed=await progressed(4,9,1600);
  const time=await video().evaluate(v=>v.currentTime);
  const starts=await attempts();check(lastSeek,resumed&&time<12&&starts.length===2,{resumed,time,starts});
 });
 const silent='跳集后画面有缓存、播放调用成功但时钟不走，自动换槽续播且不跳到下一集';
 await scenario(silent,async()=>{
  await start();
  const at=await video().evaluate(v=>{
   window.__qa.frozen=v;v.pause();Object.defineProperty(v,'paused',{configurable:true,get:()=>false});
   v.play=async()=>{};return v.currentTime;
  });
  const resumed=await progressed(4,at,3400);
  const switched=await video().evaluate(v=>{const old=window.__qa.frozen;delete old.play;delete old.paused;return v!==old;});
  const starts=await attempts();check(silent,resumed&&switched&&starts.length===2&&Math.abs(starts[1]-at)<.2,{resumed,switched,starts,at});
 });
 const frozen='有缓冲但播放指令不推进时，从拖动点换槽恢复本集且不反复重建';
 await scenario(frozen,async()=>{
  await start();await control().click();await seek(3);await seek(7);
  await video().evaluate(v=>{window.__qa.frozen=v;v.play=()=>new Promise(()=>{});});
  await control().click();const resumed=await progressed(4,7,3400);
  const switched=await video().evaluate(v=>{const old=window.__qa.frozen;delete old.play;return v!==old;});
  const starts=await attempts();check(frozen,resumed&&switched&&starts.length===2&&Math.abs(starts[1]-7)<.2,{resumed,switched,starts});
 });
}
async function transitionChecks(){
 for(const rate of [1,1.5,3]){await page.goto(origin+'/?rate='+rate);await ready();for(let from=1;from<=3;from++){await warm(Math.max(4,rate*3));await transition(rate+'倍速自动切集 '+from,from);}}
 await page.goto(origin+'/?rate=1.5');await ready();
 for(let from=1;from<=3;from++){await warm(23);await transition('1.5倍速手动切集 '+from,from,'manual');}
 await page.goto(origin+'/?rate=3&transient');await ready();await warm(9);
 check('一次临时网络错误后本集播放期间重新完成预热',await page.evaluate(()=>window.__qa.requests.filter(r=>r.method==='POST'&&r.body?.episode===2).length===2&&document.querySelector('video[data-active=true]').dataset.episode==='1'));
 await transition('临时网络恢复后自动切集',1);
 check('临时网络恢复后片尾复用预热会话',await page.evaluate(()=>window.__qa.requests.filter(r=>r.method==='POST'&&r.body?.episode===2).length===2));
 gate=2;await page.goto(origin+'/?rate=3');await ready();await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=false]');return v?.videoWidth>0&&v.buffered.length&&v.buffered.end(0)>1;});await transition('三倍速慢线路预热',1,'slow');
 release();await page.goto(origin+'/?rate=3&duration=6');await ready();await transition('三倍速短集已完整缓存',1);
}
try{
 instance=await electron.launch({args:[path.join(work,'main.cjs')],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(work,'profile'),HG_QA_ORIGIN:origin,TEMP:work,TMP:work},timeout:60000});page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.message));
 await jumpChecks();
 if(!process.argv.includes('--jump-only'))await transitionChecks();
 await instance.evaluate(({BrowserWindow})=>{for(const window of BrowserWindow.getAllWindows())window.hide();});
 check('测试结束窗口隐藏静音，无渲染异常',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(w=>!w.isVisible())&&webContents.getAllWebContents().every(w=>w.isAudioMuted())));
}catch(error){checks.push({name:'自动切集性能验收',ok:false,error:error.message});console.error(error.message);process.exitCode=1;}
finally{release();await writeFile(path.join(work,'result.json'),JSON.stringify({checks,errors,measurements},null,2));if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}

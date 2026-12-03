// Account-free regression against the real Player and HLS decoders.
// Measures decoded frames and sustained playback, not just the selected episode label.
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','playback-handoff-qa');
await mkdir(work,{recursive:true});
// Use the reported cached episodes read-only; no account or upstream requests.
const nextCodec=process.argv.includes('--hevc')?'hevc':'h264';
const cache=path.join(process.env.APPDATA,'红果桌面','media-cache'),sources=new Map();
for(const item of await (await import('node:fs/promises')).readdir(cache,{withFileTypes:true})){
 if(!item.isDirectory())continue;const folder=path.join(cache,item.name);let meta;
 try{meta=JSON.parse(await readFile(path.join(folder,'complete.json'),'utf8'));}catch{continue;}
 if([190,191].includes(meta.episode)&&Math.abs(meta.duration-50.033008)<.01)sources.set(meta.episode+':'+meta.videoCodec,folder);
}
if(!sources.has('190:hevc')||!sources.has('191:'+nextCodec))throw new Error('Reported media cache unavailable');
await writeFile(path.join(work,'fixture.jsx'),String.raw`
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import Hls from 'hls.js';
import Player from '../../src/components/Player';
import '../../src/styles.css';
const query=new URLSearchParams(location.search),duration=50.033008,rate=3;
const data=window.__qa={requests:[],engines:[],events:[],frames:[],samples:[],record:false,transient:query.has('transient')};
const attach=Hls.prototype.attachMedia;Hls.prototype.attachMedia=function(video){data.engines.push({engine:this,video});return attach.call(this,video);};
const detail={series:{id:'12345678',title:'Local transition QA',totalEpisodes:2,cover:'',intro:'',tags:[],actors:[]},episodes:[190,191].map(index=>({index,vid:String(12345000+index),title:'Episode '+index,duration}))};
let counter=0;const sessions=new Map();
window.hongguo={
 async request(route,options={}){
  data.requests.push({route,method:options.method||'GET',body:options.body});
  if(route.endsWith('/seasons'))return{seriesId:'12345678',status:'single',currentSeason:1,seasons:[]};
  if(route.endsWith('/next-season'))return{seriesId:'12345678',status:'none',season:1,nextSeason:null,next:null,source:null,firstEpisode:null};
  if(route==='/media/session'&&options.method==='POST'){if(data.transient&&options.body.episode===2){data.transient=false;throw new TypeError('Failed to fetch');}const id=String(++counter),session={id,phase:'complete',duration,videoCodec:options.body.episode===190?'hevc':query.get('codec'),url:location.origin+'/media/'+duration+'/'+options.body.episode+'/'+id+'/index.m3u8'};sessions.set(id,session);return session;}
  if(route.startsWith('/media/session/')){const id=route.split('/').at(-1);if(options.method==='DELETE'){sessions.delete(id);return{};}return sessions.get(id);}
  if(route.startsWith('/catalog/danmaku'))return{seriesId:'12345678',vid:'12345671',source:'mobile',start:0,end:duration,items:[],hasMore:false};
  if(route.startsWith('/catalog/comments'))return{items:[],total:0,cursor:0,hasMore:false};
  throw new Error('Unexpected local transition route');
 },
 async getLibrary(){return{history:[],favorites:[]};},async saveProgress(){},onLibrary(){return()=>{};},onShutdown(){return()=>{};},onVisibility(fn){data.visibility=fn;return()=>{};},async window(){return false;}
};
function Fixture(){const [settings,update]=useState({theme:'dark',quality:'1080p',rate,autoplay:true,volume:0,cacheGB:4,danmaku:{enabled:false}});return <Player detail={detail} initialEpisode={190} settings={settings} isActive={true} accountKey='local' onSettings={patch=>update(old=>({...old,...patch}))} onClose={()=>{}} onLibrary={()=>{}}/>;}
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
 const match=file.match(/^media\/([0-9.]+)\/(\d+)\/\d+\/(.+)$/);
 if(match){if(Number(match[2])===gate&&/^seg[0-9]+/.test(match[3])&&Number(match[3].match(/[0-9]+/)[0])>=2)await new Promise(resolve=>held.push(resolve));file=path.join(sources.get(match[2]+(match[2]==='190'?':hevc':':'+nextCodec)),match[3]);}
 const body=await readFile(path.isAbsolute(file)?file:path.join(work,file));res.setHeader('Content-Type',file.endsWith('.m3u8')?'application/vnd.apple.mpegurl':file.endsWith('.m4s')||file.endsWith('.mp4')?'video/mp4':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(body);
}catch{res.writeHead(404);res.end();}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const origin='http://127.0.0.1:'+server.address().port,pageUrl=origin+'/?codec='+nextCodec;
let instance,page;const checks=[],errors=[];
const ready=async(episode=1)=>page.waitForFunction(episode=>{const v=document.querySelector('video[data-active=true]');return v?.dataset.episode===String(episode)&&v.currentTime>.15&&!v.paused&&v.videoWidth>0;},episode,{timeout:15000});
const snapshot=()=>page.evaluate(()=>({error:document.querySelector('.player-error')?.textContent||'',pending:document.querySelector('.switch-status')?.textContent||'',videos:[...document.querySelectorAll('video')].map(v=>({episode:v.dataset.episode,active:v.dataset.active,time:v.currentTime,duration:v.duration,paused:v.paused,ended:v.ended,ready:v.readyState,buffered:Array.from({length:v.buffered.length},(_,i)=>[v.buffered.start(i),v.buffered.end(i)])})),engines:window.__qa.engines.map(({engine})=>({destroyed:!engine.media,tail:engine.bufferedToEnd,live:engine.latestLevelDetails?.live,edge:engine.latestLevelDetails?.edge}))}));
const scenario=async(name,fn)=>{const started=performance.now();try{await fn();checks.push({name,ok:true,ms:Math.round(performance.now()-started)});}catch(e){checks.push({name,ok:false,errorType:e.name,snapshot:await snapshot()});process.exitCode=1;}console.log(JSON.stringify(checks.at(-1)));};
try{
 instance=await electron.launch({args:[path.join(work,'main.cjs')],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(work,'profile'),HG_QA_ORIGIN:pageUrl,TEMP:work,TMP:work},timeout:60000});page=await instance.firstWindow();page.on('pageerror',e=>errors.push(e.name));
 await scenario('N switches cached 190 to 191 without stuck preparation',async()=>{await ready(190);await page.waitForTimeout(700);await page.keyboard.press('n');await ready(191);});
 await scenario('natural completion advances to 191',async()=>{await page.goto(pageUrl);await ready(190);await page.waitForTimeout(700);await page.locator('video[data-active=true]').evaluate(v=>{v.currentTime=v.duration-.5;});await ready(191);});
 gate=191;
 await scenario('focus never replays the ended episode while next is pending',async()=>{
  await page.goto(pageUrl);await ready(190);await page.locator('video[data-active=true]').evaluate(v=>{v.currentTime=v.duration-.5;});
  await page.waitForFunction(()=>document.querySelector('video[data-active=true]')?.ended,undefined,{timeout:4000});
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));await page.waitForTimeout(400);
  if(!await page.locator('video[data-active=true]').evaluate(v=>v.ended&&v.paused&&v.currentTime>49))throw new Error('Focus replayed ended episode');
  release();await ready(191);
 });
 release();gate=191;
 await scenario('manual pause survives pending handoff and focus',async()=>{
  await page.goto(pageUrl);await ready(190);await page.keyboard.press('n');await page.keyboard.press('Space');
  const at=await page.locator('video[data-active=true]').evaluate(v=>v.currentTime);
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));await page.waitForTimeout(350);
  if(!await page.locator('video[data-active=true]').evaluate((v,at)=>v.paused&&Math.abs(v.currentTime-at)<.2,at))throw new Error('Pause moved');
  release();await page.waitForFunction(()=>{const v=document.querySelector('video[data-active=true]');return v?.dataset.episode==='191'&&v.paused&&!document.querySelector('.switch-status')&&!document.querySelector('.player-error');},undefined,{timeout:15000});
 });

 release();gate=191;
 await scenario('hide and restore during next preparation resumes the requested episode',async()=>{
  await page.goto(pageUrl);await ready(190);await page.keyboard.press('n');
  await page.evaluate(()=>window.__qa.visibility(false));await page.waitForTimeout(100);
  await page.evaluate(()=>window.__qa.visibility(true));release();await ready(191);
  if(await page.locator('.switch-status').count())throw new Error('Selection remained pending');
 });
 if(errors.length)throw new Error('Renderer exceptions in handoff regression');
}finally{release();await writeFile(path.join(work,'result-'+nextCodec+'.json'),JSON.stringify({nextCodec,checks,errors},null,2));if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}server.closeAllConnections();await new Promise(resolve=>server.close(resolve));}

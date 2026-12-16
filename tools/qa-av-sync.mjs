// Real Electron + local fMP4 HLS regression for long-play A/V sync self-healing.
// Injects only the mediaTime metadata passed to renderer callbacks; decoding stays real.
import { quietElectron as electron } from './quiet-electron.mjs';
import { build } from 'esbuild';
import { createServer } from 'node:http';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('..', import.meta.url));
const work = path.resolve(root, '_work', 'av-sync-qa');
if (!work.startsWith(path.resolve(root) + path.sep)) throw new Error('QA work directory escaped the repository');
await rm(work, { recursive: true, force: true });
await mkdir(work, { recursive: true });

const duration = 120;
const fixtureDir = path.join(work, String(duration));
await mkdir(fixtureDir, { recursive: true });
const generated = spawnSync(path.join(root, 'runtime', 'ffmpeg.exe'), [
  '-hide_banner', '-loglevel', 'error', '-y',
  '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=25',
  '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000',
  '-t', String(duration),
  '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-g', '25',
  '-c:a', 'aac', '-hls_time', '1', '-hls_list_size', '0', '-hls_playlist_type', 'vod',
  '-hls_segment_type', 'fmp4', '-hls_fmp4_init_filename', 'init.mp4',
  '-hls_segment_filename', path.join(fixtureDir, 'seg%03d.m4s'),
  path.join(fixtureDir, 'index.m3u8'),
], { cwd: fixtureDir, windowsHide: true, encoding: 'utf8' });
if (generated.status !== 0) throw new Error('Local A/V sync HLS fixture generation failed');

await writeFile(path.join(work, 'fixture.jsx'), String.raw`
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import Hls from 'hls.js';
import Player from '../../src/components/Player';
import '../../src/styles.css';

const duration=120;
const data=window.__qa={
  requests:[],loadSources:[],engines:[],currentTimeSets:[],statusTexts:[],diagnostics:[],
  mediaShift:0,observe:false,currentTimeWrapped:false,stop:()=>{}
};

// Record only app-driven currentTime writes on the active slot. Natural playback
// advances the native getter without touching this setter.
const currentDescriptor=Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype,'currentTime');
if(currentDescriptor&&currentDescriptor.get&&currentDescriptor.set&&currentDescriptor.configurable){
  Object.defineProperty(HTMLMediaElement.prototype,'currentTime',{
    configurable:true,enumerable:currentDescriptor.enumerable,
    get:currentDescriptor.get,
    set(value){
      const previous=currentDescriptor.get.call(this);
      if(data.observe&&this.dataset&&this.dataset.active==='true'){
        data.currentTimeSets.push({at:performance.now(),episode:this.dataset.episode,
          previous,next:value,delta:Number(value)-Number(previous),seeking:!!this.seeking});
      }
      return currentDescriptor.set.call(this,value);
    }
  });
  data.currentTimeWrapped=true;
}

// Shift only metadata delivered to renderer callbacks. Decoded frames and the
// media clock stay real; cancelling handles still maps to the native callback.
const nativeFrameCallback=HTMLVideoElement.prototype.requestVideoFrameCallback;
const nativeCancelFrameCallback=HTMLVideoElement.prototype.cancelVideoFrameCallback;
const handles=new WeakMap();
HTMLVideoElement.prototype.requestVideoFrameCallback=function(callback){
  const element=this;
  const wrapped=(now,metadata)=>{
    if(metadata&&data.mediaShift)metadata={...metadata,mediaTime:metadata.mediaTime-data.mediaShift};
    return callback(now,metadata);
  };
  const id=nativeFrameCallback.call(element,wrapped);
  let map=handles.get(element);
  if(!map){map=new Map();handles.set(element,map);}
  map.set(id,wrapped);
  return id;
};
HTMLVideoElement.prototype.cancelVideoFrameCallback=function(id){
  const map=handles.get(this),wrapped=map&&map.get(id);
  if(wrapped){map.delete(id);return nativeCancelFrameCallback.call(this,wrapped);}
  return nativeCancelFrameCallback.call(this,id);
};

const attachMedia=Hls.prototype.attachMedia;
Hls.prototype.attachMedia=function(video){
  data.engines.push({engine:this,video});
  return attachMedia.call(this,video);
};
const loadSource=Hls.prototype.loadSource;
Hls.prototype.loadSource=function(url){
  data.loadSources.push({at:performance.now(),url:String(url)});
  return loadSource.call(this,url);
};

const detail={
  series:{id:'12345678',title:'Local A/V sync QA',totalEpisodes:4,cover:'',intro:'',tags:[],actors:[]},
  episodes:Array.from({length:4},(_,i)=>({index:i+1,vid:String(12345671+i),title:'Episode '+(i+1),duration}))
};
let counter=0;
const sessions=new Map();
data.createdSessions=[];
window.hongguo={
  async request(route,options={}){
    data.requests.push({at:performance.now(),route,method:options.method||'GET',body:options.body});
    if(route.endsWith('/seasons'))return{seriesId:'12345678',status:'single',currentSeason:1,seasons:[]};
    if(route.endsWith('/next-season'))return{seriesId:'12345678',status:'none',season:1,nextSeason:null,next:null,source:null,firstEpisode:null};
    if(route==='/media/session'&&options.method==='POST'){
      const id=String(++counter);
      const body=options.body||{};
      const session={id,phase:'complete',duration,videoCodec:'h264',
        url:location.origin+'/media/'+duration+'/'+body.episode+'/'+id+'/index.m3u8'};
      sessions.set(id,session);
      data.createdSessions.push({id,episode:body.episode,start:body.start,url:session.url});
      return session;
    }
    if(route.startsWith('/media/session/')){
      const id=route.split('/').at(-1);
      if(options.method==='DELETE'){sessions.delete(id);return{};}
      return sessions.get(id);
    }
    if(route.startsWith('/catalog/danmaku'))return{seriesId:'12345678',vid:'12345671',source:'mobile',start:0,end:duration,items:[],hasMore:false};
    if(route.startsWith('/catalog/comments'))return{items:[],total:0,cursor:0,hasMore:false};
    throw new Error('Unexpected local av-sync route');
  },
  async getLibrary(){return{history:[],favorites:[]};},
  async saveProgress(){},
  onLibrary(){return()=>{};},
  onShutdown(){return()=>{};},
  onVisibility(){return()=>{};},
  async window(){return false;},
  async recordPlaybackDiagnostics(snapshot){data.diagnostics.push(snapshot);}
};

function Fixture(){
  const [settings,update]=useState({theme:'dark',quality:'1080p',rate:3,autoplay:true,volume:0,cacheGB:4,danmaku:{enabled:false}});
  const [open,setOpen]=useState(true);
  data.stop=()=>setOpen(false);
  return open
    ? <Player detail={detail} initialEpisode={1} settings={settings} isActive={true} accountKey='local'
        onSettings={patch=>update(old=>({...old,...patch}))} onClose={()=>setOpen(false)} onLibrary={()=>{}}/>
    : <div data-player-closed="true"/>;
}
createRoot(document.getElementById('root')).render(<Fixture/>);

function scanStatus(){
  const node=document.querySelector('.player-recovery-status');
  const text=node&&node.textContent?node.textContent.trim():'';
  if(text&&data.statusTexts.at(-1)?.text!==text)data.statusTexts.push({at:performance.now(),text});
  requestAnimationFrame(scanStatus);
}
requestAnimationFrame(scanStatus);
`);

await build({
  entryPoints: [path.join(work, 'fixture.jsx')],
  outfile: path.join(work, 'fixture.js'),
  bundle: true, format: 'iife', platform: 'browser', jsx: 'automatic',
  define: { 'process.env.NODE_ENV': '"production"' }, logLevel: 'silent',
  plugins: [{
    name: 'local-emoji',
    setup(builder) {
      builder.onLoad({ filter: /emoji-painter\.ts$/ }, async args => ({
        contents: (await readFile(args.path, 'utf8')).replace(/^const resources = .*$/m, 'const resources: Record<string, string> = {};'),
        loader: 'ts', resolveDir: path.dirname(args.path),
      }));
    },
  }],
});

await writeFile(path.join(work, 'index.html'), '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script src="/fixture.js"></script></body></html>');
await writeFile(path.join(work, 'main.cjs'), String.raw`
const {app,BrowserWindow}=require('electron');
app.setPath('userData',process.env.HG_TEST_DATA_DIR);
app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required');
app.whenReady().then(()=>{
  const window=new BrowserWindow({show:false,webPreferences:{backgroundThrottling:false,offscreen:true}});
  window.webContents.setAudioMuted(true);
  window.loadURL(process.env.HG_QA_ORIGIN);
});
app.on('window-all-closed',()=>app.quit());
`);

const server = createServer(async (request, response) => {
  try {
    let file = decodeURIComponent(new URL(request.url, 'http://localhost').pathname).slice(1) || 'index.html';
    if (file.includes('..')) throw new Error('Invalid fixture path');
    const media = file.match(/^media\/(\d+)\/\d+\/\d+\/(.+)$/);
    if (media) {
      if (Number(media[1]) !== duration) throw new Error('Unknown media fixture');
      file = media[1] + '/' + media[2];
    }
    const body = await readFile(path.join(work, file));
    response.setHeader('Content-Type', file.endsWith('.m3u8') ? 'application/vnd.apple.mpegurl'
      : file.endsWith('.m4s') || file.endsWith('.mp4') ? 'video/mp4'
      : file.endsWith('.js') ? 'application/javascript'
      : file.endsWith('.css') ? 'text/css' : 'text/html');
    response.end(body);
  } catch {
    response.writeHead(404); response.end();
  }
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const origin = 'http://127.0.0.1:' + server.address().port;

let instance, page;
const checks = [], pageErrors = [], measurements = {};
const check = (name, ok, detail = {}) => {
  const row = { name, ok: !!ok, ...detail };
  checks.push(row); console.log(JSON.stringify(row));
  if (!ok) process.exitCode = 1;
};
const activeState = () => page.evaluate(() => {
  const video = document.querySelector('video[data-active=true]');
  return video ? {
    episode: video.dataset.episode, time: video.currentTime, duration: video.duration,
    paused: video.paused, ready: video.readyState, width: video.videoWidth,
    rate: video.playbackRate, error: document.querySelector('.player-error p')?.textContent || '',
    status: document.querySelector('.player-recovery-status')?.textContent || '',
  } : null;
});
const episodeOnePosts = () => page.evaluate(() =>
  window.__qa.requests.filter(row => row.method === 'POST' && row.body?.episode === 1).length);
const episodeOneLoads = () => page.evaluate(() =>
  window.__qa.loadSources.filter(row => /\/media\/\d+\/1\/\d+\//.test(row.url)).length);

try {
  instance = await electron.launch({
    args: [path.join(work, 'main.cjs')],
    cwd: root,
    env: { ...process.env, HG_TEST_DATA_DIR: path.join(work, 'profile'), HG_QA_ORIGIN: origin, TEMP: work, TMP: work },
    timeout: 60000,
  });
  page = await instance.firstWindow();
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.waitForFunction(() => {
    const video = document.querySelector('video[data-active=true]');
    return window.__qa?.currentTimeWrapped && !!video && video.dataset.episode === '1'
      && video.currentTime > .8 && !video.paused && video.videoWidth > 0 && video.readyState >= 2
      && !document.querySelector('.player-error');
  }, undefined, { timeout: 30000 });

  // 1. Aligned playback: no correction and no source rebuild.
  await page.evaluate(() => { window.__qa.currentTimeSets = []; window.__qa.observe = true; });
  const normalPostsBefore = await episodeOnePosts();
  const normalLoadsBefore = await episodeOneLoads();
  const normalStart = (await activeState()).time;
  await page.waitForTimeout(5000);
  const normal = await page.evaluate(() => ({
    sets: window.__qa.currentTimeSets.filter(row => row.episode === '1'),
    posts: window.__qa.requests.filter(row => row.method === 'POST' && row.body?.episode === 1).length,
    loads: window.__qa.loadSources.filter(row => /\/media\/\d+\/1\/\d+\//.test(row.url)).length,
    diagnostics: window.__qa.diagnostics.length,
  }));
  const normalNow = await activeState();
  measurements.normal = { normalStart, normalNow, normalPostsBefore, normalPostsAfter: normal.posts, normalLoadsBefore, normalLoadsAfter: normal.loads, sets: normal.sets };
  check('正常对齐播放 5 秒不触发同步校正或重建', normalNow && normalNow.episode === '1' && !normalNow.paused
    && normalNow.width > 0 && normalNow.time - normalStart > 8 && normal.sets.length === 0
    && normal.posts === normalPostsBefore && normal.loads === normalLoadsBefore, measurements.normal);

  // 2. Inject a persistent -0.8s mediaTime offset to renderer callbacks.
  await page.evaluate(() => {
    window.__qa.currentTimeSets = [];
    window.__qa.statusTexts = [];
    window.__qa.mediaShift = .8;
  });
  await page.waitForFunction(() => window.__qa.currentTimeSets.some(row =>
    row.episode === '1' && row.delta > .01 && row.delta < .08), undefined, { timeout: 12000 });
  const soft = await page.evaluate(() => {
    const sets = window.__qa.currentTimeSets.filter(row => row.episode === '1' && row.delta > .01 && row.delta < .08);
    return {
      sets,
      posts: window.__qa.requests.filter(row => row.method === 'POST' && row.body?.episode === 1).length,
      loads: window.__qa.loadSources.filter(row => /\/media\/\d+\/1\/\d+\//.test(row.url)).length,
    };
  });
  measurements.soft = { ...soft, postsBefore: normalPostsBefore, loadsBefore: normalLoadsBefore };
  check('持续偏移先触发一次约 +0.03 秒轻量校正且不中断会话',
    soft.sets.length === 1 && soft.sets.every(row => row.delta > .01 && row.delta < .08)
    && soft.posts === normalPostsBefore && soft.loads === normalLoadsBefore, measurements.soft);

  // 3. Continued drift escalates to a new media session and Hls.loadSource.
  await page.waitForFunction(initial => window.__qa.requests.filter(row =>
    row.method === 'POST' && row.body?.episode === 1).length > initial, normalPostsBefore, { timeout: 15000 });
  const reload = await page.evaluate(() => {
    const posts = window.__qa.requests.filter(row => row.method === 'POST' && row.body?.episode === 1);
    const sessions = window.__qa.createdSessions.filter(row => row.episode === 1);
    const latest = sessions.at(-1);
    return {
      postCount: posts.length, session: latest,
      statusTexts: window.__qa.statusTexts.slice(),
      loads: window.__qa.loadSources.slice(),
    };
  });
  // Stop injecting drift immediately after the reload is committed so recovery
  // can be verified without another escalation cycle.
  await page.evaluate(() => { window.__qa.mediaShift = 0; });
  await page.waitForFunction(url => window.__qa.loadSources.some(row => row.url === url),
    reload.session?.url, { timeout: 10000 });
  await page.waitForFunction(() => window.__qa.statusTexts.some(row => row.text.includes('恢复音画同步')),
    undefined, { timeout: 5000 });
  await page.waitForFunction(start => {
    const video = document.querySelector('video[data-active=true]');
    return !!video && video.dataset.episode === '1' && !video.paused && video.readyState >= 2
      && video.videoWidth > 0 && video.currentTime >= Math.max(0, start - 1.5);
  }, Number(reload.session?.start || 0), { timeout: 15000 });
  const recovered = await activeState();
  const recoveredA = recovered.time;
  await page.waitForTimeout(1600);
  const recoveredB = (await activeState()).time;
  measurements.reload = {
    postCount: reload.postCount, sessionId: reload.session?.id, sessionStart: reload.session?.start,
    loadSourceUrlMatched: reload.loads.some(row => row.url === reload.session?.url),
    statusTexts: reload.statusTexts, recoveredA, recoveredB,
  };
  check('漂移持续时重建当前片源并显示恢复音画同步提示',
    reload.postCount > normalPostsBefore && !!reload.session
    && reload.loads.some(row => row.url === reload.session.url)
    && reload.statusTexts.some(row => row.text.includes('恢复音画同步'))
    && recoveredB - recoveredA > .8 && !recovered.paused && recovered.width > 0, measurements.reload);

  // 4. Once aligned again, playback stays stable without rebuilding repeatedly.
  await page.evaluate(() => { window.__qa.currentTimeSets = []; });
  const stablePosts = await episodeOnePosts();
  const stableLoads = await episodeOneLoads();
  await page.waitForTimeout(4500);
  const stable = await page.evaluate(() => ({
    sets: window.__qa.currentTimeSets.filter(row => row.episode === '1' && row.delta > .005 && row.delta < .1),
    posts: window.__qa.requests.filter(row => row.method === 'POST' && row.body?.episode === 1).length,
    loads: window.__qa.loadSources.filter(row => /\/media\/\d+\/1\/\d+\//.test(row.url)).length,
  }));
  const stableNow = await activeState();
  measurements.stable = { stablePosts, stableLoads, ...stable, stableNow };
  check('恢复对齐后不再反复重建且画面持续解码', stable.posts === stablePosts && stable.loads === stableLoads
    && stable.sets.length === 0 && stableNow && !stableNow.paused && stableNow.width > 0
    && stableNow.time - recoveredB > 6, measurements.stable);

  // 5. Closing the player flushes the bounded diagnostic ledger with the sync actions.
  await page.evaluate(() => window.__qa.stop());
  await page.waitForSelector('[data-player-closed=true]', { state: 'attached', timeout: 10000 });
  await page.waitForTimeout(300);
  const diagnostics = await page.evaluate(() => window.__qa.diagnostics.flatMap(snapshot => snapshot?.events || []));
  const syncSeek = diagnostics.some(event => event.stage === 'decoder' && event.action === 'seek' && event.reason === 'none');
  const syncReload = diagnostics.some(event => event.stage === 'deck' && event.action === 'reconnect' && event.reason === 'pipeline-failed');
  measurements.diagnostics = { count: diagnostics.length, syncSeek, syncReload };
  check('有界播放诊断记录包含轻量校正与同步重建事件', syncSeek && syncReload, measurements.diagnostics);
  check('验收过程无页面异常', pageErrors.length === 0, { pageErrors });
} catch (error) {
  check('音画同步自愈验收执行', false, { errorType: error.name, errorMessage: String(error.message || '').slice(0, 300) });
  console.error(error.message);
} finally {
  await writeFile(path.join(work, 'result.json'), JSON.stringify({ checks, pageErrors, measurements }, null, 2));
  if (instance) {
    await instance.evaluate(({ app }) => app.quit()).catch(() => {});
    await instance.close().catch(() => {});
  }
  server.closeAllConnections();
  await new Promise(resolve => server.close(resolve));
}

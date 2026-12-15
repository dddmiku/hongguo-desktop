// Real Player + HLS regression for a transient source error while preparing the next episode.
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {spawnSync} from 'node:child_process';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','next-episode-recovery'),duration=4;
await mkdir(path.join(work,String(duration)),{recursive:true});
const clip=spawnSync(path.join(root,'runtime','ffmpeg.exe'),['-hide_banner','-loglevel','error','-y','-f','lavfi','-i','testsrc2=s=320x180:r=25','-f','lavfi','-i','sine=frequency=440:sample_rate=48000','-t',String(duration),'-c:v','libx264','-preset','ultrafast','-pix_fmt','yuv420p','-g','25','-c:a','aac','-hls_time','1','-hls_list_size','0','-hls_playlist_type','vod','-hls_segment_type','fmp4','-hls_fmp4_init_filename','init.mp4','-hls_segment_filename',path.join(work,String(duration),'seg%03d.m4s'),path.join(work,String(duration),'index.m3u8')],{cwd:path.join(work,String(duration)),windowsHide:true,encoding:'utf8'});
if(clip.status!==0)throw new Error('Local recovery fixture generation failed');

await writeFile(path.join(work,'fixture.jsx'),String.raw`
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import Player from '../../src/components/Player';
import '../../src/styles.css';
const query=new URLSearchParams(location.search),rate=1.25,duration=${duration};
const data=window.__qa={requests:[],sessions:new Map(),remainingFailures:Number(query.get('failures')||0)};
let counter=0;
const detail={series:{id:'12345678',title:'下一集恢复回归',totalEpisodes:2,cover:'',intro:'',tags:[],actors:[]},episodes:Array.from({length:2},(_,i)=>({index:i+1,vid:String(12345671+i),title:'Episode '+(i+1),duration}))};
window.hongguo={
 async request(route,options={}){
  data.requests.push({route,method:options.method||'GET',body:options.body});
  if(route.endsWith('/seasons'))return{seriesId:'12345678',status:'single',currentSeason:1,seasons:[]};
  if(route.endsWith('/next-season'))return{seriesId:'12345678',status:'none',season:1,nextSeason:null,next:null,source:null,firstEpisode:null};
  if(route==='/media/session'&&options.method==='POST'){
   const episode=Number(options.body.episode),id=String(++counter);
   const fail=episode===2&&data.remainingFailures>0;if(fail)data.remainingFailures--;
   const session={id,phase:fail?'preparing':'complete',duration,videoCodec:'h264',url:location.origin+'/media/'+duration+'/'+episode+'/'+id+'/index.m3u8'};
   data.sessions.set(id,{...session,fail});
   return session;
  }
  if(route.startsWith('/media/session/')){
   const id=route.split('/').at(-1);if(options.method==='DELETE'){data.sessions.delete(id);return{};}
   const session=data.sessions.get(id);
   if(session?.fail)return{...session,phase:'error',error:'手机播放接口暂时不可用，请稍后重试当前集',errorCode:'UPSTREAM_UNAVAILABLE'};
   return session;
  }
  if(route.startsWith('/catalog/danmaku'))return{seriesId:'12345678',vid:'12345671',source:'mobile',start:0,end:duration,items:[],hasMore:false};
  if(route.startsWith('/catalog/comments'))return{items:[],total:0,cursor:0,hasMore:false};
  throw new Error('Unexpected local recovery route '+route);
 },
 async getLibrary(){return{history:[],favorites:[]};},async saveProgress(){},onLibrary(){return()=>{};},onShutdown(){return()=>{};},onVisibility(){return()=>{};},async window(){return false;}
};
function Fixture(){const [settings,update]=useState({theme:'dark',quality:'1080p',rate,autoplay:true,volume:0,cacheGB:4,danmaku:{enabled:false}});return <Player detail={detail} initialEpisode={1} settings={settings} isActive={true} accountKey='local' onSettings={patch=>update(old=>({...old,...patch}))} onClose={()=>{}} onLibrary={()=>{}}/>;}
createRoot(document.getElementById('root')).render(<Fixture/>);
`);
await build({entryPoints:[path.join(work,'fixture.jsx')],outfile:path.join(work,'fixture.js'),bundle:true,format:'iife',platform:'browser',jsx:'automatic',define:{'process.env.NODE_ENV':'"production"'},logLevel:'silent',plugins:[{name:'local-emoji',setup(builder){builder.onLoad({filter:/emoji-painter\.ts$/},async args=>({contents:(await readFile(args.path,'utf8')).replace(/^const resources = .*$/m,'const resources: Record<string,string> = {};'),loader:'ts',resolveDir:path.dirname(args.path)}));}}]});
await writeFile(path.join(work,'index.html'),'<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script src="/fixture.js"></script></body></html>');
await writeFile(path.join(work,'main.cjs'),String.raw`const {app,BrowserWindow}=require('electron');app.setPath('userData',process.env.HG_TEST_DATA_DIR);app.commandLine.appendSwitch('autoplay-policy','no-user-gesture-required');app.whenReady().then(()=>{const window=new BrowserWindow({show:false,webPreferences:{backgroundThrottling:false,offscreen:true}});window.webContents.setAudioMuted(true);window.loadURL(process.env.HG_QA_ORIGIN);});app.on('window-all-closed',()=>app.quit());`);

const server=createServer(async(req,res)=>{try{
 let file=decodeURIComponent(new URL(req.url,'http://localhost').pathname).slice(1)||'index.html';
 if(file.includes('..'))throw new Error('Invalid fixture path');
 const media=file.match(/^media\/(\d+)\/\d+\/\d+\/(.+)$/);if(media)file=media[1]+'/'+media[2];
 const body=await readFile(path.join(work,file));
 res.setHeader('Content-Type',file.endsWith('.m3u8')?'application/vnd.apple.mpegurl':file.endsWith('.m4s')||file.endsWith('.mp4')?'video/mp4':file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(body);
}catch{res.writeHead(404);res.end();}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));const origin='http://127.0.0.1:'+server.address().port;
let instance,page;const checks=[],errors=[];
const check=(name,ok,detail={})=>{checks.push({name,ok,detail});console.log(JSON.stringify(checks.at(-1)));if(!ok)throw new Error(name);};
const playing=episode=>page.waitForFunction(episode=>{const v=document.querySelector('video[data-active=true]');return v?.dataset.episode===String(episode)&&v.currentTime>.15&&!v.paused&&v.videoWidth>0;},episode,{timeout:20000});
try{
 instance=await electron.launch({args:[path.join(work,'main.cjs')],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(work,'profile'),HG_QA_ORIGIN:origin,TEMP:work,TMP:work},timeout:60000});
 page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.message));page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});

 await page.goto(origin+'/?failures=2');await playing(1);
 await playing(2);
 const transient=await page.evaluate(()=>({
  episode:document.querySelector('video[data-active=true]')?.dataset.episode,
  error:document.querySelector('.player-error')?.textContent||'',
  requests:window.__qa.requests.filter(item=>item.route==='/media/session'&&item.method==='POST'&&item.body?.episode===2).length,
 }));
 check('本集播完后会话内瞬态片源错误有界重试并自动切到下一集',transient.episode==='2'&&transient.requests===3&&!transient.error,transient);

 await page.goto(origin+'/?failures=999');await playing(1);
 await page.waitForSelector('.player-error',{timeout:20000});
 const persistent=await page.evaluate(()=>({
  episode:document.querySelector('video[data-active=true]')?.dataset.episode,
  text:document.querySelector('.player-error p')?.textContent||'',
  button:document.querySelector('.player-error button')?.textContent||'',
 }));
 check('重试预算耗尽后明确说明下一集未开始且按钮指向正确集数',
   persistent.episode==='1'&&persistent.text.includes('第 2 集暂时未能开始')&&!persistent.text.includes('当前集')&&persistent.button==='重试第 2 集',
   persistent);
 await page.evaluate(()=>{window.__qa.remainingFailures=0;});
 await page.getByRole('button',{name:'重试第 2 集',exact:true}).click();
 await playing(2);
 check('点击下一集重试按钮后恢复并开始真实解码',await page.evaluate(()=>!document.querySelector('.player-error')&&document.querySelector('video[data-active=true]')?.dataset.episode==='2'));

 await instance.evaluate(({BrowserWindow})=>{for(const window of BrowserWindow.getAllWindows())window.hide();});
 check('测试结束窗口隐藏静音且无渲染异常',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(w=>!w.isVisible())&&webContents.getAllWebContents().every(w=>w.isAudioMuted())));
}catch(error){
 checks.push({name:'下一集恢复验收',ok:false,error:error.message});console.error(error.stack);process.exitCode=1;
 if(page)await page.screenshot({path:path.join(work,'failure.png')}).catch(()=>{});
}finally{
 await writeFile(path.join(work,'result.json'),JSON.stringify({checks,errors},null,2));
 if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
 server.closeAllConnections();await new Promise(resolve=>server.close(resolve));
}

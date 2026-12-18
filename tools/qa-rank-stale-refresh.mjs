/**
 * 红果桌面排行榜缓存刷新串页回归（PC 1.5.35）
 * 参考 tools/qa-series-pagination.mjs 的受控排行榜夹具（2026-12-17）与 1.5.34 自动补批实现。
 * 流程：
 * 1) 在 localStorage 放入 37 部旧缓存（cursor 为旧会话游标），模拟上次会话残留；
 * 2) 首次进入排行榜：服务端返回 10 部首屏的 stale 视图（cached+updating=true，前缀与旧缓存一致），
 *    并同时挂起旧游标续页；
 * 3) 1.5 秒轮询返回新的 10 部首屏（新会话游标），旧游标续页随后被释放；
 * 4) 核对页面最终只保留新会话自动补批的 99 部，旧会话响应不得混入，数量不得停在 70。
 * 依赖：esbuild、本地 Electron、_work/rank-stale-refresh 输出目录。
 */
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','rank-stale-refresh');
await mkdir(work,{recursive:true});
const fixture=String.raw`
import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Catalog from '../../src/components/Catalog';import '../../src/styles.css';
const rows=(base,start,end)=>Array.from({length:end-start},(_,i)=>({id:String(base+start+i),title:'样片 '+(start+i),cover:'',intro:'',totalEpisodes:20,tags:['第2季'],actors:[]}));
const old37=rows(10000000,0,37),old10=old37.slice(0,10),old27=old37.slice(10,37);
const fresh10=rows(20000000,0,10),fresh27a=rows(20000000,10,37),fresh27b=rows(20000000,37,64),fresh35=rows(20000000,64,99);
const cachePayload=[{key:'/catalog/rank?board=recommend&genre=series',at:Date.now(),data:{items:old37,hasMore:true,cursor:'old-chain-1',resumable:true}}];
localStorage.setItem('hongguo:public-catalog-v2',JSON.stringify(cachePayload));
localStorage.removeItem('hongguo:catalog-selection-v1');
const state=window.__qa={requests:[],pending:null,firstNoCursor:0};
state.releaseOld=()=>{const done=state.pending;state.pending=null;if(done)done();};
window.hongguo={async request(route){
 const url=new URL(route,'http://fixture.invalid'),params=url.searchParams,board=params.get('board')||'',genre=params.get('genre')||'',cursor=params.get('cursor')||'',limit=params.get('limit')||'';
 state.requests.push({route,board,genre,cursor,limit,refresh:params.get('refresh')});
 if(board==='recommend'&&genre==='series'){
  if(!cursor){state.firstNoCursor++;return state.firstNoCursor===1?{items:old10,hasMore:true,cursor:'old-page1-out',resumable:true,cached:true,stale:true,updating:true}:{items:fresh10,hasMore:true,cursor:'new-1',resumable:true,cached:true,updating:false};}
  if(cursor==='old-page1-out'||cursor==='old-chain-1'){await new Promise(resolve=>state.pending=resolve);return {items:old27,hasMore:true,cursor:'old-chain-2',resumable:true};}
  if(cursor==='old-chain-2')return {items:old27,hasMore:true,cursor:'old-chain-3',resumable:true};
  if(cursor==='old-chain-3')return {items:rows(10000000,64,72),hasMore:false,cursor:''};
  if(cursor==='new-1')return {items:fresh27a,hasMore:true,cursor:'new-2',resumable:true};
  if(cursor==='new-2')return {items:fresh27b,hasMore:true,cursor:'new-3',resumable:true};
  if(cursor==='new-3')return {items:fresh35,hasMore:false,cursor:''};
 }
 throw new Error('unexpected '+route);
}};
function Fixture(){const [genre,setGenre]=useState('short_play');return <div className="app-shell"><main className="app-main"><div className="content-scroll"><Catalog page="rank" query="" genre={genre} accountKey="local" favorites={[]} history={[]} onOpen={()=>{}} onFavorite={()=>{}} onGenre={setGenre}/></div></main></div>;}
createRoot(document.getElementById('root')).render(<Fixture/>);
`;
await writeFile(path.join(work,'fixture.jsx'),fixture);
await build({entryPoints:[path.join(work,'fixture.jsx')],outfile:path.join(work,'fixture.js'),bundle:true,format:'iife',platform:'browser',jsx:'automatic',define:{'process.env.NODE_ENV':'"production"'},logLevel:'silent'});
await writeFile(path.join(work,'index.html'),'<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script src="/fixture.js"></script></body></html>');
await writeFile(path.join(work,'main.cjs'),String.raw`const {app,BrowserWindow}=require('electron');app.setPath('userData',process.env.HG_TEST_DATA_DIR);app.whenReady().then(()=>{const window=new BrowserWindow({width:1100,height:800,show:false,webPreferences:{contextIsolation:false,nodeIntegration:false,sandbox:true,backgroundThrottling:false,offscreen:true}});window.webContents.setAudioMuted(true);window.loadURL(process.env.HG_QA_ORIGIN);});app.on('window-all-closed',()=>app.quit());`);
const server=createServer(async(req,res)=>{try{const file=decodeURIComponent(new URL(req.url,'http://localhost').pathname).slice(1)||'index.html';if(file.includes('..'))throw new Error('Outside fixture');res.setHeader('Content-Type',file.endsWith('.css')?'text/css':file.endsWith('.js')?'application/javascript':'text/html');res.end(await readFile(path.join(work,file)));}catch{res.writeHead(404);res.end();}});
await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
const origin='http://127.0.0.1:'+server.address().port,checks=[],errors=[];let instance,page;
const check=(name,ok,detail)=>{checks.push({name,ok,...(detail===undefined?{}:{detail})});console.log(JSON.stringify(checks.at(-1)));if(!ok)throw new Error(name);};
try{
 const env={...process.env,HG_TEST_DATA_DIR:path.join(work,'profile'),HG_QA_ORIGIN:origin,TEMP:work,TMP:work};delete env.ELECTRON_RUN_AS_NODE;
 instance=await electron.launch({args:[path.join(work,'main.cjs')],cwd:root,env,timeout:60000});page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
 await page.waitForFunction(()=>window.__qa&&window.__qa.firstNoCursor===1);
 await page.waitForTimeout(300);
 const early=await page.evaluate(()=>window.__qa.requests.map(r=>r.cursor));
 check('旧缓存恢复后首屏过期更新期间不发送旧游标续页',await page.locator('.catalog-page .series-card').count()===37&&!early.some(c=>c.startsWith('old-')),early);
 await page.waitForFunction(()=>window.__qa.firstNoCursor===2,undefined,{timeout:8000});
 await page.waitForFunction(()=>document.querySelectorAll('.catalog-page .series-card').length===99,undefined,{timeout:10000});
 const ids=await page.locator('.catalog-page .series-card').evaluateAll(nodes=>nodes.map(node=>node.dataset.seriesId));
 const expected=Array.from({length:99},(_,i)=>String(20000000+i));
 check('新会话首屏轮询返回后自动补齐 99 部且不混入旧会话',JSON.stringify(ids)===JSON.stringify(expected),{count:ids.length,first:ids[0],last:ids[98]});
 const reqs=await page.evaluate(()=>window.__qa.requests.map(r=>({cursor:r.cursor,limit:r.limit})));
 check('旧会话响应保持挂起或丢弃，未产生旧游标续页',reqs.every(r=>!r.cursor.startsWith('old-')),reqs);
 check('新会话补批全部使用 27 部批次并停止在真实末页',reqs.filter(r=>r.cursor).length===3&&reqs.filter(r=>r.cursor).every(r=>r.limit==='27')&&await page.locator('.load-more').count()===0);
 await page.evaluate(()=>window.__qa.releaseOld());
 await page.waitForTimeout(400);
 const afterRelease=await page.evaluate(()=>document.querySelectorAll('.catalog-page .series-card').length);
 check('释放被挂起的旧游标响应后页面仍保持 99 部新会话作品',afterRelease===99&&JSON.stringify(await page.locator('.catalog-page .series-card').evaluateAll(nodes=>nodes.map(node=>node.dataset.seriesId)))===JSON.stringify(expected),{afterRelease});
 check('验收窗口隐藏静音且运行中无渲染异常',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())));
}catch(error){checks.push({name:'排行榜缓存刷新串页回归',ok:false,errorType:error.name,message:error.message});console.error(error.name+': '+error.message);process.exitCode=1;}
finally{
 await writeFile(path.join(work,'result.json'),JSON.stringify({ok:checks.length>0&&checks.every(item=>item.ok),passed:checks.filter(item=>item.ok).length,failed:checks.filter(item=>!item.ok).length,checks,errors,fixture:'real Catalog React component; restored old cache, stale cached first page with updating, poll for fresh session, delayed old continuation; hidden silent Electron'},null,2));
 if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
 await new Promise(resolve=>server.close(resolve));
}

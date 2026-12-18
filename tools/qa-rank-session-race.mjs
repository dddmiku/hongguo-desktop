/**
 * 红果桌面排行榜会话串页回归（PC 1.5.35）
 * 参考 tools/qa-series-pagination.mjs 的受控排行榜夹具（2026-12-17）与 1.5.34 自动补批实现。
 * 流程：
 * 1) 用真实 Catalog 组件挂载排行榜夹具；
 * 2) 首屏返回 10 部旧缓存（cached=true, updating=true），并挂起其旧游标续页请求；
 * 3) 轮询拿到新会话首屏后释放旧会话响应，核对旧响应不会混入新列表；
 * 4) 新会话继续自动补批到末页 99 部；再切新季榜验证新鲜缓存仍会自动续页。
 * 依赖：esbuild、本地 Electron、_work/rank-session-race 输出目录。
 */
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','rank-session-race');
await mkdir(work,{recursive:true});
const fixture=String.raw`
import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Catalog from '../../src/components/Catalog';import '../../src/styles.css';
localStorage.removeItem('hongguo:catalog-selection-v1');localStorage.removeItem('hongguo:public-catalog-v2');
const state=window.__qa={requests:[],oldPending:null};
state.releaseOld=()=>{const done=state.oldPending;state.oldPending=null;if(done)done();};
const rows=(base,start,end)=>Array.from({length:end-start},(_,i)=>({id:String(base+start+i),title:'样片 '+(start+i),cover:'',intro:'',totalEpisodes:20,tags:['第2季'],actors:[]}));
const old10=rows(10000000,0,10),oldP2=[...rows(10000000,8,10),...rows(10000000,10,35)],oldP3=rows(10000000,35,62),oldP4=rows(10000000,62,70);
const new10=rows(20000000,0,10),newP2=rows(20000000,10,37),newP3=rows(20000000,37,64),newP4=rows(20000000,64,99);
const cache10=rows(30000000,0,10),cacheP2=rows(30000000,10,37),cacheP3=rows(30000000,37,45);
let firstPages=0;
window.hongguo={async request(route){
 const url=new URL(route,'http://fixture.invalid'),params=url.searchParams,board=params.get('board')||'',genre=params.get('genre')||'',cursor=params.get('cursor')||'',limit=params.get('limit')||'';
 state.requests.push({route,board,genre,cursor,limit,refresh:params.get('refresh')});
 if(board==='recommend'&&genre==='series'){
  if(!cursor){firstPages++;return firstPages===1?{items:old10,hasMore:true,cursor:'old-p1',resumable:true,cached:true,stale:true,updating:true}:{items:new10,hasMore:true,cursor:'new-p1',resumable:true,cached:false,updating:false};}
  if(cursor==='old-p1'){await new Promise(resolve=>state.oldPending=resolve);return {items:oldP2,hasMore:true,cursor:'old-p2',resumable:true};}
  if(cursor==='old-p2')return {items:oldP3,hasMore:true,cursor:'old-p3',resumable:true};
  if(cursor==='old-p3')return {items:oldP4,hasMore:false,cursor:''};
  if(cursor==='new-p1')return {items:newP2,hasMore:true,cursor:'new-p2',resumable:true};
  if(cursor==='new-p2')return {items:newP3,hasMore:true,cursor:'new-p3',resumable:true};
  if(cursor==='new-p3')return {items:newP4,hasMore:false,cursor:''};
 } 
 if(board==='new'&&genre==='series'){
  if(!cursor)return {items:cache10,hasMore:true,cursor:'cached-p1',resumable:true,cached:true,updating:false};
  if(cursor==='cached-p1')return {items:cacheP2,hasMore:true,cursor:'cached-p2',resumable:true};
  if(cursor==='cached-p2')return {items:cacheP3,hasMore:false,cursor:''};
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
 const firstId=()=>page.evaluate(()=>document.querySelector('.catalog-page .series-card')?.dataset.seriesId||'');
 await page.waitForFunction(()=>document.querySelectorAll('.catalog-page .series-card').length===10);
 await page.waitForTimeout(200);
 const before=await page.evaluate(()=>window.__qa.requests.map(r=>({cursor:r.cursor,limit:r.limit})));
 check('首屏是旧缓存且更新中时不提前续页旧游标',await firstId()==='10000000'&&before.length===1&&before[0].cursor===''&&before[0].limit==='10',before);
 await page.waitForFunction(()=>document.querySelector('.catalog-page .series-card')?.dataset.seriesId==='20000000',undefined,{timeout:8000});
 const mid=await page.evaluate(()=>window.__qa.requests.map(r=>r.cursor));
 check('轮询刷新出新的首屏会话',await firstId()==='20000000'&&mid.filter(cursor=>cursor==='').length===2&&!mid.includes('old-p1'),mid);
 await page.evaluate(()=>window.__qa.releaseOld());
 await page.waitForFunction(()=>document.querySelectorAll('.catalog-page .series-card').length===99,undefined,{timeout:8000});
 const ids=await page.locator('.catalog-page .series-card').evaluateAll(nodes=>nodes.map(node=>node.dataset.seriesId));
 const expected=Array.from({length:99},(_,i)=>String(20000000+i));
 const ranks=await page.locator('.catalog-page .rank-number').allTextContents();
 check('新会话自动补批到 99 部且不混入旧会话或重复作品',JSON.stringify(ids)===JSON.stringify(expected)&&ranks.every((rank,i)=>rank===String(i+1).padStart(2,'0')),{count:ids.length,first:ids[0],last:ids[99-1]});
 const after=await page.evaluate(()=>window.__qa.requests);
 check('旧会话没有产生续页请求，所有续页都是 27 部新会话批次',after.every(r=>!r.cursor.startsWith('old-'))&&after.filter(r=>r.cursor).length===3&&after.filter(r=>r.cursor).every(r=>r.limit==='27'),after.map(r=>({cursor:r.cursor,limit:r.limit})));
 check('加载完成后隐藏续页哨兵且无错误提示',await page.locator('.load-more').count()===0&&await page.locator('.catalog-warning').count()===0);
 await page.getByRole('group',{name:'排行榜类型'}).getByRole('button',{name:'新季榜',exact:true}).click();
 await page.waitForFunction(()=>document.querySelectorAll('.catalog-page .series-card').length===45,undefined,{timeout:8000});
 const cachedIds=await page.locator('.catalog-page .series-card').evaluateAll(nodes=>nodes.map(node=>node.dataset.seriesId));
 check('未过期的磁盘缓存首屏仍从缓存游标自动续页',cachedIds.length===45&&cachedIds[0]==='30000000'&&cachedIds[44]==='30000044');
 check('验收窗口隐藏静音且运行中无渲染异常',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())));
}catch(error){checks.push({name:'排行榜会话串页回归',ok:false,errorType:error.name,message:error.message});console.error(error.name+': '+error.message);process.exitCode=1;}
finally{
 await writeFile(path.join(work,'result.json'),JSON.stringify({ok:checks.length>0&&checks.every(item=>item.ok),passed:checks.filter(item=>item.ok).length,failed:checks.filter(item=>!item.ok).length,checks,errors,fixture:'real Catalog React component; stale first page, delayed old-session continuation and polling refresh; hidden silent Electron'},null,2));
 if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
 await new Promise(resolve=>server.close(resolve));
}

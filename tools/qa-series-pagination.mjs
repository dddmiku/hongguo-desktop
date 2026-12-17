/**
 * 红果桌面排行榜连续自动补批受控回归（PC 1.5.34）
 * 参考 1.5.32 版受控分页脚本与 1.5.34 排行榜自动补批改动（2026-12-17）。
 * 流程：
 * 1) 用真实 Catalog 组件挂载受控排行榜夹具；
 * 2) 核对首屏 10 部后无需滚动自动按 27 部批次补到官方末页；
 * 3) 核对失败重试、刷新、切榜隔离与迟到响应；
 * 4) 核对所有请求保持榜单/游标/批次契约且窗口隐藏静音。
 * 依赖：esbuild、本地 Electron、_work/series-pagination-qa 输出目录。
 */
import {quietElectron as electron} from './quiet-electron.mjs';
import {build} from 'esbuild';
import {createServer} from 'node:http';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';

const root=process.cwd(),work=path.join(root,'_work','series-pagination-qa');
await mkdir(work,{recursive:true});
const fixture=String.raw`
import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Catalog from '../../src/components/Catalog';import '../../src/styles.css';
localStorage.removeItem('hongguo:catalog-selection-v1');localStorage.removeItem('hongguo:public-catalog-v2');
const state=window.__qa={requests:[],completed:[],pending:[],block:null,fail:{board:'recommend',cursor:'recommend-p1+/= &?'}};
state.release=()=>{for(const resolve of state.pending.splice(0))resolve();};
const token=(board,page)=>board+'-p'+page+'+/= &?';
const rows=(board,start,end)=>Array.from({length:end-start},(_,index)=>({id:String((board==='recommend'?12345678:22345678)+start+index),title:board+' '+(start+index),cover:'',intro:'',totalEpisodes:20,tags:['第2季'],actors:[]}));
window.hongguo={async request(route){
 const params=new URLSearchParams(route.split('?')[1]),board=params.get('board'),genre=params.get('genre'),cursor=params.get('cursor')||'',request={route,board,genre,cursor,refresh:params.get('refresh')};
 state.requests.push(request);
 if(state.block?.board===board&&state.block.cursor===cursor){state.block=null;await new Promise(resolve=>state.pending.push(resolve));}
 if(state.fail?.board===board&&state.fail.cursor===cursor){state.fail=null;throw new Error("Error invoking remote method 'api:request': Error: 后续榜单暂未加载，请重试");}
 let result;
 if(genre!=='series')result={items:[],hasMore:false,cursor:''};
 else if(!cursor)result={items:rows(board,0,10),hasMore:true,cursor:token(board,1)};
 else if(cursor===token(board,1))result={items:rows(board,8,18),hasMore:true,cursor:token(board,2)};
 else if(cursor===token(board,2))result={items:rows(board,18,23),hasMore:false,cursor:''};
 else throw new Error('榜单游标串用');
 state.completed.push(request);return result;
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
const check=(name,ok)=>{checks.push({name,ok});console.log(JSON.stringify(checks.at(-1)));if(!ok)throw new Error(name);};
const countAtLeast=expected=>page.waitForFunction(expected=>document.querySelectorAll('.catalog-page .series-card').length>=expected,expected,{timeout:8000});
const more=()=>page.getByRole('button',{name:'加载更多故事',exact:true});
const boardButton=label=>page.getByRole('group',{name:'排行榜类型'}).getByRole('button',{name:label,exact:true});
const token=(board,index)=>board+'-p'+index+'+/= &?';
const rowsMatch=(board,length)=>page.locator('.catalog-page .series-card').evaluateAll((nodes,{board,length})=>nodes.length===length&&nodes.every((node,index)=>node.dataset.seriesId===String((board==='recommend'?12345678:22345678)+index)),{board,length});
const ranksMatch=async length=>{const ranks=await page.locator('.catalog-page .rank-number').allTextContents();return ranks.length===length&&ranks.every((rank,index)=>rank===String(index+1).padStart(2,'0'));};
try{
 const env={...process.env,HG_TEST_DATA_DIR:path.join(work,'profile'),HG_QA_ORIGIN:origin,TEMP:work,TMP:work};delete env.ELECTRON_RUN_AS_NODE;
 instance=await electron.launch({args:[path.join(work,'main.cjs')],cwd:root,env,timeout:60000});page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
 await page.waitForSelector('.catalog-warning',{timeout:15000});
 check('首屏 10 部完成后无需滚动即自动请求下一页，失败保留首屏并给出重试',await rowsMatch('recommend',10)&&await page.locator('.catalog-warning').getByRole('button',{name:'重试',exact:true}).count()===1&&await page.evaluate(()=>window.__qa.requests.length>=2));
 await page.locator('.catalog-warning').getByRole('button',{name:'重试',exact:true}).click();
 await countAtLeast(23);
 check('重试后无需再次滚动自动补齐到末页并按 ID 去重、名次连续',await rowsMatch('recommend',23)&&await ranksMatch(23)&&await more().count()===0&&await page.locator('.catalog-warning').count()===0);
 check('所有请求均为 10 部首屏与 27 部续页批次，游标正确编码且保持当前榜单',await page.evaluate(cursor=>{const q=window.__qa.requests;const first=q.find(r=>r.cursor===''&&r.board==='recommend');return !!first&&new URLSearchParams(first.route.split('?')[1]).get('limit')==='10'&&q.filter(r=>r.cursor).every(r=>r.board==='recommend'&&r.genre==='series'&&new URLSearchParams(r.route.split('?')[1]).get('limit')==='27'&&r.cursor.startsWith('recommend-p'))&&q.some(r=>r.cursor===cursor);},token('recommend',1)));
 await boardButton('新季榜').click();
 await countAtLeast(23);
 check('切换榜单后自动补批到末页且不混入旧榜作品',await rowsMatch('new',23)&&await ranksMatch(23)&&await more().count()===0);
 check('新季榜使用独立游标批次',await page.evaluate(()=>window.__qa.requests.filter(r=>r.board==='new'&&r.cursor).every(r=>r.cursor.startsWith('new-p'))));
 await page.evaluate(()=>window.__qa.block={board:'new',cursor:''});
 await page.getByRole('button',{name:'刷新',exact:true}).click();
 await page.waitForFunction(()=>window.__qa.pending.length===1);
 check('刷新带 refresh 参数且等待期间保留完整片单',await rowsMatch('new',23)&&await page.evaluate(()=>{const r=window.__qa.requests.at(-1);return r.board==='new'&&r.cursor===''&&r.refresh==='true';}));
 await page.evaluate(()=>window.__qa.release());
 await countAtLeast(23);
 check('刷新完成后重新自动补批到末页',await rowsMatch('new',23)&&await ranksMatch(23)&&await more().count()===0);
 await boardButton('推荐榜').click();
 await countAtLeast(23);
 await page.evaluate(()=>window.__qa.block={board:'new',cursor:'new-p1+/= &?'});
 await boardButton('新季榜').click();
 await page.waitForFunction(()=>window.__qa.pending.length===1);
 await boardButton('推荐榜').click();
 await page.waitForFunction(()=>document.querySelectorAll('.catalog-page .series-card').length>=10);
 const completed=await page.evaluate(()=>window.__qa.completed.length);
 await page.evaluate(()=>window.__qa.release());
 await page.waitForFunction(completed=>window.__qa.completed.length>completed,completed);
 await countAtLeast(23);
 check('跨榜后迟到的新季榜分页不能覆盖或混入推荐榜',await rowsMatch('recommend',23)&&await boardButton('推荐榜').getAttribute('aria-pressed')==='true'&&await more().count()===0);
 check('验收窗口隐藏静音且运行中无渲染异常',errors.length===0&&await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())));
}catch(error){checks.push({name:'系列排行榜分页验收',ok:false,errorType:error.name,message:error.message});console.error(error.name+': '+error.message);process.exitCode=1;}
finally{
 await writeFile(path.join(work,'result.json'),JSON.stringify({ok:checks.length>0&&checks.every(item=>item.ok),passed:checks.filter(item=>item.ok).length,failed:checks.filter(item=>!item.ok).length,checks,errors,fixture:'real Catalog React component; controlled independent ranking pages, automatic rank prefetch, retries, refresh and delayed responses; hidden silent Electron'},null,2));
 if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
 await new Promise(resolve=>server.close(resolve));
}

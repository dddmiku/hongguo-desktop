/**
 * 红果桌面 1.5.33 离线缓存回归验收
 * 参考 tools/qa-catalog-autoload.mjs 的隔离夹具协议（2026-12-16）与 1.5.33 缓存设计。
 * 流程：
 * 1) 构建真实 Catalog 组件 + 本地夹具服务器，首次进入排行榜加载 10 部；
 * 2) 滚动到第 2 页（10→37），验证总请求数为 2，不重复请求首屏；
 * 3) 页面 reload 模拟重启，等待出现 37 部缓存，并确认无重复首屏请求；
 * 4) 再次滚动触发第 3 页，确认离线状态游标仍可续页并核对无渲染异常。
 * 依赖：esbuild、本地 Electron、_work/catalog-offline-cache-qa。
 */
import { quietElectron as electron } from '../tools/quiet-electron.mjs';
import { build } from 'esbuild';
import { createServer } from 'node:http';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
const root = process.cwd(), work = path.join(root, '_work', 'catalog-offline-cache-qa');
await mkdir(work, { recursive: true });
const fixture = String.raw`
import React,{useState} from 'react';import {createRoot} from 'react-dom/client';import Catalog from '../../src/components/Catalog';import '../../src/styles.css';
localStorage.removeItem('hongguo:catalog-selection-v1');
const q=window.__qa={requests:[]};
const rows=(prefix,start,end)=>Array.from({length:end-start},(_,i)=>({id:String(prefix+start+i),title:'缓存样片 '+(start+i),cover:'',intro:'',totalEpisodes:30,tags:['奇幻'],actors:[],score:'8.2',heatText:'1234万热度'}));
window.hongguo={async request(route){
  const url=new URL(route,'http://fixture.invalid'),pathname=url.pathname,cursor=url.searchParams.get('cursor')||'';
  q.requests.push({pathname,board:url.searchParams.get('board'),cursor,limit:url.searchParams.get('limit'),refresh:url.searchParams.get('refresh')});
  if(pathname==='/catalog/rank'){
    if(!cursor)return{items:rows(10000000,0,10),hasMore:true,cursor:'p1',resumable:true};
    if(cursor==='p1')return{items:rows(10000000,10,37),hasMore:true,cursor:'p2',resumable:true};
    if(cursor==='p2')return{items:rows(10000000,37,64),hasMore:false,cursor:''};
  }
  if(pathname==='/catalog/browse')return{items:rows(20000000,0,18),hasMore:false,cursor:'',filters:{groups:[]}};
  if(pathname==='/catalog/filters')return{filters:{groups:[]}};
  if(pathname==='/account/session')return{loggedIn:false,uid:'',nickname:'',avatar:'',mobile:''};
  if(pathname==='/media/cache/settings')return{};
  throw new Error('unexpected '+route);
}};
function F(){const [genre,setGenre]=useState('series');return <div className="app-shell"><main className="app-main"><div className="content-scroll"><Catalog page="rank" query="" genre={genre} accountKey="local" favorites={[]} history={[]} onOpen={()=>{}} onFavorite={()=>{}} onGenre={setGenre}/></div></main></div>;}
createRoot(document.getElementById('root')).render(<F/>);
`;
await writeFile(path.join(work, 'fixture.jsx'), fixture);
await build({ entryPoints: [path.join(work, 'fixture.jsx')], outfile: path.join(work, 'fixture.js'), bundle: true, format: 'iife', platform: 'browser', jsx: 'automatic', define: { 'process.env.NODE_ENV': '"production"' }, logLevel: 'silent' });
await writeFile(path.join(work, 'index.html'), '<!doctype html><html><head><meta charset="utf-8"><link rel="stylesheet" href="/fixture.css"></head><body><div id="root"></div><script src="/fixture.js"></script></body></html>');
await writeFile(path.join(work, 'main.cjs'), String.raw`const {app,BrowserWindow}=require('electron');app.setPath('userData',process.env.HG_TEST_DATA_DIR);app.whenReady().then(()=>{const w=new BrowserWindow({width:1100,height:800,show:false,webPreferences:{contextIsolation:false,nodeIntegration:false,sandbox:true,backgroundThrottling:false,offscreen:true}});w.webContents.setAudioMuted(true);w.loadURL(process.env.HG_QA_ORIGIN);});app.on('window-all-closed',()=>app.quit());`);
const server = createServer(async (req, res) => { try { const file = decodeURIComponent(new URL(req.url, 'http://x').pathname).slice(1) || 'index.html'; if (file.includes('..')) throw new Error('x'); res.setHeader('Content-Type', file.endsWith('.css') ? 'text/css' : file.endsWith('.js') ? 'application/javascript' : 'text/html'); res.end(await readFile(path.join(work, file))); } catch { res.writeHead(404); res.end(); } });
await new Promise(r => server.listen(0, '127.0.0.1', r));
const origin = 'http://127.0.0.1:' + server.address().port;
const env = { ...process.env, HG_TEST_DATA_DIR: path.join(work, 'profile'), HG_QA_ORIGIN: origin, TEMP: work, TMP: work }; delete env.ELECTRON_RUN_AS_NODE;
const app = await electron.launch({ args: [path.join(work, 'main.cjs')], cwd: root, env, timeout: 60000 });
const checks = [], errors = []; const check = (name, ok, detail) => { checks.push({ name, ok, detail }); console.log(JSON.stringify(checks.at(-1))); if (!ok) process.exitCode = 1; };
try {
  const page = await app.firstWindow(); page.on('pageerror', e => errors.push(e.name));
  await page.waitForSelector('.catalog-rank .series-card', { timeout: 10000 });
  check('首屏加载缓存样片', await page.locator('.catalog-rank .series-card').count() === 10, { count: await page.locator('.catalog-rank .series-card').count() });
  const scroll = () => page.locator('.content-scroll').evaluate(async node => { await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); node.scrollTop = node.scrollHeight; node.dispatchEvent(new Event('scroll')); });
  await scroll();
  await page.waitForFunction(() => document.querySelectorAll('.catalog-rank .series-card').length === 37, undefined, { timeout: 5000 });
  check('首屏 10 部后滚动续页直接加载到 37 部', await page.locator('.catalog-rank .series-card').count() === 37 && await page.evaluate(() => window.__qa.requests.filter(r => r.pathname === '/catalog/rank').length === 2), { requests: await page.evaluate(() => window.__qa.requests) });
  await page.reload(); await page.waitForSelector('.catalog-rank .series-card', { timeout: 10000 });
  await page.waitForFunction(() => document.querySelectorAll('.catalog-rank .series-card').length === 37, undefined, { timeout: 5000 });
  const afterReload = await page.evaluate(() => window.__qa.requests.filter(r => r.pathname === '/catalog/rank'));
  check('刷新页面/重启后立即显示 37 部且不重复加载首屏', await page.locator('.catalog-rank .series-card').count() === 37 && afterReload.length <= 1 && afterReload[0]?.cursor === '', { requests: afterReload });
  await scroll();
  await page.waitForFunction(() => document.querySelectorAll('.catalog-rank .series-card').length === 64, undefined, { timeout: 5000 });
  check('缓存恢复后继续滚动按游标加载第 3 页到 64 部', await page.evaluate(() => window.__qa.requests.some(r => r.cursor === 'p2')), { requests: await page.evaluate(() => window.__qa.requests.filter(r => r.pathname === '/catalog/rank')) });
  check('运行无渲染异常', errors.length === 0, { errors });
} catch (e) { check('离线缓存回归执行', false, { errorType: e.name, message: String(e.message).slice(0, 200) }); }
finally { await writeFile(path.join(work, 'result.json'), JSON.stringify({ checks, errors }, null, 2)); await app.evaluate(({ app }) => app.quit()).catch(() => {}); await app.close().catch(() => {}); server.close(); }

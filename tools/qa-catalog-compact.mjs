// Synthetic all-expanded catalog QA. No product main, signer, account or network access.
import {expect} from '@playwright/test';
import {quietElectron as electron} from './quiet-electron.mjs';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';

const root=process.cwd(),out=path.join(root,'_work/catalog-expanded'),fixture=path.join(out,'fixture-app');
const baseline=process.argv.includes('--baseline'),red=process.argv.includes('--red')||baseline,checks=[],metrics={};
await mkdir(fixture,{recursive:true});
let renderer=process.env.HG_QA_INDEX_PATH||path.join(root,'dist/index.html');
if(baseline&&!process.env.HG_QA_INDEX_PATH){
  const directory=path.join(out,'baseline-app');await mkdir(directory,{recursive:true});
  createRequire(import.meta.url)('@electron/asar').extractAll(path.join(root,'release/win-unpacked/resources/app.asar'),directory);
  renderer=path.join(directory,'dist/index.html');
}
const groups=[
  {type:'category_dim_theme',name:'题材',items:Array.from({length:36},(_,i)=>({id:'cate_theme_'+(i+1),name:'合成题材'+String(i+1).padStart(2,'0')}))},
  {type:'category_dim_role',name:'设定',items:Array.from({length:52},(_,i)=>({id:'cate_role_'+(i+1),name:'合成设定'+String(i+1).padStart(2,'0')}))},
  {type:'category_dim_epoch',name:'背景',items:Array.from({length:18},(_,i)=>({id:'cate_epoch_'+(i+1),name:'合成背景'+String(i+1).padStart(2,'0')}))},
  {type:'gender',name:'受众',items:[{id:'1',name:'男频'},{id:'0',name:'女频'}]},
  {type:'online_time',name:'上新时间',items:[7,14,30,90].map(days=>({id:'days_'+days,name:days+'天内'}))},
  {type:'creation_status',name:'连载状态',items:[{id:'creation_status_0',name:'已完结'},{id:'creation_status_1',name:'连载中'}]},
  {type:'category_dim_art_style',name:'画风',items:[{id:'cate_style_1',name:'3D漫'},{id:'cate_style_2',name:'2D漫'},{id:'cate_style_3',name:'表情包'}]},
];

function fixturePreload(){
  const {contextBridge,ipcRenderer}=require('electron');
  const bridge={request:(route,options)=>ipcRenderer.invoke('fixture:request',route,options)};
  for(const name of ['getSettings','saveSettings','getLibrary','getHistory','saveProgress','toggleFavorite','removeHistory','syncLibrary','setOnline','recordPlaybackDiagnostics','window','openExternal','exportDiagnostics','checkUpdate','downloadUpdate'])bridge[name]=(...args)=>ipcRenderer.invoke('fixture:call',name,args);
  bridge.mediaRequestResult=async()=>({ok:false,error:{code:'FIXTURE_NO_MEDIA',message:'Fixture does not play media'}});
  for(const name of ['onUpdate','onVisibility','onShutdown','onLibrary','onSettings','onSession'])bridge[name]=()=>()=>{};
  contextBridge.exposeInMainWorld('hongguo',bridge);
}
function fixtureMain(data){
  const {app,BrowserWindow,ipcMain}=require('electron');
  app.setPath('userData',data.profile);
  const state=globalThis.__catalogCompactQa={requests:[],unexpected:[],blockedNetwork:0};
  const settings={theme:'dark',quality:'auto',rate:1,autoplay:false,volume:0,cacheGB:4,closeToTray:false,bossKey:'Ctrl+Shift+B'};
  const library={history:[],favorites:[]};
  const rows=Array.from({length:12},(_,i)=>({id:String(99900001+i),title:'合成样片'+String(i+1).padStart(2,'0'),cover:'',intro:'Synthetic renderer fixture',totalEpisodes:10,tags:[],actors:[]}));
  const filters=genre=>({groups:data.groups.filter(group=>genre==='comic_series'||!['creation_status','category_dim_art_style'].includes(group.type))});
  ipcMain.handle('fixture:request',async(_event,route)=>{
    const u=new URL(route,'https://fixture.invalid'),params=Object.fromEntries(u.searchParams);
    state.requests.push({path:u.pathname,params});
    if(u.pathname==='/account/session')return{loggedIn:false,uid:'',nickname:'',avatar:'',mobile:''};
    if(u.pathname==='/health')return{ok:true,version:'fixture',signer:false};
    if(u.pathname==='/catalog/filters')return{filters:filters(params.genre)};
    if(u.pathname==='/catalog/search/suggestions')return{items:[],queries:[]};
    if(['/catalog/home','/catalog/browse','/catalog/rank','/catalog/search'].includes(u.pathname))return{items:rows,filters:filters(params.genre),hasMore:false,cursor:''};
    if(u.pathname==='/media/cache')return{bytes:0,limit:1,entries:0,active:0};
    if(u.pathname==='/media/cache/settings')return{};
    state.unexpected.push(u.pathname);throw new Error('Unexpected fixture API route');
  });
  ipcMain.handle('fixture:call',async(_event,name,args)=>{
    if(name==='getSettings')return settings;
    if(name==='saveSettings')return Object.assign(settings,args[0]);
    if(name==='getLibrary'||name==='removeHistory'||name==='toggleFavorite')return library;
    if(name==='getHistory')return{items:[],total:0,cursor:null};
    if(name==='syncLibrary')return{library,warnings:[]};
    if(name==='checkUpdate')return{available:false,version:'fixture',url:'',sha256:'',notes:''};
    if(['setOnline','saveProgress','recordPlaybackDiagnostics','window','openExternal','exportDiagnostics','downloadUpdate'].includes(name))return{};
    state.unexpected.push(name);throw new Error('Unexpected fixture bridge method');
  });
  app.whenReady().then(()=>{
    const window=new BrowserWindow({width:1360,height:900,useContentSize:true,frame:false,show:false,webPreferences:{preload:data.preload,contextIsolation:true,nodeIntegration:false,sandbox:true,backgroundThrottling:false,offscreen:true}});
    globalThis.__catalogCompactWindow=window;
    window.webContents.setAudioMuted(true);
    window.webContents.session.webRequest.onBeforeRequest({urls:['http://*/*','https://*/*']},(_details,callback)=>{state.blockedNetwork++;callback({cancel:true});});
    window.loadFile(data.renderer);
  });
  app.on('window-all-closed',()=>app.quit());
}
const preload=path.join(fixture,'preload.cjs'),main=path.join(fixture,'main.cjs');
await writeFile(preload,'('+fixturePreload.toString()+')();');
await writeFile(main,'('+fixtureMain.toString()+')('+JSON.stringify({profile:path.join(fixture,'profile'),preload,renderer,groups})+');');

const check=(name,ok,dimensions)=>{checks.push({name,ok,...(dimensions?{dimensions}:{})});console.log(JSON.stringify(checks.at(-1)));if(!ok)process.exitCode=1;};
let instance,page,stage='launch';const errors=[];
const shelf=()=>page.locator('.category-shelf, .category-panel');
const dimension=async()=>shelf().evaluate(element=>{const r=element.getBoundingClientRect();return{width:Math.round(r.width*10)/10,height:Math.round(r.height*10)/10};});
const browse=()=>instance.evaluate(()=>globalThis.__catalogCompactQa.requests.filter(row=>row.path==='/catalog/browse'));
const waitQuery=async(patch)=>{await expect.poll(async()=>{const calls=await browse();return Object.entries(patch).every(([key,value])=>calls.at(-1)?.params[key]===value);},{timeout:5000}).toBe(true);};
const row=name=>shelf().getByRole('group',{name,exact:true});
const pick=async(group,option,query)=>{await row(group).getByRole('button',{name:option,exact:true}).click();await waitQuery(query);};
const rowsVisible=async(expected)=>{
  await expect.poll(()=>shelf().locator('.category-row').count()).toBe(expected);
  return shelf().locator('.category-row').evaluateAll(rows=>rows.every(row=>{const r=row.getBoundingClientRect();const s=getComputedStyle(row);return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';}));
};
const allInline=async()=>shelf().locator('.category-options').evaluateAll(areas=>areas.every(area=>{
  const s=getComputedStyle(area),r=area.getBoundingClientRect(),buttons=[...area.querySelectorAll('button')];
  return s.flexWrap==='wrap'&&area.scrollWidth<=area.clientWidth+1&&area.scrollHeight<=area.clientHeight+1&&
    buttons.every(button=>{const b=button.getBoundingClientRect(),bs=getComputedStyle(button);return b.width>0&&b.height>0&&bs.display!=='none'&&bs.visibility!=='hidden'&&b.left>=r.left-1&&b.right<=r.right+1&&b.top>=r.top-1&&b.bottom<=r.bottom+1;});
}));
const layout=async()=>page.evaluate(()=>{
  const content=document.querySelector('.content-scroll'),shelf=document.querySelector('.category-shelf, .category-panel'),grid=document.querySelector('.series-grid');
  const s=shelf?.getBoundingClientRect(),g=grid?.getBoundingClientRect();
  const horizontalOverflow=document.documentElement.scrollWidth>innerWidth+1||!!content&&content.scrollWidth>content.clientWidth+1;
  return {noHorizontalOverflow:!horizontalOverflow,separateRegions:!!s&&!!g&&s.bottom<=g.top+1,shelfHeight:s?Math.round(s.height):0,gridGap:s&&g?Math.round(g.top-s.bottom):null};
});
try{
  instance=await electron.launch({args:[main],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(fixture,'profile'),HG_TEST_BACKGROUND:'1',TEMP:out,TMP:out},timeout:60000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  stage='boot';await page.waitForSelector('.app-shell');await page.evaluate(()=>localStorage.clear());await page.reload();await page.waitForSelector('.app-shell');
  stage='browse-navigation';await page.getByRole('navigation',{name:'主导航',exact:true}).getByRole('button',{name:'探索片库',exact:true}).click();
  await shelf().waitFor();await waitQuery({genre:'short_play'});
  check('initial short-play categories need no expand operation',await rowsVisible(5));
  check('initial source options are all inline with natural wrapping',await allInline());
  check('no category accordion, more popup, or drawer hides options',await shelf().locator('.category-more,.category-popover,[role=dialog],.category-expand').count()===0);
  stage='comic-genre';
  const genreTabs=page.getByRole('tablist',{name:'作品类型',exact:true});
  await genreTabs.getByRole('tab',{name:'漫剧',exact:true}).click();await waitQuery({genre:'comic_series'});
  await page.waitForFunction(()=>document.querySelectorAll('.series-card').length===12);
  check('all seven comic dimensions are expanded immediately',await rowsVisible(7));
  const names=['题材','设定','背景','受众','上新时间','连载状态','画风'];
  const counts=await Promise.all(names.map(name=>row(name).locator('.category-options button').count()));
  check('all upstream options plus All are retained in each dimension',counts.every((count,index)=>count===[37,53,19,3,5,3,4][index]),{counts});
  check('every comic option is displayed without hidden row scrolling',await allInline());
  const originalSettingOrder=await row('设定').locator('.category-options button').allTextContents();
  stage='single-and-combined-selection';
  await pick('设定','合成设定49',{setting:'cate_role_49'});
  await expect(row('设定').getByRole('button',{name:'合成设定49',exact:true})).toHaveAttribute('aria-pressed','true');
  check('selecting retains source order and clicked-option focus',JSON.stringify(await row('设定').locator('.category-options button').allTextContents())===JSON.stringify(originalSettingOrder)&&await row('设定').getByRole('button',{name:'合成设定49',exact:true}).evaluate(button=>button===document.activeElement));
  await pick('设定','合成设定50',{setting:'cate_role_50'});
  check('each dimension is single-select',await row('设定').locator('.category-options button[aria-pressed=true]').count()===1&&await row('设定').getByRole('button',{name:'合成设定49',exact:true}).getAttribute('aria-pressed')==='false');
  await pick('设定','合成设定49',{setting:'cate_role_49'});
  await pick('题材','合成题材35',{theme:'cate_theme_35',setting:'cate_role_49'});
  await pick('背景','合成背景18',{background:'cate_epoch_18',theme:'cate_theme_35',setting:'cate_role_49'});
  await pick('受众','女频',{gender:'0'});
  check('gender string zero remains visibly active',await row('受众').getByRole('button',{name:'女频',exact:true}).getAttribute('aria-pressed')==='true');
  await pick('上新时间','14天内',{days:'days_14'});
  await pick('连载状态','已完结',{status:'creation_status_0'});
  await pick('画风','2D漫',{style:'cate_style_2'});
  const applied=(await browse()).at(-1).params;
  check('all selected dimensions reach actual renderer IPC browse query',Object.entries({genre:'comic_series',theme:'cate_theme_35',setting:'cate_role_49',background:'cate_epoch_18',gender:'0',days:'days_14',status:'creation_status_0',style:'cate_style_2'}).every(([key,value])=>applied[key]===value));
  check('source options remain fully visible after combined selection',await allInline()&&await rowsVisible(7));
  stage='keyboard-wrapped-options';
  const settingArea=row('设定').locator('.category-options'),allSetting=row('设定').getByRole('button',{name:'全部',exact:true});
  await allSetting.focus();
  const firstLine=await settingArea.evaluate(area=>{const rects=[...area.querySelectorAll('button')].map(button=>button.getBoundingClientRect());const first=rects[0];return{top:first.top,nextTop:Math.min(...rects.filter(rect=>rect.top>first.top+1).map(rect=>rect.top))};});
  await page.keyboard.press('ArrowDown');
  const down=await settingArea.evaluate(area=>{const active=document.activeElement;return{inside:area.contains(active),top:active.getBoundingClientRect().top};});
  check('ArrowDown moves to the adjacent visual option line',down.inside&&Number.isFinite(firstLine.nextTop)&&Math.abs(down.top-firstLine.nextTop)<1);
  await page.keyboard.press('ArrowUp');
  check('ArrowUp returns to the preceding visual line',await settingArea.evaluate((area,top)=>area.contains(document.activeElement)&&Math.abs(document.activeElement.getBoundingClientRect().top-top)<1,firstLine.top));
  await page.keyboard.press('End');
  check('End focuses the last inline option',await row('设定').getByRole('button',{name:'合成设定52',exact:true}).evaluate(button=>button===document.activeElement));
  await page.keyboard.press('ArrowRight');
  check('ArrowRight wraps to the first option',await allSetting.evaluate(button=>button===document.activeElement));
  await page.keyboard.press('ArrowLeft');
  check('ArrowLeft wraps to the last option',await row('设定').getByRole('button',{name:'合成设定52',exact:true}).evaluate(button=>button===document.activeElement));
  await page.keyboard.press('Home');await page.keyboard.press('ArrowRight');await page.keyboard.press('Enter');await waitQuery({setting:'cate_role_1'});
  check('keyboard activation reaches the actual IPC browse query',(await browse()).at(-1).params.setting==='cate_role_1');
  await pick('设定','合成设定49',{setting:'cate_role_49'});
  stage='genre-scope';
  await genreTabs.getByRole('tab',{name:'真人短剧',exact:true}).click();await waitQuery({genre:'short_play'});
  check('short-play categories also remain fully expanded on switch',await rowsVisible(5));
  const shortQuery=(await browse()).at(-1).params;
  check('comic-only values do not leak to short-play query',!shortQuery.status&&!shortQuery.style);
  check('short-play does not render unsupported comic controls',await row('连载状态').count()===0&&await row('画风').count()===0);
  await pick('设定','合成设定01',{setting:'cate_role_1'});
  await genreTabs.getByRole('tab',{name:'AI 剧',exact:true}).click();await waitQuery({genre:'ai_series',setting:''});
  check('AI genre has a separate selection scope and all five categories',await rowsVisible(5));
  await genreTabs.getByRole('tab',{name:'真人短剧',exact:true}).click();await waitQuery({genre:'short_play',setting:'cate_role_1'});
  await pick('设定','全部',{setting:''});
  check('All clears only its own single dimension',!(await browse()).at(-1).params.setting);
  await genreTabs.getByRole('tab',{name:'漫剧',exact:true}).click();await waitQuery(applied);
  const restored=(await browse()).at(-1).params;
  check('returning to comic restores every combined filter',await rowsVisible(7)&&Object.entries(applied).every(([key,value])=>restored[key]===value));
  stage='responsive-layout';
  for(const [width,height] of [[1360,900],[900,720],[760,720]]){
    await instance.evaluate(({BrowserWindow},{width,height})=>BrowserWindow.getAllWindows()[0].setContentSize(width,height),{width,height});
    await page.waitForTimeout(120);
    const key=width+'x'+height;metrics[key]={...await dimension(),...await layout()};
    check('all categories and options stay inline at '+width+'px',await rowsVisible(7)&&await allInline());
    check('no horizontal overflow or filter/poster overlap at '+width+'px',metrics[key].noHorizontalOverflow&&metrics[key].separateRegions,metrics[key]);
    check('full dimension labels remain readable at '+width+'px',await shelf().locator('.category-row-label').evaluateAll(labels=>labels.every(label=>label.scrollWidth<=label.clientWidth+1)));
    await shelf().scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(out,'expanded-'+key+'.png')});
  }
  await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(1360,900));
  await page.waitForTimeout(120);
  stage='summary-and-reset';
  const summary=shelf().locator('.category-summary');
  check('summary retains all seven selected dimension badges',await summary.locator('button').count()===7);
  await shelf().getByRole('button',{name:'移除合成设定49筛选',exact:true}).click();await waitQuery({setting:'',theme:'cate_theme_35'});
  check('summary removal clears only its dimension',!(await browse()).at(-1).params.setting&&(await browse()).at(-1).params.theme==='cate_theme_35');
  await shelf().getByRole('button',{name:'重置筛选',exact:true}).click();await waitQuery({theme:'',setting:'',background:''});
  const resetQuery=(await browse()).at(-1).params;
  check('reset clears all filters and keeps categories fully expanded',['theme','setting','background','gender','days','status','style'].every(key=>!resetQuery[key])&&await summary.locator('button').count()===0&&await rowsVisible(7)&&await allInline());
  await page.screenshot({path:path.join(out,'expanded-wide-reset.png')});
}catch(error){
  const snapshot=page?await page.evaluate(()=>({hasBridge:!!window.hongguo,rootChildren:document.querySelector('#root')?.childElementCount||0,bodyWidth:document.body.clientWidth,bodyHeight:document.body.clientHeight,hasShell:!!document.querySelector('.app-shell')})).catch(()=>null):null;
  checks.push({name:'all-expanded renderer QA completed',ok:false,errorType:error.name,stage,snapshot});console.error(JSON.stringify({errorType:error.name,stage,snapshot}));process.exitCode=1;
}finally{
  let state={unexpected:[],requests:[],blockedNetwork:0};
  if(instance){
    state=await instance.evaluate(()=>globalThis.__catalogCompactQa).catch(()=>state);
    check('fixture remains hidden and muted',await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())).catch(()=>false));
  }
  check('no renderer exceptions or unexpected bridge routes',errors.length===0&&state.unexpected.length===0);
  check('synthetic QA makes no external network requests',state.blockedNetwork===0);
  await writeFile(path.join(out,baseline?'baseline-result.json':red?'red-result.json':'result.json'),JSON.stringify({synthetic:true,productMainStarted:false,signerStarted:false,checks,metrics,errors,requestCount:state.requests.length},null,2));
  if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
}

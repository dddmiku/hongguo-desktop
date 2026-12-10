// Synthetic real-renderer QA. No product main, signer, account or network access.
import {expect} from '@playwright/test';
import {quietElectron as electron} from './quiet-electron.mjs';
import {mkdir,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';

const root=process.cwd(),out=path.join(root,'_work/catalog-compact'),fixture=path.join(out,'fixture-app');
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
const openMore=async(name)=>{await row(name).getByRole('button',{name:'更多'+name+'筛选',exact:true}).click();const popup=page.getByRole('dialog',{name:'更多'+name+'筛选',exact:true});await popup.waitFor();return popup;};
try{
  instance=await electron.launch({args:[main],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(fixture,'profile'),HG_TEST_BACKGROUND:'1',TEMP:out,TMP:out},timeout:60000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  stage='boot';await page.waitForSelector('.app-shell');await page.evaluate(()=>localStorage.clear());await page.reload();await page.waitForSelector('.app-shell');
  stage='browse-navigation';await page.getByRole('navigation',{name:'主导航',exact:true}).getByRole('button',{name:'探索片库',exact:true}).click();
  stage='category-shelf';await shelf().waitFor();
  stage='comic-genre';
  await page.getByRole('tablist',{name:'作品类型',exact:true}).getByRole('tab',{name:'漫剧',exact:true}).click();
  await page.waitForFunction(()=>document.querySelectorAll('.series-card').length===12);
  metrics.wideCollapsed=await dimension();check('wide collapsed panel stays at most 100px',metrics.wideCollapsed.height<=100,metrics.wideCollapsed);
  const expand=shelf().locator('.category-expand');await expand.click();
  await page.waitForTimeout(100);metrics.wideExpanded=await dimension();
  check('wide expanded panel stays at most 300px',metrics.wideExpanded.height<=300,metrics.wideExpanded);
  await page.screenshot({path:path.join(out,'wide.png')});
  const compact=await shelf().locator('.category-more').count();
  check('renderer contains compact category controls',compact>0);
  if(red||!compact){
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(900,720));await page.waitForTimeout(100);
    metrics.narrowExpanded=await dimension();check('narrow expanded panel stays at most 300px',metrics.narrowExpanded.height<=300,metrics.narrowExpanded);
    await page.screenshot({path:path.join(out,'narrow.png')});
  }else{
    await expect.poll(()=>shelf().locator('.category-row').count()).toBe(7);check('all seven supported dimensions are preserved',await shelf().locator('.category-row').count()===7);
    const optionCounts=await Promise.all(['题材','设定','背景','受众','上新时间','连载状态','画风'].map(name=>row(name).locator('.category-options button').count()));
    check('every inline dimension retains every source option',optionCounts.every((count,index)=>count===[37,53,19,3,5,3,4][index]));
    const settingPopup=await openMore('设定');
    check('setting popup retains every upstream option',await settingPopup.locator('.category-popover-options button').count()===53);
    const panelBefore=await dimension(),popupBox=await settingPopup.boundingBox(),panelDuring=await dimension();
    check('popup is bounded without growing the panel',popupBox.height<=320&&Math.abs(panelBefore.height-metrics.wideExpanded.height)<1&&Math.abs(panelDuring.height-metrics.wideExpanded.height)<1,{panelHeight:panelDuring.height,popupHeight:Math.round(popupBox.height)});
    await settingPopup.getByLabel('搜索设定筛选',{exact:true}).fill('49');await expect(settingPopup.locator('.category-popover-options button')).toHaveCount(2);
    await settingPopup.getByRole('button',{name:'合成设定49',exact:true}).click();await waitQuery({setting:'cate_role_49'});
    check('setting search selection produces the actual browse IPC query',(await browse()).at(-1).params.setting==='cate_role_49');
    await expect(row('设定').getByRole('button',{name:'合成设定49',exact:true})).toHaveAttribute('aria-pressed','true');
    const themePopup=await openMore('题材');check('theme popup retains all 36 upstream options',await themePopup.locator('.category-popover-options button').count()===37);
    await themePopup.getByLabel('搜索题材筛选',{exact:true}).fill('35');await themePopup.getByRole('button',{name:'合成题材35',exact:true}).click();await waitQuery({theme:'cate_theme_35',setting:'cate_role_49'});
    check('theme selection retains the previous setting query',(await browse()).at(-1).params.theme==='cate_theme_35'&&(await browse()).at(-1).params.setting==='cate_role_49');
    const backgroundPopup=await openMore('背景');check('background popup retains all 18 upstream options',await backgroundPopup.locator('.category-popover-options button').count()===19);
    await backgroundPopup.getByRole('button',{name:'合成背景18',exact:true}).click();await waitQuery({background:'cate_epoch_18'});
    check('background selection reaches the actual browse IPC query',(await browse()).at(-1).params.background==='cate_epoch_18');
    await row('受众').getByRole('button',{name:'女频',exact:true}).click();await waitQuery({gender:'0'});
    await expect(row('受众').getByRole('button',{name:'女频',exact:true})).toHaveAttribute('aria-pressed','true');
    check('gender zero remains visibly active',await row('受众').getByRole('button',{name:'女频',exact:true}).getAttribute('aria-pressed')==='true');
    await row('上新时间').getByRole('button',{name:'14天内',exact:true}).click();await waitQuery({days:'days_14'});
    await row('连载状态').getByRole('button',{name:'已完结',exact:true}).click();await waitQuery({status:'creation_status_0'});
    await row('画风').getByRole('button',{name:'2D漫',exact:true}).click();await waitQuery({style:'cate_style_2'});
    const applied=(await browse()).at(-1).params;check('query contains all selected dimension values',Object.entries({gender:'0',days:'days_14',status:'creation_status_0',style:'cate_style_2'}).every(([key,value])=>applied[key]===value));
    const genreTabs=page.getByRole('tablist',{name:'作品类型',exact:true});
    await genreTabs.getByRole('tab',{name:'真人短剧',exact:true}).click();await waitQuery({genre:'short_play'});
    const shortQuery=(await browse()).at(-1).params;
    check('comic-only filter values do not leak to another genre',!shortQuery.status&&!shortQuery.style);
    if(await shelf().locator('.category-expand').getAttribute('aria-expanded')!=='true')await shelf().locator('.category-expand').click();
    await expect.poll(()=>shelf().locator('.category-row').count()).toBe(5);
    check('other genre omits unsupported status and style controls',await shelf().getByRole('group',{name:'连载状态',exact:true}).count()===0&&await shelf().getByRole('group',{name:'画风',exact:true}).count()===0);
    await genreTabs.getByRole('tab',{name:'漫剧',exact:true}).click();
    await waitQuery({genre:'comic_series',theme:'cate_theme_35',setting:'cate_role_49',gender:'0',days:'days_14',status:'creation_status_0',style:'cate_style_2'});
    await expect.poll(()=>shelf().locator('.category-row').count()).toBe(7);
    const restored=(await browse()).at(-1).params;check('restored browse query matches each saved filter',Object.entries(applied).every(([key,value])=>restored[key]===value));
    await openMore('背景');await page.keyboard.press('Escape');await expect(page.locator('.category-popover')).toHaveCount(0);
    check('Escape closes popup and restores its trigger focus',await row('背景').getByRole('button',{name:'更多背景筛选',exact:true}).evaluate(button=>button===document.activeElement));
    await shelf().getByRole('button',{name:'收起筛选',exact:true}).click();metrics.wideCollapsedSelected=await dimension();
    check('collapsed summary keeps selected conditions visible',metrics.wideCollapsedSelected.height<=100&&await shelf().locator('.category-summary button').count()===7,metrics.wideCollapsedSelected);
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(900,720));await page.waitForTimeout(100);metrics.narrowCollapsedSelected=await dimension();
    const summary=await shelf().locator('.category-summary').evaluate(element=>{const style=getComputedStyle(element);return{singleRow:style.flexWrap==='nowrap',scrollable:['auto','scroll'].includes(style.overflowX),allBadges:element.querySelectorAll('button').length===7};});
    check('narrow selected summary stays one bounded horizontally scrollable row',metrics.narrowCollapsedSelected.height<=100&&summary.singleRow&&summary.scrollable&&summary.allBadges,metrics.narrowCollapsedSelected);
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(1360,900));await page.waitForTimeout(100);
    await shelf().getByRole('button',{name:'移除合成设定49筛选',exact:true}).click();await waitQuery({setting:''});check('summary removal clears only its own query condition',(await browse()).at(-1).params.setting===''&&(await browse()).at(-1).params.theme==='cate_theme_35');
    await shelf().getByRole('button',{name:'重置筛选',exact:true}).click();await waitQuery({theme:'',setting:'',background:''});const resetQuery=(await browse()).at(-1).params;
    check('reset clears every selected filter',['theme','setting','background','gender','days','status','style'].every(key=>!resetQuery[key])&&await shelf().locator('.category-summary button').count()===0);
    await shelf().getByRole('button',{name:'展开筛选',exact:true}).click();await page.screenshot({path:path.join(out,'wide.png')});
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(900,720));await page.waitForTimeout(100);metrics.narrowExpanded=await dimension();
    check('narrow expanded panel stays at most 300px',metrics.narrowExpanded.height<=300,metrics.narrowExpanded);
    const narrowPopup=await openMore('设定'),narrowBox=await narrowPopup.boundingBox();
    check('narrow popup stays within viewport and preserves all options',narrowBox.x>=0&&narrowBox.x+narrowBox.width<=900&&narrowBox.y>=0&&narrowBox.y+narrowBox.height<=720&&await narrowPopup.locator('.category-popover-options button').count()===53,{width:Math.round(narrowBox.width),height:Math.round(narrowBox.height)});
    await page.keyboard.press('Escape');const overflow=await page.evaluate(()=>{const content=document.querySelector('.content-scroll');return document.documentElement.scrollWidth>innerWidth+1||content.scrollWidth>content.clientWidth+1;});
    check('narrow layout has no horizontal overflow',!overflow);
    check('full dimension labels remain readable',await shelf().locator('.category-row-label').evaluateAll(labels=>labels.every(label=>label.scrollWidth<=label.clientWidth)));
    await page.screenshot({path:path.join(out,'narrow.png')});
  }
}catch(error){const snapshot=page?await page.evaluate(()=>({hasBridge:!!window.hongguo,rootChildren:document.querySelector('#root')?.childElementCount||0,bodyWidth:document.body.clientWidth,bodyHeight:document.body.clientHeight,hasShell:!!document.querySelector('.app-shell')})).catch(()=>null):null;checks.push({name:'renderer fixture QA completed',ok:false,errorType:error.name,stage,snapshot});console.error(JSON.stringify({errorType:error.name,stage,snapshot}));process.exitCode=1;}
finally{
  let state={unexpected:[],requests:[]};
  if(instance){state=await instance.evaluate(()=>globalThis.__catalogCompactQa).catch(()=>state);check('fixture remains hidden and muted',await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())).catch(()=>false));}
  check('no renderer exceptions or unexpected bridge routes',errors.length===0&&state.unexpected.length===0);
  await writeFile(path.join(out,baseline?'baseline-result.json':red?'red-result.json':'result.json'),JSON.stringify({synthetic:true,productMainStarted:false,signerStarted:false,checks,metrics,errors,requestCount:state.requests.length},null,2));
  if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
}

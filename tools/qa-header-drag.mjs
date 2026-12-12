// Synthetic native header hit-test regression. Never launches the product main or a user profile.
import {expect} from '@playwright/test';
import {quietElectron as electron} from './quiet-electron.mjs';
import {mkdir,writeFile} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {createRequire} from 'node:module';
import path from 'node:path';

const root=process.cwd(),out=path.join(root,'_work/header-drag'),fixture=path.join(out,'fixture-app');
const baseline=process.argv.includes('--baseline'),checks=[],sizes=[];
let renderer=process.env.HG_QA_INDEX_PATH||path.join(root,'dist/index.html'),baselineVersion=null;
await mkdir(fixture,{recursive:true});
if(baseline&&!process.env.HG_QA_INDEX_PATH){
  const asar=createRequire(import.meta.url)('@electron/asar'),archive=path.join(root,'release/win-unpacked/resources/app.asar');
  const directory=path.join(out,'baseline-app');
  baselineVersion=JSON.parse(asar.extractFile(archive,'package.json')).version;
  if(baselineVersion!=='1.5.21')throw new Error('Header regression baseline requires the original 1.5.21 renderer; set HG_QA_INDEX_PATH to an archived original renderer');
  for(const file of asar.listPackage(archive)){
    const native=file.replace(/^[/\\]/,''),relative=native.replaceAll('\\','/');
    if(!relative.startsWith('dist/')||asar.statFile(archive,native).files)continue;
    const target=path.join(directory,relative);await mkdir(path.dirname(target),{recursive:true});
    await writeFile(target,asar.extractFile(archive,native));
  }
  renderer=path.join(directory,'dist/index.html');
}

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
  const state=globalThis.__headerDragQa={requests:[],calls:[],unexpected:[],blockedNetwork:0};
  const settings={theme:'dark',quality:'auto',rate:1,autoplay:false,volume:0,cacheGB:4,closeToTray:false,bossKey:'Ctrl+Shift+B'};
  const library={history:[],favorites:[]};
  const rows=Array.from({length:12},(_,i)=>({id:String(99900001+i),title:'合成样片'+String(i+1).padStart(2,'0'),cover:'',intro:'Synthetic renderer fixture',totalEpisodes:10,tags:[],actors:[]}));
  ipcMain.handle('fixture:request',async(_event,route)=>{
    const u=new URL(route,'https://fixture.invalid'),params=Object.fromEntries(u.searchParams);
    state.requests.push({path:u.pathname,params});
    if(u.pathname==='/account/session')return{loggedIn:false,uid:'',nickname:'',avatar:'',mobile:''};
    if(u.pathname==='/health')return{ok:true,version:'fixture',signer:false};
    if(u.pathname==='/catalog/filters')return{filters:{groups:[]}};
    if(u.pathname==='/catalog/search/suggestions')return{items:[rows[0]],queries:[]};
    if(u.pathname==='/catalog/series/'+rows[0].id)return{series:rows[0],episodes:[]};
    if(u.pathname==='/catalog/series/'+rows[0].id+'/seasons')return{seriesId:rows[0].id,status:'single',source:null,currentSeason:null,seasons:[],complete:true};
    if(['/catalog/home','/catalog/browse','/catalog/rank','/catalog/search'].includes(u.pathname))return{items:rows,hasMore:false,cursor:''};
    if(u.pathname==='/media/cache')return{bytes:0,limit:1,entries:0,active:0};
    if(u.pathname==='/media/cache/settings')return{};
    state.unexpected.push(u.pathname);throw new Error('Unexpected fixture API route');
  });
  ipcMain.handle('fixture:call',async(_event,name,args)=>{
    state.calls.push({name,args:name==='window'?args:[]});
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
    const window=new BrowserWindow({width:1440,height:900,useContentSize:true,frame:false,show:false,webPreferences:{preload:data.preload,contextIsolation:true,nodeIntegration:false,sandbox:true,backgroundThrottling:false,offscreen:true}});
    globalThis.__headerDragWindow=window;
    window.webContents.setAudioMuted(true);
    window.webContents.session.webRequest.onBeforeRequest({urls:['http://*/*','https://*/*']},(_details,callback)=>{state.blockedNetwork++;callback({cancel:true});});
    window.loadFile(data.renderer);
  });
  app.on('window-all-closed',()=>app.quit());
}
const nativeProbe=String.raw`import ctypes,json,sys
from ctypes import wintypes
data=json.load(sys.stdin)
user32=ctypes.WinDLL('user32',use_last_error=True)
try:user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except AttributeError:pass
handle=int(data['handle'])
user32.ClientToScreen.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.POINT)]
user32.GetDpiForWindow.argtypes=[wintypes.HWND]
user32.SendMessageTimeoutW.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t,wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)]
user32.SendMessageTimeoutW.restype=ctypes.c_ssize_t
origin=wintypes.POINT(0,0)
if not user32.ClientToScreen(handle,ctypes.byref(origin)):raise RuntimeError('Client origin unavailable')
scale=user32.GetDpiForWindow(handle)/96
results=[]
for point in data['points']:
 x=origin.x+round(point['x']*scale);y=origin.y+round(point['y']*scale)
 packed=(x&0xffff)|((y&0xffff)<<16);result=ctypes.c_size_t()
 if not user32.SendMessageTimeoutW(handle,0x0084,0,packed,2,2000,ctypes.byref(result)):raise RuntimeError('Native hit test timed out')
 results.append(dict(point,hit=ctypes.c_ssize_t(result.value).value))
print(json.dumps({'scale':scale,'points':results}))
`;
const preload=path.join(fixture,'preload.cjs'),main=path.join(fixture,'main.cjs'),probe=path.join(out,'native-hit-test.py');
await writeFile(preload,'('+fixturePreload.toString()+')();');
await writeFile(main,'('+fixtureMain.toString()+')('+JSON.stringify({profile:path.join(fixture,'profile'),preload,renderer})+');');
await writeFile(probe,nativeProbe);
const check=(name,ok,details)=>{const item={name,ok,...(details?{details}:{})};checks.push(item);console.log(JSON.stringify(item));if(!ok)process.exitCode=1;};
let instance,page;const errors=[];
try{
  instance=await electron.launch({args:[main],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:path.join(fixture,'profile'),HG_TEST_BACKGROUND:'1',TEMP:out,TMP:out},timeout:60000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  await expect(page.locator('.app-header')).toBeVisible();
  await expect(page.locator('.series-card').first()).toBeVisible();
  check('brand image cannot start a native image drag',await page.locator('.top-brand img').evaluate(image=>image.draggable===false&&getComputedStyle(image).webkitUserDrag==='none'));
  check('noneditable header text is unselectable',await page.locator('.app-header').evaluate(header=>{
    const walker=document.createTreeWalker(header,NodeFilter.SHOW_TEXT);let node;
    while((node=walker.nextNode())){
      if(!node.textContent.trim()||node.parentElement.closest('input,textarea,[contenteditable=true]'))continue;
      if(getComputedStyle(node.parentElement).userSelect!=='none')return false;
    }
    return true;
  }));
  const handle=await instance.evaluate(()=>globalThis.__headerDragWindow.getNativeWindowHandle().readBigUInt64LE().toString());
  for(const width of [1440,1280,1200,1040,940]){
    await instance.evaluate((_electron,width)=>globalThis.__headerDragWindow.setContentSize(width,900),width);
    await expect.poll(()=>page.evaluate(()=>innerWidth)).toBe(width);
    await page.waitForTimeout(150);
    const geometry=await page.evaluate(()=>{
      const header=document.querySelector('.app-header'),h=header.getBoundingClientRect(),points=[],boundaries=[];
      const midpoint=rect=>({x:rect.x+rect.width/2,y:rect.y+rect.height/2});
      const append=(name,rect,expected)=>points.push({name,...midpoint(rect),expected});
      const children=[...header.children].map(el=>({name:el.className,rect:el.getBoundingClientRect()}));
      children.forEach(({name,rect},index)=>{
        if(!index&&rect.left>h.left+10)points.push({name:'before '+name,x:(h.left+rect.left)/2,y:h.y+h.height/2,expected:2});
        if(index){const prev=children[index-1];if(rect.left>prev.rect.right+1)points.push({name:'between '+prev.name+' and '+name,x:(prev.rect.right+rect.left)/2,y:h.y+h.height/2,expected:2});}
      });
      for(const selector of ['.top-brand','.top-nav','.global-search','.header-tools','.window-buttons']){
        const rect=document.querySelector(selector).getBoundingClientRect(),x=rect.x+rect.width/2;
        points.push({name:selector+' upper blank',x,y:h.y+12,expected:2},{name:selector+' lower blank',x,y:h.bottom-12,expected:2});
      }
      for(const selector of ['.top-nav','.header-tools']){
        const buttons=[...document.querySelectorAll(selector+' button')];
        buttons.forEach((button,index)=>{
          const r=button.getBoundingClientRect();append(selector+' control '+index,r,1);
          if(index){const prev=buttons[index-1].getBoundingClientRect();if(r.left>prev.right+1)points.push({name:selector+' gap '+index,x:(prev.right+r.left)/2,y:r.y+r.height/2,expected:2});}
        });
      }
      append('search input',document.querySelector('.global-search input').getBoundingClientRect(),1);
      for(const button of document.querySelectorAll('.window-buttons button'))append(button.getAttribute('aria-label'),button.getBoundingClientRect(),1);
      for(const button of document.querySelectorAll('.top-nav button')){
        const rect=button.getBoundingClientRect(),span=button.querySelector('span'),text=span?.getBoundingClientRect(),visibleText=!!text&&text.width>0&&text.height>0;
        const icon=button.querySelector('svg')?.getBoundingClientRect(),visibleIcon=!!icon&&icon.width>0&&icon.height>0;
        const x=rect.x+rect.width/2,label=button.getAttribute('aria-label');
        const bounds=r=>({left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height});
        boundaries.push({label,button:bounds(rect),text:visibleText?bounds(text):null,icon:visibleIcon?bounds(icon):null});
        points.push({name:label+' button top minus 2',x,y:rect.top-2,expected:2});
        points.push({name:label+' button top plus 2',x,y:rect.top+2,expected:2});
        points.push({name:label+' button bottom minus 2',x,y:rect.bottom-2,expected:2});
        if(visibleText){points.push({name:label+' text top minus 2',x,y:text.top-2,expected:2});append(label+' text center',text,1);}
        if(visibleIcon){points.push({name:label+' icon top minus 2',x,y:icon.top-2,expected:2});append(label+' icon center',icon,1);}
      }
      const spans=[...document.querySelectorAll('.top-brand strong,.top-brand strong span,.top-nav button span,.my-library-button span')].filter(el=>el.getBoundingClientRect().width>0);
      return{width:innerWidth,height:h.height,points,boundaries,text:spans.map(el=>({label:el.textContent,userSelect:getComputedStyle(el).userSelect})),overflow:document.documentElement.scrollWidth>innerWidth+1};
    });
    const native=JSON.parse(execFileSync('python',['-B',probe],{input:JSON.stringify({handle,points:geometry.points}),encoding:'utf8',env:{...process.env,PYTHONUTF8:'1',PYTHONIOENCODING:'utf-8'},windowsHide:true}));
    const failed=native.points.filter(point=>point.hit!==point.expected);
    check(width+' native blank regions are caption, controls are client',!failed.length,failed);
    check(width+' header labels are not selectable',geometry.text.every(text=>text.userSelect==='none'),geometry.text);
    check(width+' header has no horizontal overflow',!geometry.overflow);
    sizes.push({...geometry,native});
    const nav=page.locator('.top-nav');
    for(const name of ['发现','为你推荐','排行榜','探索片库']){
      await nav.getByRole('button',{name,exact:true}).click();
      await expect(nav.getByRole('button',{name,exact:true})).toHaveAttribute('aria-current','page');
    }
    check(width+' all navigation controls remain clickable',true);
    for(const [name,key] of [['发现','Enter'],['探索片库','Space']]){
      const button=nav.getByRole('button',{name,exact:true});await button.focus();await button.press(key);
      await expect(button).toHaveAttribute('aria-current','page');
    }
    check(width+' navigation supports Enter and Space keyboard activation',true);
    const tools=page.locator('.header-tools');
    for(const [name,selector] of [['观看历史','.history-page'],['我的收藏','.favorites-page'],['登录账号','.account-page'],['设置','.settings-page']]){
      await tools.getByRole('button',{name,exact:true}).click();
      await expect(page.locator(selector)).toBeVisible();
    }
    await tools.getByRole('button',{name:'我的片库',exact:true}).click();
    await expect(page.getByRole('dialog',{name:'我的片库',exact:true})).toBeVisible();
    await expect(tools.getByRole('button',{name:'我的片库',exact:true})).toHaveAttribute('aria-expanded','true');
    await page.getByRole('dialog',{name:'我的片库',exact:true}).getByRole('button',{name:'关闭',exact:true}).click();
    await expect(tools.getByRole('button',{name:'我的片库',exact:true})).toHaveAttribute('aria-expanded','false');
    check(width+' history, favorites, account, settings and library controls work',true);
    await page.getByRole('button',{name:'红果桌面首页',exact:true}).click();
    await expect(nav.getByRole('button',{name:'发现',exact:true})).toHaveAttribute('aria-current','page');
    check(width+' brand control returns to discovery',true);
    const label=nav.getByRole('button',{name:'为你推荐',exact:true}).locator('span');
    if(await label.isVisible()){
      await page.evaluate(()=>window.getSelection()?.removeAllRanges());
      const box=await label.boundingBox();
      await page.mouse.move(box.x+1,box.y+box.height/2);await page.mouse.down();
      await page.mouse.move(box.x+box.width-1,box.y+box.height/2,{steps:12});await page.mouse.up();
      check(width+' dragging across navigation text does not select text',!(await page.evaluate(()=>window.getSelection()?.toString())));
      await page.mouse.dblclick(box.x+box.width/2,box.y+box.height/2);
      check(width+' double clicking a navigation label does not select text',!(await page.evaluate(()=>window.getSelection()?.toString())));
    }
    const input=page.getByRole('combobox',{name:'搜索剧名、演员或关键词',exact:true});
    await input.fill('合成检索文字');await input.press('Control+A');
    check(width+' search supports typing and selecting text',await input.inputValue()==='合成检索文字'&&await input.evaluate(el=>el.selectionStart===0&&el.selectionEnd===el.value.length));
    const inputBox=await input.boundingBox();
    await page.mouse.move(inputBox.x+2,inputBox.y+inputBox.height/2);await page.mouse.down();
    await page.mouse.move(inputBox.x+Math.min(inputBox.width-3,115),inputBox.y+inputBox.height/2,{steps:12});await page.mouse.up();
    check(width+' search supports normal mouse text selection',await input.evaluate(el=>el.selectionEnd>el.selectionStart));
    await input.press('Enter');await expect(page.locator('.catalog-search')).toBeVisible();
    await expect.poll(()=>instance.evaluate(()=>globalThis.__headerDragQa.requests.filter(row=>row.path==='/catalog/search').at(-1)?.params.q)).toBe('合成检索文字');
    check(width+' search submission reaches its existing bridge',true);
    await page.keyboard.press('Control+K');
    check(width+' Ctrl+K focuses and selects search text',await input.evaluate(el=>el===document.activeElement&&el.selectionStart===0&&el.selectionEnd===el.value.length));
    await input.fill('合成按钮检索');
    await page.locator('.global-search').getByRole('button',{name:'搜索',exact:true}).click();
    await expect.poll(()=>instance.evaluate(()=>globalThis.__headerDragQa.requests.filter(row=>row.path==='/catalog/search').at(-1)?.params.q)).toBe('合成按钮检索');
    check(width+' search button submits its own query',true);
    await input.fill('合成建议');
    await expect(page.getByRole('listbox',{name:'搜索建议',exact:true})).toBeVisible();
    await page.getByRole('option',{name:'查看 合成样片01',exact:true}).click();
    await expect(page.getByRole('dialog',{name:'合成样片01',exact:true})).toBeVisible();
    check(width+' suggestion click opens the requested series',true);
    await page.getByRole('dialog').getByRole('button',{name:'关闭',exact:true}).click();
    await input.fill('清除测试');
    await page.getByRole('button',{name:'清除搜索关键词',exact:true}).click();
    check(width+' search clear retains editable input focus',await input.inputValue()===''&&await input.evaluate(el=>el===document.activeElement));
    await input.press('Escape');
    await page.screenshot({path:path.join(out,(baseline?'baseline-':'')+'header-'+width+'.png')});
  }
  await page.locator('.window-buttons').getByRole('button',{name:'最小化窗口',exact:true}).click();
  await page.locator('.window-buttons').getByRole('button',{name:'最大化或还原窗口',exact:true}).click();
  await page.locator('.window-buttons').getByRole('button',{name:'关闭窗口',exact:true}).click();
  const actions=await instance.evaluate(()=>globalThis.__headerDragQa.calls.filter(call=>call.name==='window').map(call=>call.args[0]));
  check('window control clicks reach the original IPC actions',JSON.stringify(actions)===JSON.stringify(['minimize','maximize','close']));
}catch(error){check('header fixture completed',false,{error:error.name,message:error.message.split('\n')[0]});}
finally{
  let state={unexpected:[],blockedNetwork:0};
  if(instance){
    state=await instance.evaluate(()=>globalThis.__headerDragQa).catch(()=>state);
    check('fixture windows remain hidden and muted',await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())).catch(()=>false));
  }
  check('no renderer exceptions or unexpected bridge calls',!errors.length&&!state.unexpected.length,{errors,unexpected:state.unexpected});
  check('no external network request',state.blockedNetwork===0);
  await writeFile(path.join(out,baseline?'baseline-result.json':'result.json'),JSON.stringify({synthetic:true,productMainStarted:false,realProfileTouched:false,renderer,baselineVersion,checks,sizes},null,2));
  await instance?.close().catch(()=>{});
}

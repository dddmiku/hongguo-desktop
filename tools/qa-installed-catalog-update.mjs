// Installed public-update/catalog QA in an isolated profile; no user records or media.
import {quietElectron as electron} from './quiet-electron.mjs';
import {expect} from '@playwright/test';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {createHash} from 'node:crypto';
import {createReadStream} from 'node:fs';
import {mkdir,stat,writeFile} from 'node:fs/promises';
import path from 'node:path';

const root=process.cwd(),out=path.join(root,'_work/install-1.5.20'),profile=path.join(out,'verify-profile');
const executable=process.env.HG_QA_EXECUTABLE||path.join(process.env.ProgramFiles||'C:\\Program Files','hongguo-desktop','红果桌面.exe');
const updateOnly=process.argv.includes('--update-only'),checks=[],dimensions={},errors=[];
const exec=promisify(execFile);let instance,page,owned=false,stage='preflight',feedVersion,ownedPid=0;
await mkdir(profile,{recursive:true});
const check=(name,ok,detail)=>{checks.push({name,ok,...(detail?{detail}:{})});console.log(JSON.stringify(checks.at(-1)));if(!ok)throw new Error('QA_CHECK_FAILED');};
async function noForeignInstance(pid=0){
  const script=[
    '$target=[IO.Path]::GetFullPath($env:HG_QA_INSTALLED_EXE);',
    '$leaf=[IO.Path]::GetFileName($target);',
    '$rows=@(Get-CimInstance Win32_Process | Where-Object {($_.ExecutablePath -and [string]::Equals($_.ExecutablePath,$target,[StringComparison]::OrdinalIgnoreCase)) -or (-not $_.ExecutablePath -and $_.Name -eq $leaf)});',
    '$owned=New-Object "System.Collections.Generic.HashSet[int]"; if([int]$env:HG_QA_OWN_PID -gt 0){[void]$owned.Add([int]$env:HG_QA_OWN_PID)};',
    'do {$changed=$false; foreach($row in $rows){if($owned.Contains([int]$row.ParentProcessId) -and $owned.Add([int]$row.ProcessId)){$changed=$true}}}while($changed);',
    '$foreign=@($rows | Where-Object {-not $owned.Contains([int]$_.ProcessId)}); ($foreign.Count -eq 0) | ConvertTo-Json -Compress;',
  ].join('');
  const result=await exec(path.join(process.env.SystemRoot,'System32/WindowsPowerShell/v1.0/powershell.exe'),['-NoProfile','-NonInteractive','-Command',script],{windowsHide:true,timeout:15000,env:{...process.env,HG_QA_INSTALLED_EXE:executable,HG_QA_OWN_PID:String(pid)}});
  return result.stdout.trim()==='true';
}
async function localDigests(){
  const result={};
  for(const version of ['1.5.19','1.5.20']){
    const file=path.join(root,'release','hongguo-'+version+'-setup.exe');
    if(!await stat(file).then(value=>value.isFile(),()=>false))continue;
    const hash=createHash('sha256');for await(const chunk of createReadStream(file))hash.update(chunk);result[version]=hash.digest('hex');
  }
  return result;
}
const shelf=()=>page.locator('.category-shelf');
const measure=()=>shelf().evaluate(element=>{const r=element.getBoundingClientRect();return{width:Math.round(r.width*10)/10,height:Math.round(r.height*10)/10,viewportWidth:innerWidth,viewportHeight:innerHeight};});
try{
  check('installed executable exists',await stat(executable).then(value=>value.isFile(),()=>false));
  check('no pre-existing installed application instance',await noForeignInstance());
  stage='launch';instance=await electron.launch({executablePath:executable,args:[],cwd:root,env:{...process.env,HG_TEST_DATA_DIR:profile,HG_TEST_BACKGROUND:'1',TEMP:out,TMP:out},timeout:60000});
  const actualProfile=await instance.evaluate(({app})=>app.getPath('userData'));
  owned=path.resolve(actualProfile)===path.resolve(profile);check('test application uses only its isolated profile',owned);
  ownedPid=await instance.evaluate(()=>process.pid);
  const actualExecutable=await instance.evaluate(()=>process.execPath);
  check('isolated test runs the requested installed executable',Number.isSafeInteger(ownedPid)&&ownedPid>0&&path.resolve(actualExecutable).toLowerCase()===path.resolve(executable).toLowerCase());
  const version=await instance.evaluate(({app})=>app.getVersion());check('installed application version is 1.5.20',version==='1.5.20',{version});
  page=await instance.firstWindow();page.on('pageerror',()=>errors.push('renderer-error'));await page.waitForSelector('.app-shell');
  await page.evaluate(()=>localStorage.clear());await page.reload();await page.waitForSelector('.app-shell');
  stage='installed-update-bridge';const expected=await localDigests();
  const update=await page.evaluate(async digests=>{
    const info=await window.hongguo.checkUpdate();
    const url='https://github.com/dddmiku/hongguo-desktop/releases/download/v'+info.version+'/hongguo-'+info.version+'-setup.exe';
    return{version:info.version,available:info.available,validHash:/^[a-f0-9]{64}$/i.test(info.sha256),canonicalUrl:info.url===url,hashMatchesLocal:!!digests[info.version]&&info.sha256.toLowerCase()===digests[info.version]};
  },expected);
  feedVersion=update.version;check('installed main process resolves the official public update feed',['1.5.19','1.5.20'].includes(update.version)&&update.validHash&&update.canonicalUrl&&update.hashMatchesLocal&&!update.available,update);
  stage='settings-update-button';await page.locator('.header-settings').click();await page.waitForSelector('.settings-page');
  const updateRow=page.locator('.settings-page .setting-row').filter({has:page.locator('h3').filter({hasText:'当前版本'})});
  await updateRow.getByRole('button').click();await expect(updateRow.locator('p')).toHaveText('已经是最新版本',{timeout:45000});await expect(updateRow.getByRole('button')).toBeEnabled();
  check('settings update check completes without a generic error',await page.locator('.settings-error').count()===0);
  if(!updateOnly){
    stage='catalog-classification';
    const expectedTypes=['category_dim_theme','category_dim_role','category_dim_epoch','gender','online_time','creation_status','category_dim_art_style'];
    const filterTypes=await page.evaluate(async()=>{const value=await window.hongguo.request('/catalog/filters?genre=comic_series',{timeout:90000});const filters=value.filters||value;return(Array.isArray(filters)?filters:filters.groups||[]).map(group=>group.type);});
    check('official comic metadata exposes the seven supported dimensions',expectedTypes.every(type=>filterTypes.includes(type)),{filterTypes:filterTypes.filter(type=>expectedTypes.includes(type)).sort()});
    await page.getByRole('navigation',{name:'主导航',exact:true}).getByRole('button',{name:'探索片库',exact:true}).click();await shelf().waitFor();
    await page.getByRole('tablist',{name:'作品类型',exact:true}).getByRole('tab',{name:'漫剧',exact:true}).click();
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(1360,900));
    if(await shelf().locator('.category-expand').getAttribute('aria-expanded')==='true')await shelf().locator('.category-expand').click();
    dimensions.wideCollapsed=await measure();check('installed wide collapsed filter panel stays bounded',dimensions.wideCollapsed.height<=100,dimensions.wideCollapsed);
    await shelf().locator('.category-expand').click();await expect.poll(()=>shelf().locator('.category-row').count(),{timeout:90000}).toBe(7);
    dimensions.wideExpanded=await measure();check('installed wide expanded panel has seven compact rows',dimensions.wideExpanded.height>=250&&dimensions.wideExpanded.height<=300,dimensions.wideExpanded);
    await instance.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setContentSize(900,720));await page.waitForTimeout(100);
    dimensions.narrowExpanded=await measure();check('installed narrow expanded panel stays bounded',dimensions.narrowExpanded.height>=250&&dimensions.narrowExpanded.height<=300,dimensions.narrowExpanded);
    const overflow=await page.evaluate(()=>{const content=document.querySelector('.content-scroll');return document.documentElement.scrollWidth>innerWidth+1||content.scrollWidth>content.clientWidth+1;});
    check('installed narrow catalog has no horizontal overflow',!overflow);
    await shelf().locator('.category-expand').click();dimensions.narrowCollapsed=await measure();check('installed narrow collapsed panel stays bounded',dimensions.narrowCollapsed.height<=100,dimensions.narrowCollapsed);
  }
  stage='isolation-final';check('no foreign user application was interrupted',await noForeignInstance(ownedPid));
  check('test window remains hidden and muted',await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())));
  check('no renderer exception',errors.length===0);
}catch(error){checks.push({name:'installed QA completed',ok:false,stage,errorType:error.name});console.error(JSON.stringify({stage,errorType:error.name}));process.exitCode=1;}
finally{
  if(instance&&owned){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
  await writeFile(path.join(out,updateOnly?'installed-update-only.json':'installed-catalog-update.json'),JSON.stringify({version:'1.5.20',feedVersion,updateOnly,isolatedProfile:owned,userRecordsRead:false,mediaSelected:false,checks,dimensions},null,2));
}

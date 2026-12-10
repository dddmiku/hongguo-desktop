// Real read-only regression for the reported 19-season family. Never uses the user's profile.
import {expect} from '@playwright/test';
import {quietElectron as electron} from './quiet-electron.mjs';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';

os.setPriority(0,os.constants.priority.PRIORITY_BELOW_NORMAL);
const root=process.cwd(),packaged=process.argv.includes('--packaged');
const out=path.join(root,'_work/nineteen-seasons',...(packaged?['packaged']:[]));
await mkdir(out,{recursive:true});
const args=process.argv.slice(2),sidIndex=args.indexOf('--series-id');
const requestedId=args.find(value=>value.startsWith('--series-id='))?.split('=')[1]||(sidIndex>=0?args[sidIndex+1]:'');
const checks=[],errors=[],evidence={};let stage='launch';
const startedAt=Date.now();
const check=(name,ok,details)=>{
  const row={name,ok,...(details?{details}:{})};checks.push(row);console.log(JSON.stringify(row));
  if(!ok)throw new Error(name);
};
let instance,page;
try{
  instance=await electron.launch({...(packaged?{executablePath:path.join(root,'release/win-unpacked/红果桌面.exe'),args:[]}:{args:['.']}),cwd:root,
    env:{...process.env,HG_TEST_DATA_DIR:path.join(out,'profile'),HG_TEST_BACKGROUND:'1',TEMP:out,TMP:out},timeout:60000});
  page=await instance.firstWindow();page.on('pageerror',error=>errors.push(error.name));
  await page.waitForSelector('.app-shell');
  evidence.packaged=packaged;
  evidence.version=await instance.evaluate(({app})=>app.getVersion());
  if(packaged){
    const expected=JSON.parse(await readFile(path.join(root,'package.json'),'utf8')).version;
    check('打包应用实际版本与当前源码一致',evidence.version===expected,{actual:evidence.version,expected});
  }
  if(!requestedId)throw new Error('请通过 --series-id 指定本地测试作品');
  const prefix='';stage='direct-series-detail';
  let query='';
  let found;
  if(requestedId){
    if(!/^\d{8,24}$/.test(requestedId))throw new Error('invalid series id');
    const series=await page.evaluate(async sid=>(await window.hongguo.request(`/catalog/series/${sid}`,{timeout:90000})).series,requestedId);
    found=[{id:series.id,title:series.title,totalEpisodes:series.totalEpisodes}];query=series.title;
  }else found=await page.evaluate(async query=>{
    const response=await window.hongguo.request(`/catalog/search/suggestions?query=${encodeURIComponent(query)}`,{timeout:20000});
    return (response.items||[]).map(item=>({id:item.id,title:item.title,totalEpisodes:item.totalEpisodes}));
  },query);
  evidence.search=found;console.log(JSON.stringify({searchCount:found.length}));
  const eighteenth=found.find(item=>/第(?:18|十八)季$/.test(item.title));
  check('读取选定测试作品的真实元数据',!!eighteenth);
  evidence.current=eighteenth;
  stage='season-overview';
  const overviewStartedAt=Date.now();
  const overview=await page.evaluate(sid=>window.hongguo.request(`/catalog/series/${sid}/seasons`,{timeout:90000}),eighteenth.id);
  evidence.overviewElapsedMs=Date.now()-overviewStartedAt;
  evidence.overview={status:overview.status,currentSeason:overview.currentSeason,complete:overview.complete,
    seasons:overview.seasons.map(item=>({season:item.season,id:item.series.id,title:item.series.title,totalEpisodes:item.series.totalEpisodes}))};
  console.log(JSON.stringify({seasonCount:overview.seasons.length,elapsedMs:evidence.overviewElapsedMs}));
  stage='open-eighteenth';
  await page.getByLabel('搜索剧名、演员或关键词').fill(query);
  const card=page.locator(`.search-suggestion[data-series-id="${eighteenth.id}"]`).first();
  await card.waitFor({timeout:30000});await card.click();
  const sheet=page.getByRole('dialog');
  await sheet.locator('.season-overview-card').first().waitFor({timeout:120000});
  const readRows=()=>sheet.locator('.season-overview-card').evaluateAll(nodes=>nodes.map(node=>({
    season:Number(node.querySelector('small')?.textContent.match(/\d+/)?.[0]),
    title:node.querySelector('strong')?.textContent,total:Number(node.querySelector('em')?.textContent.match(/\d+/)?.[0]),
    current:node.getAttribute('aria-current')==='true'})));
  const rows=await readRows();evidence.ui=rows;
  await sheet.getByLabel('全部季概览').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(out,'eighteenth.png')});
  stage='assert-nineteen-seasons';
  check('真实接口和详情完整显示1至19季并按序排列',
    overview.seasons.length===19&&overview.seasons.every((item,index)=>item.season===index+1)&&
    rows.length===19&&rows.every((item,index)=>item.season===index+1),{numbers:rows.map(item=>item.season)});
  check('每季展示真实正数集数且与接口一致',rows.every((row,index)=>row.total>0&&row.total===overview.seasons[index].series.totalEpisodes));
  check('第18季高亮',rows[17].current&&rows.filter(row=>row.current).length===1);
  const nineteenth=overview.seasons.find(item=>item.season===19).series;
  await sheet.getByRole('button',{name:/^查看第 19 季：/}).click();
  await expect.poll(()=>sheet.locator('.detail-hero h2').textContent(),{timeout:90000}).toBe(nineteenth.title);
  await expect.poll(()=>sheet.locator('.season-overview-card').count(),{timeout:90000}).toBe(19);
  check('查看第19季保留19季概览和正确高亮',(await readRows())[18].current);
  const refresh=sheet.getByLabel('刷新季信息');await refresh.click();
  await expect(refresh).toBeDisabled({timeout:5000});
  await expect(refresh).toBeEnabled({timeout:120000});
  check('局部刷新后仍完整显示19季且保持第19季',
    (await readRows()).length===19&&(await readRows())[18].current);
  await sheet.getByLabel('全部季概览').scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(out,'nineteenth.png')});
}catch(error){checks.push({name:'19季真实验收',ok:false,errorType:error.name,stage});console.error(JSON.stringify({errorType:error.name,stage}));process.exitCode=1;}
finally{
  if(instance){
    const silent=await instance.evaluate(({BrowserWindow,webContents})=>BrowserWindow.getAllWindows().every(window=>!window.isVisible())&&webContents.getAllWebContents().every(contents=>contents.isAudioMuted())).catch(()=>false);
    checks.push({name:'测试窗口隐藏静音',ok:silent});
    checks.push({name:'无渲染异常',ok:errors.length===0});
    if(!silent||errors.length)process.exitCode=1;
  }
  evidence.elapsedMs=Date.now()-startedAt;
  const result=JSON.stringify({checks,errors,evidence},null,2);
  await writeFile(path.join(out,'result.json'),result);
  if(checks.some(row=>!row.ok)){
    const red=path.join(out,'red-result.json');
    if(!(await readFile(red).then(()=>true,()=>false)))await writeFile(red,result);
  }
  if(instance){await instance.evaluate(({app})=>app.quit()).catch(()=>{});await instance.close().catch(()=>{});}
}

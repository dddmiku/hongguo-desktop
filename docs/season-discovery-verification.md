# 十九季系列漏季修复验收

日期：2026-12-10。版本：1.5.19。修复阶段已完成本地构建及实际打包验收，用户随后授权公开发布并自行安装；不执行用户覆盖安装，也不读取或更改用户账号。

## 现象与根因

- 用户截图的“执掌京师书院，誉满国子监3D版”详情只显示第 1–7、11、18 季，共 9 季，而片单已标出第 19 季。
- 官网 `/api/search/result` 真实返回 HTTP 444；联想接口返回有限候选。只把补季来源改为完整搜索、再回退联想，真实客户端仍只有 14 季。
- 补查若让无关作品占满候选容量，或把后续未校验的同名季号当成已填补缺口，会提前停止发现。两种情况均增加了可复现的离线回归。

证据链：截图缺季 → 真实接口与 UI 重现 14 季 → 完整搜索不可用且联想有限 → 有界定向补查、隔离无关追加结果 → 真实详情显示 1–19 季。

## 修复边界

`service/web_search.py` 的 `OfficialWebSearch.candidates()`：

1. 完整结果接口只请求一次；不可用时读取联想整批，而非 UI 的 8 条展示截断。公开 autocomplete 仍最多 8 条。
2. 只在已观察的同标题家族季号范围内，针对初始缺号查询“基标题 + 第中文季号季”，不猜未来季。首轮仍缺该号时，再走短标题中文季号、完整标题阿拉伯季号两种形状；所有形状共用预算。
3. 补查最多 16 次，20 秒内才允许启动新补查，候选最多 128 条。在途请求仍受原有连接/读取超时限制；20 秒不是硬取消时限或整个概览 RPC 耗时上限。
4. 补查追加只保留同基标题候选，保留初始搜索结果；后续未验证同名季号不能取消另一初始缺号的定向查询。
5. `SeasonResolver` 仍核对官方专辑、作品类型和真实元数据。标题只用于发现，不证明关联。部分结果保留 `complete: false` 与刷新提示，不宣称有界发现穷尽了官网。

## 实跑验证

### 离线

- Python 服务：418 项通过。使用开发机测试依赖，追加产品 PyAV 路径；未宣称便携 Python 的完整测试环境通过。
- 前端/Electron 单测：430 项通过。TypeScript 检查、正式构建和 `git diff --check` 通过。
- 回归覆盖十九季、完整搜索不可用、同名异专辑拒绝、末季不猜下一季、无关结果挤占容量、请求次数/时间预算与 autocomplete 边界。
- 新增前端单测检查公共请求边界，不等同于真实 DOM 验收。

```powershell
python -m unittest discover -s service/tests -p test_web_search.py
python -m unittest discover -s service/tests -p test_seasons.py
python -c 'import sys,unittest;from pathlib import Path;sys.path.append(str(Path("runtime/python/Lib/site-packages").resolve()));r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover("service/tests"));sys.exit(not r.wasSuccessful())'
npm test
npm run typecheck
```

普通 Python 全套测试在本机因未加载 PyAV 导致一个 HEVC remux 测试失败；追加产品 PyAV 后该项及全套通过。便携 Python 缺测试依赖 `httpx2`，未往产品运行时安装测试专用依赖。

### 真实源码客户端

```powershell
node tools/qa-nineteen-seasons-live.mjs --series-id 7712692227662695449
```

追加备用形状前的源码客户端八项检查通过：真实概览与详情 UI 按序显示 1–19 季；各季集数一致；第 18 季高亮；查看第 19 季保留完整概览及正确高亮；局部刷新仍为 19 季；窗口隐藏静音；无渲染异常。概览 RPC 31,761 ms，完整流程 61,342 ms。最终源码由补丁后同轮诊断及最终打包客户端另外验证，不将旧轮次当成最终版本复跑。

真实集数依次为：`686, 242, 296, 304, 209, 217, 229, 215, 221, 212, 211, 259, 198, 205, 148, 151, 155, 146, 155`。

结果与截图在 `_work/nineteen-seasons/`。脚本使用隔离 profile，通过真实详情和搜索建议打开目标作品。本轮不将初次普通全文搜索的接口故障计入已修复，也未验收每季媒体播放。

## 本地交付

`npm run package -- --publish never` 构建成功。安装包：`release/hongguo-1.5.19-setup.exe`，267,738,272 bytes。构建日志：`_work/season-fix/package.log`。

SHA-256：`d9c801f571e94ef6d8dc48e286cf5c4842572124a25afcd0982711066afdbc25`。固定摘要文件：`_work/season-fix/SHA256SUMS.txt`。

已核对 EXE ProductVersion `1.5.19.0`、app.asar 包版本 `1.5.19`，打包服务的 `web_search.py` 与当前源码 SHA-256 相同。源码提交、推送、公开标签及资产核验走独立发布流程；本记录不把构建成功等同于公开发布成功，用户覆盖安装由用户自行完成。

前次仅完整标题中文补查的打包客户端验收：首轮 18 季，缺第 14 季，RPC 22,754 ms；次轮缺第 17 季，RPC 23,881 ms，均未当作通过。随后同轮 Provider 阶段诊断确认：一次 overview 全 19 季，但 refresh 缺 17；这次候选补查仅 5,938 ms，17 根本未进入候选，没有详情异常。已经定位为官网联想排名未召回目标季，而不是详情拒绝、旧包或 20 秒预算耗尽。

因此追加有界备用查询形状；完整标题第 17 季仅返回其他季、以及仅阿拉伯季号能召回的离线用例均先失败再修复通过。旧失败证据保留，不以反复刷到绿冒充已定位。

补丁后，同轮诊断的 overview 21,250 ms、refresh 19,062 ms 均完整 19 季，详情无异常。这轮实时接口首轮即补齐，未自然触发备用形状；备用分支由准确故障回归覆盖，不将其写成已实时触发。追踪在 `_work/nineteen-seasons/diagnostic/pipeline-trace.json`；旧缺 17 的同轮证据在 `prior-pipeline-trace.json`。Provider 与签名服务均已关闭。

### 最终打包客户端

```powershell
node tools/qa-nineteen-seasons-live.mjs --packaged --series-id 7712692227662695449
```

最终新包 9 项验收全部通过：实际 app.getVersion 为 1.5.19；首屏真实 IPC 与详情 UI 完整 1–19 季，各季集数相符，第 18 季高亮；查看第 19 季后保留完整列表与正确高亮；刷新明确经过 disabled → enabled 后仍为 19 季；隐藏静音、无渲染异常。概览 RPC 23,577 ms，全流程 59,041 ms，测试实例已关闭。

最终结果 `_work/nineteen-seasons/packaged/result.json`，截图 `packaged/nineteenth.png`。旧缺 14 的失败仍在 `packaged/red-result.json`，不覆盖为通过。最终 UI 无法观察官网查询形状，因此只确认最终包真实功能通过，不声称该轮实际触发备用形状。

## 公开发布范围

仅发布独立仓库 `dddmiku/hongguo-desktop` 的 `v1.5.19`，资产恰为安装包、`latest.json`、`SHA256SUMS.txt` 三件。运行时沿用 `runtime-manifest.json` 的 1.4.0，不重复上传，也不修改已停止维护的旧仓库。公开成功必须同时核对源码标签、三个资产的大小/摘要、匿名更新清单及真实下载；发布过程不启动安装器。

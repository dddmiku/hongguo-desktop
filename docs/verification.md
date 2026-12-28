# 1.5.53 切集恢复与播控修复验收

2026-12-29（Asia/Shanghai），Windows 10 x64，版本 `1.5.53`，构建提交 `143482a5b488ecd740e40172b98be0c447d5bcc9`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 740 项通过**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 播放恢复：切集、跳集、拖到断点后按播放键/空格/重试、慢准备即时暂停、解码错误后恢复、下一集恢复、线路恢复、跨季与静音隐藏窗口回归通过；`qa-playback-transitions.mjs` **46 项**（14 次已预热切集，最大帧间隔 133.3ms）、`qa-playback-stall.mjs` **10 项**、`qa-next-episode-recovery.mjs` **7 项**、`qa-season-playback.mjs` **20 项**。
- 连续播放：`qa-playback-soak.mjs --final` **7 项通过**，单次进程运行 20 次自然切集，21 集均有真实解码帧；退出后 lease、decoder、timer 与 HLS worker 归零。以上为隔离 FFmpeg 合成 HLS，未替代真实片源实播。
- 热更新与打包：隔离 Electron 的 `qa-hot-update.mjs` **5/5 通过**；`npm run package` 成功；`release/hongguo-1.5.53-setup.exe` 为 **268,118,576 字节**，SHA-256 **`85442e7ab1ea5b80774b8500e0ef9c3551c10473ac2ff05efc3c4d4eafeb958d`**；`release/hongguo-hot-1.5.53.zip` 为 **2,405,639 字节、103 个文件**，SHA-256 **`cf6396fb01e91f52a572f386f305c0a1bb393b7cc5cce652cc02e2e13c78a21d`**；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/publish.py check` 通过；原草稿上传首次超时后保留空草稿，复用同一构建与已验收资产完成上传；公开 Release 元数据、正文、资产摘要、`repo/main` 与 `v1.5.53` 标签一致；从公开地址逐字节下载核对安装包、热更新包、校验清单与 `latest.json`，并运行 `verify_installer` / `verify_hot_archive`，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.53 。
- 在线更新与本机状态：公开 `latest.json` 与构建清单逐字节一致，1.5.48 及之后开启自动检测的客户端会在正常在线检测周期发现并提示一次；1.5.39–1.5.52 也可在确认后通过热更新升级，1.5.38 及更早版本使用完整安装包。本机已运行的正式客户端为同一 1.5.53 应用代码，本轮未强杀或重启它，也未改动其热更新指针。

# 1.5.52 观看徽标浅灰底深色字验收

2026-12-26（Asia/Shanghai），Windows 10 x64，版本 `1.5.52`，构建提交 `65181f7bb6c0513e59122e41cda11dd08ba7d962`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 728 项通过**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 样式：海报上的 `.card-seasons-watched`、`.card-watch-state`（含已看完和看到第N集）统一为 `#f1eff6` 浅灰底、深色字、浅色描边和圆角胶囊；移除已看完状态的粉色高亮。底部进度文字和季数胶囊保持原样。
- 隔离页面：`node tools/qa-page-layout.mjs` **24 个视图 / 16 项断言通过**，overflow=[]、collisions=0、clipped=[]；`rank.png` 已核对看到第N季、已看完徽标均为灰底深色字。
- 热更新：`node tools/qa-hot-update.mjs` **5/5 通过**；`npm run package` 成功；`release/hongguo-1.5.52-setup.exe` 为 **268,114,862 字节**，SHA-256 **`af486403606262183572296b94e723a8feb5179b7a34e3ff2d8a470354fdcdc1`**；`release/hongguo-hot-1.5.52.zip` 为 **2,404,888 字节**，SHA-256 **`f275d1ae740113c902979e236245793d43d91a792f6368bbc50de76f01ffc360`**；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/publish.py check` 通过；首次上传在安装包完成后的下一资产连接被重置，草稿保留并按摘要复用安装包后完成发布；`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.52 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.52-f275d1ae7401`；`previous.json` 保留 `1.5.51` 单槽回滚目标，新版本目录通过逐文件摘要校验，下次正常重启生效。
- 本轮未强杀或重启正式客户端；1.5.39–1.5.51 用户可在确认后通过热更新升级，1.5.38 及更早版本使用完整安装包。

# 1.5.51 播放器控制栏上一集箭头验收

2026-12-26（Asia/Shanghai），Windows 10 x64，版本 `1.5.51`，构建提交 `9b4f5aeb2a20432d3ca81d1e3fd3cd38df9ab9bb`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 728 项通过**。
- 播放器控制栏：在下一集箭头左侧新增 `SkipBack` 上一集箭头，复用 `adjacentEpisode(...,-1)` 与 `selectEpisode`，第一集或切换中禁用；原有选集区上一集按钮、下一集按钮和快捷键保持不变。
- 隔离页面：`node tools/qa-page-layout.mjs` **24 个视图 / 16 项断言通过**，新增断言确认控制栏存在可用上一集箭头，overflow=[]、collisions=0、clipped=[]；`player.png` 已核对控制栏顺序。
- 热更新：`node tools/qa-hot-update.mjs` **5/5 通过**；`npm run package` 成功；`release/hongguo-1.5.51-setup.exe` 为 **268,101,813 字节**，SHA-256 **`bddb20d89cb9eb28e0dbd248762ce975be78227b0ff072bc95bea356719ecefd`**；`release/hongguo-hot-1.5.51.zip` 为 **2,404,883 字节**，SHA-256 **`40cb1784d2565512a2a221a6d66817483e20b0b911040ad70ab6e2c9e5d1307f`**；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 边界：`tools/qa-window-fullscreen.mjs` 在既有的画中画置顶环境断言处中止（Windows 返回 `always=false`），未计为通过，也未执行到新增上一集路径；本次新增按钮由隔离布局脚本验证。
- 发布复验：`tools/publish.py check` 通过；`tools/verify-current-release.py` 通过（首次下载遇到一次 SSL EOF，重试通过），`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.51 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.51-40cb1784d256`；`previous.json` 保留 `1.5.50` 单槽回滚目标，新版本目录通过逐文件摘要校验，下次正常重启生效。
- 本轮未强杀或重启正式客户端；1.5.39–1.5.50 用户可在确认后通过热更新升级，1.5.38 及更早版本使用完整安装包。

# 1.5.50 播放器标题当前季与中性样式验收

2026-12-26（Asia/Shanghai），Windows 10 x64，版本 `1.5.50`，构建提交 `c3ae4a36295f21605ec8fe476dd8fced64bb3f23`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 728 项通过**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 播放器标题：新增 `CurrentSeason`，优先读取作品 `seasonIndex`，其次解析标题中的季号，缺省为第一季；从全部季卡片切换季时把 `seasonIndex` 带到详情和播放器，`mergeDetailSeries` 不再丢弃该字段。普通标题、全屏工具条和返回播放条均显示当前季，不再显示总季数；普通标题同时移除总集数，标题区只保留当前集。
- 样式：当前季徽标使用中性背景、边框和弱化文字，移除全屏工具条的粉色品牌高亮；片单、搜索和详情中的总季数徽标保持不变。
- 隔离页面：`node tools/qa-page-layout.mjs` **24 个视图 / 14 项断言通过**，overflow=[]、collisions=0、clipped=[]；`player.png` 中标题显示 `第1季` 与 `第7集`，不再出现 `共`；`node tools/qa-search-suggestions.mjs` **26/26 通过**；`node tools/qa-hot-update.mjs` **5/5 通过**。
- 构建与热更新：`npm run package` 成功；`release/hongguo-1.5.50-setup.exe` 为 **268,101,928 字节**，SHA-256 **`8c64f815712bb6d35b3c9bbb26b31fd71bcaf85a3162456b20f84967220415d5`**；`release/hongguo-hot-1.5.50.zip` 为 **2,404,811 字节**，SHA-256 **`5949d2dd593467a3c4bde1116dce72dc56faf636e6432a4ac5fed6a6e32af610`**；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/publish.py check` 通过；`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.50 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.50-5949d2dd5934`；`previous.json` 保留 `1.5.49` 单槽回滚目标，新版本目录通过逐文件摘要校验，下次正常重启生效。
- 边界：本轮未强杀或重启正式客户端；1.5.39–1.5.49 用户可在确认后通过热更新升级，1.5.38 及更早版本使用完整安装包。

# 1.5.49 搜索提速与预约季标签纠偏验收

2026-12-26（Asia/Shanghai），Windows 10 x64，版本 `1.5.49`，构建提交 `f68ea2e7be076df21de171e4020a360bd08c70c2`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 726 项通过**。`python -X utf8 -B tools/run-service-tests.py`：**721 项通过，skipped=7**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 搜索建议：新增官方 `search/suggest/v` 快路径，只接受可验证数字作品标识、标题与集数字段；纯联想词跳过，缺失视频字段或结构异常标记部分结果；传输、超时、结构和零有效剧集才回退旧 tab，鉴权/风控/设备身份/取消错误不重复请求。手机建议失败或为空才回退官网。`search_suggestions` 定向与分页/Provider 回归通过。
- 搜索时延：同机隔离探针首次 `000` 建议约从 6.7 秒降至 2.8 秒，后续中文查询约从 2.6 秒降至 0.6–0.9 秒；隔离 UI 首轮 `000` 可见约 3.8 秒（仍受上游冷启动波动影响），同进程第二个中文词约 1.28 秒，失焦重开同词约 7ms；`tools/qa-search-suggestions.mjs` **26/26 通过**。防抖 300ms→180ms，同词 30 秒内结果内存复用，清空即失效。
- 预约季与标签：`service/seasons.py` 将非当前 0 集季保留为内部成员但从 `overview.items`、可播总数、`next` 自动切换和展示列表中排除；当前 0 集季保留并显示即将上线。`SeasonCount` 即使列表已有更新/总数文案也进入共享核实；`seasonVerified` 仅对当前进程完整连续快照生效且落盘剥离；`displaySeasonInfo` 用排除预约季后的总数覆盖旧标签，完整单季隐藏徽标。新增单季预约、10→9 季、显式标签覆盖与持久化重验回归通过。
- 真实榜单与页面：隔离 Electron 打开排行榜，首屏卡片季数与季概览一致；滚动到 `欺诈师：欺神演出` 后由 8 季更正为 `共9季`；`tools/qa-page-layout.mjs` **24 个视图 / 14 项断言全部通过**，overflow=[]、collisions=0、clipped=[]、unexpected=[]，其中季数核实 14 次、批量查询有界去重。
- 构建与热更新：`npm run package` 成功；`release/hongguo-1.5.49-setup.exe` 为 **268,100,967 字节**，SHA-256 **`086db5939caa591b29b884695a92b75d9e5ae3d809e4e8946c3bec7f5ac62242`**；`release/hongguo-hot-1.5.49.zip` 为 **2,404,536 字节**，SHA-256 **`8b369dc81e4ad002a67a0b3733ed36d702faac8f88c926b1c1c38907e6a9809d`**；`node tools/qa-hot-update.mjs` **5/5 通过**。本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/publish.py check` 通过；`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.49 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.49-8b369dc81e4a`；`previous.json` 保留 `1.5.48` 单槽回滚目标，新版本目录 103 个文件通过逐文件摘要校验，下次正常重启生效。
- 边界：本轮未强杀或重启正式客户端；1.5.39–1.5.48 用户可在确认后通过热更新升级，1.5.38 及更早版本使用完整安装包。

# 1.5.48 在线更新主动广播验收

2026-12-26（Asia/Shanghai），Windows 10 x64，构建提交 `e4c723ff97c0ef557614f741dbf61ddc9f5a8e0b`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 724 项通过**（新增 15 分钟调度、每版本一次通知、跨重启去重、更高版本再次通知与启动补发回归）；`node tools/qa-page-layout.mjs`：**24 个视图全部 overflow=[]、collisions=0、clipped=[]**。
- 在线广播：运行期约每 15 分钟条件检查静态 `latest.json`，发现新版后等待 1 小时复查后续版本，网络恢复后 15–30 秒补查；沿用 ETag / Last-Modified、直连↔代理换线与失败/限流退避。每个版本只通知一次并写入 `update-check-state.json`，窗口在前台时页内提示，隐藏/最小化/未聚焦时发 Windows 系统通知；通知点击恢复窗口，播放中不切走页面。不会静默下载或安装。
- 热更新与播放回归：`release/hongguo-hot-1.5.48.zip` 为 **2,402,903 字节**，SHA-256 **`87608b0b89cf459b97c5f19c70a10894a9f789f00ebfcb8358fbaf810d34a8c4`**；`node tools/qa-hot-update.mjs` **5/5 通过**；`node tools/qa-release-playback-smoke.mjs --exe=...` 通过匿名真实起播、两集 3× 连续解码、自然切集、无终止错误与无云进度上传。
- 最终安装器 `release/hongguo-1.5.48-setup.exe` 为 **268,098,738 字节**，SHA-256 **`ed2f0a6ce100a9aa717d28408773c86811cf5bc8749220cae72c4d68c33a4357`**；`tools/publish.py check` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.48 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.48-87608b0b89cf`；`previous.json` 保留 `1.5.47` 单槽回滚目标，新版本目录 104 个文件通过逐文件摘要校验，下次正常重启生效。
- 边界：未重启正式客户端；1.5.47 及更早版本仍使用旧 6 小时调度，需先升级到 1.5.48 一次，后续新版才按 15 分钟在线广播。

# 1.5.47 运行时播放线路追踪与官方更新适配验收

2026-12-26（Asia/Shanghai），Windows 10 x64，构建提交 `e43da292f5a5c573d712f909955faa942476eef7`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 722 项通过**；`python -X utf8 -B tools/run-service-tests.py`：**714 项通过，skipped=7**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。定向回归：`test_api_runtime_config` **15/15**、`test_domestic_signing` **51/51**、`test_media_source_contract` **27/27**。
- 播放线路运行时追踪：默认每 15 分钟读取 `service/api-runtime.json`；raw 支持真实 HTTP 304 与 ETag/Last-Modified，失败后按 raw GitHub → `ghproxy.net` → `gh-proxy.com` → jsDelivr → fastly.jsDelivr 固定源回退。每个源禁止跳转并核对最终 URL，校验 16 KiB、schema、官方域名/路径、revision 单调与同 revision 防漂移；全部失败保留上次校验缓存与内置线路。
- 健康学习与路由排序：成功路由前移；只有传输错误或 HTTP 5xx 冷却主机；401/403、风控、取消与 HTTP 200 空响应不误降级或放大请求。未知契约或越界内容整份拒绝，不影响账号、历史、收藏、设置或设备身份。
- 官方 APK 核对：应用宝最新 `7.5.1.32` / `versionCode 75132`，APK 大小 `165224921` 字节、SHA-256 `ba08662dd6d9a4c763699fb2c76c757414ab30b7bb6073ceec7c8fc4621e9891`，签名证书与旧版一致。播放 host、RPC 路径、gzip 与签名主链路未变；`dr_scene`、`drm_auth` 均为默认关闭的 AB 能力，不强制发送；继续使用已验证的 `74732` 身份契约，不因官方小版本更新强制轮换或重复注册。
- 新增 `tools/track-official-app.py`，实测可查询应用宝、可选下载、校验证书、扫描 29 个 DEX 的 host/路径/AB 键并输出只读差异摘要；不自动修改清单或提交。
- 热更新与回归：`release/hongguo-hot-1.5.47.zip` 为 **2,402,096 字节**，SHA-256 **`6152c6a37dc6bdf33eacd128158a66900962029ff5bc0558511bcc5c50f32007`**；`node tools/qa-hot-update.mjs` **5/5 通过**。`node tools/qa-release-playback-smoke.mjs` 通过匿名真实起播、两集 3× 连续解码、自然切集、无终止错误与无云进度上传。
- 最终安装器 `release/hongguo-1.5.47-setup.exe` 为 **268,097,253 字节**，SHA-256 **`c48b3f258e54a3ac8768c49a9c1c44bb48b5684e34e2904a7164dc535d173fbe`**；`tools/publish.py check` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.47 。
- 本机正式热更新：未强杀正在运行的正式客户端，原子写入 `%APPDATA%\红果桌面\hot\current.json` 指向 `1.5.47-6152c6a37dc6`；`previous.json` 保留 `1.5.45` 单槽回滚目标，新版本目录 104 个文件通过逐文件摘要校验，下次正常重启生效。
- 边界：未重启或强杀本机正在运行的正式客户端以验证热更新生效；未做完整安装器覆盖正式安装；官方 APK 未逐指令 diff 全部 native `.so`，结论限于静态播放契约、DEX 与签名证据。

# 1.5.46 播放与重启稳定性修复验收

2026-12-25（Asia/Shanghai），Windows 10 x64，构建提交 `2bc61fd07f2d439a1e2a1232a496bf745fe74123`。

- `npm run verify`：类型检查通过，**62 个测试文件 / 722 项通过**（新增与扩展渲染进程恢复、服务生命周期/缓存边界、播放断点/租约/双槽等回归）；`python -X utf8 -B tools/run-service-tests.py`：**698 项通过，skipped=7**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 本机服务生命周期：关闭/重启交接、旧维护延迟重命名、缓存目录占用或外部消失、任务完成回调早于会话挂载、取消阻塞与慢 `.part` 清理均有确定性回归；`test_media_lifecycle.py` 25 项连续 5 轮通过，`test_media*.py` 83/83 通过。未实测 POSIX 文件锁分支（本机 Windows）。
- 播放恢复与长稳压测：
  - `node tools/qa-playback-channels.mjs`：10/10 通过（含实际 503 自动重连与手动暂停后只重建一次、从暂停点续播、原会话位置恢复）。
  - `node tools/qa-playback-stall.mjs`：10 项全部通过（真实断点重试、意外暂停恢复、手动暂停保持、隐藏/倍速/缓冲耗尽/解码冻结与并发 fatal）。
  - `node tools/qa-next-episode-recovery.mjs`：7/7 通过（旧集真实 HLS fatal 不覆盖下一集待播/重试目标）。
  - `node tools/qa-playback-transitions.mjs`：16 项全部通过（1×/3× 连续切集、临时网络错误、慢线路保留旧画面、控制栏可用）。
  - `node tools/qa-playback-soak.mjs`：真实本地 HLS 单生命周期 20 次自然切集，21 集全部真实解码、无终止错误/非片尾长暂停/回跳，退出后 lease/decoder/timer/HLS worker 全清零；尾部故障时暖槽提前接管，故意故障的同集重试最终恢复，预取与事务租约峰值有界且稳定态 ≤2。
- 主界面恢复与诊断：隔离真实 main/preload 强制渲染进程崩溃，首次自动重载并恢复；5 分钟内再次崩溃停止重载，隐藏窗口暂存提示并在重新显示时只提示一次；`retry/recovered/failed/blocked` 生命周期事件增量写入最近/故障诊断槽，无动态异常文本。记录见 `_work/renderer-recovery-qa/result.json`。
- 热更新：`release/hongguo-hot-1.5.46.zip` 为 **2,397,221 字节**，SHA-256 **`6fac63569b76fe26ebbb378ccc952bc5a4c2a35ceb8d2ae8446474cb03c178d5`**；`node tools/qa-hot-update.mjs` 的 base-launch、hot-load、同步加载失败回滚、界面未就绪回滚、第二实例隔离 **5/5 通过**。
- 最终安装器 `release/hongguo-1.5.46-setup.exe` 为 **268,091,917 字节**，SHA-256 **`a9b3c0ee7f298f4b892935a21318fca4d0f0c466f49192539222edfccf2ecf16`**；`tools/publish.py check` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.46 。
- 边界：本轮未执行正式用户档案覆盖安装；未访问或改写正式账号/设备身份，所有播放回归使用本地合成片源与隔离配置；未重新制作运行组件清单。渲染进程恢复为本地强制崩溃验证，不代表系统级进程崩溃全场景。

# 1.5.45 低频自动检测更新与限流退避验收

2026-12-25（Asia/Shanghai），Windows 10 x64，构建提交 `21ef12b85bbc6d2eb36b823f935abdce5d617319`。

- `npm run verify`：类型检查通过，**61 个测试文件 / 628 项通过**（新增自动检测调度器 9 项、更新器增量/限流/线路回退 8 项、设置开关 1 项）；`python -X utf8 -B tools/run-service-tests.py`：**673 项通过，skipped=7**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 调度与防拉黑策略：启动后随机延迟 20–60 秒首次检测；通常每 6 小时复查、发现新版本后放宽到 12 小时，间隔叠加 ±15% 随机抖动；普通失败按 15m→30m→1h→2h→4h→6h 指数退避；429 或带限流标记的 403 按 Retry-After / X-RateLimit-Reset 冷却 1–24 小时并落盘，重启后保持；后台检测只请求静态 latest.json（关闭 API 回退），携带 ETag / If-Modified-Since，304 复用缓存；手动检查 15 秒防抖并遵守冷却。
- 线路回退：更新清单先走当前网络设置（默认直连），失败时自动换另一条线路（直连↔系统代理）补查一次，命中限流不换线。本机直连 GitHub 实测失败；换线回退前版本实测失败后落盘 `consecutiveFailures=1`、下次复查 +15 分钟（验证失败退避）；加入回退后同机首次检测成功并缓存 ETag 与 Last-Modified。
- 打包态实测（`_work/auto-update-live/check.mjs`，隔离 HG_TEST_DATA_DIR + `--start-hidden`）：启动后 66 秒内首次后台检测落盘 `update-check-state.json`，`lastCheckedAt>0`、`consecutiveFailures=0`、`etag` 与 `lastModified` 均已缓存、按 6.13 小时安排复查；设置页显示「自动检测更新」开关且默认开启；正常退出后状态保留。
- 界面与布局：设置页新增「自动检测更新」开关；发现新版本时仅设置按钮红点 + 轻提示一次，不自动下载或安装；`node tools/qa-page-layout.mjs` 24 个视图全部 overflow=[]、collisions=0、clipped=[]。
- 热更新：`release/hongguo-hot-1.5.45.zip` 为 **2,389,148 字节**，SHA-256 **`e0da6f3a5bdb46abd6c3c3aaffab4acf32a811df0741beca072db8b29c49d6b9`**；`node tools/qa-hot-update.mjs` 的 base-launch、hot-load、同步加载失败回滚、界面未就绪回滚、第二实例隔离 **5/5 通过**。
- 最终安装器 `release/hongguo-1.5.45-setup.exe` 为 **268,073,179 字节**，SHA-256 **`19d4fd2bda956d4d3016b2edaa5ed23da918a68793bdf1657fc34fb062f99ebd`**；`tools/publish.py check` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`、`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.45 。
- 边界：本轮未执行正式用户档案覆盖安装；自动检测仅访问公开更新清单，未输出或落盘任何凭据；未重新制作运行组件清单。

# 1.5.44 APP 端播放恢复与身份稳定性验收

2026-12-25（Asia/Shanghai），Windows 10 x64，构建提交 `a81e982666b11c4de9b582dca3ed5fd82e2129b5`。

- `npm run verify`：类型检查通过，**60 个测试文件 / 610 项通过**；`python -X utf8 -B tools/run-service-tests.py`：**673 项通过，skipped=7**；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 播放链路彻底移除网页版通道，只保留 APP 端 `player/v1` + gzip + 原生签名主路径与已签名兼容回退；网页会话和旧线路偏好文件不再读取或改写，退出登录也不删除既有本地文件。
- 设备身份升级为 revision 3 一次性迁移并保存注册响应下发的 `klink_egdi`；新增身份/迁移夹具覆盖该字段的取值校验、持久化与后续请求注入。
- 隔离真实账号迁移与取源（`_work/live-migration-e2e.py`）：迁移 **5,969ms** 提交 revision 3，`klinkPresent=true`；搜索返回 9 项并匹配；详情 100 集；目标作品第 4 集源准备成功 **6,986,735 字节 / 6,328ms**，临时凭据副本退出即清理。
- 打包态真实 UI（`_work/pc-ui-playback-verify/result.json`、`playing.png`）：搜索返回 9 卡并进入详情（100 个选集按钮），真实播放器解码到 **1920×1080**，1.8 秒窗口内 `currentTime` 推进 **2.052s**、未暂停、页面异常 0。该自动化样本点击第 4 集后最终采样到第 5 集，解码阶段用时 **122,086ms**（总流程 137,942ms），可能由历史进度接近集尾自动续集影响；不把该样本写成“秒开”，也不把它替代隔离源准备的 6.3 秒数据。
- 既有 `tools/qa-first-playback.mjs --packaged` 按完整卡片标题做 exact `hasText` 匹配，本次在标题截断的搜索结果页超时；截图确认搜索已返回 19 个结果，随后使用可访问标题属性的独立隔离脚本完成了上述真实 UI 解码验证。
- 热更新：`release/hongguo-hot-1.5.44.zip` 为 **2,384,675 字节**，SHA-256 **`f4207fc84416c884654b361a73d0f8cd26ee4f09b9402c99077cadd14df56bec`**；`node tools/qa-hot-update.mjs` 的 base-launch、hot-load、同步加载失败回滚、界面未就绪回滚、第二实例隔离 **5/5 通过**。
- 最终安装器 `release/hongguo-1.5.44-setup.exe` 为 **268,062,561 字节**，SHA-256 **`6e186c8a32942265f8920c7d719c69649ffc1e7100ab50155bfac4af6d2bd89d`**；`tools/publish.py check` 通过（`verify_installer` 与热包校验）；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 发布复验：`tools/verify-current-release.py` 通过，`downloadAndFeedVerified=true`、`checksumsVerified=true`、`deliveryAssetsVerified=2`、`hotArchiveVerified=true`，`runtimeArchiveVerified=false`（运行组件未更换），Release：https://github.com/dddmiku/hongguo-desktop/releases/tag/v1.5.44 。
- 边界：本轮未执行正式用户档案覆盖安装；真实账号与登录态仅在自有隔离副本中验证并在退出后清理；未重新制作运行组件清单。所有 PC 真实请求均未输出或落盘凭据原文。

# 1.5.43 精确总季数与起播提速验收

2026-12-24（Asia/Shanghai），Windows 10 x64。

- `npm run typecheck`：通过；`npx vitest run`：**60 个测试文件、610/610 通过**。
- Python 服务测试：`python -X utf8 -B tools/run-service-tests.py`：**680 项通过，skipped=7**（新增相关作品完整季族、当前季非第一季、0 集预约季下一季拒绝、严格分页/身份校验、跨重启摘要缓存、并发 supersede/落盘锁、空响应连续计数混合序列、短冷却与偏好不滑动、账号切换清理、共享限流令牌桶等回归）。
- Python 工具测试：`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：**93/93 通过**。
- 真实界面 `qa-page-layout.mjs`：**24 个视图全部 overflow=[]、collisions=0、clipped=[]**，覆盖窄窗口、浅色主题、详情、播放、榜单与设置。
- 隔离真实会话界面验收（`_work/season-count-live/result.json`）：搜索「万妖图录」打开真实片单，目标卡片等待后显示 **`共18季`**（初始尚为无季数提示，补查完成自动升级），无渲染异常。
- 隔离真实链路季数（`_work/pc-live-verify/result.json`）：4 个多季样本轻量概览依次解析为 **18 / 7 / 9 / 12 季**，`complete=true`、`source=official`，耗时约 **1.10s / 1.03s / 1.10s / 1.12s**；补查后批量摘要首次 **0ms** 返回精确 `seasonCount`，模拟重启后仍 **0ms、readCalls=0**，摘要缓存共 46 条。
- 隔离真实起播（同一结果文件，原问题链路曾为 20–22 秒级）：首次冷启动第 1/2 集为 **7.797s / 2.552s**；删除缓存模拟重启后为 **2.865s / 1.591s**；官网线路后续集命中 180 秒短冷却，不再重复等待无效主接口，手机模型调用 0 次，持久 JSON 只保存 6 小时官网优先截止时间，不保存跨重启永久 fallback-first 开关。
- 热更新与打包：`tools/build-hot.py` 生成 `hongguo-hot-1.5.43.zip`（**2,386,917 字节**，SHA-256 `4a8c3ba74a0d8bad1000b5ed2cc35047dd7039fb3341d08b7fa5bde84b78846d`）；`node tools/qa-hot-update.mjs` 的 base-launch、hot-load、两种自动回滚与第二实例隔离 **全部通过**；打包态 `qa-rank-tabs.mjs --packaged` **10/10 通过**。
- 最终安装器 `release/hongguo-1.5.43-setup.exe` 为 **268,064,958 字节**，SHA-256 **`2cc6a0654c0ec06e88265b039a1d779965a0295f42788070895fd4c93925775d`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 边界：`qa-playback-channels.mjs` 前 6 项续租/503 重连通过，最后一项「手动暂停期间网络重连」在 10 秒内未重建会话；该用例自 2026-11-12 未改，播放器 `HlsDeck` 本轮未改，故未计入本轮通过项；本轮未做正式用户档案覆盖安装。

# 1.5.38 观看徽标微调验收

2026-12-19（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，52 个测试文件、555/555 测试通过（更新卡片徽标用例：进行中不再渲染状态块、右上角为「看到第 N 季」、单季不显示该徽标）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 真实匿名 QA 档案实测（`_work/watch-badge-probe/result.json`、截图 `_work/watch-badge-probe/badges.png`）：
  - 进行中的卡片只保留右下角「第3集/共70集」与进度条，页面中不再出现「看到第3集」状态块；
  - 已看完的卡片仍显示「已看完」与「第200集/共200集」；
  - 右上角显示「看到第3季」（同系列已看到的最新一季）、「看到第2季」，不再出现「看过 N 季」。
- 既有回归：`qa-rank-session-race`、`qa-series-pagination` 通过（并行跑两个 Electron 回归时 `qa-series-pagination` 的刷新用例曾因时序抖动失败，单独重跑 9/9 通过）。
- 最终安装器 `release/hongguo-1.5.38-setup.exe` 为 **267,962,989 字节**，SHA-256 **`6daa71c4007f60ff14bb431c02b8ee584fd1e962555043c272d5182c83e34a18`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；徽标验证使用公开匿名 QA 档案，不含账号、Cookie、Token 或设备身份。

# 1.5.37 片单观看徽标验收

2026-12-19（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，52 个测试文件、554/554 测试通过（新增标题季数解析、HistoryStore.watchBadges、CardBadges 渲染测试）；`python -X utf8 -B tools/run-service-tests.py` 654 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 徽标行为（真实匿名 QA 档案写入观看记录后）：卡片分别显示「第2季 + 看过2季」（同系列追过其他两季、当前季未看）、「第4季 + 已看完 + 第179集/共179集」、「第7季 + 看到第3集 + 第3集/共70集」；截图 `_work/watch-badge-probe/badges.png`，明细 `_work/watch-badge-probe/result.json`。
- 真实历史数据校验：对正式档案 `history.sqlite3` 的只读副本（2122 条）执行同一聚合，最近 120 部中 100 部有观看记录、25 部同系列看过 2 季以上（如「我家院子有棵通天树 / 第二季」看过 2 季、「我越丢脸越无敌第三季」看过 3 季），未写正式档案。
- 布局：排行榜页名次数字保留在左上角，季数/看过季数徽标在右上角纵向排列；普通卡片左上角季数、右上角看过季数；底部为已看完/看到第 N 集与第 N 集/共 M 集进度条。截图 `_work/rank-badge-layout/rank.png`。
- 既有回归：`qa-series-pagination`、`qa-catalog-autoload`、`qa-rank-session-race`、`qa-rank-stale-refresh`、`qa-recommend-refresh-live` 全部通过；`qa-discovery` 的发现页渲染、真实封面、收藏、离线切页与完整榜单步骤通过，其「完整题材设定背景留在探索片库」步骤因分类面板仍在加载、时序断言未等待而失败（既有测试时序问题，与本轮改动无关）。
- 最终安装器 `release/hongguo-1.5.37-setup.exe` 为 **267,962,600 字节**，SHA-256 **`53d41150b6e0b31bc5015cce0e05eea977edef2cbfe14317f9bceb0695d62014`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；徽标验证使用公开匿名 QA 档案与正式历史只读副本，不含账号、Cookie、Token 或设备身份。

# 1.5.36 为你推荐换一批修复验收

2026-12-19（Asia/Shanghai），Windows 10 x64。

- 问题复现（修复前，真实匿名 QA 实测）：点击「为你推荐」的换一批后再拉取 `/catalog/home`，漫剧 30→30、真人短剧 18→18、AI 剧 30→30，ID 顺序完全一致（重合 100%）。原因是漫剧/AI 剧的推荐分支直接走了发现页的静态热榜 `browse(sort=hot_score, max_items=30)` 并与发现页共用同一份缓存，真人短剧推荐则每次不带游标重新请求推荐流第一屏。
- 修复方式：真人短剧推荐沿推荐流游标向后取下一批；漫剧与 AI 剧推荐改走分类页游标（每批 30 部，含剩余缓冲，不丢失中间作品）；带男频/女频偏好的推荐同样按分类页游标换批；翻到末尾后自动从头开始新一轮；换批位置按类型/偏好写入 `catalog-state` 持久状态，重启后继续；推荐流滚动加载更多时同步推进换批位置。
- `npm run verify`：类型检查通过，50 个测试文件、547/547 测试通过；`python -X utf8 -B tools/run-service-tests.py` 654 项通过（skipped=7，新增 5 项推荐轮换、跨重启持久化与到期回卷测试）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 真实匿名 QA 回归 `node tools/qa-recommend-refresh-live.mjs` 14/14 通过：漫剧连续两次换一批均为 30→30、相邻两批重合 0；真人短剧 18→18、重合 0；AI 剧 30→30、重合 0；三次请求均为 `refresh=true` 且返回 200，无页面渲染异常（`_work/recommend-refresh-live/result.json`）。
- 最终安装器 `release/hongguo-1.5.36-setup.exe` 为 **267,943,993 字节**，SHA-256 **`88faeb4ab7cd9e88ec1d95cf1357d1401cb4e0d352a89193271328aeb4ebce2b`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；换一批验证使用公开匿名 QA 档案，不含账号、Cookie、Token 或设备身份。

# 1.5.35 剧集详情提速、榜单刷新修复与回到顶部验收

2026-12-18（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，50 个测试文件、547/547 测试通过（新增详情异步补全与详情补全合并测试）；`python -X utf8 -B tools/run-service-tests.py` 649 项通过（skipped=7，新增无 enrichment 的轻量详情、详情磁盘缓存跨重启命中、独立 enrichment 路由测试）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 受控榜单回归：`node tools/qa-series-pagination.mjs` 9/9 通过；`node tools/qa-rank-session-race.mjs` 7/7 通过；`node tools/qa-rank-stale-refresh.mjs` 6/6 通过（恢复旧缓存、首屏后台刷新、轮询新会话与迟到的旧会话续页均不串页）；`node tools/qa-catalog-autoload.mjs` 全部通过（补齐 enrichment 夹具路由后无意外 API）。
- 真实匿名 QA 实测（真实上游、匿名 QA 档案、Electron 窗口）：点击榜单卡片后详情头部约 20–92 毫秒渲染（此前整窗停在加载提示约 5–8 秒）；冷详情在剧集列表返回后约 2.8–5.9 秒显示选集，再次打开或重启后命中详情磁盘缓存约 50–66 毫秒；评分/剧评/主创的独立 enrichment 请求约 3.0–4.8 秒返回，不阻塞剧集列表与播放按钮；卡片悬停约 0.22 秒后发起详情预取，实测预取请求在点击前约 1.6 秒已发出。
- 回到顶部按钮：真实窗口向下滚动后出现，点击后回到顶部并隐藏（`_work/detail-speed-probe/result.json` 中 `backToTop.visibleThenHidden=true`）。
- 最终安装器 `release/hongguo-1.5.35-setup.exe` 为 **267,943,160 字节**，SHA-256 **`c7e502cc1469b7acb853cd179b894cb8c29c29ddf43b7975a9c8a82b0ee90a30`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；缓存与详情验证均使用公开匿名 QA 档案，不含账号、Cookie、Token 或设备身份。

# 1.5.34 排行榜自动连续补批验收

2026-12-17（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，49 个测试文件、544/544 测试通过；`python -X utf8 -B tools/run-service-tests.py` 645 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 受控排行榜分页回归：`node tools/qa-series-pagination.mjs` 9/9 通过，覆盖首屏 10 部后无需滚动自动请求下一页、失败保留首屏并手动重试、重试后自动补齐到末页、按 ID 去重与名次连续、切榜隔离、刷新后重新自动补批、迟到响应不串榜以及隐藏静音窗口。
- 受控目录自动续页回归：`node tools/qa-catalog-autoload.mjs` 全部通过，确认排行榜无需滚动自动补批到末页，推荐、搜索与探索片库仍只在接近容器底部时续页，既有失败重试、无进展保护、播放返回保留列表与窗口放大补齐均保持通过。
- 真实匿名 QA 实测：进入漫剧推荐榜后不滚动，首屏 10 部约 5.0 秒出现，随后自动连续补批到 99 部，全程约 18.6 秒；切换到漫剧热播榜后不滚动自动补到 99 部，约 11.6 秒；重启后首屏缓存约 0.11 秒恢复，并按已确认游标继续自动补齐。
- 最终安装器 `release/hongguo-1.5.34-setup.exe` 为 **267,939,618 字节**，SHA-256 **`32061e2db243a887f7ed8517355459d64b10a81178945fa6c07f1600c9dfb36c`**；`tools/publish.py verify_installer` 通过；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；缓存与榜单验证均使用公开匿名 QA 档案，不包含账号、Cookie、Token 或设备身份。

# 1.5.33 片单与封面磁盘缓存验收

2026-12-17（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，49 个测试文件、542/542 测试通过；`python -X utf8 -B tools/run-service-tests.py` 644 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 服务端片单缓存：排行榜、探索片库、筛选面板响应按查询条件分文件落盘，重启服务后可无网络命中；5 分钟新鲜期内不重复请求上游，过期后先返回旧片单并单飞后台更新，手动刷新等待新结果并替换。游标状态独立保存，1 小时过期，重启后继续滚动可直接续页。
- 站内缓存与恢复：localStorage 快照有 12 条 / 200 万字符上限并保留最近使用条目；服务端确认可续页的游标在重启后恢复，未确认的旧游标仍按原规则丢弃；已加载多页榜单在前缀一致时不会被缓存回包缩回首屏。
- 封面缓存：`.image`/`.jpg`/`.png`/`.webp`/`.heic`/`.heif` 统一经本机有界转换并写入哈希磁盘缓存，按作品资源路径合并 `.image`/`.heic` 与不同 CDN 子域；签名轮换不失效，默认 2048 项 / 128 MB / 30 天 LRU。
- 真实链路验收（匿名 QA 档案）：首次进入系列剧推荐榜加载 10 部并滚动到 37 部，磁盘生成片单响应 6 个、游标状态 5 个、封面缓存 44 个；重启客户端后排行榜 37 部约 129 ms 恢复，排行榜片单请求 5 ms 命中本地缓存，37/37 张封面未重写文件且全部命中磁盘缓存；探索片库恢复后热度字段仍在。
- 受控离线缓存验收：首次 10 部、滚动到 37 部仅产生两次请求；页面 reload 后立即恢复 37 部且不重拉首屏，继续滚动可按旧游标加载第 3 页到 64 部。既有自动续页、分类切换、探索片库与封面回归全部通过；`qa-cover-images.mjs` 真实封面 152/152 通过。
- 最终安装器 `release/hongguo-1.5.33-setup.exe` 为 **267,939,891 字节**，SHA-256 **`420cc689a881d9dd476115e8e2dce9191e7bd16ef738095764b79480e61e9602`**；`tools/publish.py verify_installer` 通过，运行时归档沿用 1.5.28 清单；安装包含 `resources/LICENSES/GPL-3.0-only.txt`，不含已移除的许可声明文件；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；缓存均为公开目录/封面数据，不包含账号、Cookie、Token 或设备身份。

# 1.5.32 榜单快速首屏与卡片统计补全验收

2026-12-17（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，49 个测试文件、534/534 测试通过；`python -X utf8 -B tools/run-service-tests.py` 636 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 首屏与续页：排行榜首次请求 10 部立即展示，滚动续页按 27 部请求；已缓存多页榜单在后台刷新完整 99 部，手动刷新与切榜保持原有作品、筛选与自动续页状态。受控分页回归全部通过；公开匿名 QA 实测真人短剧热播榜界面首屏 10 部后经滚动自动加载至 91 部，卡片名次、数据与分类筛选正常。
- 首屏耗时实测（匿名 QA 档案、新启动客户端、无本地缓存）：漫剧首屏约 1.3 秒、漫剧热播榜约 0.8 秒出现 10 张卡片；系列剧首次请求含启动期身份校验约 4–5 秒，后续切换榜单均在 1–2 秒级；探索片库约 1.8–3.8 秒。此前完整 99 部聚合请求实测约 8.4–15.1 秒。
- 卡片统计：探索片库卡片显示上游真实热度值（如「6667万热度」），标签不再混入季数与热度值；预约榜卡片显示真实「期待」「预约」数据；收藏榜显示真实收藏与点赞且不把分享数当作点赞；剧集详情真实评分/热度/收藏/标签/主创/剧评继续通过匿名 QA。
- 最终安装器 `release/hongguo-1.5.32-setup.exe` 为 **267,933,479 字节**，SHA-256 **`b6d31bb380d9445a6f0fb29c36e333732dfd4d4fedd9e2b984d067e0b19a61e5`**；`tools/publish.py verify_installer` 通过，运行时归档沿用 1.5.28 清单；安装包含 `resources/LICENSES/GPL-3.0-only.txt`，不含已移除的许可声明文件；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行正式用户档案覆盖安装；榜单统计来自公开目录接口，上游未提供的字段保持隐藏。

# 1.5.31 片源编辑列表时间轴音画同步修复验收

2026-12-17（Asia/Shanghai），Windows 10 x64。

- `npm run verify`：类型检查通过，49 个测试文件、534/534 测试通过；`python -X utf8 -B tools/run-service-tests.py` 632 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 85/85 通过。
- 时间轴修复：服务层读取源 MP4 的视频/音频起始时间，对起始时间差达到阈值的片源，将较晚轨道的偏移写入全部 HLS fMP4 分片的 `tfdt`；低于阈值的普通片源不做改动。新增 `service/tests/test_media_av_offset.py` 覆盖轨道映射、`tfdt` v0/v1、阈值判断与旧缓存清理。
- 旧缓存一次性重建：媒体缓存写入 `cacheRevision: 2`，启动时清理缺少该标记的旧 HLS 缓存并在播放时重新生成；不会清除账号、历史、收藏、设备身份。
- 真实 Electron/Chromium MSE 播放器验收：使用匿名 QA 数据重新生成命中阈值的片源分片，Chromium 首帧媒体时间为校正后的轨道时间，播放与拖动后视频帧时间与播放时钟一致，无错误提示、无启动遮罩残留；普通片源不受影响。
- 最终安装器 `release/hongguo-1.5.31-setup.exe` 为 **267,907,154 字节**，SHA-256 **`23ab0e1bf2ac512a934a9392a7da512e3c874cb363ae758d7c18a7ea99a1b897`**；`tools/publish.py verify_installer` 通过，运行时归档沿用 1.5.28 清单；安装包含 `resources/LICENSES/GPL-3.0-only.txt`，不含已移除的许可声明文件；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行真实登录账号或正式用户档案覆盖安装；匿名 QA 数据与缓存验证不代表正式用户数据迁移测试。

# 1.5.30 长播音画同步完整管道重建验收

2026-12-17（Asia/Shanghai），Windows 10 x64。基于 1.5.29 的完整榜单、详情资料与基础音画同步修复，进一步将持续漂移的二级恢复升级为完整解码槽切换。

- `npm run verify`：类型检查通过，49 个测试文件、534/534 测试通过；Python 工具测试（含发布隐私与安装包校验）42/42 通过。
- 音画同步：正常 1200 秒 H.264/H.265 长播与 15 集连播未发现累积漂移；`tools/qa-av-sync.mjs` 6/6 通过，覆盖正常播放不触发校正/重建、约 +0.03 秒轻量校正不切换会话、持续漂移时通过新会话与另一解码槽重建并显示「正在恢复音画同步」、恢复后不再反复重建、诊断事件记录和无页面异常；`tools/qa-playback-transitions.mjs` 自动切集、慢线路、临时网络失败与控制栏交互全部通过。
- 完整重建由播放器统一限流，5 分钟内最多两次，避免异常音频设备导致反复切换；同一集在另一解码槽准备完成前保留当前画面和进度。
- 最终安装器 `release/hongguo-1.5.30-setup.exe` 为 **267,905,529 字节**，SHA-256 **`a25da3566d1c9d7ce36a2e1eedfd9a5a8809a618870f3aaf705f39ef07764acc`**；`tools/publish.py verify_installer` 通过，运行时清单沿用 1.5.28（未改变）。安装包含 `resources/LICENSES/GPL-3.0-only.txt`，不含已移除的许可声明文件；本机 `signExecutable=false`，按 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 榜单/详情真实匿名矩阵 QA、预约详情、Electron 分页/筛选/封面/播放返回保留等 1.5.29 验收项在本版本保持通过；本轮未重新执行真实登录账号或正式用户档案迁移。

# 1.5.29 完整官方榜单、详情资料与长播音画同步验收

2026-12-17（Asia/Shanghai），Windows 10 x64。使用独立且持久的自有匿名 QA 数据，不读取或重置正式用户档案。

- 
pm run verify：类型检查通过，49 个测试文件、533/533 测试通过；python -X utf8 -B tools/run-service-tests.py 630 项通过（skipped=7）；Python tools 测试 85/85 通过；	ools.test_release_privacy 3/3 通过。
- 官方榜单矩阵真实匿名验收（
ode tools/qa-rank-matrix-live.mjs --full）全部通过：系列剧推荐/新季各 99；漫剧推荐/热播/新剧/热搜 99、预约 96；真人短剧推荐 97，热播/新剧/热搜 99、预约 98，必看/收藏 50（上游到底）；AI 剧推荐/热播/新剧/热搜/收藏 99、预约 98，必看 62（上游到底）。界面实测 99 条展示、卡片真实数据、官方分类菜单、女频筛选、历史背景筛选和详情真实数据均通过。
- 预约榜无剧集详情匿名校验：漫剧预约前 3 条与真人预约前 3 条均成功打开，series.id 匹配、pisodes=[]，标题/评分/收藏/标签/主演/出品方等真实字段存在，缺失字段隐藏；可播放系列剧详情 127 集与评分/主创/热度/收藏等字段正常，无渲染异常。
- Electron 回归：qa-rank-tabs 10/10、qa-series-pagination 16/16、滚动自动续页、播放返回保留片单/筛选/滚动与内容偏好全流程通过；封面回归发现 28/28、片库 54/54、排行前后各 99/99 全部加载；自动切集、慢线路、重试、控制栏交互回归全部通过。
- 长播音画同步：检查 6 个真实缓存片源，视频 	fdt 与 m3u8 累计时长一致，音频仅有 AAC 帧取整抖动、无累积漂移；1200 秒 H.264 3 倍速真实解码（600 对音视频脉冲，400 秒墙钟）、600 秒 HEVC 3 倍速与 15 集连续自动切集均未发现持续增长偏移。播放器新增真实帧时间/播放时钟守卫：持续偏差先约 +0.03 秒轻量校正，仍持续偏差时重建当前片源并保留进度；qa-av-sync 6/6 通过，包含正常播放不误触、轻量校正不换会话、持续漂移重建并显示「正在恢复音画同步」、恢复后不再反复重建及诊断事件记录。
- 最终安装器 
elease/hongguo-1.5.29-setup.exe 为 **267,905,048 字节**，SHA-256 **75b0eb8768b50a6dec4932a1f14fedc548d79d53c5343236c98ead07357fba0f**；	ools/publish.py verify_installer 通过，运行时归档沿用 1.5.28 清单（172,564,502 字节，SHA-256 1f985684098dd688fd48bfb4438ee970a478a93f9e0381d735268afd306e91c5）。安装包含 
esources/LICENSES/GPL-3.0-only.txt，不含已移除的许可声明文件；本机 signExecutable=false，通过 SHA-256 与内容核验，不声称 Authenticode 已签名。
- 本轮未执行真实短信/MFA、评论/弹幕/进度/收藏写入、正式用户档案覆盖安装，也不把合成/匿名验证当作实体设备验收。

# 1.5.28 当前播放接口、便携 V5 签名与设备身份迁移验收

2026-12-16（Asia/Shanghai），版本目标 `1.5.28`。运行时由 `tools/build-domestic-signer.py` 与 `tools/package-runtime.py` 重新生成，`runtime-manifest.json` 更新为 `1.5.28`，不手填或假定摘要。

## 已确定的测试规模与实现事实

- 已执行测试：`npm run typecheck` 通过，`npm test` 46 个文件 510/510 通过；`python -X utf8 -B tools/run-service-tests.py` 607 项通过（skipped=7）；Python tools 测试 85/85 通过；V5 Java 金向量与 `/sign-v5` loopback 测试通过。
- 播放接口契约：覆盖 raw JSON `POST /novel/player/multi_video_model/v1/`、`POST /novel/player/multi_video_model/player/v1`、`POST /novel/player/video_model/v1/` 与 `video_tab` 单/批量 GET 回退；校验内容类型映射、播放请求头、共享秒/毫秒时间戳、canonical 查询编码和精确视频 ID，错误响应、风控、取消与身份未提交不会降级为空模型。
- V5 签名：服务覆盖 `/sign-v5` 启动、回环地址、每次启动令牌、请求体摘要、时间戳与安全头校验，以及签名失败不自动回退旧播放签名；离线 Java 测试覆盖固定向量、签名器与端点。签名服务不接收账号 Cookie 或 Token。
- 设备身份与迁移窗口：服务测试覆盖 revision 1→2 一次性迁移、提交前保留旧身份与 session、中断/损坏恢复、已登记候选不重复注册，以及搜索和播放只接受已提交身份、详情继续使用 active 身份的门禁；同安装重启与跨版本恢复复用同一记录。
- 既有未发布修复：内容偏好（全部/男频/女频）、内容服务与签名进程异常恢复、同集媒体任务独立临时目录与旧任务收尾、下一集预热及自动切集的有限瞬态重试均有对应服务/前端回归。
## 隔离真实链路与 Electron 回归

- 真实 `DomesticSigner` + `Provider.from_runtime`（当前重建 JAR、每启动 token）隔离验证通过：全新匿名设备单次注册、旧 revision 1 profile 经真实 `CandidateValidator` 提交为 revision 2、账号文件字节不变且 session 保留、重启不再注册；pending 窗口搜索等待且不发送 legacy 请求，提交后自动重试成功。
- 匿名与登录态各 5/5 部历史剧目当前集取流成功（每部 5 轨、5 个可用 URL），下一集链路 10/10 成功；强制主路由返回空体后 V5 回退路径恢复 5 轨，全程旧播放签名调用 0 次。搜索、详情、首页、用户信息、历史、收藏接口矩阵通过。
- `/sign-v5` 与 `/sign` 门禁实测：无/错误 token 401、错误 Host/Origin 403、错误 Content-Type 400、非法域名/路径/device_id/超长 URL 400、非法方法与子路径 404/405；8 个慢 `/sign` 连接存在时 `/sign-v5` 仍可在毫秒级返回。敏感值扫描未发现 Cookie、Token、设备全值或签名原文进入响应失败信息或落盘报告。
- 隔离源码 Electron 代理切换与真实搜索回归通过；`qa-content-gender.mjs` 的 revision 1 fixture 与 `qa-proxy-settings.mjs` 的通用 radio 选择器已同步当前版本并复验。真实用户 profile 仅只读复制，前后摘要不变。

## 许可、打包与边界

- V5 Java 源文件已保留 GPL-3.0-only SPDX 头；PC 安装包 `resources/LICENSES/GPL-3.0-only.txt` 与仓库根文件逐字节一致，`tools/publish.py` 会在发布预检中校验。
- 最终安装器 `release/hongguo-1.5.28-setup.exe` 为 **267,886,219 字节**，SHA-256 **`7071ade38fab3c88ad8951dad2836b38835f0e469f9e97e2516055104e523990`**；运行时归档 **172,564,502 字节**，SHA-256 **`1f985684098dd688fd48bfb4438ee970a478a93f9e0381d735268afd306e91c5`**。`tools/publish.py verify_installer/verify_runtime_archive` 预检通过，3016 项运行时清单校验通过。本机配置 `signExecutable=false`，PC 安装包为未签名，发布验收使用 SHA-256 与内容核对，不写“Authenticode 已签名”。
- 本机实测未执行真实短信/MFA、评论/弹幕/进度/收藏写入、实际媒体字节解密/remux 与正式用户 profile 启动迁移；这些边界不以匿名与只读测试替代。Windows 覆盖安装和正式 Update 链路由发布后安装验收另行记录。

# 1.5.27 PC 网络代理设置验收

2026-12-15（Asia/Shanghai），Windows 10 x64。本轮只修改 PC 客户端；TV 仓库 `git status --short` 为空，未改动 TV。

- `npm run verify`：45 个测试文件、494/494 通过；`python -X utf8 -B tools/run-service-tests.py`：559 项 OK（skipped=7）；工具套件 83/83 通过。
- 服务层网络策略单测：默认/非法/缺失 `HG_PROXY_MODE` 均按直连；`direct` 下 `create_session`、`web_search`、`qr_login`、封面下载、`api_runtime_config` 与设备注册均不读取环境/系统代理；`local=True` 在 `system` 模式仍直连；`system` 模式保留环境代理与 CA bundle；真实 TLS fixture 确认直连不触碰本地代理、系统模式仍按 CONNECT 代理。
- Electron 主进程单测：设置只接受 `direct`/`system`，旧数据默认直连；`session.setProxy` 与 `closeAllConnections` 顺序正确；切换模式时先等待旧 Python 子进程退出，再以新 `HG_PROXY_MODE` 启动，期间并发请求等待新世代；设置保存串行化，切换期间其它设置会排在代理切换之后落盘；服务重启后会补跑被中断的旧数据迁移与账号初始化。
- 首次启动设备初始化的响应性问题：新档案注册约需 7 秒，测试复现了过早进入探索片库会提示分类加载失败；`Provider._read` 现在会在 `IDENTITY_NOT_COMMITTED` 时等待有界初始化结果并重试一次，超时或失败仍返回固定安全错误，不吞掉业务错误。
- 最终打包版真实 Electron + 真实本地服务 QA（`tools/qa-proxy-settings.mjs`，独立 `_work/proxy-settings-qa-final2` 档案，不读取正式用户数据）：14/14 通过。覆盖默认直连、启动阶段先切系统代理再切回直连、真实探索片库（18 部）、运行中切换代理与 Python 服务 PID 重建、代理切换期间并发保存其它设置串行落盘、重启保留直连、真实搜索（9 部）以及页面无运行时异常。
- 最终安装器 `_work/release-1.5.27-final/hongguo-1.5.27-setup.exe` 为 267801793 字节，SHA-256 `e2d64c34470536fdd65686ca04d24d69252eadcb4b7babf54dce6f6fddfc0bb8`。NSIS 内嵌归档 CRC 通过，独立提取后 3121 个文件与 `release/win-unpacked` 逐字节一致；`app.asar` 独立解包后 68 个 renderer 文件、4 个 Electron 主进程文件、30 个服务文件与工作区构建/源码逐字节一致，版本 1.5.27。固定运行时不变：3015 个文件、`release/runtime-win-x64.zip` SHA-256 `6419cb74c34f69e80b9ec97fadb7c768b69901db90cd5bb7b2ee035af1788a29`。
- 证据：`_work/release-1.5.27-final/qa-proxy-result.json`、`settings-network.png`、`content-audit.json`、`verify.log`、`service-tests.log`、`tools-tests.log`。

本轮未修改 Windows 系统代理设置，也未覆盖正式安装的用户档案；`system` 模式的真实环境代理路径由离线 fixture 与受控真实 TLS 测试验证。未在用户本机既有代理订阅进程下实测播放，因该场景依赖用户当前代理配置；直连默认值及切换后的真实内容读取与搜索已通过最终打包版验证。

# 1.5.26 HEIC 封面恢复与滚动自动续页验收

2026-12-15（Asia/Shanghai），Windows 10 x64。使用独立合成数据与已登记的自有匿名 QA 数据，不读取、覆盖或清理正式用户档案。

- `npm run verify`：类型检查通过，44 个测试文件、490/490 单元测试通过。便携 Python 服务套件共 551 项，OK（skipped=6）；工具套件 83/83 通过。
- 滚动续页确定性回归：真实生产 renderer + 受控 IPC 的 `tools/qa-catalog-autoload.mjs` 33/33 通过；从最终安装包独立提取的 `dist/index.html` 复跑仍为 33/33。覆盖推荐、搜索、探索片库与排行榜无手动加载更多按钮、首屏不提前取页、滚动触发、连续滚动只发一个在途请求、顺序与去重、失败停住并可手动重试、重复游标不循环、切换搜索词/榜单重置、加载后窗口放大为短页仍自动补齐，以及播放返回保持列表组件、44 部作品、滚动位置与请求数。
- 生产 App 生命周期回归 `tools/qa-browse-retention.mjs` 30/30 通过：探索、榜单、推荐、搜索、历史、收藏和发现页从详情/播放返回均保留原组件、项目、筛选和滚动位置；四个目录页均从原游标继续加载。接入自动续页时，该回归复现了页面切换后“作品数、游标、加载状态恰好相同”导致监听未重绑定的竞态；改用内容修订号后复验通过。
- 受控分页回归：`qa-catalog-initial` 8/8、`qa-catalog-pagination` 6/6、`qa-search-pagination` 8/8、`qa-series-pagination` 16/16；覆盖短页自动补齐、过期游标自动恢复、错误保留与重试、特殊字符游标编码、跨榜迟到响应隔离及结束状态。
- 真实公网目录回归：`qa-series-rank.mjs` 33/33，推荐榜 50→85 部、新季榜 50→99 部，均由滚动自动续页完成并保持真实名次与封面解码；`qa-categories.mjs` 18/18，爱情题材从 18 部自动续到 36 部，分类筛选、组合、缓存与窄窗口无横向溢出通过。
- 最终安装包提取 EXE 的真实搜索回归 `tools/qa-catalog-autoload-live.mjs` 3/3：首屏 10 部且仅一次首屏请求，滚动到底部后自动发出游标请求（HTTP 200，约 1210ms）并追加至 19 部，无手动按钮、无警告、无渲染异常。该脚本只使用自有匿名 QA 档案。
- 最终安装包提取 EXE 的冷缓存封面回归 `tools/qa-cover-images.mjs` 14/14：147/147 个 `/catalog/cover` 请求均为有界 JPEG，0 失败，最大耗时 7755ms；发现 28/28、片库与自动补齐后 36/36、详情 1/1、排行自动续页后 99/99 全部解码，刷新后排行 50/50 全部解码，无占位图。白名单外自定义协议被拒绝且后端调用数为 0。滚动过程中同时验证片库和排行榜自动续页后新增封面正常加载。
- 最终安装器 `_work/release-1.5.26-final/hongguo-1.5.26-setup.exe` 为 267796688 字节，SHA-256 `03b7ff7601074daf4ff586af406b2ecd3d1b289520b703d835f9e7a47fcd7090`。NSIS 内嵌归档 CRC 通过，独立提取后 3121 个文件与 `release/win-unpacked` 逐字节一致；解包 `app.asar`（70211009 字节，SHA-256 `ef58e970d96d7ed69d1a32471561176dd5a6ca4b7df1b2fa1d90fe894aa5362a`）后，68 个 renderer 文件、4 个 Electron 文件、3 个资源文件、30 个服务文件与工作区构建/源码逐字节一致。版本为 1.5.26，确认包含 HEIC 协议、封面服务、封面缓存预算修复、自动续页及窗口放大补页标记，且打包 renderer 不再包含旧的手动加载按钮文案。
- 固定运行时继续使用 1.5.25 清单：`release/runtime-win-x64.zip` 为 172500120 字节，SHA-256 `6419cb74c34f69e80b9ec97fadb7c768b69901db90cd5bb7b2ee035af1788a29`。ZIP CRC 通过，安装包内 3015 个运行时文件与归档逐文件一致，没有额外日志或缓存文件。`release/latest.yml` 的版本、大小与 SHA-512 与最终安装器一致。

封面转码并发固定为 12、单请求等待预算为 30 秒；若上游极端缓慢导致多波排队，靠后的请求可能先返回 504，后台转换与缓存仍会完成，之后可重试。本轮真实冷缓存最大耗时 8.2 秒，未触发该边界。

完整机器可读证据：`_work/catalog-autoload/result.json`、`_work/release-1.5.26-final/qa-autoload-extracted/result.json`、`_work/release-1.5.26-final/qa-live-search/result.json`、`_work/release-1.5.26-final/qa-cover-cold/result.json`、`_work/browse-retention/result.json`、`_work/category-ui-qa/result.json`、`_work/series-rank-qa/source/result.json` 与 `_work/release-1.5.26-final/content-audit.json`。

本轮没有覆盖正式用户已安装应用，也没有执行真实短信/MFA、登录后云端写入或正式档案升级；直接覆盖安装由发布后的用户端更新流程完成。所有实时读取均来自公开目录接口，匿名 QA 设备与合成夹具分开记录。

# 1.5.25 连续修复与完整安装器验收

2026-12-13（Asia/Shanghai），Windows 10 x64。使用独立且持久的匿名 QA 数据，不读取或重置用户档案；后续运行复用同一已提交设备，注册次数始终为 1。

- `npm run verify`：类型检查通过，41 组 461/461 单元测试通过。便携 Python 3.11.9 执行完整服务套件 529/529、当前工具套件 78/78，均为 0 failure、0 error、0 skip；原先缺依赖的 6 个 TLS 测试已在独立 test-only 官方 PyPI wheel 目录真实执行，不改产品运行时。HTTP/媒体测试限制在 loopback，真实公网验收另列。
- 独立注册编码源码、JAR、便携 JRE/JNI 与原始 native leaf 已验证。一个新匿名 QA 安装完成真实注册、模型验证和提交。相同数据目录以未来直接更新及跳版更新的应用版本参数恢复时，身份保持一致且次数仍为 1；这是状态机与启动参数验收，不冒充尚未构建的未来安装器覆盖升级。
- ProxyPin 运行、Windows 系统代理开启且设置未改时，正常 Provider 的 13 项只读读取通过：首页三类型、分类、探索、排行、完整搜索、建议、详情、季列表、视频模型、评论及匿名会话。未关闭 HTTPS 证书或主机名校验。
- 最终安装器 `_work/release-readiness/pc-final/hongguo-1.5.25-setup.exe` 为 267786850 字节，SHA-256 `0218268c0dc0c9171fc235a232ca72b66cae521ff63270fc0026967d7f2b77bc`。直接提取 NSIS 内部 payload，68 个前端文件、4 个 Electron 文件、29 个服务文件与当前生产源码/构建字节逐个一致；3015 个运行时文件与固定归档逐个一致，包含两个此前缺失的注册组件。
- 启动该安装器内的实际 EXE，在同一匿名设备、空媒体缓存、禁用浏览器缓存的条件下完成 19/19 检查：三页 54 个不重复作品，首集与 UI 下一集均有 1080×1920 的连续呈现帧及媒体时钟推进。退出播放后保持同一列表组件、全部作品、筛选和 450px 滚动位置；分类/探索请求数仍为 4，没有重读首屏。真实 HLS manifest、init 和 115 个分片响应无 HTTP 失败，无 renderer exception。只清理自有 QA 媒体/历史，设备保留。
- 同一最终安装器提取的 renderer 另通过七页面保留回归 30/30、首屏/空搜索/失败缓存回归 7/7，以及顶栏原生拖动/导航/搜索输入命中回归 82/82。受控桥测试不冒充真实公网播放。先前 catalog 超时、未等待首次刷新造成的片单比较失败，以及错误的清理选择器均保留在 `_work/pc-proxypin/ui-playback/` 固定报告中，不能把它们算作产品已连续多轮稳定通过。
- `runtime-win-x64.zip` 为 172500120 字节，SHA-256 `6419cb74c34f69e80b9ec97fadb7c768b69901db90cd5bb7b2ee035af1788a29`。CRC、3015 个逐文件摘要与 `runtime-manifest.json` 一致。来源和兼容性证据不等于专有 native 组件再分发许可已确认。

本轮没有替用户执行真实短信/MFA、登录后云端写入或正式用户档案覆盖安装。上述匿名、合成、本机 payload 和公网只读范围分开记录，不宣称全部账号或硬件场景均已验证。发版工具单独核验精确包/SHA/源码提交、草稿多余安装资产、更新清单和逐字节外部下载；实际公开发布结果以交付报告为准。

# 1.5.18 播放镜像故障恢复与配置自动更新

2026-12-10，Windows 10 x64。本轮目标为复现并修复切集后的播放模型读取故障。

- 修复前以只读方式复现，确认剧集详情仍包含有效视频标识，而播放模型线路返回 HTTP 200 空正文；界面显示播放接口暂不可用。
- 刷新片源后恢复取源，受测镜像完成有界探测，签名模型请求与 PyAV 实际视频解码均通过。媒体及登录操作在工程 `_work` 隔离数据目录执行，使用受保护会话，未写入账号进度/历史，也未覆盖用户缓存。
- 新增离线回归：首个可用模型镜像返回有效 VID 后停止探测；空响应总请求数有上限；账号过期与风控错误保持终止；远端优先级只收受信 HTTPS 清单中的官方 hostname，检查版本回退、响应大小、重定向、六小时缓存和离线回退，永不执行远端代码。
- `python tools/run-service-tests.py`：405 项通过。`npm run verify`：类型检查通过，Vitest 429 项通过。
- 正式安装程序 `release/hongguo-1.5.18-setup.exe`：267736898 字节；SHA-256 `1bbe00dc2f3b778277d1dde0e858ef18704ae2780d60fd1542c2cd8f8a89d9db`。
- 因当前指定的真实剧集接口已成功取源和解码，本轮没有启动 MuMu；没有把模拟器或 TV 设备写成已验收。远端清单通道需随本版本提交公开后才能供已安装客户端读取。

实时证据：`_work/episode152/source-run-rerun2/result.json`。

# 1.0.0 验收记录

2026-11-06，Windows 10 x64。

类型检查与构建通过。33 项主进程/迁移/偏好单测通过；40 项独立服务与媒体测试通过。测试覆盖并发保存、账号隔离、进度时间冲突、服务超时后恢复、DPAPI、MFA 模拟流程、只读 SQLite 与 LevelDB 迁移、共享媒体任务、取消编码、缓存保护，以及 API/媒体令牌隔离。

实际 Electron 验收通过：真实真人片单 30 部、剧集详情、1080×1920 视频解码并实际推进播放、20 条真实评论、连续切集、3 倍再切 2 倍、操作后焦点 BODY 与控制栏收起、关闭到托盘暂停、本机观看记录，以及 960px 窗口布局。运行时无 pageerror。亮色和暗色主题均截图检视。

旧 SQLite 已完成只读历史迁移；画质、倍速和连播设置得到保留。迁移保留源文件，不把既有历史加入进度上报队列。真实短信发送/MFA 尚未执行，仅完成对应模拟流程；不将未验证的账号写操作计为通过。

2026-11-07，正式发布 1.0.0 后核对：安装程序退出码 0，实际安装位置 `%LOCALAPPDATA%\Programs\hongguo-desktop`，Windows 产品版本与界面版本均为 1.0.0。实际迁移恢复 完整历史、有效登录态、1080p、3 倍速与自动连播，待上传队列为 0；桌面旧入口已经指向新客户端，并保留一个固定快捷方式备份。

新仓库 v1.0.0 与旧仓库 v1.9.10 迁移桥的安装包摘要一致：`c1add280d0896721c4917c307ac3f304576be044941ef63ca3236da574966c58`，大小 244717102 字节。使用原旧客户端的真实更新解析模块成功识别 1.9.9 → 1.9.10，实际新客户端为 1.0.0。两份更新清单均保留电视端版本 1.0.9。GitHub Windows CI 已通过。

公开运行时 ZIP 已通过加速下载并验证完整 SHA-256，安全解压后全部文件校验通过，可从公开源码独立准备构建运行时。
# 1.1.0 验收记录

2026-11-07，Windows 10 x64。

- 全屏区域实际为 2560×1440，F、双击、Esc、评论、切集和画质切换验收通过。
- 首页真实 Electron 无缓存首启约 5.8 秒；缓存后重开应用片单 567ms、主图 591ms 出现，返回片单 132–270ms。首次无缓存仍需一次真实联网请求。
- 双缓冲真实视频连续采样 182 帧，没有无效帧或黑帧，切换间隔约 12.4ms；单音轨、快速切集、暂停换画质、自然结束自动连播均通过。
- 完整时长修复后再次采样 217 帧，仍为 0 无效帧、0 黑帧，换集、换画质、自然结束与全屏通过。首次缓存的原 UI 分母从 2.08 秒增加到 50.08 秒；修复后首片仅 2.08 秒时整集时长始终为 179.420998 秒。未来定位 143.536→143.596 秒、换画质位置 146.511→146.546 秒、暂停 13.520445 秒立即保存完全一致，缓存重播总时长保持不变。
- 完整历史 SQLite 1500 条保存与分页测试通过；真实云端连续读取 3 页，1373 部有效独立作品，重复项按 ID 与真实时间合并，不再裁到 100 条。
- PC 观看进度上报携带对应剧集的实际视频 ID、毫秒级位置和时间戳；接口读取确认写入结果正确。该轮未以手机界面作为验证依据。
- 官方客户端只读核对确认观看历史与续播进度是独立数据源；仅更新历史会留下旧续播进度，补充 `read_progress/upload` 后，两套返回按对应视频标识、位置和时间戳保持一致。
- 手机界面验收使用重新安装的官方客户端，而非修改版。PC 保持所选播放位置后，云端进度与手机历史卡片及续播位置一致；只读手机 Room 的 `t_video_serial_progress` 核对视频标识、index 和位置。未手动选手机剧集、未改数据库、未使用 hook 伪造结果。真实短信/MFA 未测试。
- 后续真实剧场测试 11 项通过：正常1418×798 → 剧场2552×1284，播放连续推进；按钮反馈、T 切换、退出恢复原尺寸与滚动位置、剧场中真全屏及 Esc 行为正确。
- 覆盖安装首次失败的实际锁文件为旧 Java 的 jar、模块与两份 native 库。最终安装器在 4 个 Electron、1 个 Python 和 1 个 Java 正在运行时覆盖安装，退出码 0，旧 PID 全退出；账号状态、1379 条完整历史、收藏、画质/倍速/连播设置均保留，近期窗口 50 条。真实待上报进度继续保留和重试；安装预检查回归验证不影响外部同名 Java、相似前缀目录和外部锁持有者。
- 分类真实 Electron 验收 18 项通过：上游 26 个题材、80 个设定、24 个背景；动作、爱情、年代、传奇各返回 18 部作品，字段匹配率 18/18；爱情分页 18→36，切换重置分页，设定/背景组合、类型隔离、返回筛选与缓存均通过。深浅主题及 960px 窗口截图检视通过。
- 最终类型检查、74 项 TypeScript 测试、92 项 Python 服务测试、11 项草稿发布测试通过；真实视频与安装验收另见上述记录。

旧客户端卸载程序执行成功，旧 EXE、运行环境、卸载项及启动入口已移除。工具安全策略拦下了残留 106 字节描述文件和两个快捷方式备份的删除，因此这些小文件保留，不能称旧目录已完全删除。

# 1.2.0 验收记录

2026-11-07，Windows 10 x64。

- 90 项 TypeScript 测试、101 项 Python 服务测试、11 项草稿发布测试与类型检查通过。
- 官方 30 秒弹幕协议只读查询已验证，响应包含实际时间段数据，按真实媒体时间显示，不使用评论发布时间。
- 正式安装版真实弹幕回归 13 项通过：首段加载、手机表情图片、暂停停绘、恢复、D 开关、设置、老板键、窗口与全屏往返、拖动、倍速、正确剧集 vid 及无渲染异常。
- 手机表情资源来自实际 Gecko 配置版本 7，共 60 张 PNG、353583 字节；“送花”“鼓掌”“爽”“爱慕”使用真实图片绘制，没有将标记作为文字绘制。资源已随包提供，第一次播放无需再等网络下载表情。未知标记保留原文。
- 切集回归 8 项通过，连续采样 126 帧，0 无效帧、0 黑帧；单音轨、快速连续切集、退出全屏、暂停换画质、自然结束自动连播与无渲染异常均通过。
- 运行中覆盖安装返回 0，旧 4 个 Electron、1 个 Python 和 1 个 Java 全退出。登录身份、1382 条完整历史、收藏、画质/倍速/连播设置均保留；近期窗口为 50 条，待上传队列为 0。首轮安装被正在运行的 其他应用 进程锁住主程序，标准 Restart Manager 只读定位后等待用户正常退出游戏，再完成覆盖安装。
- 最终安装包 SHA-256：`5d7266c680ee35fde3682a1c2e42d8f5f68e7c58071026395260e24fdd5ba132`。

本轮没有逐条验收手机 UI 与 PC 的每条弹幕位置一致性，也没有测试真实短信/MFA。手机协议、真实上游弹幕和 PC 实际画面分别验证，不能将协议读取通过写成所有手机 UI 场景通过。

# 1.2.1 验收记录

2026-11-07，Windows 10 x64。用户报告播放器收藏无反馈、弹幕成批出现及提示不自动消失。

- 93 项 TypeScript 测试、106 项 Python 服务测试、11 项发布测试及类型检查通过。锁文件仅更新应用版本，第三方依赖的版本、摘要和下载位置与 1.2.0 一致。
- 收藏按目标状态提交，主进程合并同账号同作品在途请求。服务端状态已经是目标时直接确认，失败后不重复写而是只读核对延迟结果；真实读取验证与目标状态一致。成功前的迟到同步不能覆盖刚完成的操作。
- 最终安装版真实反馈与连续弹幕 8 项验收通过：处理中防连点、失败原状态可重试、提示位于视频内、失败 6 秒收起、成功持久保存、全屏反馈、成功 3 秒收起及真实跨段连续显示。
- 使用真实媒体与弹幕接口验证固定时间段、倍速和跨段边界。回归未出现成片空白，真实弹幕按时入场并按密度排队，不复制内容或以评论填充。
- 13 项原手机表情、暂停像素冻结、显示设置、全屏、拖动和对应集 vid 验收在本轮源码通过。新增时间点密集队列与预取距离测试，未修改双解码槽的切集实现。
- 覆盖安装最终包返回 0，旧 Electron/Python/Java 退出。1383 条完整历史、收藏、登录身份与用户当时的 画质/倍速/连播设置保留；待上传队列为 0。
- 安装包 245230567 字节，SHA-256 `7174e640d9cc8f1c466b8551f008c69c2e73db1601eedeeeec6dcc602e7c81e1`。

收藏失败/延迟成功/防连点使用隔离实例和受控 IPC 失败验证，真实查询只用于确认用户请求的作品状态；没有为了验收反复取消再添加用户收藏。

# 1.2.2 性能、导航与稀疏弹幕验收

2026-11-07。用户提出 8GB/八代 i5 性能、播放中点头像失去返回入口、稀疏弹幕仍形成中间空带。测试机为 i5-14600KF/RTX 5060/32GB，所有真实媒体场景使用独立未登录档案。

- 97 项 TypeScript 测试、109 项 Python 测试、11 项发布合同测试通过，类型检查、构建和 NSIS 打包通过。新回归先捕获了自动解码线程未受限、原视频不能走封装路径、后台第二个转换进程争抢，以及稀疏模式数量填满后产生约 1.43 秒的中部空白。
- 同一 53.03 秒 1080p HEVC Main 原视频：原转换 10.256 秒/FFmpeg 峰值 467.8MB；两端限线程 10.059 秒/315.6MB；原视频封装 0.111 秒/17.9MB。限制四个逻辑处理器后生产封装 0.127 秒/17.8MB。数值只描述转换子进程；没有把它当作整个 Electron 客户端内存，也没有把限核当八代 i5 实机。
- 真解码验证覆盖 HEVC 原视频封装和强制硬解不可用的 H.264 兼容路径；活动缓冲有界。隐藏播放器后 1.5 秒内播放位置、弹幕重绘次数和测宽次数保持不变。FFmpeg 同时最多一个进程，输入/编码均限线程；后台下一集首帧准备后停止继续加载。
- 源码 10 项导航验收通过：账号、设置、历史、收藏和发现往返保留同一视频，播放位置和倍速不丢，手动暂停仍保持，账号输入不触发隐藏播放器快捷键；明确结束才释放。
- 8 项实际切集/全屏回归通过，无清空媒体或黑帧；8 项整集时长与拖动回归通过，包括 3 倍速拖至 143.536798 秒、换画质位置保持、暂停保存 15.02252 秒与实际位置完全一致。媒体比较和片单定位使用真实作品 ID，避免同名作品让验收读到另一条记录。
- 真实弹幕稀疏模式回归覆盖固定时间段与暂停状态，入场算法消除了原来的内部成片空白；正式安装版检查通过。后台隐藏时无连续空白，暂停时不推进媒体时间；来源为真实手机弹幕，不拼接或生成内容。
- 正式安装版另通过 13 项真实弹幕回归：正确作品/视频 ID、首段加载、手机表情、暂停停绘、恢复、开关、密度/字号、窗口与全屏往返、拖动、倍速、切集后的对应弹幕及无渲染异常。
- 用户要求静默更新后，验证窗口保持隐藏并采用离屏绘制，避免隐藏窗口节流将正常弹幕错误测成冻结。先只读确认游戏占用安装外壳，并验证相同运行时能够启动新代码；之后文件锁自行释放，最终执行完整 `/S` 覆盖安装，返回 0，没有采用仅资源替换。
- 正式安装前后 完整历史按完整内容一致，收藏、全部设置与 账号/设备配置文件保留；已安装 app.asar 和两份播放服务文件 SHA-256 与最终包相同。Windows 已注册版本 1.2.2，新客户端在托盘启动，无启动窗口。正式安装版 18 项导航、密度与实际硬解/暂停停绘检查通过。
- 安装包 245234808 字节，SHA-256 `cb05306253eac1c870f17f56d194299dba554a5a4cced81cc63c3d12cbcb9460`。旧兼容桥增为 1.9.14，实际客户端仍为 1.2.2，运行时继续固定原版本。

详情和复现命令见 `performance.md`。本轮没有八代 i5 实机或所有显卡驱动的测试；没有替用户执行新短信登录、MFA 或真实收藏反复写操作。

# 旧版更新路由与停止维护验收

2026-11-07。旧混合仓库保留最终 `v1.9.15` 兼容桥并恢复归档，后续 PC 与 TV 分别在 `dddmiku/hongguo-desktop`、`dddmiku/hongguo-tv` 维护。PC 实际安装包仍为 1.2.2，TV 为 1.1.3/code 14；本轮仅修改迁移入口和发布工具，不递增应用版本。

- 旧清单的 Windows URL 直接指向新 PC 仓库 1.2.2；TV URL、版本、大小与摘要直接取自新 TV 仓库 1.1.3。更早 PC 下载器会忽略 URL 并按版本拼旧仓库文件名，因此额外保留 `hongguo-1.9.15-setup.exe`，与新 PC 安装包采用相同字节和 SHA-256。已公开的 1.9.14 安装包保持原内容。
- 用真实旧更新器代码分别传入本机版本 1.1.0、1.4.0、1.9.9、1.9.14，静态清单路径均能识别兼容桥并返回新 PC 下载地址和摘要。这是同一旧更新器代码对不同本机版本值的验证，不是安装了四个旧二进制客户端。
- 四个原有加速入口和 GitHub 原始 `releases/latest/download/latest.json` 均返回 1.9.15、新 PC 地址和相同摘要。旧仓库 README 与 `MAINTENANCE_END.md` 已同步停止维护说明、更新方式和两个新仓库地址，保留折叠的历史项目说明。
- 本机 21 项发布与迁移合同测试通过，包括真实旧检测/下载核心、API 回退字段解析、传输读取重试、写入不盲目重放、草稿摘要复用、公开资产不可覆盖和中断后重新归档。新 PC 的 CI 运行全部工具测试；CI 没有外部旧工程时会明确跳过三项旧源码测试，本机未跳过。TV 四项独立发布合同测试通过。
- 真实旧下载器按原有源顺序从 `gh-proxy-v4` 完整取得 245234808 字节兼容安装包，SHA-256 为 `cb05306253eac1c870f17f56d194299dba554a5a4cced81cc63c3d12cbcb9460`，与新 PC 1.2.2 和本机正式包一致。新 TV 地址完整下载 2573411 字节，摘要 `3bdf3a74409c6666dce57c8732e4eb2d55582171832e63855f2ad91a80339f94` 与正式签名构建相同。两份文件只下载校验，没有执行安装。
- 当前代理出口访问匿名 GitHub API 返回 `查询被限流（HTTP 403），稍后再试`。本轮未将匿名 API 兜底联网验证记为通过；默认静态清单链路已通过，API 回退解析由真实旧代码的隔离合同测试覆盖。
- Git 推送通过子进程环境中的 GitHub 认证头直接使用已有 Token，清空交互凭据辅助器并关闭认证跟踪输出。Token 不进入命令参数、工程文件或报告；无需读取桌面密码或 2FA 文件。
- TV 包名、版本码和原证书沿用 1.1.3 的签名构建证据；本轮没有在线 Android 设备，不声称完成 TV 1.1.3 的设备覆盖安装验证。PC 安装内容、账号、历史和偏好未在本轮路由验收中改动。

复验命令：`python -u -B tools/verify-release.py --download`。检测与下载在项目 `_work/retirement` 下隔离运行，命令不会启动安装包或操作用户账户。

# 1.2.3 历史自动刷新与弹幕时间修复

2026-11-08，Windows 10 x64。用户反馈首页“接着看”必须进入历史页手动同步才会刷新，弹幕按固定斜梯排列。

- `node tools/qa-history-autosync.mjs --baseline` 使用固定提交 `f0a13a7` 的旧主进程与隔离云历史重现了返回客户端后不自动刷新。新主进程、真实 preload、React 界面与 SQLite 联动的十项验收通过：首次自动落库、停留首页与返回首页更新、历史页更新、展开分页与搜索保留、快速切换请求合并、片库抽屉更新、浏览器网络恢复事件及同步中切换账号隔离。
- 新同步协调器统一管理启动、页面与窗口恢复、联网和手动刷新。前台每两分钟检查，自动触发之间保留一分钟冷却，在途请求合并；失败三十秒后重试，隐藏、最小化、断网和退出时停止自动轮询。完整历史首次逐页补齐，周期刷新只更新最近记录，不反复重置旧记录的补齐过程。慢分页请求不会因反复聚焦而并行读取同一页。
- 弹幕复现中，30 条连续评论的 29 次轨道转换全部按顺序递进；同时间的四条评论只入场一条，其余被全局节奏队列延后。新引擎直接处理原媒体时间到达的评论，同时间可以多轨同时出现，按评论 ID 分散选择安全轨道；密度预算在当时筛选而不排队。过期网络数据不补到新剧情，轻微传输延迟沿原时间的位置显示。
- 106 项 TypeScript、109 项 Python 服务与 21 项发布合同测试通过；类型检查、构建与 NSIS 打包通过。全局 Python 缺少 PyAV 的初轮性能测试失败，补齐项目 `_work/test-dependencies` 中的隔离解码依赖后，109 项全量测试通过；未更改发布运行时的依赖内容。
- 真实媒体弹幕回归覆盖倍速、稀疏密度和固定时间段，未出现内部成片空白。十三项真实视频检查在源码及正式安装版均通过，包括首段、暂停停绘、恢复、开关、表情图片、设置、全屏、窗口往返、拖动和换集。
- 真实账号在新建的隔离档案中无需手动同步即读到 491 条云历史，首页显示自动拉取的真实集数；源码及正式安装版各五项云端读取与界面验收通过，待上传播放记录为零。该验证仅复制本机加密会话并读取历史，未发送短信、执行新登录或写手机观看进度；没有将它写成手机 UI 的设备验收。
- 1.2.3 正式安装包 245240147 字节，SHA-256 `96fdb65f3a399c6e8f3bc488a366fe133950e29f7288fddd57779646fd852188`。完整 `/S` 覆盖安装返回 0，已安装 app.asar 与审阅构建一致，Windows 注册版本为 1.2.3。安装前后 完整历史的完整内容、收藏、设置、账号/设备配置文件、移除记录与待上传队列均一致。正式客户端在托盘恢复。

复验：`npm test`、`node tools/qa-history-autosync.mjs`、`node tools/qa-history-cloud-autosync.mjs --installed`、`node tools/qa-danmaku.mjs --installed`。所有播放与云读取验收使用隔离档案，临时产物留在项目 `_work/`。旧 1.9.15 迁移入口继续归档，常规 1.2.3 仅发布 PC 新仓库。

# 1.2.4 首次播放与片尾自动连播

2026-11-08，Windows 10 x64。本轮排查首次进入播放器等待较久，以及片尾暂停不自动续播的故障。

- 隔离播放回归确认，部分媒体已经封口且停止推进，却未触发 `ended`；时间轴与实际可解码媒体片尾不同，使旧完成判定漏掉停顿。首次起播也存在可观察的等待。
- 完整 VOD 的最终片段追加完成后才标记流已封闭并通知 MSE。只有活动播放、完整尾部、当前位置接近缓冲末尾且至少 800ms 不再前进时启用兜底；暂停、拖动、页面隐藏、切集准备和错误状态均停止检查。正常结束和兜底对同一播放会话只能提交一次下一集。
- 详情停留 250ms 后只提前准备最近观看的一集；播放器复用该在途任务，关闭详情、换剧、切换账号或闲置 30 秒会释放未认领任务。首次加载播放器及首帧解码期间显示真实海报与状态，已有视频切集时继续保留原画面。
- 片源优先保持完整单连接下载，仅收到至少 1MB 后仍预计剩余超过 1.2 秒、文件至少 4MB 且支持 byte range 才拆分剩余部分。所有片源共享两个网络槽，验证 Content-Range、文件长度与源校验字段；Range 被忽略时重走完整下载。加密片源仍在完整下载后解密，没有将该方案记为边下载边解密的流式首播。
- 当前源码的隔离回归通过片尾停顿兜底、暂停和关闭连播等场景：手动暂停与关闭连播不会误接，重新启用可恢复续播，并且不跳过紧邻下一集。十一项检查全部通过。首次起播耗时仍依赖签名/网络与系统负载，不能把单次结果当作跨环境固定时延。
- 115 项 TypeScript、116 项 Python 服务与 21 项发布合同测试通过，类型检查与 NSIS 构建通过。八项真实切集回归通过，最后一次静音复验的 55 帧画面采样中没有无效帧或黑帧，切换帧间距约 17.9ms；快速连续选集保持全屏，暂停切换画质保持暂停。十项历史自动同步回归通过，分页、搜索、账号隔离和联网恢复保持正常。
- 八项播放进度回归通过：冷缓存首个样本即显示约 179.421 秒的完整时长，41 个采样中保持一致；定位到尚未生产的后段、切换画质、暂停立即保存位置、换集和缓存重播均通过，时间与进度没有非用户操作造成的倒退或跳跃。
- 1.2.4 正式安装包 245245207 字节，SHA-256 `410164a3ac52006e49b034a011f5ff1b6fbedebb65f4bb16ec985409d5c443b6`。完整 `/S` 覆盖安装返回 0，Windows 注册版本为 1.2.4，app.asar、provider、source_download 及播放服务与审阅构建一致。安装前后 1398 条完整历史、收藏、设置、账号/设备配置文件、隐藏记录和待上传队列均一致，正式客户端已在托盘恢复。
- 安装版独立冷缓存首画面 4459ms，仍在约 200ms 显示海报；缓存重播首画面 1027ms，完整十一项首播与连播回归通过。首轮安装版 QA 已通过冷缓存首画面及四次自动切集，但脚本随后将尚在增长的 HLS extent 当作完整片尾，导致关闭连播后应暂停的断言失败；修正 QA 为先等待完整媒体时间轴后重跑通过。冷缓存与缓存重播测量分别留存，没有把缓存结果写成冷启动速度。
- 安装版十项播放器导航与十三项真实弹幕回归通过：账号、设置、历史和收藏往返保留同一视频，真实时间点、手机表情图片、暂停、拖动、倍速及切集正常。用户要求测试静音后，所有 Electron 验收入口统一使用启动参数与窗口音频双层静音；启动时检查静音已生效，新建窗口继续静音，测试设置恢复音量也不会出声。真实弹幕回归已用该入口复验，不改变正式客户端的音量偏好。

复验：`node tools/qa-playback-startup.mjs --cold`、`node tools/qa-seamless.mjs`、`node tools/qa-playback-progress.mjs`。测试使用独立档案和隐藏窗口，产物固定写入项目 `_work/`，不修改用户的观看记录或账号。历史自动同步的复验使用隔离主进程与受控云数据，不将它记为真实手机 UI 验收。


# 1.3.0 跨季、扫码登录、精选发现与兼容播放

2026-11-09–10，Windows 10 x64。新增跨季播放、全部季概览、手机 App 扫码登录与独立发现页，并修复完整标题搜索和跨季兼容播放。

- 全部季优先验证官方 `related_album_id` 与 `season_index`，歧义不会自动选季；缺少官方关联时严格核对标题、类型与演员。概览与下一季解析共享有界缓存，网络失败不缓存。真实多季接口的关系、总集数及唯一集号均由官方剧集列表核对。
- 完整标题查询曾遗漏相关季，而主标题查询可召回。搜索保留原始精确查询，最多补一次主标题检索，按 SID 去重和季号排序；真实全称搜索与详情概览均验证了相关季及官方集数。每次查询不遍历所有可能的标点变体。
- 剩最后三集开始识别并提前准备下一季源，最后一集用已有第二解码槽预热首集。原季播放结束后切到新季，保留 DOM 解码槽、全屏、倍速、画质、静音和弹幕；新旧季各自使用正确 SID 保存历史及读取评论、弹幕和收藏。二十项实际 HLS 样片与受控桥接回归通过，覆盖慢关联期间暂停、关连播、隐藏、换号与拖动，失败重试和歧义停止；这组不记为官方在线播放测试。
- 官方在线播放八项验收通过：兼容播放实际画面解码、季末预热下一季首集、自动衔接并保持全屏与倍速、新旧 SID 的历史归属正确、导航往返仍显示新季。
- 兼容播放样本的失败码为 `MEDIA_CODEC_UNSUPPORTED`，五档源均为 ByteVC2。修复使用官方模型自带的 HEVC 回退与标准播放地址解码，未直接把 ByteVC2 加入解码白名单。真实源的 PyAV 首帧解码通过；10 项兼容源回归覆盖不可接受回退、解码封包、失败重试与取消。
- PC 扫码生成、轮询、取消与账号交接已接入。二维码实际 confirmed 流程及随后账号、历史和收藏三读通过；未发送短信或写入手机进度。候选认证 Cookie 仅在内存，身份复核和三读通过后才保存 DPAPI。二维码过期、切方式和离页释放，短暂网络失败可继续轮询。
- 发现改为精选主视觉、正在热播、新上架、真实标签主题片单及接着看。完整筛选仅探索片库。十五项实际界面验收通过，包括真实来源与全局去重、海报像素加载、收藏真实落库、三种作品类型、窄窗左右滚动、模拟断网切页保留片单与滚动、入口跳转。首次主视觉不等待新增榜单请求完成。
- 图标采用用户提供的渐彩图，透明去除外围黑背景，保留原设计和圆角；PNG 与 ICO 多尺寸同时用于顶部、窗口、托盘和安装包。所有自动播放验收入口强制静音，实扫码窗口采用可见绘制。
- 148 项 TypeScript、215 项 Python 服务及 21 项发布合同测试通过。首轮全量服务测试遇到既有媒体目录提升的偶发 Windows PermissionError，独立 14 项媒体测试与完整 215 项重跑均通过，没有将失败那轮记为通过。

复验：`npm test`、`python -m unittest discover -s service/tests`、`node tools/qa-season-playback.mjs`、`node tools/qa-season-live.mjs`、`node tools/qa-discovery.mjs`。所有临时数据位于项目 `_work/`，媒体测试静音。TV 使用独立仓库与 1.2.0 版本线，设备扫码证据在 TV 工程，旧仓库兼容桥保持原公开资产。

- 1.3.0 正式安装包 247077063 字节，SHA-256 `3f2354ca212e8586faec0eb6036cbb49a67338e033faf3fed64dbe2539172881`。完整 `/S` 覆盖安装返回 0，Windows 注册版本 1.3.0，安装内容与构建逐项一致。完整历史、收藏、账号/设备配置文件、设置、移除记录和待上传队列内容一致，正式客户端已托盘恢复。
- 正式安装版八项官方播放跨季回归通过；十项安装功能回归通过，包括新版图标、独立发现入口、全称搜索与八季真实集数、详情八季概览、官方扫码生成与取消、验证码选项及无界面异常。媒体和功能测试使用隔离档案与静音后台窗口。


# 1.3.1 播放页全部季概览

2026-11-10，Windows 10 x64。播放页选集后、简介前补齐全部季，复用现有官方季概览。卡片显示封面、标题和总集数，当前季高亮；点击其他季从首集直接播放，使用原两个解码槽，不重建全屏容器。

- 33 项真实 HLS 样片与受控接口回归通过，包括卡片位置、标题和总集数、当前季高亮、正向及反向首集播放、双视频 DOM 与最多两个解码槽、倍速/画质/音量/静音、各季 SID 历史归属，以及快速改选、点击当前季取消、手动选集、暂停、隐藏、离页和换号使旧结果失效。概览失败仅影响卡片，不中断视频。
- 首轮补查重现了媒体准备中改点当前季后原视频停留暂停。现保留切换前的播放意图：原来播放则恢复，原来暂停则保持；准备中暂停按钮的文案和行为一致。对应回归从红灯转为通过。
- 八项官方在线播放回归通过：播放页季概览展示官方集数，点击其他季首集直接播放并支持反向切回，实际解码、偏好及原双视频节点保持，各季历史按 SID 保存。截图已目视核对，季卡在选集下方且简介在季卡之后。
- 既有二十项自动跨季回归通过。原账号变更测试立即释放旧查询而未等待 React 账号提交，新增概览请求后暴露该 QA 时序缺陷；fixture 改为等待账号已提交后释放，仍断言旧查询不请求下一季详情，原谓词未放宽。没有把该失败轮写为通过。
- 类型检查、148 项 TypeScript 测试和安装包构建通过；未改服务、账号协议或 TV 版本。所有播放验收使用独立档案、隐藏窗口和强制静音。

复验：`node tools/qa-player-seasons.mjs`、`node tools/qa-player-seasons-live.mjs`、`node tools/qa-season-playback.mjs`。QA 夹具内的三季和色块仅用于竞态及像素检查，官方两季播放证据另行保存。

1.3.1 完整 `/S` 覆盖安装返回 0，Windows 注册版本为 1.3.1，安装 app.asar 与服务模块逐项匹配构建。安装前后 完整历史、收藏、账号/设备配置文件、设置、移除记录和待上传队列内容一致，正式客户端已在托盘恢复。安装包 247078830 字节，SHA-256 `d76468bf595cda207e7f7b6495dfa202a8f98e3f709900655bc58206fbe34f9d`。

正式安装版八项官方播放页季卡回归通过，当前季高亮、正反向首集播放、实际解码视频、原双视频节点和历史归属与源码验收一致，测试窗口全程隐藏静音。

# 1.3.2 季概览、搜索与窗口恢复修复

2026-11-11，Windows 10 x64。本轮排查播放页全部季无法加载、完整标题搜索内部调用报错，以及多季作品只显示部分季的故障；通过回归定位并核对实际接口与客户端界面，完成正式覆盖安装。

- 上游详情有时省略 `is_multi_season`，但仍返回有效官方关联 ID 和季号；批量详情还可能省略关联信息或集列表。解析保留字段是否存在，显式关闭不认可为官方关系；候选批量读取身份后，仅为匹配季、严格同标题家族的缺身份候选或已知同关联的缺季号候选补单剧详情。补读后重新核对关联、季号和内容类型，缺数据的失败不缓存。
- 集数取真实 `total_episode` 或 `video_list` / `video_list_unique` 中唯一的正集号，不取搜索卡片估计值。只存在一个可播首集时不能把这个首集当成全季总数；缺少总数会继续取完整剧集详情。
- `python -B -m unittest discover -s service/tests -p test_seasons.py` 的 64 项最终测试通过。修复前故障用例复现了缺开关漏季、批量缺身份漏季、批量缺集数、未读唯一集列表及多季发现上限；回归还覆盖部分结果、补读重试、相邻季缺失保护、不同关联和显式关闭不误合并，以及原缓存和并发合同。
- 真实接口回归验证了从不同季读取完整概览，各季总集数与当前季标识均由官方详情核对。PC 接口验证不能替代正式安装版的播放页与窗口恢复验收。
- 搜索将已读取页面与尚未完成页面分开处理：后页失败保留已取得的作品，并给出部分结果未补齐的提示；不把不完整页存为成功缓存。完整查询失败时最多补一次可识别的主标题，仍按作品标题家族筛选与去重，补查没有对应作品时保留失败。
- 界面清理已知 Electron 调用包装，只显示可读错误文案。季概览返回不同作品标识时转为可重试失败，避免停在加载状态。
- 154 项 TypeScript 测试、250 项 Python 服务测试和 21 项发布合同全部通过；最终类型检查、前端与 Electron 构建、NSIS 安装包重建通过。
- `node tools/qa-player-visibility.mjs` 的十二项静音回归通过。测试使用实际 Player、HLS 样片解码与原生窗口 minimize/restore 事件，验证最小化暂停保存、恢复同一解码器和位置、手动暂停保持、重复恢复、其他页面不播放隐藏视频，以及首次准备和切画质准备被取消后可继续播放。样片与媒体响应是隔离本地夹具，不将其写成真实上游网络播放验收。
- `node tools/qa-player-seasons.mjs` 的三十三项受控跨季回归通过，保留原两个视频节点、偏好与各季历史归属，快速切季、取消、暂停、隐藏和换号的旧请求保护保持正常。这组证据用于实际播放器的受控竞态与画面检查，与官方在线片源分别计数。
- `node tools/qa-search-seasons-live.mjs` 的七项真实接口与界面验收通过：全称取得八季，第七季当前高亮，第八季显示 213 集，错误提示不含内部调用前缀，测试窗口隐藏且媒体静音。该组核对真实搜索和概览，没有把它称为实际视频解码验收。
- 多季发现最多读取十二页、128 个候选；本例实际读取八页。问号后接副标题的作品使用问号前主句发现，必要时去掉末尾“的”；该改写只影响发现查询，作品标题、季号和官方关联核验不变。推荐结果继续返回 `has_more` 或达到读取边界时标记 `complete=false`，使用短缓存并保留刷新，避免把发现的数量称为已经完整补齐。
- 大型多季候选中单季详情暂时读取失败时保留其余已验证季并标记未补齐，自动续播仍要求紧邻下一季已验证，不跨过缺季。小型两季查询的补读失败仍按原可重试错误处理，不缓存失败结果。
- 实际 PC 接口对超出旧发现上限的多季系列执行有界分页与局部补读，逐一核对官方季号和真实集数。从中间季再次查询可复用经过验证的快照，无新增 API 调用。由于推荐尾页仍可能包含其他候选，结果保留未完整提示，不声称有界发现已穷尽所有可能的季。
- `node tools/qa-many-seasons-live.mjs` 七项真实接口和界面检查通过：列表顺序、当前季高亮、真实集数、未完整提示及刷新入口均已验证，并目视检查截图。测试使用真实多季接口，不合并剧集，也不冒充单集视频加载验收。
- 最终 1.3.2 完整 `/S` 覆盖安装退出码为 0，Windows 注册版本为 1.3.2，安装内容与最终构建逐项字节一致。安装前后 1425 条完整历史、收藏、账号/设备配置文件、设置、移除记录和待上传队列内容一致。
- 最终安装程序 247082085 字节，SHA-256 `82d73c4da03dcd05148011dc8e4346f00e79016b661d1349c54b6da0974190c8`。

- 最终正式安装版 `qa-many-seasons-live.mjs --installed` 七项全部通过；`qa-search-seasons-live.mjs --installed --playback` 十一项通过，包括实际解码、原生最小化与恢复保留同一视频及位置、手动暂停在恢复后仍保持、再次播放可以推进。测试使用独立未登录档案，窗口移到屏幕外并强制静音，未回写正式账号观看位置。

公开发行包的下载摘要、版本清单、源码标签和独立 PC 更新来源可运行 `python -u -B tools/verify-current-release.py --installer $installer --sha256 $sha256 --source-commit $commit` 核对；三个参数必须取自同一份构建验收记录。该命令只下载与验证，不执行安装。旧混合仓库的迁移桥继续保持原公开资产。

# 1.4.0 手机播放、实时搜索与安装验收

2026-11-12 完成构建和覆盖安装。本节替代此前 1.4.0 等待重新登录的中间状态记录。

- 国内 SDK feature-hash 生成六类安全头，签署实际 gzip 请求体。PC 本机登录态逐请求读取，本机设备标识正确带入；正式运行不连接模拟器。
- 播放取源与画质映射缺陷已用真实媒体重现并修复，受测画质取得有效片源且 FFmpeg 解码通过。安装前后实播验证了画质标签与实际分辨率一致、位置推进正常，以及无错误缓存。
- 完整通过 311 项服务测试、169 项前端及主进程测试、21 项发布工具测试，类型检查与构建通过。服务完整回归使用随包 Python，并将 httpx2 测试依赖放在工作区；未将测试依赖打入安装包。
- 真实搜索建议、失焦收起、完整剧名分页、六季关联和官方集数 77/85/118/200/188/154 均已核对。
- 本机 HLS 八项检查通过：过期预热及活动会话重建、旧会话单次释放、关闭后无迟到播放、实际 503 回复下同集同进度接续、手动暂停意图保留。恢复测试先真实定位到两秒之后，再检查重建请求起播位置和显示位置；长网络等待不会被换算成未观看内容。
- 最终 hongguo-1.4.0-setup.exe 覆盖安装退出码 0；安装文件与构建产物哈希一致，Windows 注册版本为 1.4.0。完整历史、收藏、完整设置、账号配置文件、待同步与隐藏历史均核对保留。
- 可重建运行时 ZIP 共 3012 个成员，CRC、路径和必须文件通过检查。SDK 元数据不含抓取的设备/安装/会话/fetched-device 字段，ZIP 排除了本机 bootstrap 校验状态；本机全部文件校验通过。

正式安装与回归结果：`_work/signature-recovery/install/result.json`、`_work/domestic-playback-live/installed/result.json`、`_work/search-v2/installed-ui/result.json`。安装包与运行时随 1.4.0 发布携带 SHA-256 清单及更新 feed；安装包摘要为 29620b28a577910acc0b269f53a99afc0136ee00ce80325ff3fc73ffa91ec3c4，运行时摘要见 runtime-manifest.json。

HLS 故障组使用本机受控回复，不表示所有公网中断均已覆盖；真实后续集组使用用户现有手机授权。官网仍可能拒绝后续集，保留手机优先与真实权限错误，不以其他集预览替代。

# 1.4.1 窗口全屏

2026-11-14，将原剧场模式调整为覆盖整个应用视口的窗口全屏。

- 修复前 `node tools/qa-window-fullscreen.mjs` 已复现原按钮留下顶部 156 像素和右侧滚动条：1280×800 窗口中播放区为 1272×644，起点为 (0,156)。修复后播放区为 (0,0,1280,800)，导航隐藏且原视频节点继续播放。
- `npm test` 的 169 项前端与主进程测试、类型检查、正式构建及 14 项发布工具测试通过。`qa-window-fullscreen.mjs` 的 15 项检查在源码构建和已安装 1.4.1 上通过，覆盖四边布局、窄窗口、Esc/T、滚动恢复、评论、弹幕设置、切集、手动暂停和系统全屏往返。该脚本以本地 HLS 样片驱动真实 Electron/Player，不冒充公网片源验收。
- `qa-theater.mjs` 在源码构建及已安装 1.4.1 上读取真实片单并解码播放，2560×1440 播放区覆盖顶部导航，T 恢复普通区域，Esc 从系统全屏返回窗口全屏。截图在 `_work/theater-qa/`。
- `qa-install-upgrade.mjs` 完成原 1.4.0 运行中覆盖安装，安装器退出码 0，1.4.1 服务健康。原账号、完整历史、收藏及完整偏好保留；1 条真实待上传进度保留重试。安装后的 `app.asar` 与最终构建字节一致。
- 2026-11-15 补上窗口全屏顶部 28 像素透明拖动区。修复前原生 `WM_NCHITTEST` 返回 `HTCLIENT=1`，修复后返回 `HTCAPTION=2`；控制栏收起后仍返回标题区，退出按钮返回普通客户区，系统全屏隐藏拖动区。源码及最终安装版的窗口全屏检查扩展为 19 项并全部通过。原生命中检查不改变鼠标位置，也不移动用户窗口。
- 含拖动修复的本地安装包再次覆盖安装成功，完整历史、收藏、账号及偏好保留。安装版 `app.asar` 与最终构建一致。该轮安装包 `hongguo-1.4.1-setup.exe` 为 248372082 字节，SHA-256 为 `66955b0e4c18a092ef6f0b4abb4a3af04adcad420ee461ae328c316e927b0b4b`。运行时继续使用 `runtime-manifest.json` 固定的 1.4.0 资产。
- 用户要求“先不发”后停止发布进程。远端 1.4.1（Release ID 445410398）仍为未公开草稿，仅含此前构建的安装包和更新清单；未将本轮拖动修复推送或上传。公开最新版本仍为 1.4.0。以后继续发布需将草稿资产替换为本轮最终构建并重新核对，禁止直接公开旧资产。

证据：`_work/window-fullscreen/result.json`、`_work/window-fullscreen/installed-result.json`、`_work/theater-qa/result.json`、`_work/install-upgrade-qa/result.json`。这些是维护记录，不放入发布更新说明。

# 1.5.5 自动切集与等待期间控制栏复检

2026-11-21，Windows 10 x64。范围为 PC 客户端；本轮没有修改 TV 端或上游授权协议。

- 用户补报自动切集卡住时鼠标无法唤出控制栏。受控慢线路在旧代码下复现：`auto-switching` 的 CSS 无条件设定 `opacity:0` 与 `pointer-events:none`，覆盖鼠标显示意图。移除这一条限制后，等待期间能唤栏、实际点击静音并进出全屏。原先左右方向键不主动唤栏的行为不变。
- 预热首次临时网络失败后，旧逻辑在本集剩余播放期间不再尝试，到片尾才冷启动。新增同一 operation 内最多两次网络/超时重试（1 秒、3 秒退避），前台接管复用任务，取消/隐藏/改选停止后续工作；稳定业务错误与主动取消不重试。
- 原 HEVC 兼容回退递归漏传 `prewarm`，可在仅 2 秒缓冲时交接；回归先失败，补传后继续遵守预热门槛。另复现 3 倍速的 6 秒完整短集无法满足 9 秒缓冲而卡住，仅在最终 VOD 已封口并且连续缓冲覆盖完整尾部时放行。
- 季内真实片尾回归确认，固定 180ms 轮询会漏掉末帧至 `ended` 之间的完成窗口。新的完成判定保留 active、片尾、已封口媒体、可见性与非 seek 条件，任何正常时间推进都会重置独立预算。同片同速对照验证了衔接延迟改善且无连续两秒停顿；两轮本地真实连续切集也完成验证。
- 前端及主进程 250 项、服务端 352 项、Python 工具 31 项全部通过；另通过历史迁移 3 个故障场景、安装进程隔离 3 组检查、可见性 12 项与跨季改选 33 项回归。服务测试通过随包 Python 在进程内加载已有测试依赖，未给产品运行时安装测试包。
- 新增 `node tools/qa-playback-transitions.mjs`：本地合成 HLS 驱动实际 Player/双解码器，验证常速与 3 倍速连续自动切集、一次网络错误后的提前预热、慢线路保留旧画面和控件交互、完整短集续播。记录 rVFC 帧、实际推进、空画面与缓冲提示。该组是受控媒体验收，不冒充公网测速。
- `node tools/qa-playback-startup.mjs` 更新验收计时：集号切换耗时单列，另验证新集首个实际呈现帧和至少 750ms 的连续解码/时间推进；4 次 seek 到片尾、暂停与连播开关、整集自然续播共 17 项通过。真实片源冷缓存准备一轮约 17.3 秒，反映取源和整集下载成本，不能将热缓存结果当冷启动。
- `qa-seamless.mjs` 随机首页作品一轮在连接片源阶段超时；该轮未通过，不能计作所有线上片源均可播。上述固定剧集实播与受控 HLS 专项另行计数。

证据：`_work/playback-transitions-qa/result.json`、`_work/playback-transitions-qa/waiting-fullscreen-controls.png`、`_work/playback-startup/before-tail-fix.json`、`_work/playback-startup/current/result.json`、`_work/playback-startup/cold-current/result.json`。这些性能数字为本机本轮样本，不是所有线路的保证。

1.5.5 最终构建已直接覆盖到既有 Program Files 安装目录，仅更新程序文件，保留用户档案目录；原程序与 app.asar 保留单槽回滚副本。安装 EXE 产品版本为 1.5.5.0，app.asar 与最终构建摘要一致，23 个服务文件逐个摘要一致。`HG_QA_EXECUTABLE` 指向实际安装 EXE 后执行 `qa-playback-startup.mjs --installed`，17 项实播/连续呈现检查通过；异常尾部同集帧间隔本轮约 634ms，正常自然结束帧间隔约 134ms。直覆不改 Windows 卸载项的显示版本，运行版本以实际 EXE 与应用版本为准。安装版证据为 `_work/playback-startup/installed/result.json`。

# 1.5.39 小体积热更新

2026-12-19，Windows 10 x64。范围为 PC 客户端更新链路与随包发布工具；未改动账号协议、播放取源和 TV 端。

- 新增 `electron/loader.ts` 入口与 `hot-state`/`hot-boot`/`hot-install`/`zip` 模块：按 `runtimeKey`、加载协议和基础版本选择热版本，严格解析 ZIP 中央目录与逐文件 SHA-256 清单，拒绝路径穿越、重复条目、加密包、ZIP64、异常压缩比和清单外文件；解压到用户数据目录独立版本文件夹并原子切换当前指针，保留单槽回滚版本。
- 启动确认改为渲染器首次提交后经 `boot:ready` 回报，仅在主进程单实例锁内执行热状态读写；第二实例由加载器直接退出，不覆盖已运行实例的确认状态。同步加载失败或上次启动未确认时，先回退上一热版本，再回退安装包内置基础版本。
- 更新清单新增 `runtimeKey` 与 `hot`（协议、版本、固定资产地址、SHA-256、大小）；运行组件摘要不匹配、加载协议变化或缺少热包时，设置页显示原因并只提供完整安装包。`runtimeKey` 与 Python 发布脚本一致：`9e692d9623a42db3ca0a4ae3477086294c57cd1eeffa947dc8b96045bf56c8d8`。
- `npm run verify`：58 个测试文件、589 项通过（含 ZIP 安全解析、热状态回滚、热包安装、清单兼容与 UI 文案测试）。`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"`：93 项通过。`python -X utf8 -B tools/run-service-tests.py`：654 项通过，7 项跳过。
- `node tools/qa-hot-update.mjs`：在隔离 `HG_TEST_DATA_DIR` 下基于 `release/win-unpacked/红果桌面.exe` 完成 5 组端到端检查并通过，包括基础版本启动、模拟下一热版本加载（界面元数据、健康检查版本与热目录服务标记一致）、主进程同步加载失败回滚、界面未就绪的下次启动回滚、运行中第二实例隔离。模拟版本仅存放在 `_work/hot-update-qa/`，未触碰正式用户数据。
- 构建与安装包校验：`release/hongguo-1.5.39-setup.exe` 为 267981035 字节，SHA-256 `fd3faea3c0765cf4845241cd9706492356edfcc5fff4e1851a4e6c55e19d73f6`；`tools/publish.py` 的 `verify_installer` 通过，包内 `resources/app.asar` 的 `package.json` `main` 为 `out/loader.cjs` 且包含该文件。`release/hongguo-hot-1.5.39.zip` 为 2375479 字节、103 个文件，SHA-256 `ed0ff17bf334c5b994cf3ad6cc8bd337980be134e3ada52d198b9e7217ea219d`，未包含 `out/loader.cjs` 与源码映射。
- 1.5.38 及更早版本不含加载器，本次仍需完整安装一次；完整安装后同一运行组件的后续版本可走热更新。

# 1.5.40 片单卡片只保留看到第几季

2026-12-19，Windows 10 x64。范围为 PC 片单卡片徽标显示。

- 移除卡片左上角当前季标签（`card-season-badge`），仅保留同系列已看到最高季数的右上角「看到第 N 季」；未看过任何一季或单季作品不显示季数标签，已看完、集数进度与底部进度条保持不变。
- `npm run verify`：58 个测试文件、590 项通过；`src/components/WatchBadges.test.ts` 覆盖已看完、看到一半、未看当前季、未看过任何季、单季与无徽标场景。构建后的 `dist/assets/index-*.js` 中 `card-season-badge` 出现次数为 0。
- 打包后实际渲染检查：使用 1.5.40 打包程序加载真实 `styles.css`，多季已看卡片只渲染 1 个「看到第 5 季」徽标，距海报右边缘与上边缘均为 9 像素，未渲染当前季标签；截图见 `_work/card-badge-qa/card-badges.png`。
- `node tools/qa-hot-update.mjs`：5 组热更新端到端检查通过（1.5.40 基础启动、模拟下一热版本加载、同步加载失败回滚、界面未就绪回滚、第二实例隔离）。
- 构建与安装包校验：`release/hongguo-1.5.40-setup.exe` 为 267981217 字节，SHA-256 `e90dc58f6171f5c9168960f2a2e88c74d6614e82befde257bfade27a79e1fd85`；`tools/publish.py` 的 `verify_installer` 通过。`release/hongguo-hot-1.5.40.zip` 为 2375424 字节、103 个文件，SHA-256 `00e86e05e8d8f4ffbe0305c82d8c6579338d062bd577408348667b8ce65e40f5`，运行键与 1.5.39 相同，可走热更新。

# 1.5.41 全站季数展示与多页布局优化

2026-12-24，Windows 10 x64。范围为 PC 全站季数展示、批量季数摘要接口与多页布局优化。

- 全站内容入口（发现、为你推荐、排行榜、探索片库、搜索建议、搜索结果、我的收藏、观看历史、剧集详情、播放页标题与全屏工具条、返回播放悬浮条）补齐可核实季数或官方上新季数，与海报右上角「看到第 N 季」分别呈现且题材标签去重；发现页、推荐页与抽屉的「接着看」区域保持仅显示剧名与播放进度。
- `npm run verify`：类型检查通过，60 个测试文件、610/610 项通过（新增 `src/season-info.test.ts`、`src/season-store.test.ts`，更新卡片、缓存、详情元数据与全部季测试）。
- `python -X utf8 -B tools/run-service-tests.py`：666 项通过（skipped=7，新增 12 项季数摘要、批量缓存与 `/catalog/season-summaries` 路由校验用例）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 93/93 通过。
- `node tools/qa-page-layout.mjs`：离线隔离 Electron 全页 24 视图（1393×792 / 1440×960 / 1920×1080 / 940×640，深色与浅色）14/14 断言通过：横向溢出 0、控件碰撞 0、文本裁切 0；1393px 榜单首卡统计由 3 行降至 2 行，卡片高度 329px→307px，榜单首排 304px→249px，推荐首排 804px→668px；三处「接着看」确认 0 个季数标签；其余 12 个内容入口均展示季数且批量查询单批 ≤ 20 去重生效。
- `node tools/qa-hot-update.mjs`：基于 `release/win-unpacked/红果桌面.exe` 完成 5 组热更新端到端检查并通过（1.5.41 基础启动、模拟下一热版本加载、同步加载失败回滚、界面未就绪回滚、第二实例隔离）。
- 构建与安装包校验：`release/hongguo-1.5.41-setup.exe` 为 267994665 字节，SHA-256 `4edac3de59cd95cc18ae35a27053f3b3a75429c330490f2c917b730b263e952d`；`tools/publish.py` 的 `verify_installer` 通过（本机 `signExecutable=false`，按 SHA-256 与内容核验）。`release/hongguo-hot-1.5.41.zip` 为 2381457 字节、103 个文件，SHA-256 `7ecd41c494b5c273945e6567bfb3b8058d832cf01930bee8f2fa96079146a099`，运行键 `9e692d9623a42db3ca0a4ae3477086294c57cd1eeffa947dc8b96045bf56c8d8`（与 1.5.39/1.5.40 相同，可走热更新）。

# 1.5.42 卡片视觉降噪与榜单季数补全

2026-12-24，Windows 10 x64。范围为片单卡片方案 D 容器/双指标单行降噪与排行榜/预约榜多季作品季数补全。

- 卡片样式与信息区：`.series-card` 收进统一圆角容器（深浅双主题适配），题材靠左、低噪中性季数微标靠右对齐，底部以细分隔线承接严格单行核心双指标（悬停查看全部统计）；紧凑卡片采用简明季数文案并保留完整提示。
- 榜单季数补全：`service/rank_metadata.py` 在 `season_summary` 中透传官方 `season_index`（2–999）；`service/seasons.py` 支持未上线 0 集预约季概览与 `1004`/`1007` 漫剧同类匹配，同时保持播放页下一季的可播集数校验；`src/season-store.ts` 支持 2 路批查并在已获得官方季序号下界时避免列表页滥发重搜索；`src/components/SeasonCount.tsx` 补齐首屏视口兜底。
- `npm run verify`：类型检查通过，60 个测试文件、610/610 项通过；`python -X utf8 -B tools/run-service-tests.py` 667 项通过（skipped=7）；`python -X utf8 -B -m unittest discover -s tools -p "test_*.py"` 93/93 通过（含发布隐私检查）。
- `node tools/qa-page-layout.mjs`：24 视图（1393×792 / 1440×960 / 1920×1080 / 940×640，深色与浅色）14/14 断言通过，所有卡片视图 `statRows === 1`、横向溢出 0、控件碰撞 0、文本裁切 0。
- 隔离匿名真机榜单复测（`_work/live-pc/data`）：漫剧预约榜前 10 部中 9 部多季作品全部展示季数下界、热播榜前 10 部 10/10 展示季数或「多季」，单行底栏无折行。
- `node tools/qa-hot-update.mjs`：基于 `release/win-unpacked/红果桌面.exe` 完成 5 组热更新端到端检查并通过（1.5.42 基础启动、模拟下一热版本加载、同步加载失败回滚、界面未就绪回滚、第二实例隔离）。
- 构建与安装包校验：`release/hongguo-1.5.42-setup.exe` 为 267997286 字节，SHA-256 `53499e8ea952672ce05bd0117d096236521fffbb68d7bc00d80d9142f6d76da8`；`tools/publish.py` 的 `verify_installer` 通过（本机 `signExecutable=false`，按 SHA-256 与内容核验）。`release/hongguo-hot-1.5.42.zip` 为 2382441 字节、103 个文件，SHA-256 `9eb9a3f1277b70630278aeaa09e24a86f7a4b7e1731be7af2c235e100ac2745a`，运行键 `9e692d9623a42db3ca0a4ae3477086294c57cd1eeffa947dc8b96045bf56c8d8`（与 1.5.39–1.5.41 相同，可走热更新）。

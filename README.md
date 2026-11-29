# 红果桌面

在电脑大屏上看短剧：精选找剧、1080P 播放、实时搜索与多季连播。支持真人短剧、漫剧和 AI 剧，提供深色、浅色与系统主题。

**[下载 Windows 安装包](https://github.com/dddmiku/hongguo-desktop/releases/latest)** · [使用与安装](#安装与使用) · [问题反馈](https://github.com/dddmiku/hongguo-desktop/issues) · [电视版](https://github.com/dddmiku/hongguo-tv)

## 界面预览

精选首页，把热播、新上架和真实海报放在一起，打开就能挑剧。

[![精选发现首页](docs/screenshots/home.png)](docs/screenshots/home.png)

<table>
  <tr>
    <td width="33%" align="center"><a href="docs/screenshots/playback.webp"><img src="docs/screenshots/playback.webp" alt="1080P 播放、弹幕与选集" width="300"></a><br><strong>1080P 播放与弹幕</strong><br>画质、倍速、选集随手切换</td>
    <td width="33%" align="center"><a href="docs/screenshots/search.webp"><img src="docs/screenshots/search.webp" alt="输入剧名即时显示搜索建议与海报" width="300"></a><br><strong>边输入，边找剧</strong><br>实时建议，直接打开剧集</td>
    <td width="33%" align="center"><a href="docs/screenshots/seasons.webp"><img src="docs/screenshots/seasons.webp" alt="六季作品的海报、真实集数和当前季" width="300"></a><br><strong>全部季一眼看全</strong><br>查看每季集数，直接切季</td>
  </tr>
</table>

点击图片可查看原图。

## 安装与使用

Windows PC 的源码、下载、更新和反馈在本仓库独立维护。Android TV / 电视盒子请使用 [hongguo-tv](https://github.com/dddmiku/hongguo-tv)。旧混合仓库自 **2026 年 11 月 7 日**起停止维护，详见 [停止维护与迁移说明](docs/legacy-retirement.md)。

在 [GitHub Releases](https://github.com/dddmiku/hongguo-desktop/releases) 下载最新 `hongguo-*-setup.exe`，按向导安装。安装包自带播放所需运行时，无需另装 Python、Java 或 FFmpeg。

常用功能：

- 1.4.1 将播放器的显示器图标改为“窗口全屏”：画面铺满整个软件窗口，隐藏顶部导航和剧名栏；按 T 或 Esc 恢复，右侧按钮仍可进入系统全屏。

- 精选发现、推荐、排行榜与片库探索，支持真人短剧、漫剧和 AI 剧筛选。发现展示热播、新上架与主题片单，完整分类筛选在探索片库。
- 顶部边输入边显示最多八部相关作品，可直接打开详情；失焦或 Esc 收起，方向键和 Enter 选择，Ctrl K 聚焦。中文输入法确认后查询，过期回复不覆盖当前输入。
- 提交关键词可进入完整搜索页，优先使用手机短剧结果，并按游标继续加载后续作品；手机搜索不可用时尝试官网备用结果。
- 剧集详情、选集播放、画质和倍速切换、自动连播及后续剧集预取。
- 搜索完整剧名暂时失败时尝试可识别的主标题；后续结果未能加载时保留已有作品并提供重试，不用无关推荐填充搜索结果。
- 详情与播放页均显示全部季概览和每季真实集数；播放页选集下方点击季卡即可直接切到该季首集，当前季高亮。季末提前准备下一季首集并自动续播，官方季关联有歧义时停止自动跨季。
- 多季作品继续核对后续关联；尚未确认补齐时显示“已找到”及刷新入口，保留已验证的季和各季真实集数，自动续播不跨过缺失季。
- 打开详情时提前准备最近观看的剧集与播放器，首次画面准备期间显示海报；慢速片源按需使用两个下载连接，快速连接直接复用。完整片尾发生音视频末尾停顿时自动恢复续播，手动暂停及关闭连播时按用户设置处理。
- 本地观看记录与收藏；登录后读取并同步账号数据。
- 手机验证码或正版红果 App 扫码登录，手机确认后自动连接历史和收藏。
- 观看历史完整保存到 SQLite，按真实时间分组，可搜索、筛选及分页，不按固定条数淘汰。
- 历史和收藏在启动、登录、点击“发现”或“观看历史”、手动刷新时同步；其余导航不触发。停留页面不定时拉取，窗口聚焦和恢复联网不额外刷新。已展开的历史分页和筛选保持原位。
- 评论、窗口与托盘操作、老板键、缓存限额和清理、诊断导出与更新检查。
- 手机端真实弹幕随剧集进度显示；支持 D 开关、字号、透明度、区域、密度和本机屏蔽词。
- 弹幕直接按原始播放时间入场，轨道分散选择并保持同轨间距。密度只筛选当时可显示的内容，不把弹幕排队延迟到后面的剧情。
- 播放中进入账号、设置或片库会保留当前剧集，暂停后可以从“返回播放”继续；最小化会暂停并停止后台预取，恢复窗口沿用原视频和位置，手动暂停仍保持暂停。

1.2.2 根据实际显卡解码能力选择播放路径：支持流畅硬解的 HEVC 与兼容 H.264 原视频直接封装，不额外重编码；不满足条件时自动采用 H.264 兼容转码。最多一个视频转换任务并行，输入解码与软件编码都限为两线程，后台槽只准备下一集的少量数据。8GB 内存与八代 i5 是优化目标，实际体验仍取决于显卡解码能力、驱动、片源及同时运行的应用，当前验收机不是八代 i5。

题材、评论和可选画质以实际片源及上游接口为准。无网络时可查看本机记录；首次播放与在线同步仍需要联网。

1.4.0 增加实时搜索建议与完整搜索分页，修复国内手机签名、后续集取流与断线恢复。

### 旧版用户

新客户端的初代正式版本是 **1.0.0**，与旧客户端的 1.9.x 版本序列独立。旧版从原更新入口获取 **1.9.15 兼容桥**，安装后运行红果桌面 **1.2.2**；兼容桥的编号仅供旧更新器比较，不是新应用版本。

在旧客户端点击“检查更新”即可按提示迁移。旧版会缓存更新结果；若刚检查过仍显示旧结果，请从托盘完全退出客户端后重新打开再检查。新客户端安装后，更新入口自动使用本仓库。

新安装包与界面的版本一致，运行时 ZIP 另行固定版本和摘要。新客户端使用独立应用 ID 和安装目录，首次启动只读导入旧历史、收藏和可用登录会话，已有账号与记录在后续覆盖升级时保留。

导入不会把旧历史加入待上传队列，也不会重写云端进度。已核验的旧 SQLite 历史表没有秒级位置，导入后从对应集的开头继续；旧 WebView 的画质、倍速和自动连播偏好采用只读 LevelDB 解析导入，无法验证的数据保留新版默认值。详见 [迁移说明](docs/migration.md)。

## 从源码构建

客户端由 **Electron + React + TypeScript** 和独立 Python 内容服务组成，界面与内容服务从源码构建。

环境：Windows x64、Node.js 22 或更新版本、Python 3.11 或更新版本。

```powershell
git clone https://github.com/dddmiku/hongguo-desktop.git
cd hongguo-desktop
npm ci
python tools/bootstrap-runtime.py
npm run build
npm start
```

`bootstrap-runtime.py` 从 `runtime-manifest.json` 指定的本项目 Release 下载 `runtime-win-x64.zip`，优先尝试国内加速源，按完整 SHA-256 校验后安全解压到 `runtime/`。下载与展开产物都位于项目 `_work/`，不使用系统临时目录。运行时包含第三方许可证。

检查已安装运行时，或生成安装包：

```powershell
python tools/bootstrap-runtime.py --check
npm run package
```

安装包输出到 `release/`。发布源码不跟踪便携运行时；运行时 ZIP 和固定摘要使普通克隆环境可以取得与该源码版本配套的依赖。`tools/prepare_runtime.py` 是维护者在本机整理发行运行时的工具，普通开发者无需旧客户端目录，只使用 bootstrap。

## 验证

```powershell
npm run typecheck
npm test
python -m pip install -r service/requirements.txt httpx2
python -m unittest discover -s service/tests -v
```

自动测试使用隔离文件、合成 SQLite 和接口替身，覆盖本地持久化、迁移、服务生命周期、接口契约与媒体任务管理。它们不发送真实短信，不登录真实账号，不向云端写入进度。

开发验收包含实际 Electron 客户端与真实片单、播放、切集、主题和本地库操作。**真实短信登录和 MFA 验证仍需要实际账号测试，不能由自动测试或现有会话恢复代替。** 最新截图可见 [界面截图目录](docs/screenshots/)。

GitHub Actions 在 Windows 上运行类型检查、前端/主进程测试和 Python 服务测试。手动触发工作流并勾选安装包构建后，下载运行时、构建 NSIS 安装包并作为 Actions artifact 保存；工作流不会自动公开发布 Release。

## 版本迭代

从 1.0.0 开始，新客户端遵循 SemVer 的 `主版本.次版本.修订版本`：

- **主版本（major）**：破坏兼容性，或明确的重大产品代际变化。
- **次版本（minor）**：保持兼容的新增功能。
- **修订版本（patch）**：修复缺陷、性能与外观优化，保持现有功能和数据兼容。

一般修复与优化按修订版本递增，新增功能按次版本递增。没有破坏兼容或明确产品代际变化时，不随意跳主版本。旧版的 1.9.10 兼容桥不参与新客户端的版本递增。

## 目录与依赖

```text
electron/            桌面主进程、受限 preload bridge、本地存储、服务监督与迁移
src/                 React 界面、播放器与主题
shared/              跨层 TypeScript 数据契约
service/             独立 Python 网关、内容适配与媒体服务
service/vendor/      已使用的第三方协议/解密实现
runtime/             经清单校验的便携运行时，不纳入源码 Git
runtime-manifest.json 配套运行时的 URL、版本与 SHA-256
tools/               构建与运行时准备工具
docs/                架构、迁移及真实客户端截图
```

内容适配层复用了现有协议 SDK 和签名依赖；界面、Electron 外壳、服务网关、媒体任务和本地存储均在新仓库中维护。第三方依赖包括 Python、JRE、FFmpeg、PyAV 与签名组件，其许可证随运行时保留；这些依赖不是本项目原创代码。更详细的边界见 [架构说明](docs/architecture.md)。

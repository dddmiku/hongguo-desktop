# 红果桌面

在电脑大屏上看短剧：精选找剧、高清播放、实时搜索与多季连播。支持真人短剧、漫剧和 AI 剧，提供深色、浅色与系统主题。

**[下载 Windows 安装包](https://github.com/dddmiku/hongguo-desktop/releases/latest)** · [安装与使用](#安装与使用) · [问题反馈](https://github.com/dddmiku/hongguo-desktop/issues) · [电视版](https://github.com/dddmiku/hongguo-tv)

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

## 主要功能

- **发现与探索**：精选推荐、热播与上新榜单、主题片单和完整片库筛选，支持真人短剧、漫剧与 AI 剧。
- **搜索与找剧**：顶部实时搜索建议和完整搜索页；支持键盘操作、手机短剧结果与官网备用结果，列表滚动到底部附近自动续页。
- **播放与选集**：剧集详情、选集播放、画质与倍速切换、自动连播、窗口全屏和系统全屏，以及下一集预取。
- **全部季与连播**：展示每季真实集数与当前季，可直接切季；季末提前准备下一季并自动续播，季关联尚未确认时保留已验证结果与刷新入口，不跳过缺失季。
- **观看记录与收藏**：本地历史完整保存在 SQLite，按时间分组，可搜索、筛选和分页；支持登录后同步观看记录与收藏。
- **账号登录**：手机验证码或正版红果 App 扫码登录，手机确认后自动连接历史与收藏。
- **弹幕与评论**：随剧集进度显示弹幕，支持开关、字号、透明度、区域、密度和本机屏蔽词；提供评论浏览。
- **桌面体验**：窗口与托盘操作、老板键、缓存管理、诊断导出、在线自动检测更新与增量热更新，以及返回原片单时保留分页、筛选和滚动位置。
- **播放设置**：支持「直连」或「跟随系统代理」，默认直连；内容偏好可选全部、男频或女频，探索片库中手动选择的受众筛选不会被覆盖。

题材、评论和可选画质以实际片源及上游接口为准。无网络时可查看本机记录；首次播放与在线同步仍需要联网。

## 安装与使用

Windows PC 的源码、下载、更新和反馈在本仓库独立维护。Android TV / 电视盒子请使用 [hongguo-tv](https://github.com/dddmiku/hongguo-tv)。

在 [GitHub Releases](https://github.com/dddmiku/hongguo-desktop/releases) 下载最新 `hongguo-*-setup.exe`，按向导安装。正式安装包内置 Python、Java 和 FFmpeg。

从 1.5.39 起，普通界面、主进程与服务代码更新可下载约 2.4 MB 的热更新包并在重启后生效；涉及 Electron 或随包运行组件变化时会提示下载完整安装包。1.5.38 及更早版本首次升级仍需完整安装一次。

客户端默认开启后台自动检测更新：在线时约每 15 分钟检查一次，每个新版本只主动提示一次并跨重启记住；窗口在后台时发送系统通知，当前线路不通时自动换线补查一次，网络失败或遇到限流会自动退避；不会静默下载或安装，可在设置里关闭。

覆盖安装即可保留账号、历史、收藏、设置和本机设备身份，无需先卸载。首次启动可只读导入旧版历史、收藏与可用登录会话，导入不会把旧历史加入待上传队列，也不会重写云端进度；详见 [迁移说明](docs/migration.md)。

安装包不分发共享设备身份。各套安装在本机独立注册并持久保存设备数据，后续覆盖更新和跨版本更新都会复用本机记录。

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

安装包输出到 `release/`。运行时 ZIP 的 SHA-256 校验只能确认下载内容与清单一致；还需检查最终安装包是否包含全部依赖，并分别验证新安装和覆盖更新。`tools/prepare_runtime.py` 供维护者整理发行运行时使用。

## 验证

```powershell
npm run typecheck
npm test
python -m pip install -r service/requirements.txt httpx2
python -m unittest discover -s service/tests -v
```

自动测试使用隔离文件、合成 SQLite 和接口替身，覆盖本地持久化、迁移、服务生命周期、接口契约与媒体任务管理。它们不发送真实短信，不登录真实账号，不向云端写入进度。

开发验收还需在实际 Electron 客户端上检查片单、播放、切集、主题和本地库。短信登录和安全验证需要使用实际账号单独验收。界面预览见 [截图目录](docs/screenshots/)，验收范围与未覆盖项见 [验收记录](docs/verification.md)。

GitHub Actions 在 Windows 上运行类型检查、前端/主进程测试和 Python 服务测试。手动触发工作流并勾选安装包构建后，下载运行时、构建 NSIS 安装包并作为 Actions artifact 保存；工作流不会自动公开发布 Release。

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

内容适配层复用了现有协议 SDK 和签名依赖；界面、Electron 外壳、服务网关、媒体任务和本地存储均在新仓库中维护。第三方依赖包括 Python、JRE、FFmpeg、PyAV 与签名组件，其许可证随运行时保留；这些依赖不是本项目原创代码。

更详细的边界见 [架构说明](docs/architecture.md)。

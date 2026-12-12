# 顶部拖动区域与文字选择验收

验收日期：2026-12-12。本轮已构建 1.5.22 本地安装包。本文记录源码、原生命中、合成交互与包内一致性验收，不包含真实账户、作品或观看数据；本轮未安装或公开发布。

## 问题与修复边界

主窗口使用 `frame:false`，顶部通过 Electron 的 `-webkit-app-region` 定义拖动区。原版 `.app-header` 已设为 `drag`，但 `.top-nav`、`.header-tools` 及导航按钮本身为 `no-drag`。这既扣除了容器内的按钮间隙，也扣除了导航文字或图标周围的透明 padding，导致这些空白不能用于拖动窗口。

原版原生命中测试确认，导航区、搜索框、工具区和窗口按钮**外侧的上下留白原本就返回 `HTCAPTION=2`**。这些区域作为回归检查保留，不计作本轮新增修复。实际恢复的是导航与工具按钮之间的空隙，以及导航按钮内文字或图标周围的透明 padding：原版返回 `HTCLIENT=1`，修复后应返回 `HTCAPTION=2`。

具体变更：

- `.top-nav`、`.header-tools` 的容器设为 `drag`，使按钮之间的空隙可拖动。
- `.top-nav button` 本体设为 `drag`，其直接子元素 `span` 和 `svg` 单独设为 `no-drag`。导航文字或图标上方、下方及侧面的透明 padding 可拖动；文字与图标的可见矩形保留 `HTCLIENT=1` 和原有导航点击。
- 品牌、工具、搜索和窗口控制按钮继续沿用原有 `no-drag` 点击区域。搜索表单与建议浮层保留原有交互。
- `.app-header` 局部设为 `user-select:none`，顶栏 `input`、`textarea` 和 `contenteditable=true` 明确恢复 `user-select:text`。品牌图片增加 `draggable={false}`，顶栏图片设为 `-webkit-user-drag:none`。
- 未新增主进程拖动 IPC、Windows 消息 hook、透明覆盖层或全局鼠标事件拦截。

涉及生产源码：`src/styles.css`、`src/App.tsx`。本轮未改变导航布局尺寸，导航仍可使用 Enter 和 Space 进行键盘操作。

## 原生命中与交互验证

`tools/qa-header-drag.mjs` 使用原版 1.5.21 打包 renderer 作为红测基线，使用 1.5.22 的 `dist/index.html` 作为源码绿测对象。两者均在独立 Electron fixture 中运行，未启动产品 main，未读取用户真实档案。

最终脚本的红测为 **82 项中 12 项失败**，280 个原生命中点中有 95 点错误：35 点位于按钮间隙，60 点位于导航 padding。源码绿测为 **82/82 通过，280 个原生命中点均符合预期**。红绿测试使用同一套断言，未使用修复后的构建冒充原版基线。

红测在五种宽度复现按钮间隙与导航 padding 错误返回客户区。旧版顶栏文字的计算样式为 `user-select:auto`，本轮为 `none`。本机红测中的实际拖选和双击没有产生文本选区，因此不能把旧版计算样式等同于已复现用户截图中的文字选中症状；绿测仍检查实际拖选与双击，确认不会产生可复制的导航文本选区。

采样宽度为 1440、1280、1200、1040、940px，覆盖文本导航与窄窗图标导航，最小宽度与产品主窗口约束一致。使用 Windows `SendMessageTimeoutW(WM_NCHITTEST)` 验证原生命中，并按 `GetDpiForWindow` 换算屏幕坐标。本轮已记录的五种宽度缩放比例均为 1。

导航采点包括按钮外上方、按钮内上方和下方的空白，文字或图标上方的空白，以及文字或图标中心。空白预期返回 `HTCAPTION=2`，可见控件中心预期返回 `HTCLIENT=1`；所有采点都带预期值。测试依据实际 DOM 矩形取点，不把本机字体下的坐标当作固定布局常量。

已运行的源码交互检查覆盖：

- 全部顶部导航可点击，页面与 `aria-current` 跟随切换；Enter 和 Space 可激活导航。
- 观看历史、我的收藏、登录账号、设置按钮分别打开对应页面；我的片库按钮打开抽屉，关闭后 `aria-expanded` 恢复为 `false`；品牌按钮返回发现首页。
- 导航文字拖选和双击不会产生文本选区；窄窗隐藏文字时，测试改查可见图标的原生命中。
- 搜索框可输入并使用键盘全选、鼠标选字和 Enter 提交；Ctrl+K 正常聚焦并全选。
- 搜索提交按钮可点击，并以新输入的合成关键词触发对应搜索请求。
- 搜索建议点击打开对应合成详情，清除搜索后输入框保持焦点。
- 最小化、最大化或还原、关闭按钮进入原有桥接动作。fixture 只记录动作，没有实际最小化、最大化或关闭用户窗口。
- 五种宽度无顶部横向溢出；测试窗口始终隐藏、静音，无 renderer 异常、未知桥接调用或外网请求。

前端 TypeScript 检查、41 个文件中的 455 项测试和构建通过，发布隐私检查 3 项通过。源码与包内测试分别执行，未沿用原版安装包或旧实验的通过结论。

## 本地安装包验收

`release/hongguo-1.5.22-setup.exe` 已构建，大小为 267742876 字节，SHA-256 为 `4375c60c9ee0a5f118b3232b170bc7c4dcbdfae21ffbba473e05c27240c74bb4`。包内版本为 1.5.22。

从最终 `app.asar` 提取的 68 个 renderer 文件和 4 个 `out` 文件，与本轮构建逐字节一致；打包的 25 个 service 文件与源码逐字节一致。包内 renderer 提取到独立目录后，重新执行全部顶栏验收，结果为 **82/82 通过，280 个原生命中点均符合预期**。该检查使用包内实际 renderer 和独立 fixture，不代表已运行安装器或启动用户已安装程序。

另从最终 NSIS 安装包提取内嵌 `app-64.7z` 并读取其中 `resources/app.asar`，其 SHA-256 与上述已验收的 `app.asar` 相同，确认交付安装包实际包含该构建。

## 复现与证据

```powershell
npm run verify
npm run build
node tools/qa-header-drag.mjs --baseline
node tools/qa-header-drag.mjs
```

`--baseline` 默认要求 `release/win-unpacked/resources/app.asar` 仍是原版 1.5.21。重新打包前保留原版 renderer；打包后使用 `HG_QA_INDEX_PATH` 指向事先归档的原版 `dist/index.html` 再做红测，不得把修复后的包当成基线。

最终包内 renderer 已提取到 `_work/header-drag/packaged-app/dist/index.html`。在此目录仍与最终包一致的前提下，可重新执行包内顶栏检查：

```powershell
$env:HG_QA_INDEX_PATH = (Resolve-Path '_work/header-drag/packaged-app/dist/index.html').Path
try {
  node tools/qa-header-drag.mjs
} finally {
  Remove-Item Env:HG_QA_INDEX_PATH
}
```

红测与源码绿测的合成证据分别保存在未提交的 `_work/header-drag/baseline-result.json`、`source-result.json`；包内绿测保存为 `packaged-result.json`，版本、文件一致性和安装包摘要保存为 `package-verification.json`。脚本默认写出 `result.json`，本轮结束时该文件已恢复为源码绿测记录，独立结果均另行保留。红测失败用于证明旧问题，不应当写成修复发布失败。

## 验证边界

- 原生命中测试证明采点被窗口识别为拖动区，未通过真实鼠标拖动测量窗口位移，也没有操作用户当前程序。
- 尚未在高 DPI、多显示器、不同 Windows 缩放或远程桌面环境实际验收。探针包含 DPI 换算，不代表这些环境已经通过验证。
- 1.5.22 本地安装包已构建并完成包内验收，未安装、未公开发布；源码与 fixture 通过不能写成生产安装通过。


# 第三方依赖与协议适配

应用源码使用 Electron、React、TypeScript、Vite、hls.js、lucide-react、FastAPI、requests、PyAV 与 PyCryptodome；各依赖许可由相应软件包和运行时 notices 保留。

`service/vendor` 保留本地维护分支已有的协议 SDK 字段与纯文件算法，来源和删减范围见该目录 README。新客户端的窗口、IPC、UI、播放器、缓存、同步策略与服务生命周期由新项目实现。

独立 `runtime-win-x64.zip` 与安装包带有 Python/JRE 的原 LICENSE、NOTICE 和 legal 目录，以及 `licenses/runtime-notices`、`media-notices`、`media-build-recipe` 与 `media-sources.json`。PyAV 链接的媒体库与独立 FFmpeg 可执行文件分别保留来源，不能混用版本号。

独立 FFmpeg 来自 imageio-ffmpeg 0.6.0 的 Windows wheel，版本为 `7.1-essentials_build-www.gyan.dev`，启用 GPL 和 version3。相关许可证、对应 FFmpeg 7.1 源码与构建方来源索引见 `runtime/licenses/ffmpeg-7.1/`。

设备初始化的独立 Java 编码 leaf 由本项目源码编译，不包含官方应用代码、设备身份或账号资料。
其 unidbg 0.9.9 依赖复用已有校验运行时，项目来源为 [unidbg](https://github.com/zhkl0228/unidbg)，
依赖 notices 保留在运行时。原始 ARM64 `libEncryptor.so` 是本地官方 7.4.7.32 APK 的独立成员，
原 APK/native/源码/JAR 的固定摘要与来源记录在 `runtime/licenses/registration-encoder.json`。
该上游库属于专有组件，再分发许可尚未核实；本项目的 hash、兼容性验证与来源记录不构成许可授予。

## 便携 V5 播放签名组件（GPL-3.0-only 衍生代码）

此前版本中关于该组件“按协议事实独立编写”“没有复制 GPL 参考 JS 源码”的表述与来源复核结果不符，现予撤回并由本节取代。`native/sign/src/com/hongguo/sign/` 下的 `Sm3.java`、`V5ProfileConstants.java`、`PortableV5Signer.java` 与 THL portable V5 参考实现高度对应，包含对应的算法结构、常量表与实现细节；本项目按 **GPL-3.0-only 衍生组件**处理。`PortableV5Backend.java`、`V5SigningEndpoint.java` 是将该组件接入本机 `/sign-v5` 的适配代码，随 V5 签名组件一并以 GPL-3.0-only 条款提供。本说明不对仓库其他部分的整体许可证作法律结论。

### 上游来源、文件与版权归属

- 参考快照：`sunnysky123/hongguo-web`，commit `2957395f28118e6b5401dbfadc6f9ad98b566354`，文件 `server/src/core/thl-sign.js`（307,129 字节，SHA-256 `6b71fc626a28dec2f88f9601659e4bf163c21219166317eac481facd498d512a`），仓库地址：https://github.com/sunnysky123/hongguo-web 。
- 该文件头注明其内嵌的 `THL_PORTABLE_APP_BEGIN` 便携签名 IIFE 来自 `never88gone/THLRedGuo` 的 release/tag `official-source`：`hongguo.js`（2026-11-19，441,533 字节），发布地址：https://github.com/never88gone/THLRedGuo/releases/tag/official-source 。
- 同一文件头列出的上游同源项目：`jackotom/hongguo-drama` commit `84b6e88`、`N3urda/hongguoTV` commit `eea73e6`、`woshishiq1/drpys` commit `22261ad`。版权归上述上游项目的作者及其他贡献者所有；本地快照头未逐一列明个人版权人。
- 许可：**GPL-3.0-only**。`sunnysky123/hongguo-web` 外层仓库声明 MIT，但内嵌 `thl-sign.js` 的文件头明确标注 GPL-3.0-only；本项目对冲突按更严格的 GPL-3.0-only 处理。完整许可文本见 [`LICENSES/GPL-3.0-only.txt`](LICENSES/GPL-3.0-only.txt)（GNU GPL v3 标准文本，SHA-256 `3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986`）。

### 修改、对应源码与构建

本项目于 2026-12-15 将上述参考实现改写为纯 Java 8，适配桌面 JVM、包名、随机数/摘要接口与 `/sign-v5` 本机 HTTP 接入，并补充离线测试向量。对应源码位于本公开仓库：

- `native/sign/src/com/hongguo/sign/Sm3.java`
- `native/sign/src/com/hongguo/sign/V5ProfileConstants.java`
- `native/sign/src/com/hongguo/sign/PortableV5Signer.java`
- `native/sign/src/com/hongguo/sign/PortableV5Backend.java`
- `native/sign/src/com/hongguo/sign/V5SigningEndpoint.java`
- `native/sign/test/com/hongguo/sign/` 中的相关离线测试与测试向量

对应发布版本的源码以 GitHub Release 指向的提交或 tag 为准：https://github.com/dddmiku/hongguo-desktop 。构建脚本为 `tools/build-domestic-signer.py`，使用 JDK 将 `native/sign/src/com/hongguo/sign/*.java` 编译并打包到 `runtime/sign/domestic-sign.jar`。V5 路径不加载 unidbg、Metasec 或 Android 库，也不改变既有 `/sign` 行为；`native/sign/test/com/hongguo/sign/v5-expected.json` 是固定虚构设备与请求的互操作测试向量，仅用于离线校验，不随运行时打包。

整体仓库的许可证选择、与 V5 组件组合后的分发义务，以及上游“外层 MIT / 内嵌 GPL-3.0-only”声明的最终解释，仍需项目权利人和专业法律意见确认。本文件仅记录已知来源与当前分发口径，不构成法律意见，也不构成对整个仓库许可证的保证。

## 参考项目（仅行为与兼容性对照，未随包分发）

`yangbin1322/hongguo-player`（https://github.com/yangbin1322/hongguo-player ）是公开仓库，但未声明 LICENSE，且 README 说明仅发布安装包、不包含源代码。本项目仅对照其公开行为与协议兼容性进行验证；未复制、修改或随包分发其代码、二进制、图标或其它资源。作为对照的本地 Windows x64 `v1.2.37` 文件为 `hongguo-v1.2.37-windows-amd64.exe`，33,005,056 字节，SHA-256 `1b139ffd28b34c71574721db0539a71e956bc9867f71faa00ac8b323fecc0297`。此处提及不构成对该第三方软件的再分发或再许可。

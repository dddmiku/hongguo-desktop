# 国内签名组件

`src/com/hongguo/sign/DomesticSigner.java` 是独立的 Windows JVM / unidbg 适配器。它在专用线程调用国内 SDK 已注册的 JNI 分发接口；不使用原生函数地址猜测，不连接模拟器，也不保存手机账户状态。

运行时包含 `sign/domestic-sign.jar`、经过校验的 unidbg 依赖包，以及 `capture/domestic/` 的原生库和公开 SDK 元数据。元数据移除了所有抓取设备、安装、会话及 fetched-device 字段；首次签名使用 PC 请求里的本机设备和安装标识完成初始化。

构建需 JDK 与已校验的本项目运行时：

```powershell
python tools/build-domestic-signer.py
```

账号和内容请求传递实际发送的字节，压缩发生在签名前。Java 服务只绑定随机本机端口，签名串通过私有 HTTP 返回调用方；控制台只有就绪端口，错误回复使用固定消息。解包临时文件和状态均放在本客户端数据目录，父进程退出时由 `OwnedSigner` 回收。

来源：`MetasecSign` 的 unidbg 环境适配原始实现来自此前维护工程，依据 fqnovel-unidbg 的 JNI 环境处理改编。国内 SDK 二进制取自本机正版 7.4.3.32；详细哈希、分发接口和实际请求对照见 [签名修复报告](../../docs/signature-repair/report.md)。

## 便携 V5 播放签名

`src/com/hongguo/sign/` 中的 `Sm3.java`、`V5ProfileConstants.java`、`PortableV5Signer.java` 是纯 Java 8 的便携 V5 播放签名组件；`PortableV5Backend.java` 与 `V5SigningEndpoint.java` 只负责把它接到同一签名进程的本机 HTTP `/sign-v5` 路径。该路径不加载 unidbg、Metasec 或 Android 库，也不改变既有 `/sign` 的行为；`DomesticSigner` 进程仍只在随机 loopback 端口监听。

两类签名接口契约不同：

- `/sign`：既有 V3/native 签名，供账号、详情、目录等非播放请求使用，请求/响应格式保持不变。
- `/sign-v5`：仅供播放与 `video_model` 请求使用。请求为严格 UTF-8 JSON `{url, headers, body_base64?}`；`url` 必须是无 `ts`/`_rticket` 的规范 HTTPS URL，`headers` 只允许可选的 `x-ss-stub`，不会转发 Cookie/Token。响应固定为 `{url, headers}`，其中 `url` 是调谐到有效 branch 后的最终 URL，`headers` 仅含 6 个安全头、`x-ss-req-ticket`，有 body 时另含 `x-ss-stub`。调用方必须使用该响应的 URL 与 headers 发送同一份 body 字节；`_rticket` 与 `x-ss-req-ticket`、`x-khronos` 与 `ts` 必须一致。Java 端和 Python 调用端都会在发送前校验，签名器故障返回固定错误而不是回退旧签名器。

### 来源与许可

经来源复核，`Sm3.java`、`V5ProfileConstants.java`、`PortableV5Signer.java` 与 **GPL-3.0-only** 的 THL portable V5 参考实现高度对应，现按 GPL-3.0-only 衍生组件处理。此前“协议实现按公开协议事实独立完成、没有复制 GPL 参考 JS 源码”的表述不准确，已撤回。`PortableV5Backend.java` 与 `V5SigningEndpoint.java` 是该组件的本机 HTTP 适配层，随组件一并以 GPL-3.0-only 条款提供。上游项目、commit、文件摘要、修改说明、完整对应源码和构建入口见仓库根 [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)，完整许可文本见 [LICENSES/GPL-3.0-only.txt](../../LICENSES/GPL-3.0-only.txt)。

算法源码与 TV 侧便携签名器保持同一 GPL-3.0-only 基线（包名适配为 `com.hongguo.sign`），修改算法时须同步两侧并重跑金向量。`tools/build-domestic-signer.py` 使用 JDK 将 `src/com/hongguo/sign/*.java` 编译到 `runtime/sign/domestic-sign.jar`。测试目录中的 `v5-expected.json` 是固定虚构身份的互操作金向量，只用于离线测试，不进入运行时。

离线验证覆盖：

- `native/sign/test/com/hongguo/sign/V5SignerOfflineTest.java`：金向量逐字节比对、SM3/编码、GET/null/空 body 语义与 `PortableV5Backend` 适配。
- `native/sign/test/com/hongguo/sign/V5SigningEndpointOfflineTest.java`：loopback `/sign-v5` 请求校验、固定错误、并发、精确路径与错误签名拒绝。
- `service/tests/test_domestic_signing.py`：Python V5 请求/响应校验、同字节 body、ticket/URL 绑定、凭据不外传与故障不回退；`service/tests/test_device_registration.py` 覆盖候选设备的 V5 `video_model` 探活与身份/会话提交。

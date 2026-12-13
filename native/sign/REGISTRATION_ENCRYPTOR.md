# 独立注册编码叶子

`src/com/hongguo/registration/TtEncryptLeaf.java` 只负责 **JSON UTF-8 → GZIP → 官方 `ttEncrypt`**。它不是注册客户端，不生成/复制设备身份，不读取账号/profile，不调用 metasec，不发 HTTP，也不启动签名服务。

## 已验证环境与边界

- 本机 JDK 11，以 `--release 8` 编译；依赖现有 `runtime/sign/unidbg-sign.jar` 内的 unidbg 0.9.9 / Unicorn2。
- 样本 7.4.7.32 的 `lib/arm64-v8a/libEncryptor.so`，SHA-256：`e8cdc23d52b38509342c8a84a16fe2b18e381064cd41435d166c6436cd9769ca`。
- 创建独立 ARM64 VM，`AndroidResolver(23)`，`JNI_OnLoad` 后调用已注册的 `com/bytedance/frameworks/encryptor/EncryptorUtil.ttEncrypt([BI)[B`。不使用函数地址猜测。
- 这是 Windows JVM 下的 ARM64 emulation，不宣称 Android x86/ARM32 原生运行支持。
- 有效 UTF-8 且长度不超过 1 MiB；调用方负责 JSON 语法与注册 schema。空/非法 UTF-8/超限在 native 前拒绝。
- 实例限制创建线程调用，`close()` 幂等；关闭或跨线程调用拒绝。

## 独立构建

输出路径必须显式指定，推荐 D 盘 case。工具不会运行 native 或网络，不修改正式 signer JAR。

```powershell
python tools/build-tt-encrypt-leaf.py `
  --output D:\codex-work\hongguo-apk-7.4.7.32-20261213\temp\tt-encrypt-leaf\standalone-encoder.jar
```

输出 JAR 仅包含 leaf 类及其内部类，不包含依赖、native 库或测试类。完整运行 classpath = leaf JAR + 现有 `runtime/sign/unidbg-sign.jar`，Windows 以 `;` 分隔。不要为了加入叶子调用 `tools/build-domestic-signer.py`，也不要把输出覆盖成 `domestic-sign.jar` 或 `unidbg-sign.jar`。

## 本地 PC 运行时补件与复验

使用显式本地样本输入，不下载/执行官方应用、不注册设备：

```powershell
python tools/prepare-registration-runtime.py --apk <本地官方7.4.7.32.APK>
# 已独立提取的库也可使用 --library <本地ARM64-libEncryptor.so>，必须匹配上面的固定摘要。
python tools/prepare-registration-runtime.py --check
python tools/verify-registration-encoder.py
```

只安装 `runtime/sign/registration-encoder.jar`、`runtime/capture/registration/libEncryptor.so`
与 `runtime/licenses/registration-encoder.json`；依赖 JAR 和国内 signer 不修改。编译缓存在
`_work/tt-encrypt-leaf-build`，离线验证在 `_work/registration-verification`，不会被 Electron
的 `runtime/**` 资源规则带入安装包。JAR 只含 Java 8 兼容的 leaf 类，固定 ZIP 时间戳。

`prepare_runtime.py` 从 legacy backend 准备新运行时时，要额外传 `--registration-apk` 或
`--registration-library`；若来源已带完整且可校验的注册三件套，则逐文件复制复用。
缺件、ABI/哈希错误、把 signer/测试类混入 leaf、元数据与源码不一致都必须在离线阶段失败。

`bootstrap-runtime.py` 的必需文件清单和 `package-runtime.py` 归档前校验共用同一合同。
补件后旧 `.bootstrap-state.json` 不会伪称已经更新；正常本地归档生成新的 archive、manifest
和逐文件状态，再执行 `python tools/bootstrap-runtime.py --check`。归档不等于上传/发布。

元数据记录官方 APK 的 SHA-256、成员路径、native 与 leaf/dependency 摘要、编译源码摘要，
以及 unidbg 来源和现有 notices 路径。原生库属于上游专有组件，当前未核实再分发许可；
`distributionApproved=false` 只陈述本地未获得/未审核许可，**不是阻止本地兼容转换的认证 gate**，
也不能被改成 true 当作法律批准。实际分发审核由维护者负责。

离线验证使用随包便携 JRE，真实执行固定公开 fixture 的 GZIP roundtrip、两次 JNI 调用、
binary CLI、五类固定错误和生产 `NativeRegistrationEncoder` 子进程封装；不读取账号/profile，
不伪造注册回包、不发 HTTP。报告只包含计数、hash 和布尔状态，不保存设备/签名值。

## 安全 binary CLI

入口类：`com.hongguo.registration.TtEncryptLeaf`。

```text
java -Djava.io.tmpdir=<private-work> -Dorg.slf4j.simpleLogger.defaultLogLevel=off
     -cp <leaf.jar>;<unidbg-sign.jar>
     com.hongguo.registration.TtEncryptLeaf <arm64-libEncryptor.so> <private-emulator-root>
```

- stdin：调用方已经序列化好的 JSON bytes。不能把数据放进命令行参数、环境变量、终端日志。
- stdout：成功时只输出密文 bytes，没有 base64、hex、JSON envelope 或日志。
- stderr：成功为空；失败只有固定 `TT_ENCRYPT_ERROR:<stage>`，退出码 2。阶段为 `ARGS`、`INPUT`、`NATIVE_LOAD`、`NATIVE_ENCODE`、`NATIVE_CLOSE`、`OUTPUT`。
- CLI 丢弃 unidbg/native 的 stdout/stderr 日志。直接 Java API 不全局改 JVM stdio；集成应用应另外配置日志，推荐调用隔离子进程 CLI。
- caller 应给进程设置超时并检查 exit code 后才使用 stdout；不要在 PowerShell 文本 pipeline 中转二进制。使用 `subprocess.run(..., input=body_bytes, capture_output=True, timeout=...)`。
- `java.io.tmpdir` 与 emulator root 放在安装实例自己的数据/临时目录，不能放共享profile或 `%TEMP%`。每个实例独立、成功重用；本叶子不拥有注册状态迁移。

Python 接入示意（示例只含固定公开 fixture，不发请求）：

```python
import json
import os
import subprocess

body = json.dumps({"header": {"fixture": "offline-only"},
                   "magic_tag": "ss_app_log", "_gen_time": 0},
                  ensure_ascii=False, separators=(",", ":")).encode("utf-8")
args = [java, "-Djava.io.tmpdir=" + private_work,
        "-Dorg.slf4j.simpleLogger.defaultLogLevel=off", "-cp",
        os.pathsep.join((leaf_jar, unidbg_jar)),
        "com.hongguo.registration.TtEncryptLeaf", arm64_library, private_root]
result = subprocess.run(args, input=body, capture_output=True, timeout=45)
if result.returncode != 0 or result.stderr or not result.stdout:
    raise RuntimeError("REGISTRATION_ENCODE_FAILED")
ciphertext = result.stdout  # 直接交 HTTP body；不要打印。
```

Native库的来源/许可须沿现有分发审核流程处理。本文不授权把未审核的样本二进制直接加入公开安装包。

## 已完成的离线检查

case 脚本 `D:/codex-work/hongguo-apk-7.4.7.32-20261213/scripts/verify_ttencrypt_leaf.py`：

- 固定公开 76 bytes JSON → GZIP 90 bytes；GZIP 解压回原字节。
- `JNI_OnLoad` 与两次调用真实样本 `ttEncrypt` 均成功；各返回 198 bytes，调用不改调用方输入。
- binary CLI stdout 198 bytes、stderr 0，无原 JSON/日志前缀。
- null/empty/length mismatch/UTF-8/大小/线程归属/关闭后调用拒绝。
- 空stdin、坏UTF-8、超限、缺库、缺参数 CLI 返回 2、stdout 0，stderr仅固定阶段。
- 正式 `unidbg-sign.jar`、`domestic-sign.jar` 前后 SHA-256 不变。

报告：`D:/codex-work/hongguo-apk-7.4.7.32-20261213/reports/tt-encrypt-leaf-verification.json`。

这证明本机 PC leaf 能执行正确入口与编码顺序，**不是单独的注册成功、回包ID有效性、账号登录、取流或设备解码证明**。真实单例注册由独立QA客户端负责，它还必须原子提交有效服务器双ID并验证重启/升级/跳版稳定。

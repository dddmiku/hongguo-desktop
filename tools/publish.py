"""发布独立 PC 客户端及热更新包。

主题：hongguo-desktop Windows 安装包、热更新 ZIP、latest.json 与 SHA256SUMS.txt
的离线预检、草稿续传、上传和公开。

参考来源：tools/build-hot.py 的热更新构建约定、tools/verify-current-release.py
的发布验收流程，以及 2026-12-19 新增的小体积热更新发布要求。

流程：校验安装包与运行时包 → 检查更新说明、Git 状态、分支与提交 →
生成并校验热更新包 → 写入更新清单与校验清单 → 上传草稿资产 → 核对摘要后公开。
旧混合仓库已停止维护；凭据只在内存和 Git 子进程环境中使用，不写入磁盘或日志。

参数与依赖：check/push/release 均需 --installer、--sha256、--source-commit；
依赖 Python 标准库、本地 7-Zip 与 Git。
"""
import argparse
import base64
import copy
import ctypes
from ctypes import wintypes
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
OWNER = "dddmiku"
REPO = OWNER + "/hongguo-desktop"
LEGACY = OWNER + "/hongguo-desktop-releases"
VERSION = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
# 仅供旧 1.9.x 更新器比较与固定文件名使用，不是新客户端版本。
LEGACY_BRIDGE_VERSION = "1.9.15"


def _load_hot_tools():
    spec = importlib.util.spec_from_file_location("hongguo_build_hot", Path(__file__).with_name("build-hot.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_HOT_TOOLS = _load_hot_tools()


def hot_runtime_key(root=None):
    return _HOT_TOOLS.hot_runtime_key(ROOT if root is None else root)


def build_hot_archive(root=None, output=None, version=None):
    return _HOT_TOOLS.build_hot_archive(ROOT if root is None else root, output, version)


def verify_hot_archive(path, expected_version=None, expected_runtime_key=None):
    return _HOT_TOOLS.verify_hot_archive(path, expected_version, expected_runtime_key)


def hot_asset_name(version):
    return "hongguo-hot-%s.zip" % version


def hot_asset_url(version):
    return "https://github.com/%s/releases/download/v%s/%s" % (REPO, version, hot_asset_name(version))

# Paths inside the electron-builder NSIS payload, independent of win-unpacked.
NSIS_PAYLOAD = r"$PLUGINSDIR\app-64.7z"
BUNDLED_DEVICE = r"resources\service\vendor\device-bundled.json"
LICENSE_RESOURCES = {
    r"resources\LICENSES\GPL-3.0-only.txt": Path("LICENSES") / "GPL-3.0-only.txt",
}
REQUIRED_RESOURCES = (
    r"resources\service\gateway.py",
    r"resources\service\catalog_store.py",
    r"resources\service\device_identity.py",
    r"resources\service\device_registration.py",
    r"resources\runtime\python\python.exe",
    r"resources\runtime\ffmpeg.exe",
    r"resources\runtime\jre\bin\java.exe",
    r"resources\runtime\sign\unidbg-sign.jar",
    r"resources\runtime\sign\domestic-sign.jar",
    r"resources\runtime\capture\domestic\libmetasec_ml.so",
    r"resources\runtime\capture\domestic\libc++_shared.so",
    r"resources\runtime\capture\domestic\sdk-metadata.bin",
    r"resources\runtime\capture\fq_oversea\libmetasec_ml.so",
    r"resources\runtime\capture\fq_oversea\libc++_shared.so",
    r"resources\runtime\capture\fq_oversea\ms_16777218.bin",
    r"resources\runtime\sign\registration-encoder.jar",
    r"resources\runtime\capture\registration\libEncryptor.so",
    r"resources\runtime\licenses\registration-encoder.json",
    *LICENSE_RESOURCES,
)


def current_release_notes(path, version):
    """Select exactly one version from the chronological release-notes document."""
    text = Path(path).read_text(encoding="utf-8")
    sections = list(re.finditer(r"(?m)^红果桌面 (?P<version>[0-9]+\.[0-9]+\.[0-9]+) (?=·)", text))
    selected = [index for index, section in enumerate(sections) if section.group("version") == version]
    if len(selected) != 1:
        raise RuntimeError("当前版本更新说明缺失或重复：" + version)
    index = selected[0]
    end = sections[index + 1].start() if index + 1 < len(sections) else len(text)
    return text[sections[index].start():end].strip() + "\n"


def token():
    class Credential(ctypes.Structure):
        _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)), ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]
    native = ctypes.WinDLL("advapi32", use_last_error=True)
    native.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
    native.CredReadW.restype = wintypes.BOOL
    native.CredFree.argtypes = [ctypes.c_void_p]
    for name in ("git:https://github.com", "git:https://x-access-token@github.com"):
        ptr = ctypes.POINTER(Credential)()
        if native.CredReadW(name, 1, 0, ctypes.byref(ptr)):
            try:
                value = ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize).decode("utf-16-le").strip()
                if ":" in value and not value.startswith(("ghp_", "github_pat_")):
                    value = value.rsplit(":", 1)[-1]
                if value:
                    return value
            finally:
                native.CredFree(ptr)
    raise RuntimeError("GitHub 凭据不存在")


def proxy():
    for port in (7897, 7890, 10809):
        try:
            with socket.create_connection(("127.0.0.1", port), .3):
                return "http://127.0.0.1:%d" % port
        except OSError:
            pass
    return None


class UploadStream(io.BytesIO):
    """Avoid a single sendall deadline for a large installer over a slow proxy."""
    def __init__(self, payload):
        super().__init__(payload)
        self.total = len(payload)
        self.reported = 0

    def read(self, size=-1):
        chunk = super().read(size)
        sent = self.tell()
        if self.total >= 16 * 1024 * 1024 and sent - self.reported >= 32 * 1024 * 1024:
            self.reported = sent
            print(json.dumps({"uploadBytesSent": sent, "totalBytes": self.total}), flush=True)
        return chunk


def request(method, url, secret=None, data=None, raw=None, content_type=None):
    headers = {"User-Agent": "hongguo-desktop-publisher", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = content_type or "application/json"
    if raw is not None:
        headers["Content-Length"] = str(len(raw))
        body = UploadStream(raw)
    route = proxy()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": route, "https": route} if route else {}))
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    if secret:
        target = urlsplit(url)
        if target.scheme != "https" or target.netloc not in ("api.github.com", "uploads.github.com"):
            raise ValueError("发布凭据仅用于 GitHub API 和资产上传")
        req.add_unredirected_header("Authorization", "Bearer " + secret)
    attempts = 3 if method == "GET" else 1
    for attempt in range(attempts):
        try:
            with opener.open(req, timeout=240 if raw is not None else 25) as response:
                content = response.read()
                try:
                    return response.status, json.loads(content)
                except ValueError:
                    return response.status, content
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read())
            except ValueError:
                return error.code, {}
        except (OSError, TimeoutError):
            # Retry only reads. An interrupted mutation must be inspected before replay.
            if attempt + 1 == attempts:
                raise
            time.sleep(.5 * (attempt + 1))


def create_repo(secret):
    code, repo = request("GET", "https://api.github.com/repos/" + REPO, secret)
    if code == 404:
        code, repo = request("POST", "https://api.github.com/user/repos", secret, {
            "name": "hongguo-desktop", "description": "独立源码架构的红果桌面播放器 · Electron / React / TypeScript", "private": False, "has_issues": True})
    if code not in (200, 201) or repo.get("private"):
        raise RuntimeError("公开仓库创建或可见性核验失败：HTTP %s" % code)
    print("公开仓库：", repo["html_url"])


def git_auth_env(secret):
    """Authenticate Git directly in its child environment, without account selection or secret files."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    for key in list(env):
        if key.startswith("GIT_TRACE") or key in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_CURL_VERBOSE"):
            env.pop(key)
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    header = "Authorization: Basic " + base64.b64encode(("x-access-token:" + secret).encode()).decode()
    settings = (("credential.helper", ""), ("credential.interactive", "never"),
                ("http.https://github.com/.extraHeader", ""),
                ("http.https://github.com/.extraHeader", header))
    for offset, (key, value) in enumerate(settings):
        env["GIT_CONFIG_KEY_" + str(count + offset)] = key
        env["GIT_CONFIG_VALUE_" + str(count + offset)] = value
    env["GIT_CONFIG_COUNT"] = str(count + len(settings))
    return env


def push_source(secret=None, *, installer=None, sha256=None, source_commit=None):
    preflight(installer, sha256, source_commit)
    if secret is None:
        secret = token()
        create_repo(secret)
    env = git_auth_env(secret)
    route = proxy()
    args = ["-c", "credential.helper="]
    if route:
        args += ["-c", "http.proxy=" + route]
    # Only transfer the approved commit, even if main advances after preflight.
    subprocess.run(["git", *args, "push", "--no-follow-tags", "origin", source_commit + ":refs/heads/main"],
                   cwd=ROOT, env=env, check=True, timeout=180)


def upload(repo, release, asset, secret, expected_digest=None):
    raw = asset.read_bytes()
    if expected_digest is not None and hashlib.sha256(raw).hexdigest() != expected_digest:
        raise RuntimeError("预检后发布资产已变化：" + asset.name)
    url = release["upload_url"].split("{")[0] + "?name=" + asset.name
    started = time.monotonic()
    code, result = request("POST", url, secret, raw=raw, content_type="application/octet-stream")
    if code not in (200, 201) or result.get("size") != len(raw):
        raise RuntimeError("上传资产失败：%s HTTP %s" % (asset.name, code))
    if result.get("digest") and result["digest"] != "sha256:" + hashlib.sha256(raw).hexdigest():
        raise RuntimeError("上传资产摘要不符：" + asset.name)
    elapsed = max(.001, time.monotonic() - started)
    print("已上传：", asset.name, len(raw), "bytes", "%.1fs %.2f MiB/s" % (elapsed, len(raw) / 1048576 / elapsed), flush=True)
    return result


def _reject_extra_assets(assets, expected_names):
    """A resumed draft may include documentation, but no other delivery files."""
    for asset in assets:
        name = asset["name"]
        if name in expected_names:
            continue
        lower = name.casefold().rstrip(" .")
        if (lower.endswith((".exe", ".msi", ".msix", ".appx", ".apk", ".apks", ".xapk", ".aab",
                            ".blockmap", ".zip", ".7z", ".rar", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".zst"))
                or lower == "releases"
                or re.search(r"(?:^|[._-])(?:latest|updates?|appcast|feed|manifest|versions?|releases?)"
                             r"(?:[._-].*)?\.(?:json|ya?ml|xml)$", lower)
                or re.search(r"(?:^|[._-])(?:(?:sha-?(?:1|224|256|384|512)|md5)(?:[-_]?sums?)?|checksums?)"
                             r"(?:$|[._-].*\.(?:txt|asc|sig|json)$|\.(?:txt|asc|sig|json)$)", lower)):
            raise RuntimeError("草稿存在额外的安装包、归档、更新清单或校验文件，请核对后重试")


def _draft_release(repo, release_id, tag, secret, expected_names):
    """Read the current state before touching assets; never turn a public release back into a draft."""
    code, release = request("GET", "https://api.github.com/repos/%s/releases/%s" % (repo, release_id), secret)
    if code != 200 or release.get("id") != release_id or release.get("tag_name") != tag:
        raise RuntimeError("无法核对发布草稿，停止修改资产")
    if release.get("draft") is not True:
        raise RuntimeError("该版本已经公开，拒绝覆盖，请递增版本号")
    _reject_extra_assets(release.get("assets", []), expected_names)
    return release


def _asset_matches(remote, local, expected_digest=None):
    # Size alone cannot prove that a previous interrupted upload belongs to this build.
    return (remote.get("state", "uploaded") == "uploaded"
            and remote.get("size") == local.stat().st_size
            and remote.get("digest") == "sha256:" + (expected_digest or _sha256(local)))


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _archive(operation, kind, path, *members, stdout=subprocess.PIPE):
    """Use 7-Zip's archive parser. Never run the installer or unpack arbitrary paths."""
    tool = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip/7z.exe"
    if not tool.is_file():
        tool = next((ROOT / "_work/builder-cache").glob("7zip@*/7zip-win-x64-*/bin/7za.exe"), None)
    if not tool:
        raise RuntimeError("缺少本地 7-Zip，无法核验安装包")
    flags = ["-slt", "-ba"] if operation == "l" else ["-so"]
    try:
        return subprocess.run([str(tool), operation, "-t" + kind, "-bd", "-spd", "-sccUTF-8", *flags,
                               str(path), *members], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stdout,
                              stderr=subprocess.DEVNULL, check=True, timeout=180).stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("安装包内容读取失败，停止发布") from None


def _member_sizes(kind, path, *members):
    listing = _archive("l", kind, path, *members).decode("utf-8", errors="replace")
    sizes = {}
    for record in re.split(r"\r?\n\r?\n", listing):
        fields = dict(line.split(" = ", 1) for line in record.splitlines() if " = " in line)
        name = fields.get("Path", "").replace("/", "\\").casefold()
        if not name:
            continue
        if name in sizes or not fields.get("Size", "").isdecimal():
            raise RuntimeError("安装包内存在重复或无效条目，停止发布")
        sizes[name] = int(fields["Size"])
    return {name: sizes.get(name.casefold(), 0) for name in members}


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate field")
    return fields


def verify_installer(installer):
    """Check the actual nested payload, keeping device metadata in memory only."""
    size = _member_sizes("nsis", installer, NSIS_PAYLOAD)[NSIS_PAYLOAD]
    if not size:
        raise RuntimeError("安装包缺少 x64 应用归档")
    work = ROOT / "_work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="publisher-check-", dir=work) as folder:
        payload = Path(folder) / "app-64.7z"
        with payload.open("xb") as stream:
            _archive("x", "nsis", installer, NSIS_PAYLOAD, stdout=stream)
        if payload.stat().st_size != size:
            raise RuntimeError("安装包内的应用归档大小不符")
        sizes = _member_sizes("7z", payload, BUNDLED_DEVICE, *REQUIRED_RESOURCES)
        if not 0 < sizes[BUNDLED_DEVICE] <= 4096:
            raise RuntimeError("安装包内设备配置缺失或大小异常")
        raw = _archive("x", "7z", payload, BUNDLED_DEVICE)
        try:
            config = json.loads(raw, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            raise RuntimeError("安装包内设备配置无效") from None
        if (len(raw) != sizes[BUNDLED_DEVICE] or not isinstance(config, dict)
                or config.get("registered") is not False or set(config) - {"registered", "source"}
                or ("source" in config and config["source"] != "per-install-registration-required")):
            raise RuntimeError("安装包内设备配置含共享身份或未知字段，停止发布")
        missing = sum(not sizes[name] for name in REQUIRED_RESOURCES)
        if missing:
            raise RuntimeError(f"安装包内有 {missing} 个必需运行时文件缺失或为空，停止发布")
        for packaged_name, source_path in LICENSE_RESOURCES.items():
            try:
                expected = (ROOT / source_path).read_bytes()
            except OSError:
                raise RuntimeError("仓库根的许可文件缺失，停止发布") from None
            if not expected:
                raise RuntimeError("仓库根的许可文件为空，停止发布")
            if _archive("x", "7z", payload, packaged_name) != expected:
                raise RuntimeError("安装包内的许可文件与仓库根文件不一致，停止发布")


def verified_ci_installer():
    """Return one exact path for upload-artifact only after checking the NSIS payload."""
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", VERSION):
        raise RuntimeError("安装包版本格式无效")
    installer = ROOT / "release" / f"hongguo-{VERSION}-setup.exe"
    if not installer.is_file() or not installer.stat().st_size:
        raise RuntimeError("当前版本安装包缺失或为空")
    verify_installer(installer)
    return installer


def verify_runtime_archive(manifest, archive):
    """Require the local runtime payload to match its published manifest before release."""
    expected_digest = manifest.get("sha256")
    expected_size = manifest.get("size")
    if not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_digest):
        raise RuntimeError("运行时清单缺少合法的 SHA-256，停止发布")
    if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size <= 0:
        raise RuntimeError("运行时清单缺少合法的文件大小，停止发布")
    if not archive.is_file():
        raise RuntimeError("可重建运行时尚未归档")
    actual_size = archive.stat().st_size
    if actual_size != expected_size:
        raise RuntimeError("本地运行时 ZIP 大小与清单不符，停止发布")
    if _sha256(archive) != expected_digest.lower():
        raise RuntimeError("本地运行时 ZIP 摘要与清单不符，停止发布")


def _find_release(repo, tag, secret):
    code, release = request("GET", "https://api.github.com/repos/%s/releases/tags/%s" % (repo, tag), secret)
    if code == 200:
        return release
    if code != 404:
        raise RuntimeError("发布版本查询失败")
    # GitHub's tag endpoint returns 404 for drafts, including authenticated owners.
    # The authenticated release listing includes them and avoids duplicate creation.
    for page in range(1, 11):
        code, releases = request("GET", "https://api.github.com/repos/%s/releases?per_page=100&page=%s" % (repo, page), secret)
        if code != 200 or not isinstance(releases, list):
            raise RuntimeError("无法核对已有发布草稿")
        found = [item for item in releases if item.get("tag_name") == tag]
        if len(found) > 1:
            raise RuntimeError("同版本存在多个发布，停止修改")
        if found:
            return found[0]
        if len(releases) < 100:
            return None
    raise RuntimeError("发布列表过长，无法确定版本是否已存在")


def _require_pushed_source(repo, source_commit, secret):
    code, main = request("GET", "https://api.github.com/repos/" + repo + "/branches/main", secret)
    if code != 200 or main.get("commit", {}).get("sha") != source_commit:
        raise RuntimeError("最终源码尚未推送至 main，停止发布")


def resolve_tag_commit(repo, ref, secret):
    """Resolve an existing tag without replacing its annotation or signature."""
    seen = set()
    for _ in range(8):
        obj = ref.get("object") if isinstance(ref, dict) else None
        if not isinstance(obj, dict) or not re.fullmatch(r"[0-9a-f]{40}", str(obj.get("sha", ""))):
            raise RuntimeError("已有源码标签对象无效")
        if obj.get("type") == "commit":
            return obj["sha"]
        if obj.get("type") != "tag" or obj["sha"] in seen:
            raise RuntimeError("已有源码标签未指向提交")
        seen.add(obj["sha"])
        code, ref = request("GET", "https://api.github.com/repos/%s/git/tags/%s" % (repo, obj["sha"]), secret)
        if code != 200:
            raise RuntimeError("无法核对附注源码标签")
    raise RuntimeError("附注源码标签层级过深")


def _align_draft_tag(repo, release, tag, source_commit, secret, expected_names):
    """An unpublished replacement must expose the same source as its final installer."""
    base = "https://api.github.com/repos/" + repo
    _require_pushed_source(repo, source_commit, secret)
    code, ref = request("GET", base + "/git/ref/tags/" + tag, secret)
    if code == 200:
        old = ref.get("object", {})
        actual_commit = resolve_tag_commit(repo, ref, secret)
        if actual_commit != source_commit:
            if old.get("type") != "commit":
                raise RuntimeError("已有附注标签与最终源码不同，拒绝重写标签")
            _draft_release(repo, release["id"], tag, secret, expected_names)
            code, ref = request("PATCH", base + "/git/refs/tags/" + tag, secret,
                                {"sha": source_commit, "force": True})
            if code != 200 or ref.get("object", {}).get("sha") != source_commit:
                raise RuntimeError("草稿标签未能对齐最终源码")
            print("草稿源码标签已对齐：", old.get("sha", "")[:8], "->", source_commit[:8])
    elif code != 404:
        raise RuntimeError("无法核对草稿源码标签")
    _draft_release(repo, release["id"], tag, secret, expected_names)
    return source_commit


def make_release(repo, assets, notes, secret, version=None, title=None, source_commit=None, expected_digests=None):
    version = version or VERSION
    tag = "v" + version
    expected_names = {asset.name for asset in assets}
    if len(expected_names) != len(assets):
        raise RuntimeError("发布资产存在重复文件名")
    for asset in assets:
        if not asset.is_file():
            raise RuntimeError("发布资产缺失：" + asset.name)
    if expected_digests is None:
        expected_digests = {asset.name: _sha256(asset) for asset in assets}
    if source_commit:
        _require_pushed_source(repo, source_commit, secret)
    existing = _find_release(repo, tag, secret)
    if existing is not None:
        if existing.get("draft") is not True:
            raise RuntimeError("该版本已经发布，拒绝覆盖，请递增版本号")
        release = existing
        print("继续尚未公开的草稿：", tag)
    else:
        code, metadata = request("GET", "https://api.github.com/repos/" + repo, secret)
        if code != 200:
            raise RuntimeError("无法查询发布仓库分支")
        code, release = request("POST", "https://api.github.com/repos/%s/releases" % repo, secret, {
            "tag_name": tag, "target_commitish": metadata.get("default_branch") or "main",
            "name": title or "红果桌面 " + version, "body": notes, "draft": True, "prerelease": False})
        if code != 201:
            raise RuntimeError("无法创建发布草稿：HTTP %s" % code)
    _reject_extra_assets(release.get("assets", []), expected_names)
    for asset in assets:
        digest = expected_digests[asset.name]
        release = _draft_release(repo, release["id"], tag, secret, expected_names)
        same = [remote for remote in release.get("assets", []) if remote.get("name") == asset.name]
        if len(same) == 1 and _asset_matches(same[0], asset, digest):
            print("已复用通过摘要校验的草稿资产：", asset.name)
            continue
        for remote in same:
            _draft_release(repo, release["id"], tag, secret, expected_names)
            code, _ = request("DELETE", "https://api.github.com/repos/%s/releases/assets/%s" % (repo, remote["id"]), secret)
            if code != 204:
                raise RuntimeError("无法替换草稿资产：" + asset.name)
        release = _draft_release(repo, release["id"], tag, secret, expected_names)
        upload(repo, release, asset, secret, digest)
    release = _draft_release(repo, release["id"], tag, secret, expected_names)
    for asset in assets:
        uploaded = next((remote for remote in release.get("assets", []) if remote.get("name") == asset.name), None)
        # GitHub returns digest for release assets; no digest means this draft cannot be called verified.
        if uploaded is None or not _asset_matches(uploaded, asset, expected_digests[asset.name]):
            raise RuntimeError("草稿资产尚未校验完整，保留草稿供重试：" + asset.name)
    metadata = {"draft": False, "make_latest": "true", "name": title or "红果桌面 " + version,
                "body": notes, "prerelease": False}
    if source_commit:
        metadata["target_commitish"] = _align_draft_tag(repo, release, tag, source_commit, secret, expected_names)
    code, result = request("PATCH", "https://api.github.com/repos/%s/releases/%s" % (repo, release["id"]), secret, metadata)
    if code != 200:
        raise RuntimeError("无法公开发布草稿")
    print("已发布：", result["html_url"])
    return result


def legacy_feed(secret):
    code, latest = request("GET", "https://api.github.com/repos/%s/releases/latest" % LEGACY, secret)
    if code != 200:
        raise RuntimeError("无法读取旧客户端平台配置")
    asset = next((a for a in latest.get("assets", []) if a["name"] == "latest.json"), None)
    if not asset:
        raise RuntimeError("旧平台配置缺失，停止迁移发布")
    code, feed = request("GET", asset["browser_download_url"])
    if code != 200:
        raise RuntimeError("旧平台配置读取失败")
    if isinstance(feed, bytes):
        feed = json.loads(feed)
    return feed


def preflight(installer, sha256, source_commit):
    """Local checks shared by check, push and release. No credential or network access."""
    if not installer:
        raise RuntimeError("请用 --installer 明确指定已验收的安装包")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", sha256 or ""):
        raise RuntimeError("请用 --sha256 指定已验收安装包的 SHA-256")
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit or ""):
        raise RuntimeError("请用 --source-commit 指定构建时的完整 Git 提交号")
    installer = Path(installer).resolve()
    if installer.name != "hongguo-%s-setup.exe" % VERSION:
        raise RuntimeError("安装包文件名与当前版本不符")
    if not installer.is_file() or installer.stat().st_size <= 0:
        raise RuntimeError("安装包缺失或为空")
    if _sha256(installer) != sha256.lower():
        raise RuntimeError("安装包摘要与验收记录不符")
    digests = {installer.name: sha256.lower()}
    assets = [installer]
    runtime_manifest = json.loads((ROOT / "runtime-manifest.json").read_text(encoding="utf-8"))
    if runtime_manifest["version"] == VERSION:
        archive = installer.parent / "runtime-win-x64.zip"
        verify_runtime_archive(runtime_manifest, archive)
        assets.append(archive)
        digests[archive.name] = runtime_manifest["sha256"].lower()
    verify_installer(installer)
    # 7-Zip opens the installer separately for listing and extraction. Ensure
    # the examined file still matches the approved digest before any writes.
    if _sha256(installer) != digests[installer.name]:
        raise RuntimeError("安装包摘要与验收记录不符，预检期间文件已变化")
    notes = current_release_notes(ROOT / "docs/release-notes.md", VERSION)
    if subprocess.check_output(["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=all",
                                "--ignore-submodules=none"], cwd=ROOT).strip():
        raise RuntimeError("源码包含未提交改动或未跟踪文件，请先审查并提交")
    if subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip() != "main":
        raise RuntimeError("当前分支不是 main，停止发布")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != source_commit:
        raise RuntimeError("构建提交与当前 HEAD 不符")
    hot_output = installer.parent / hot_asset_name(VERSION)
    hot = build_hot_archive(ROOT, hot_output, VERSION)
    verify_hot_archive(hot_output, expected_version=VERSION, expected_runtime_key=hot["runtimeKey"])
    if _sha256(hot_output) != hot["sha256"]:
        raise RuntimeError("热更新包在构建后发生变化")
    assets.insert(1, hot_output)
    digests[hot_output.name] = hot["sha256"]
    return assets, digests, notes


def publish(secret=None, legacy=False, *, installer=None, sha256=None, source_commit=None):
    if legacy:
        raise RuntimeError("hongguo-desktop-releases 已于 2026-11-07 停止维护；常规更新仅发布 PC 新仓库")
    assets, digests, notes = preflight(installer, sha256, source_commit)
    installer = assets[0]
    out = installer.parent
    digest = digests[installer.name]
    hot_asset = next((asset for asset in assets if asset.name == hot_asset_name(VERSION)), None)
    if hot_asset is None:
        raise RuntimeError("热更新包未加入发布资产")
    hot_manifest = verify_hot_archive(hot_asset, expected_version=VERSION)
    platforms = {}
    platforms["windows-x86_64"] = {"version": VERSION, "sha256": digest, "size": installer.stat().st_size,
        "url": "https://github.com/%s/releases/download/v%s/%s" % (REPO, VERSION, installer.name),
        "runtimeKey": hot_manifest["runtimeKey"],
        "hot": {"protocol": hot_manifest["protocol"], "version": VERSION,
                "url": hot_asset_url(VERSION), "sha256": digests[hot_asset.name],
                "size": hot_asset.stat().st_size}}
    feed = {"version": VERSION, "sha256": digest, "notes": notes, "platforms": platforms,
            "migration": {"repository": "https://github.com/" + REPO, "preservesLegacyData": True}}
    latest = out / "latest.json"
    latest.write_text(json.dumps(feed, ensure_ascii=False, indent=2), encoding="utf-8")
    checksums = out / "SHA256SUMS.txt"
    checksums.write_text("\n".join(digests[a.name] + "  " + a.name for a in assets), encoding="utf-8")
    for metadata in (latest, checksums):
        digests[metadata.name] = _sha256(metadata)
    if secret is None:
        secret = token()
    make_release(REPO, [*assets, latest, checksums], notes, secret, source_commit=source_commit,
                 expected_digests=digests)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "create", "push", "release", "legacy"],
                        help="check 仅执行离线预检。check、push、release 均要求以下三个参数")
    parser.add_argument("--installer", type=Path, help="已验收安装包的完整路径，发布清单写入同目录")
    parser.add_argument("--sha256", help="验收记录的安装包 SHA-256")
    parser.add_argument("--source-commit", help="构建时的完整 Git 提交号")
    args = parser.parse_args(argv)
    candidate = dict(installer=args.installer, sha256=args.sha256, source_commit=args.source_commit)
    if args.action == "check":
        preflight(**candidate)
        print("离线发布预检通过", VERSION)
    elif args.action == "create":
        create_repo(token())
    elif args.action == "push":
        push_source(**candidate)
    else:
        publish(legacy=args.action == "legacy", **candidate)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None

"""红果免费短剧官方 Android App 播放线路追踪器

主题/目标：
    追踪官方包 `com.phoenix.read` 的播放主机、播放接口路径、播放 AB 键与版本画像，
    并与 `hongguo-desktop/service/api-runtime.json` 做只读差异比较。默认只生成安全摘要，
    不修改清单、不提交仓库、不输出凭据或完整 APK 内容。

参考来源（2026-12-26，Asia/Shanghai）：
    - 腾讯应用宝公开详情页：https://sj.qq.com/appdetail/com.phoenix.read
    - 小米应用商店公开详情页：https://app.mi.com/details?id=com.phoenix.read
      两处当日均显示版本 `7.5.1.32`（应用宝 md5
      `3EB647F5293FFF112E701AC371F7B20A`，大小 165224921 字节）。
    - 已下载官方 APK：`_hongguo_official/7.5.1.32/hongguo-7.5.1.32.apk`
      SHA-256 `BA08662DD6D9A4C763699FB2C76C757414AB30B7BB6073CEEC7C8FC4621E9891`。
    - 官方签名证书 SHA-256：`1fe01f1425c72dc1cd158e05cb696cb9fc17259a70f9d233fc48e8e42e6510ec`。

完整流程：
    1) 可选：读取腾讯应用宝公开页面，解析 `__NEXT_DATA__`，定位 `pkg_name=com.phoenix.read`
       的版本、md5、大小与下载地址。
    2) 可选：把官方 APK 下载到 `--download-dir`（先写同目录 `.partial`，校验大小/md5 后原子替换）。
    3) 用 `aapt` 读取 APK 包名、versionCode、versionName；用 `apksigner` 验证签名并核对
       官方证书 SHA-256。
    4) 只读扫描 `classes*.dex` 的 DEX string table，提取 fqnovel/snssdk 主机、
       `/novel/player/...` 与 `/reading/bookapi/video_tab/...` 路径、播放 AB 键。
    5) 读取 `service/api-runtime.json`，比较版本、主机、路径模板和 AB 键。
    6) 输出安全摘要 JSON 到 stdout，并写入 `--output`（默认本目录 `official-route-summary.json`）。

参数与依赖：
    --apk PATH          离线分析已下载 APK；与 --download-dir 互斥。
    --query-latest      查询腾讯应用宝公开页；可与 --apk 组合做版本对照。
    --download-dir DIR  查询并下载最新版到 DIR；不能与 --apk 同用。
    --output PATH       摘要 JSON 路径；默认脚本目录下 official-route-summary.json。
    --manifest PATH     默认 `../hongguo-desktop/service/api-runtime.json`（相对仓库根）。
    --aapt PATH         `aapt`/`aapt.exe`；未指定时自动搜索 Android SDK build-tools。
    --apksigner PATH    `apksigner`/`apksigner.bat`；未指定时自动搜索。
    --timeout SECONDS   页面/下载网络超时，默认 30。
    依赖 Python 3.10+、Android SDK build-tools 的 aapt 与 apksigner；查询/下载需要网络。
    不使用 `%TEMP%`，不读取账号或设备凭据；所有测试产物应放 `_work/official-route-tracker/`。
"""
from __future__ import annotations

import argparse
import array
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from typing import Any, Iterable
from urllib.parse import unquote, urlsplit
import urllib.request
import zipfile


APP_PACKAGE = "com.phoenix.read"
STORE_PAGE_URL = "https://sj.qq.com/appdetail/com.phoenix.read"
DOWNLOAD_BASE_URL = "https://imtt.dd.qq.com/16891/apk/{md5}.apk"
DEFAULT_EXPECTED_CERT_SHA256 = "1fe01f1425c72dc1cd158e05cb696cb9fc17259a70f9d233fc48e8e42e6510ec"
REQUIRED_AB_KEYS = (
    "video_player_api_dr_scene",
    "video_player_api_drm_auth",
)
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "official-route-summary.json"
DEFAULT_MANIFEST = Path(__file__).resolve().parents[1] / "service" / "api-runtime.json"
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_APK_BYTES = 512 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131 Safari/537.36"
)

HOST_RE = re.compile(
    r"(?i)(?<![a-z0-9.-])"
    r"(?:(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+)?"
    r"(?:fqnovel\.com|snssdk\.com)"
    r"(?![a-z0-9.-])"
)
PLAYBACK_PATH_RE = re.compile(
    r"/(?:novel/player|reading/bookapi/video_tab)/[A-Za-z0-9_./:{}-]{1,200}"
)
PLAYBACK_HOST_RE = re.compile(
    r"(?i)^(?:api\d*(?:-normal)?(?:-[a-z0-9]+)*|reading(?:-[a-z0-9]+)?|novel)"
    r"\.(?:fqnovel\.com|snssdk\.com)$"
)
AB_TOKEN_RE = re.compile(r"(?:^|_)ab(?:config|test|result|image|text|topic)?(?:_|$)")
AB_KEY_RE = re.compile(r"[a-z][a-z0-9_]{3,120}")
HEX_MD5_RE = re.compile(r"[0-9a-fA-F]{32}")
HEX_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
CERT_LINE_RE = re.compile(
    r"Signer #\d+ certificate SHA-256 digest:\s*([0-9a-fA-F:]+)"
)
PACKAGE_LINE_RE = re.compile(
    r"^package: name='([^']+)' versionCode='([^']*)' versionName='([^']*)'"
)
NEXT_DATA_RE = re.compile(
    r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S
)


class ToolError(RuntimeError):
    """Safe, user-facing failure without echoing upstream or tool output."""


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _norm_digest(value: str) -> str:
    return value.strip().replace(":", "").lower()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md5_file(path: Path) -> str:
    digest = hashlib.md5()  # noqa: S324 - public APK digest, not authentication
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sdk_roots() -> list[Path]:
    roots: list[Path] = []
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(name)
        if value:
            roots.append(Path(value))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Android" / "Sdk")
    roots.append(Path.home() / "AppData" / "Local" / "Android" / "Sdk")
    return list(dict.fromkeys(root for root in roots if root.is_dir()))


def _find_sdk_tool(name: str) -> Path:
    suffix = ".exe" if os.name == "nt" and name == "aapt" else ""
    if os.name == "nt" and name == "apksigner":
        suffix = ".bat"
    direct = Path(name + suffix)
    if direct.is_file():
        return direct.resolve()
    for root in _sdk_roots():
        build_tools = root / "build-tools"
        if not build_tools.is_dir():
            continue
        versions = sorted(
            (entry for entry in build_tools.iterdir() if entry.is_dir()),
            key=lambda entry: tuple(int(x) for x in re.findall(r"\d+", entry.name)),
            reverse=True,
        )
        for version in versions:
            candidate = version / (name + suffix)
            if candidate.is_file():
                return candidate.resolve()
    raise ToolError(f"未找到 Android SDK 工具：{name}")


def _run_tool(tool: Path, args: list[str], timeout: int = 90) -> subprocess.CompletedProcess[str]:
    try:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        return subprocess.run(
            [str(tool), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, TypeError, subprocess.SubprocessError) as error:
        raise ToolError(f"无法运行工具：{tool.name}") from error


def _apk_metadata(apk: Path, aapt: Path) -> dict[str, str]:
    result = _run_tool(aapt, ["dump", "badging", str(apk)])
    if result.returncode != 0:
        raise ToolError("aapt 读取 APK 元数据失败")
    for line in result.stdout.splitlines():
        match = PACKAGE_LINE_RE.match(line)
        if match:
            package, version_code, version_name = match.groups()
            return {
                "packageName": package,
                "versionCode": version_code,
                "versionName": version_name,
            }
    raise ToolError("APK 元数据缺少 package/version 字段")


def _verify_signature(apk: Path, apksigner: Path) -> dict[str, Any]:
    result = _run_tool(apksigner, ["verify", "--print-certs", str(apk)])
    if result.returncode != 0:
        raise ToolError("apksigner 签名校验失败")
    digests = [
        _norm_digest(match.group(1))
        for match in CERT_LINE_RE.finditer(result.stdout)
    ]
    digests = [item for item in digests if HEX_SHA256_RE.fullmatch(item)]
    if len(digests) != 1:
        raise ToolError("apksigner 未返回唯一签名证书摘要")
    expected = _norm_digest(DEFAULT_EXPECTED_CERT_SHA256)
    matches = digests[0] == expected
    if not matches:
        raise ToolError("APK 签名证书与官方证书不一致")
    return {
        "verified": True,
        "certSha256": digests[0],
        "expectedCertSha256": expected,
        "matchesOfficial": True,
    }


def _read_uleb128(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(5):
        if offset >= len(data):
            raise ValueError("ULEB128 越界")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
    raise ValueError("ULEB128 过长")


def _normalize_text(raw: bytes) -> str:
    text = raw.decode("utf-8", "ignore")
    if "%" in text or "\\u002f" in text.lower() or "\\/" in text:
        text = text.replace("\\/", "/")
        text = re.sub(r"\\u002f", "/", text, flags=re.I)
        for _ in range(3):
            decoded = unquote(text)
            if decoded == text:
                break
            text = decoded
    return text


def _is_ab_key(value: str) -> bool:
    if not AB_KEY_RE.fullmatch(value):
        return False
    if value.startswith("video_player_api_"):
        return True
    return bool(
        AB_TOKEN_RE.search(value)
        and any(token in value for token in ("video", "player", "shortvideo", "playlet", "live"))
    )


def _scan_dex(apk: Path) -> dict[str, Any]:
    hosts: set[str] = set()
    paths: set[str] = set()
    ab_keys: set[str] = set()
    dex_files = 0
    strings = 0
    with zipfile.ZipFile(apk) as archive:
        names = sorted(
            (
                name
                for name in archive.namelist()
                if re.fullmatch(r"classes\d*\.dex", name)
            ),
            key=lambda name: (len(name), name),
        )
        for name in names:
            data = archive.read(name)
            if len(data) < 112 or not data.startswith(b"dex\n"):
                continue
            dex_files += 1
            string_count, string_offset = struct.unpack_from("<II", data, 56)
            end = string_offset + string_count * 4
            if end > len(data):
                raise ToolError(f"DEX string table 越界：{name}")
            offsets = array.array("I")
            offsets.frombytes(data[string_offset:end])
            if sys.byteorder != "little":
                offsets.byteswap()
            for string_start in offsets:
                strings += 1
                try:
                    _, data_start = _read_uleb128(data, string_start)
                except ValueError:
                    continue
                data_end = data.find(b"\x00", data_start)
                if data_end < 0:
                    continue
                raw = data[data_start:data_end]
                lower = raw.lower()
                wants_host = (
                    b"fqnovel.com" in lower
                    or b"snssdk.com" in lower
                    or b"%2f" in lower
                    or b"fqnovel" in lower
                    or b"snssdk" in lower
                )
                wants_path = b"/novel/player" in lower or b"/reading/bookapi/video_tab" in lower
                wants_ab = b"video_player_api_" in raw or b"ab" in lower
                if not (wants_host or wants_path or wants_ab):
                    continue
                text = _normalize_text(raw)
                if wants_host:
                    for match in HOST_RE.finditer(text):
                        hosts.add(match.group(0).rstrip(".").lower())
                if wants_path:
                    for match in PLAYBACK_PATH_RE.finditer(text):
                        paths.add(match.group(0).rstrip("."))
                if wants_ab:
                    if _is_ab_key(text):
                        ab_keys.add(text)
    return {
        "dexFilesScanned": dex_files,
        "stringsScanned": strings,
        "hosts": sorted(hosts),
        "playbackHostCandidates": sorted(
            host for host in hosts if PLAYBACK_HOST_RE.fullmatch(host)
        ),
        "paths": sorted(paths),
        "abKeys": sorted(ab_keys),
        "requiredAbKeys": {
            key: key in ab_keys for key in REQUIRED_AB_KEYS
        },
    }


def _fetch_page(url: str, timeout: int) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "identity",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if int(getattr(response, "status", 0)) != 200:
                raise ToolError("应用宝公开页返回异常状态")
            raw = response.read(MAX_PAGE_BYTES + 1)
    except ToolError:
        raise
    except Exception as error:
        raise ToolError("读取应用宝公开页失败") from error
    if len(raw) > MAX_PAGE_BYTES:
        raise ToolError("应用宝公开页超过大小限制")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ToolError("应用宝公开页编码异常") from error


def _walk_dicts(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def _allowed_download_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    official = (
        host == "qq.com"
        or host.endswith(".qq.com")
        or host == "myapp.com"
        or host.endswith(".myapp.com")
        or host == "tfogc.com"
        or host.endswith(".tfogc.com")
    )
    cdn_port = host.endswith(".tfogc.com") and port is not None and 1 <= port <= 65535
    return (
        parsed.scheme == "https"
        and not parsed.username
        and not parsed.password
        and (port is None or port == 443 or cdn_port)
        and official
    )


def query_latest_store(timeout: int) -> dict[str, Any]:
    html = _fetch_page(STORE_PAGE_URL, timeout)
    match = NEXT_DATA_RE.search(html)
    if not match:
        raise ToolError("应用宝页面缺少 __NEXT_DATA__")
    try:
        root = json.loads(match.group(1))
    except json.JSONDecodeError as error:
        raise ToolError("应用宝页面 JSON 解析失败") from error
    candidates: list[dict[str, Any]] = []
    for node in _walk_dicts(root):
        if node.get("pkg_name") != APP_PACKAGE:
            continue
        md5 = str(node.get("md_5") or node.get("md5") or "").strip()
        version = str(node.get("version_name") or "").strip()
        try:
            size = int(node.get("apk_size") or 0)
        except (TypeError, ValueError):
            size = 0
        if not HEX_MD5_RE.fullmatch(md5) or not version or size <= 0:
            continue
        update_time = node.get("update_time")
        try:
            update_time = int(update_time or 0)
        except (TypeError, ValueError):
            update_time = 0
        candidates.append(
            {
                "versionName": version,
                "md5": md5.lower(),
                "apkSize": size,
                "updateTime": update_time,
                "downloadUrl": str(node.get("download_url") or "").strip(),
                "apkUrl": str(node.get("apk_url") or "").strip(),
            }
        )
    if not candidates:
        raise ToolError("应用宝页面未找到可核对的官方 APK 条目")
    chosen = max(
        candidates,
        key=lambda item: (_version_tuple(item["versionName"]), item["updateTime"]),
    )
    urls: list[str] = []
    for candidate in (chosen["downloadUrl"], chosen["apkUrl"]):
        if candidate and _allowed_download_url(candidate) and candidate not in urls:
            urls.append(candidate)
    constructed = DOWNLOAD_BASE_URL.format(md5=chosen["md5"].upper())
    if constructed not in urls:
        urls.append(constructed)
    return {
        "store": "Tencent Yingyongbao",
        "pageUrl": STORE_PAGE_URL,
        "queriedAt": _utc_now(),
        "packageName": APP_PACKAGE,
        "versionName": chosen["versionName"],
        "md5": chosen["md5"],
        "apkSize": chosen["apkSize"],
        "updateTime": chosen["updateTime"],
        "downloadUrl": urls[0],
        "downloadUrlCandidates": urls,
    }


def _download_apk(
    store: dict[str, Any],
    download_dir: Path,
    timeout: int,
) -> tuple[Path, bool]:
    version = re.sub(r"[^0-9A-Za-z._-]", "_", store["versionName"])
    target = download_dir / f"hongguo-{version}.apk"
    download_dir.mkdir(parents=True, exist_ok=True)
    expected_size = int(store["apkSize"])
    expected_md5 = str(store["md5"]).lower()
    if target.exists():
        if (
            target.is_file()
            and target.stat().st_size == expected_size
            and _md5_file(target) == expected_md5
        ):
            return target, False
        raise ToolError("下载目录已有同名但摘要不一致的 APK，请更换目录或自行处理该文件")
    partial = target.with_suffix(target.suffix + ".partial")
    last_error: Exception | None = None
    for url in store["downloadUrlCandidates"]:
        if not _allowed_download_url(url):
            continue
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/octet-stream",
                "Accept-Encoding": "identity",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                final_url = response.geturl()
                if not _allowed_download_url(final_url):
                    raise ToolError("下载重定向到非腾讯官方域名")
                if int(getattr(response, "status", 0)) != 200:
                    raise ToolError("下载响应状态异常")
                total = 0
                with partial.open("wb") as stream:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > expected_size or total > MAX_APK_BYTES:
                            raise ToolError("下载文件超过预期大小")
                        stream.write(chunk)
            if total != expected_size:
                raise ToolError("下载文件大小与公开页不一致")
            if _md5_file(partial) != expected_md5:
                raise ToolError("下载文件 md5 与公开页不一致")
            os.replace(partial, target)
            return target, True
        except ToolError as error:
            last_error = error
        except Exception as error:
            last_error = error
        finally:
            try:
                partial.unlink(missing_ok=True)
            except OSError:
                pass
    raise ToolError("官方 APK 下载失败或校验失败") from last_error


def _path_template_regex(path: str) -> re.Pattern[str]:
    # Official paths are observed both with and without a trailing slash.
    normalized = path[:-1] if path.endswith("/") else path
    escaped = re.escape(normalized)
    escaped = re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", "[^/]+", escaped)
    escaped = re.sub(r"\\\{[A-Za-z_][A-Za-z0-9_]*\\\}", "[^/]+", escaped)
    return re.compile(escaped + "/?")


def _manifest_summary(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"available": False, "path": manifest_path.name}
    try:
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ToolError("读取 service/api-runtime.json 失败") from error
    if not isinstance(value, dict):
        raise ToolError("service/api-runtime.json 顶层结构无效")
    hosts = [
        str(item).lower()
        for item in value.get("playbackHosts", [])
        if isinstance(item, str)
    ]
    routes = []
    for item in value.get("playbackRoutes", []):
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            routes.append(
                {
                    "id": str(item.get("id") or ""),
                    "method": str(item.get("method") or ""),
                    "path": item["path"],
                }
            )
    profile = value.get("playbackProfile")
    profile = profile if isinstance(profile, dict) else {}
    ab_keys = value.get("abKeys")
    if not isinstance(ab_keys, list):
        ab_keys = profile.get("abKeys") if isinstance(profile.get("abKeys"), list) else []
    return {
        "available": True,
        "path": manifest_path.name,
        "schemaVersion": value.get("schemaVersion"),
        "revision": value.get("revision"),
        "refreshSeconds": value.get("refreshSeconds"),
        "playbackHosts": list(dict.fromkeys(hosts)),
        "playbackRoutes": routes,
        "playbackProfile": {
            "versionCode": str(profile.get("versionCode") or ""),
            "versionName": str(profile.get("versionName") or ""),
        },
        "abKeys": [str(item) for item in ab_keys if isinstance(item, str)],
    }


def _diff_manifest(
    manifest: dict[str, Any],
    apk_info: dict[str, Any] | None,
    scan: dict[str, Any] | None,
) -> dict[str, Any]:
    if not manifest.get("available"):
        return {"available": False}
    manifest_hosts = list(manifest.get("playbackHosts") or [])
    manifest_paths = [route["path"] for route in manifest.get("playbackRoutes") or []]
    manifest_ab_keys = list(manifest.get("abKeys") or [])
    profile = manifest.get("playbackProfile") or {}
    result: dict[str, Any] = {
        "available": True,
        "manifestRevision": manifest.get("revision"),
        "manifestVersionName": profile.get("versionName") or "",
        "manifestVersionCode": profile.get("versionCode") or "",
        "manifestHostCount": len(manifest_hosts),
        "manifestRouteCount": len(manifest_paths),
    }
    if apk_info:
        result["versionAligned"] = (
            str(apk_info.get("versionName") or "") == str(profile.get("versionName") or "")
            and str(apk_info.get("versionCode") or "") == str(profile.get("versionCode") or "")
        )
    if scan is None:
        return result
    scanned_hosts = set(scan.get("hosts") or [])
    scanned_candidates = list(scan.get("playbackHostCandidates") or [])
    scanned_paths = list(scan.get("paths") or [])
    scanned_ab = set(scan.get("abKeys") or [])
    matched_hosts = [host for host in manifest_hosts if host in scanned_hosts]
    manifest_only_hosts = [host for host in manifest_hosts if host not in scanned_hosts]
    apk_only_hosts = [
        host for host in scanned_candidates if host not in set(manifest_hosts)
    ]
    result["hosts"] = {
        "manifest": manifest_hosts,
        "matchedInApk": matched_hosts,
        "manifestOnly": manifest_only_hosts,
        "apkOnlyPlaybackCandidates": apk_only_hosts,
        "allApkHostCount": len(scanned_hosts),
    }
    matched_routes: list[dict[str, str]] = []
    matched_apk_paths: set[str] = set()
    manifest_only_routes: list[str] = []
    shape_changes: list[dict[str, str]] = []
    for manifest_path in manifest_paths:
        if manifest_path in scanned_paths:
            matched_routes.append(
                {"manifestPath": manifest_path, "apkPath": manifest_path, "matchType": "exact"}
            )
            matched_apk_paths.add(manifest_path)
            continue
        template_match = next(
            (
                scanned
                for scanned in scanned_paths
                if _path_template_regex(scanned).fullmatch(manifest_path)
            ),
            None,
        )
        if template_match is None:
            manifest_only_routes.append(manifest_path)
            continue
        matched_routes.append(
            {
                "manifestPath": manifest_path,
                "apkPath": template_match,
                "matchType": "template",
            }
        )
        matched_apk_paths.add(template_match)
        shape_changes.append(
            {"manifestPath": manifest_path, "apkPath": template_match, "matchType": "template"}
        )
    apk_only_paths = [
        path for path in scanned_paths if path not in matched_apk_paths
    ]
    result["routes"] = {
        "manifest": manifest_paths,
        "matched": matched_routes,
        "manifestOnly": manifest_only_routes,
        "apkOnly": apk_only_paths,
        "shapeChanges": shape_changes,
    }
    result["abKeys"] = {
        "required": list(REQUIRED_AB_KEYS),
        "presentInApk": {key: key in scanned_ab for key in REQUIRED_AB_KEYS},
        "presentInManifest": {
            key: key in set(manifest_ab_keys) for key in REQUIRED_AB_KEYS
        },
        "manifestAbKeyCount": len(manifest_ab_keys),
    }
    return result


def _build_summary(
    *,
    apk_path: Path | None,
    store: dict[str, Any] | None,
    manifest_path: Path,
    aapt: Path | None,
    apksigner: Path | None,
    downloaded: bool = False,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "schemaVersion": 1,
        "generatedAt": _utc_now(),
        "scope": "official-android-app-playback-route-tracking",
        "packageName": APP_PACKAGE,
        "store": None,
        "apk": None,
        "scan": None,
        "manifestDiff": None,
    }
    if store is not None:
        summary["store"] = {
            key: store[key]
            for key in (
                "store",
                "pageUrl",
                "queriedAt",
                "packageName",
                "versionName",
                "md5",
                "apkSize",
                "updateTime",
                "downloadUrl",
            )
        }
        summary["store"]["downloadUrlCandidates"] = list(store["downloadUrlCandidates"])
        summary["store"]["downloaded"] = downloaded
    apk_info: dict[str, Any] | None = None
    scan: dict[str, Any] | None = None
    if apk_path is not None:
        if aapt is None or apksigner is None:
            raise ToolError("分析 APK 需要 aapt 与 apksigner")
        if not apk_path.is_file():
            raise ToolError("指定的 APK 文件不存在")
        if apk_path.stat().st_size > MAX_APK_BYTES:
            raise ToolError("APK 超过大小限制")
        metadata = _apk_metadata(apk_path, aapt)
        if metadata["packageName"] != APP_PACKAGE:
            raise ToolError("APK 包名不是官方 com.phoenix.read")
        signature = _verify_signature(apk_path, apksigner)
        apk_info = {
            "fileName": apk_path.name,
            "fileSize": apk_path.stat().st_size,
            "sha256": _sha256_file(apk_path),
            "md5": _md5_file(apk_path),
            **metadata,
            "signature": signature,
        }
        scan = _scan_dex(apk_path)
        apk_info["dexFilesScanned"] = scan["dexFilesScanned"]
        if store is not None:
            apk_info["matchesStore"] = {
                "versionName": apk_info["versionName"] == store["versionName"],
                "md5": apk_info["md5"] == str(store["md5"]).lower(),
                "apkSize": apk_info["fileSize"] == int(store["apkSize"]),
            }
        summary["apk"] = apk_info
        summary["scan"] = scan
    manifest = _manifest_summary(manifest_path)
    summary["manifestDiff"] = _diff_manifest(manifest, apk_info, scan)
    if store is not None and apk_info is None:
        summary["manifestDiff"]["storeVersionMatchesManifest"] = (
            str(store["versionName"]) == str(summary["manifestDiff"].get("manifestVersionName") or "")
        )
    return summary


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="追踪红果官方 Android App 播放线路并输出安全摘要 JSON",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--apk", type=Path, help="离线分析已下载的官方 APK")
    source.add_argument("--download-dir", type=Path, help="查询应用宝并下载最新版 APK 到该目录")
    parser.add_argument("--query-latest", action="store_true", help="查询腾讯应用宝公开页最新版本/md5/大小")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="安全摘要 JSON 输出路径")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="PC api-runtime.json 路径")
    parser.add_argument("--aapt", type=Path, help="aapt/aapt.exe 路径")
    parser.add_argument("--apksigner", type=Path, help="apksigner/apksigner.bat 路径")
    parser.add_argument("--timeout", type=int, default=30, help="网络超时秒数")
    args = parser.parse_args(argv)
    if not args.apk and not args.query_latest and not args.download_dir:
        parser.error("至少指定 --apk、--query-latest 或 --download-dir 之一")
    if args.timeout < 1 or args.timeout > 300:
        parser.error("--timeout 必须在 1..300 秒之间")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    output = args.output.resolve()
    manifest = args.manifest.resolve()
    if output == manifest:
        raise ToolError("拒绝把摘要写入 api-runtime.json")
    store = None
    downloaded = False
    apk_path: Path | None = args.apk.resolve() if args.apk else None
    if args.download_dir:
        store = query_latest_store(args.timeout)
        apk_path, downloaded = _download_apk(store, args.download_dir.resolve(), args.timeout)
    elif args.query_latest:
        store = query_latest_store(args.timeout)
    aapt = args.aapt.resolve() if args.aapt else (_find_sdk_tool("aapt") if apk_path else None)
    apksigner = (
        args.apksigner.resolve()
        if args.apksigner
        else (_find_sdk_tool("apksigner") if apk_path else None)
    )
    summary = _build_summary(
        apk_path=apk_path,
        store=store,
        manifest_path=manifest,
        aapt=aapt,
        apksigner=apksigner,
        downloaded=downloaded,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ToolError as error:
        print(f"track-official-app: {error}", file=sys.stderr)
        raise SystemExit(2) from None

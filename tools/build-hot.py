"""构建并校验红果桌面的 Windows 热更新包。

主题：把可热更新的 out/、dist/、service/、assets/ 与清单打成一个有界 ZIP，
供客户端更新器在运行组件未变化时下载、校验并切换，无需重新下载完整安装包。

参考来源：tools/publish.py 的版本清单、tools/verify-current-release.py 的
发布验收流程，以及 2026-12-19 关于降低桌面客户端更新体积的发布要求。

流程：
1) 读取 package.json 与 runtime-manifest.json，计算 Electron + runtime 运行键；
2) 收集 out/**（排除 *.map 与不可热更的 out/loader.cjs）、dist/**（排除 *.map）、
   service/**（排除 __pycache__、*.pyc、tests/**）和 assets/**；
3) 为每个文件计算 SHA-256，生成 manifest.json；
4) 按固定时间戳与固定条目顺序写入 ZIP，再重新打开逐项校验摘要和大小；
5) 默认输出 release/hongguo-hot-<version>.zip，并打印 JSON 摘要。

参数与依赖：仅使用 Python 标准库；CLI 支持 --output 指定输出路径。
不读取、不输出任何账号凭据。
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
HOT_SCHEMA = 1
HOT_PROTOCOL = 1
MAX_ENTRIES = 5000
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
REQUIRED_FILES = (
    "out/main.cjs",
    "out/preload.cjs",
    "dist/index.html",
    "service/gateway.py",
    "assets/icon.png",
)
TOP_LEVELS = ("assets", "dist", "out", "service")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_json(path, label):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError(label + " 缺失或不是有效 JSON") from None


def _check_version(version):
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise RuntimeError("热更新版本号格式无效")
    return version


def hot_runtime_key(root=ROOT):
    """Return the exact runtime compatibility key shared with the TypeScript client."""
    root = Path(root)
    package = _read_json(root / "package.json", "package.json")
    electron = package.get("devDependencies", {}).get("electron") if isinstance(package, dict) else None
    if not isinstance(electron, str) or not electron or any(ch.isspace() for ch in electron):
        raise RuntimeError("package.json 缺少固定的 Electron 版本，无法计算热更新运行键")
    runtime = _read_json(root / "runtime-manifest.json", "runtime-manifest.json")
    digest = runtime.get("sha256") if isinstance(runtime, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise RuntimeError("runtime-manifest.json 缺少合法的 SHA-256，无法计算热更新运行键")
    canonical = "hongguo-hot-runtime-v1\nelectron:%s\nruntime:%s" % (electron, digest.lower())
    return _sha256_bytes(canonical.encode("utf-8"))


def _validate_member_name(name):
    if not isinstance(name, str) or not name or len(name) > 240:
        raise RuntimeError("热更新包存在无效文件路径")
    if "\\" in name or name.startswith("/") or ":" in name:
        raise RuntimeError("热更新包存在越界文件路径")
    parts = name.split("/")
    if any(not part or part in (".", "..") for part in parts):
        raise RuntimeError("热更新包存在越界文件路径")
    if any(ord(ch) < 32 or ch in '<>"|?*' for ch in name):
        raise RuntimeError("热更新包存在非法文件名字符")
    if any(part.endswith((".", " ")) for part in parts):
        raise RuntimeError("热更新包存在非法文件名字符")
    if any(re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part) for part in parts):
        raise RuntimeError("热更新包使用了 Windows 保留文件名")
    return name


def _excluded(relpath):
    if relpath == "manifest.json" or relpath == "out/loader.cjs":
        return True
    if relpath.endswith(".map"):
        return True
    parts = relpath.split("/")
    if parts[0] == "service":
        if any(part == "__pycache__" for part in parts):
            return True
        if parts[-1].endswith(".pyc"):
            return True
        if len(parts) > 1 and parts[1] == "tests":
            return True
    return False


def _allowed_member(relpath):
    _validate_member_name(relpath)
    if relpath == "manifest.json":
        return True
    if relpath.split("/", 1)[0] not in TOP_LEVELS:
        raise RuntimeError("热更新包包含不允许的顶层目录")
    if _excluded(relpath):
        raise RuntimeError("热更新包包含不可热更新或应排除的文件：" + relpath)
    return True


def _collect(root):
    root = Path(root)
    files = {}
    total = 0
    for top in TOP_LEVELS:
        base = root / top
        if not base.is_dir():
            raise RuntimeError("热更新源目录缺失：" + top)
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                raise RuntimeError("热更新源目录不允许符号链接：" + path.relative_to(root).as_posix())
            if not path.is_file():
                continue
            rel = _validate_member_name(path.relative_to(root).as_posix())
            if _excluded(rel):
                continue
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                raise RuntimeError("热更新单文件过大：" + rel)
            total += size
            if len(files) >= MAX_ENTRIES - 1 or total > MAX_TOTAL_BYTES:
                raise RuntimeError("热更新包内容超过大小或文件数上限")
            files[rel] = path
    for rel in REQUIRED_FILES:
        path = files.get(rel)
        if path is None or not path.is_file() or path.stat().st_size <= 0:
            raise RuntimeError("热更新必需文件缺失或为空：" + rel)
    return dict(sorted(files.items()))


def _zip_info(name):
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 0
    info.external_attr = 0o100644 << 16
    return info


def verify_hot_archive(path, expected_version=None, expected_runtime_key=None):
    """Re-open a hot archive, enforce its manifest and hash every packaged file."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RuntimeError("热更新包缺失或为空")
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RuntimeError("热更新包体积超过 64 MB 上限")
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if not 1 <= len(infos) <= MAX_ENTRIES + 1:
                raise RuntimeError("热更新包文件数量异常")
            names = []
            by_name = {}
            for info in infos:
                if info.is_dir() or info.flag_bits & 0x1:
                    raise RuntimeError("热更新包包含目录或加密条目")
                _allowed_member(info.filename)
                if info.filename in by_name:
                    raise RuntimeError("热更新包存在重复文件：" + info.filename)
                by_name[info.filename] = info
                names.append(info.filename)
            if "manifest.json" not in by_name:
                raise RuntimeError("热更新包缺少 manifest.json")
            if by_name["manifest.json"].file_size > 2 * 1024 * 1024:
                raise RuntimeError("热更新清单过大")
            try:
                manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                raise RuntimeError("热更新清单不是有效 JSON") from None
            if not isinstance(manifest, dict) or set(manifest) != {
                    "schema", "protocol", "version", "runtimeKey", "files"}:
                raise RuntimeError("热更新清单字段无效")
            if manifest["schema"] != HOT_SCHEMA or manifest["protocol"] != HOT_PROTOCOL:
                raise RuntimeError("热更新清单协议版本不受支持")
            version = _check_version(manifest["version"])
            runtime_key = manifest["runtimeKey"]
            if not isinstance(runtime_key, str) or not _DIGEST.fullmatch(runtime_key):
                raise RuntimeError("热更新清单运行键无效")
            if expected_version is not None and version != expected_version:
                raise RuntimeError("热更新包版本与发布版本不符")
            if expected_runtime_key is not None and runtime_key != expected_runtime_key:
                raise RuntimeError("热更新包运行键与当前构建不符")
            files = manifest["files"]
            if not isinstance(files, dict) or not files or len(files) >= MAX_ENTRIES:
                raise RuntimeError("热更新清单文件列表无效")
            expected_names = set(files)
            for rel, digest in files.items():
                _allowed_member(rel)
                if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                    raise RuntimeError("热更新清单文件摘要无效：" + rel)
            if expected_names != set(names) - {"manifest.json"}:
                raise RuntimeError("热更新包内容与清单不一致")
            for rel in REQUIRED_FILES:
                if rel not in files:
                    raise RuntimeError("热更新清单缺少必需文件：" + rel)
            seen_total = 0
            observed_sizes = {}
            for rel in sorted(files):
                info = by_name[rel]
                if info.file_size > MAX_FILE_BYTES:
                    raise RuntimeError("热更新单文件过大：" + rel)
                digest = hashlib.sha256()
                size = 0
                try:
                    with archive.open(info, "r") as stream:
                        while True:
                            block = stream.read(1024 * 1024)
                            if not block:
                                break
                            size += len(block)
                            if size > MAX_FILE_BYTES:
                                raise RuntimeError("热更新单文件解压后过大：" + rel)
                            digest.update(block)
                except (OSError, zipfile.BadZipFile, RuntimeError):
                    raise RuntimeError("热更新包条目读取失败：" + rel) from None
                if size != info.file_size or digest.hexdigest() != files[rel]:
                    raise RuntimeError("热更新文件摘要校验失败：" + rel)
                seen_total += size
                if seen_total > MAX_TOTAL_BYTES:
                    raise RuntimeError("热更新包解压后总大小超限")
                observed_sizes[rel] = size
            for rel in REQUIRED_FILES:
                if observed_sizes[rel] <= 0:
                    raise RuntimeError("热更新必需文件为空：" + rel)
            return {
                "schema": HOT_SCHEMA,
                "protocol": HOT_PROTOCOL,
                "version": version,
                "runtimeKey": runtime_key,
                "files": files,
            }
    except (OSError, zipfile.BadZipFile):
        raise RuntimeError("热更新包无法读取或已损坏") from None


def build_hot_archive(root=ROOT, output=None, version=None):
    """Build one deterministic hot ZIP and return its verified metadata."""
    root = Path(root)
    package = _read_json(root / "package.json", "package.json")
    if version is None:
        version = package.get("version") if isinstance(package, dict) else None
    version = _check_version(version)
    output = Path(output) if output is not None else root / "release" / ("hongguo-hot-%s.zip" % version)
    output.parent.mkdir(parents=True, exist_ok=True)
    files = _collect(root)
    hashes = {}
    for rel, path in files.items():
        hashes[rel] = _sha256_file(path)
    manifest = {
        "schema": HOT_SCHEMA,
        "protocol": HOT_PROTOCOL,
        "version": version,
        "runtimeKey": hot_runtime_key(root),
        "files": hashes,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    handle = tempfile.NamedTemporaryFile(prefix=output.name + ".", suffix=".part",
                                         dir=output.parent, delete=False)
    temp = Path(handle.name)
    handle.close()
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            archive.writestr(_zip_info("manifest.json"), manifest_bytes,
                             compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            for rel in sorted(files):
                data = files[rel].read_bytes()
                if _sha256_bytes(data) != hashes[rel]:
                    raise RuntimeError("热更新源文件在构建期间发生变化：" + rel)
                archive.writestr(_zip_info(rel), data,
                                 compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        checked = verify_hot_archive(temp, expected_version=version,
                                     expected_runtime_key=manifest["runtimeKey"])
        os.replace(temp, output)
        return {
            "path": output,
            "sha256": _sha256_file(output),
            "size": output.stat().st_size,
            "version": checked["version"],
            "runtimeKey": checked["runtimeKey"],
            "protocol": checked["protocol"],
            "files": checked["files"],
        }
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="热更新 ZIP 输出路径")
    args = parser.parse_args(argv)
    result = build_hot_archive(ROOT, args.output)
    summary = {key: value for key, value in result.items() if key != "files"}
    summary["path"] = str(result["path"])
    summary["fileCount"] = len(result["files"])
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None

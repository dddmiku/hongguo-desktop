"""归档自有 runtime 目录，生成供源码重建使用的 SHA256 清单。"""
from pathlib import Path
import hashlib
import json
import importlib.util
import shutil
import zipfile
ROOT = Path(__file__).resolve().parents[1]
runtime = ROOT / "runtime"
# A archive hash cannot make a missing/incorrect encoding leaf usable. Apply
# the same component/hash/provenance check before writing a distributable ZIP.
spec = importlib.util.spec_from_file_location('runtime_bootstrap', ROOT / 'tools/bootstrap-runtime.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)
bootstrap.verify_layout(runtime)
out = ROOT / "release"
out.mkdir(exist_ok=True)
archive = out / "runtime-win-x64.zip"
def include(file):
    rel=file.relative_to(runtime).as_posix()
    return not (rel==".bootstrap-state.json" or "__pycache__" in file.parts or file.suffix==".pyc" or rel.startswith(".build/")
                or (rel.startswith("licenses/") and ("review" in file.name or "candidate" in file.name
                    or file.name.startswith("release-derivation-") or rel.startswith("licenses/application-notices/")
                    or file.name in ("application-dependencies.json","README.txt"))))
included=[]
with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zipped:
    for file in sorted(runtime.rglob("*")):
        if file.is_symlink():
            raise RuntimeError("运行时不能包含链接")
        if file.is_file() and include(file):
            # Source rebuilds with identical bytes should not depend on local
            # extraction/copy timestamps. Stream fixed-timestamp ZIP members.
            entry = zipfile.ZipInfo(file.relative_to(runtime).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            with file.open('rb') as source, zipped.open(entry, 'w') as target:
                shutil.copyfileobj(source, target, length=1024 * 1024)
            included.append(file)
def digest_file(file):
    with file.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()
digest = digest_file(archive)
version = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
(ROOT / "runtime-manifest.json").write_text(json.dumps({"version": version, "url": "https://github.com/dddmiku/hongguo-desktop/releases/download/v%s/runtime-win-x64.zip" % version, "sha256": digest, "size": archive.stat().st_size}, indent=2), encoding="utf-8")
(runtime/".bootstrap-state.json").write_text(json.dumps({"version":version,"sha256":digest,
    "files":{file.relative_to(runtime).as_posix():digest_file(file) for file in included}},indent=2),encoding="utf-8")
print(json.dumps({"archive": archive.name, "size": archive.stat().st_size, "sha256": digest}))

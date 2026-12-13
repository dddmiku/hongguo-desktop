"""Build only the registration encoder; the production signer JARs are immutable.

An explicit output is required. This command never invokes the signer, native
encoder, application, device, registration service or any other network client.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'native/sign/src/com/hongguo/registration/TtEncryptLeaf.java'
DEPENDENCY = ROOT / 'runtime/sign/unidbg-sign.jar'


def digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='Explicit isolated output JAR path')
    parser.add_argument('--dependency', type=Path, default=DEPENDENCY)
    args = parser.parse_args()
    target = args.output.resolve()
    dependency = args.dependency.resolve()
    protected = [DEPENDENCY.resolve(), (ROOT / 'runtime/sign/domestic-sign.jar').resolve()]
    if target.suffix.lower() != '.jar' or target in protected or target == dependency:
        parser.error('output must be a distinct leaf JAR, never a dependency or production signer')
    if not dependency.is_file():
        parser.error('dependency JAR is missing')
    compiler = shutil.which('javac')
    if not compiler:
        parser.error('a JDK with javac is required')
    target.parent.mkdir(parents=True, exist_ok=True)
    # Build caches must never sit next to the runtime JAR: electron-builder
    # includes all of runtime/. A fresh script-owned directory also excludes
    # classes left behind by a previous revision of the leaf.
    work = ROOT / '_work' / 'tt-encrypt-leaf-build'
    if not work.resolve().is_relative_to(ROOT.resolve()) or work.is_symlink():
        raise RuntimeError('Leaf build directory must stay inside the workspace')
    work.mkdir(parents=True, exist_ok=True)
    before = {path: digest(path) for path in protected if path.is_file()}
    with tempfile.TemporaryDirectory(prefix='classes-', dir=work) as directory:
        classes = Path(directory)
        if not classes.resolve().is_relative_to(work.resolve()):
            raise RuntimeError('Leaf class directory must stay inside its build workspace')
        compiled = subprocess.run([compiler, '-encoding', 'UTF-8', '--release', '8',
                                   '-cp', str(dependency), '-d', str(classes), str(SOURCE)],
                                  capture_output=True, timeout=90,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if compiled.returncode:
            (work / 'compile.log').write_bytes(compiled.stderr)
            raise RuntimeError('Leaf compilation failed; inspect the isolated compile.log')
        paths = sorted((classes / 'com/hongguo/registration').glob('TtEncryptLeaf*.class'))
        if not paths or not (classes / 'com/hongguo/registration/TtEncryptLeaf.class').is_file():
            raise RuntimeError('Leaf compiler produced no entry class')
        pending = target.with_suffix('.jar.part')
        with zipfile.ZipFile(pending, 'w', compression=zipfile.ZIP_DEFLATED) as jar:
            for path in paths:
                entry = zipfile.ZipInfo(path.relative_to(classes).as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                jar.writestr(entry, path.read_bytes())
        pending.replace(target)
    unchanged = all(digest(path) == value for path, value in before.items())
    if not unchanged:
        raise RuntimeError('Production signer fingerprint changed outside this isolated build')
    import json
    print(json.dumps({'artifact': str(target), 'sha256': digest(target), 'bytes': target.stat().st_size,
                      'sourceSHA256': digest(SOURCE), 'dependencySHA256': digest(dependency),
                      'classes': len(paths), 'productionJarsUnchanged': unchanged}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

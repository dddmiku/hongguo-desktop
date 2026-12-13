"""Build the isolated encoding leaf and copy only a hash-pinned local native library.

No native execution, HTTP registration, signer invocation, account/profile read
or signing-algorithm modification takes place. Source inputs are explicit. This
prepares a local compatible runtime, not a proprietary redistribution approval.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

from registration_runtime import (APK_MEMBER, APK_SHA256, DEPENDENCY_PATH, DEPENDENCY_SHA256,
                                  ENTRYPOINT, LEAF_PATH, LEAF_SOURCE, LICENSE_STATUS, NATIVE_BYTES,
                                  NATIVE_PATH, NATIVE_SHA256, PROVENANCE_PATH, ROOT, digest, verify_layout)


def prepare(runtime: Path, *, apk: Path | None = None, library: Path | None = None) -> dict:
    runtime = Path(runtime).resolve()
    dependency = runtime / DEPENDENCY_PATH
    if not dependency.is_file() or digest(dependency) != DEPENDENCY_SHA256:
        raise RuntimeError('REGISTRATION_DEPENDENCY_HASH')
    if (apk is None) == (library is None):
        raise RuntimeError('REGISTRATION_SOURCE_REQUIRED')
    if apk is not None:
        apk = Path(apk).resolve()
        if not apk.is_file() or digest(apk) != APK_SHA256:
            raise RuntimeError('REGISTRATION_SOURCE_APK_HASH')
        with zipfile.ZipFile(apk) as archive:
            info = archive.getinfo(APK_MEMBER)
            if info.file_size != NATIVE_BYTES:
                raise RuntimeError('REGISTRATION_NATIVE_SIZE')
            raw = archive.read(info)
        source_kind = 'verified-official-apk'
    else:
        library = Path(library).resolve()
        if library.is_symlink() or not library.is_file() or library.stat().st_size != NATIVE_BYTES:
            raise RuntimeError('REGISTRATION_NATIVE_SOURCE')
        raw = library.read_bytes()
        source_kind = 'hash-matched-local-library'
    if len(raw) != NATIVE_BYTES or hashlib.sha256(raw).hexdigest() != NATIVE_SHA256:
        raise RuntimeError('REGISTRATION_NATIVE_HASH')
    protected = {path: digest(path) for path in (runtime / DEPENDENCY_PATH, runtime / 'sign/domestic-sign.jar')
                 if path.is_file()}
    built = subprocess.run([sys.executable, str(ROOT / 'tools/build-tt-encrypt-leaf.py'),
                            '--output', str(runtime / LEAF_PATH), '--dependency', str(dependency)],
                           capture_output=True, timeout=120,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if built.returncode:
        # Diagnostics are compile-only and contain no request data. Keep one
        # private fixed-slot log rather than leaking subprocess text to callers.
        work = ROOT / '_work' / 'registration-runtime'
        work.mkdir(parents=True, exist_ok=True)
        (work / 'build.log').write_bytes(built.stderr)
        raise RuntimeError('REGISTRATION_LEAF_BUILD_FAILED')
    native = runtime / NATIVE_PATH
    native.parent.mkdir(parents=True, exist_ok=True)
    pending = native.with_suffix('.so.part')
    pending.write_bytes(raw)
    pending.replace(native)
    record = {
        'schemaVersion': 1,
        'component': 'isolated-registration-encoder',
        'entrypoint': ENTRYPOINT,
        'javaRelease': 8,
        'scope': 'JSON UTF-8 -> GZIP -> original ttEncrypt JNI; no identity generation, account data or HTTP',
        'files': {name: {'sha256': digest(runtime / name), 'bytes': (runtime / name).stat().st_size}
                  for name in (LEAF_PATH, NATIVE_PATH, DEPENDENCY_PATH)},
        'source': {'path': LEAF_SOURCE.relative_to(ROOT).as_posix(), 'sha256': digest(LEAF_SOURCE)},
        'nativeSource': {'kind': source_kind, 'apkSha256': APK_SHA256, 'member': APK_MEMBER,
                         'abi': 'aarch64', 'librarySha256': NATIVE_SHA256},
        'dependencySource': {'project': 'unidbg', 'version': '0.9.9',
                             'url': 'https://github.com/zhkl0228/unidbg',
                             'notices': 'licenses/runtime-notices; jre/legal'},
        'upstreamLicense': {'status': LICENSE_STATUS, 'distributionApproved': False, 'grantIncluded': False,
                            'source': 'Local official 7.4.7.32 APK, exact member and SHA-256 pinned above',
                            'note': 'Proprietary upstream library. Provenance/hash verification is not a redistribution grant.'},
    }
    provenance = runtime / PROVENANCE_PATH
    provenance.parent.mkdir(parents=True, exist_ok=True)
    pending = provenance.with_suffix('.json.part')
    pending.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    pending.replace(provenance)
    checked = verify_layout(runtime)
    if any(digest(path) != expected for path, expected in protected.items()):
        raise RuntimeError('REGISTRATION_PROTECTED_JAR_CHANGED')
    return checked


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, default=ROOT / 'runtime')
    parser.add_argument('--check', action='store_true', help='Verify local component hashes/provenance without building')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--apk', type=Path, help='The hash-pinned official 7.4.7.32 APK')
    source.add_argument('--library', type=Path, help='Explicit local library with the exact sample SHA-256')
    args = parser.parse_args()
    if not args.check and not (args.apk or args.library):
        parser.error('explicit --apk or --library is required for a local build')
    try:
        record = verify_layout(args.runtime) if args.check else prepare(args.runtime, apk=args.apk, library=args.library)
        print(json.dumps({'verified': True, 'files': record['files'],
                          'productionJarsUnchanged': True, 'redistributionApproved': False}, ensure_ascii=False))
    except (RuntimeError, OSError, ValueError, KeyError, zipfile.BadZipFile, subprocess.TimeoutExpired) as error:
        # Only our fixed code is user-visible; native/request/credential data is
        # not an input to this tool, but do not echo arbitrary exception text.
        code = str(error) if isinstance(error, RuntimeError) and str(error).startswith('REGISTRATION_') else 'REGISTRATION_PREPARE_FAILED'
        print(code, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

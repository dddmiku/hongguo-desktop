"""Pinned offline registration-encoding component layout and provenance.

This is a build/bootstrap checker, not an identity or authentication client.
The enclosing published runtime archive supplies the artifact trust boundary.
Local provenance records never grant redistribution of the upstream library.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LEAF_SOURCE = ROOT / 'native/sign/src/com/hongguo/registration/TtEncryptLeaf.java'
LEAF_PATH = 'sign/registration-encoder.jar'
NATIVE_PATH = 'capture/registration/libEncryptor.so'
DEPENDENCY_PATH = 'sign/unidbg-sign.jar'
PROVENANCE_PATH = 'licenses/registration-encoder.json'
REQUIRED = (LEAF_PATH, NATIVE_PATH, PROVENANCE_PATH)
APK_SHA256 = '1f593cac3bb4f81067efb023c0d72b57026214ba6991a3b2d5fe23daf26d1011'
APK_MEMBER = 'lib/arm64-v8a/libEncryptor.so'
NATIVE_SHA256 = 'e8cdc23d52b38509342c8a84a16fe2b18e381064cd41435d166c6436cd9769ca'
NATIVE_BYTES = 83928
DEPENDENCY_SHA256 = '03b6984d56682fbde0d941ca3ae7177260189a3c9da4a18732d1bae064bb1ecd'
ENTRYPOINT = 'com.hongguo.registration.TtEncryptLeaf'
CLASS_PREFIX = 'com/hongguo/registration/TtEncryptLeaf'
LICENSE_STATUS = 'upstream-proprietary-review-required'


def digest(path: Path) -> str:
    checked = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            checked.update(block)
    return checked.hexdigest()


def local_file(runtime: Path, name: str) -> Path:
    root = Path(runtime).resolve()
    file = Path(runtime) / name
    if not file.resolve().is_relative_to(root):
        raise RuntimeError('REGISTRATION_RUNTIME_PATH')
    current = file
    while current != Path(runtime):
        if current.exists() or current.is_symlink():
            info = current.lstat()
            if current.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise RuntimeError('REGISTRATION_RUNTIME_LINK')
        if current.parent == current:
            raise RuntimeError('REGISTRATION_RUNTIME_PATH')
        current = current.parent
    if not file.is_file() or file.stat().st_size == 0:
        raise RuntimeError('REGISTRATION_RUNTIME_MISSING:' + name)
    return file


def verify_leaf(path: Path) -> None:
    if Path(path).stat().st_size > 1024 * 1024:
        raise RuntimeError('REGISTRATION_LEAF_SIZE')
    try:
        with zipfile.ZipFile(path) as jar:
            names = jar.namelist()
            if (not 1 <= len(names) <= 16 or len(set(names)) != len(names)
                    or CLASS_PREFIX + '.class' not in names
                    or any(not re.fullmatch(re.escape(CLASS_PREFIX) + r'(?:\$[A-Za-z0-9_$]+)?\.class', name)
                           for name in names)
                    or sum(info.file_size for info in jar.infolist()) > 1024 * 1024
                    or jar.testzip() is not None):
                raise RuntimeError('REGISTRATION_LEAF_CONTENTS')
            for name in names:
                bytecode = jar.read(name)
                # --release 8 must not silently become a host-JDK-only JAR.
                if len(bytecode) < 8 or bytecode[:4] != b'\xca\xfe\xba\xbe' or int.from_bytes(bytecode[6:8], 'big') != 52:
                    raise RuntimeError('REGISTRATION_LEAF_JAVA_RELEASE')
    except (zipfile.BadZipFile, OSError):
        raise RuntimeError('REGISTRATION_LEAF_INVALID') from None


def verify_layout(runtime: Path) -> dict:
    runtime = Path(runtime)
    files = {name: local_file(runtime, name) for name in (*REQUIRED, DEPENDENCY_PATH)}
    if files[NATIVE_PATH].stat().st_size != NATIVE_BYTES or digest(files[NATIVE_PATH]) != NATIVE_SHA256:
        raise RuntimeError('REGISTRATION_NATIVE_HASH')
    if digest(files[DEPENDENCY_PATH]) != DEPENDENCY_SHA256:
        raise RuntimeError('REGISTRATION_DEPENDENCY_HASH')
    verify_leaf(files[LEAF_PATH])
    if files[PROVENANCE_PATH].stat().st_size > 65536:
        raise RuntimeError('REGISTRATION_PROVENANCE_SIZE')
    try:
        record = json.loads(files[PROVENANCE_PATH].read_text(encoding='utf-8'))
    except (ValueError, OSError):
        raise RuntimeError('REGISTRATION_PROVENANCE_INVALID') from None
    if (not isinstance(record, dict) or record.get('schemaVersion') != 1
            or record.get('entrypoint') != ENTRYPOINT or record.get('javaRelease') != 8):
        raise RuntimeError('REGISTRATION_PROVENANCE_SCHEMA')
    hashes = record.get('files')
    if not isinstance(hashes, dict) or set(hashes) != {LEAF_PATH, NATIVE_PATH, DEPENDENCY_PATH}:
        raise RuntimeError('REGISTRATION_PROVENANCE_FILES')
    for name, expected in hashes.items():
        if not isinstance(expected, dict) or expected != {'sha256': digest(files[name]), 'bytes': files[name].stat().st_size}:
            raise RuntimeError('REGISTRATION_PROVENANCE_HASH:' + name)
    source = record.get('source')
    if (not isinstance(source, dict) or source.get('path') != LEAF_SOURCE.relative_to(ROOT).as_posix()
            or not re.fullmatch(r'[0-9a-f]{64}', str(source.get('sha256', '')))
            or (LEAF_SOURCE.is_file() and source.get('sha256') != digest(LEAF_SOURCE))):
        raise RuntimeError('REGISTRATION_PROVENANCE_SOURCE')
    native = record.get('nativeSource')
    if (not isinstance(native, dict) or native.get('apkSha256') != APK_SHA256
            or native.get('member') != APK_MEMBER or native.get('abi') != 'aarch64'
            or native.get('librarySha256') != NATIVE_SHA256):
        raise RuntimeError('REGISTRATION_PROVENANCE_NATIVE_SOURCE')
    licensing = record.get('upstreamLicense')
    if (not isinstance(licensing, dict) or licensing.get('status') != LICENSE_STATUS
            or licensing.get('distributionApproved') is not False
            or licensing.get('grantIncluded') is not False):
        raise RuntimeError('REGISTRATION_PROVENANCE_LICENSE')
    return record

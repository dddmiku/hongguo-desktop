"""Offline fixed-fixture Java/JNI and binary-CLI checks against the portable JRE.

No endpoint, DeviceRegistrar, signer worker, real identity or account/profile is
opened. Only fixed public bytes enter native code. Output contains counts, safe
stage codes and artifact hashes; native diagnostic strings are never echoed.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from registration_runtime import (DEPENDENCY_PATH, ENTRYPOINT, LEAF_PATH, NATIVE_PATH,
                                  ROOT, digest, verify_layout)

FIXTURE = b'{"header":{"fixture":"offline-only"},"magic_tag":"ss_app_log","_gen_time":0}'
TEST = ROOT / 'native/sign/test/com/hongguo/registration/TtEncryptLeafOfflineTest.java'


def run(args, **kwargs):
    return subprocess.run([str(value) for value in args], capture_output=True, timeout=90,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), **kwargs)


def verify(runtime: Path, work: Path) -> dict:
    runtime, work = Path(runtime).resolve(), Path(work).resolve()
    record = verify_layout(runtime)
    compiler = shutil.which('javac')
    java = runtime / 'jre/bin' / ('java.exe' if os.name == 'nt' else 'java')
    if not compiler or not java.is_file():
        raise RuntimeError('OFFLINE_JDK_JRE_MISSING')
    if not work.is_relative_to(ROOT.resolve()) and not work.is_relative_to(Path('D:/codex-work').resolve()):
        raise RuntimeError('OFFLINE_WORK_PATH')
    work.mkdir(parents=True, exist_ok=True)
    protected = {path: digest(path) for path in (runtime / DEPENDENCY_PATH, runtime / 'sign/domestic-sign.jar')
                 if path.is_file()}
    state = {'scope': 'offline-fixed-fixtures-only', 'registrationPosts': 0, 'accountProfilesOpened': 0,
             'files': record['files'], 'passed': False}
    with tempfile.TemporaryDirectory(prefix='classes-', dir=work) as directory:
        classes = Path(directory)
        if not classes.resolve().is_relative_to(work):
            raise RuntimeError('OFFLINE_WORK_PATH')
        classpath = os.pathsep.join(str(runtime / path) for path in (LEAF_PATH, DEPENDENCY_PATH))
        compiled = run([compiler, '-encoding', 'UTF-8', '--release', '8', '-cp', classpath,
                        '-d', classes, TEST])
        state['compile'] = {'exitCode': compiled.returncode, 'stderrBytes': len(compiled.stderr)}
        if compiled.returncode:
            raise RuntimeError('OFFLINE_TEST_COMPILE')
        options = [java, '-Djava.io.tmpdir=' + str(work), '-Djna.tmpdir=' + str(work),
                   '-Dorg.slf4j.simpleLogger.defaultLogLevel=off', '-Xmx256m', '-cp',
                   str(classes) + os.pathsep + classpath]
        test_output = work / 'native-fixture-output.bin'
        tested = run(options + [ENTRYPOINT + 'OfflineTest', runtime / NATIVE_PATH,
                                work / 'test-root', test_output])
        verdicts = [json.loads(line) for line in tested.stdout.splitlines() if line.startswith(b'{"passed":')]
        state['javaTest'] = {'exitCode': tested.returncode, 'stderrBytes': len(tested.stderr),
                             'stderrSha256': hashlib.sha256(tested.stderr).hexdigest(),
                             'verdict': verdicts[0] if len(verdicts) == 1 else None}
        if tested.returncode or len(verdicts) != 1 or verdicts[0].get('passed') is not True:
            raise RuntimeError('OFFLINE_JNI_TEST')
        cli = options + [ENTRYPOINT, runtime / NATIVE_PATH, work / 'cli-root']
        success = run(cli, input=FIXTURE)
        state['binaryCli'] = {'exitCode': success.returncode, 'cipherBytes': len(success.stdout),
                              'cipherSha256': hashlib.sha256(success.stdout).hexdigest(),
                              'stderrBytes': len(success.stderr), 'stdoutContainsFixture': FIXTURE in success.stdout,
                              'sameEnvelopePrefix': success.stdout[:6] == test_output.read_bytes()[:6]}
        if (success.returncode or success.stderr or not success.stdout or FIXTURE in success.stdout
                or not state['binaryCli']['sameEnvelopePrefix']):
            raise RuntimeError('OFFLINE_BINARY_CLI')
        state['negativeCli'] = []
        for name, argv, payload, stage in (
            ('empty', cli, b'', 'INPUT'),
            ('invalid-utf8', cli, b'\xc3(', 'INPUT'),
            ('oversized', cli, b' ' * (1048576 + 1), 'INPUT'),
            ('missing-library', options + [ENTRYPOINT, work / 'missing.so', work / 'negative-root'], FIXTURE, 'NATIVE_LOAD'),
            ('bad-args', options + [ENTRYPOINT], FIXTURE, 'ARGS'),
        ):
            result = run(argv, input=payload)
            fixed = result.stderr.replace(b'\r\n', b'\n') == ('TT_ENCRYPT_ERROR:' + stage + '\n').encode()
            row = {'name': name, 'exitCode': result.returncode, 'stdoutBytes': len(result.stdout),
                   'stderrFixedStageOnly': fixed}
            state['negativeCli'].append(row)
            if result.returncode != 2 or result.stdout or not fixed:
                raise RuntimeError('OFFLINE_NEGATIVE_CLI')
        # Exercise exactly the production Python subprocess wrapper, not a fake
        # registrar or generated device response. The input is the same public
        # JSON fixture wrapped in GZIP; no network method is referenced.
        sys.path.insert(0, str(ROOT))
        from service.device_registration import NativeRegistrationEncoder
        encoder = NativeRegistrationEncoder(runtime, work / 'python-encoder')
        try:
            available = encoder.available()
            encoded = encoder(gzip.compress(FIXTURE, mtime=0))
            state['pythonEncoder'] = {'available': available, 'cipherBytes': len(encoded),
                                      'sameEnvelopePrefix': encoded[:6] == success.stdout[:6]}
            if not available or not encoded or not state['pythonEncoder']['sameEnvelopePrefix']:
                raise RuntimeError('OFFLINE_PYTHON_ENCODER')
        finally:
            encoder.close()
        state['productionJarsUnchanged'] = all(digest(path) == expected for path, expected in protected.items())
        state['runtimeBuildDirectoriesAbsent'] = not any((runtime / path).exists() for path in (
            'sign/tt-encrypt-leaf-build', 'sign/classes', 'capture/registration/encoder-root'))
        state['passed'] = state['productionJarsUnchanged'] and state['runtimeBuildDirectoriesAbsent']
    return state


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, default=ROOT / 'runtime')
    parser.add_argument('--work', type=Path, default=ROOT / '_work/registration-verification')
    args = parser.parse_args()
    try:
        state = verify(args.runtime, args.work)
    except Exception as error:
        state = {'passed': False, 'failureStage': str(error) if isinstance(error, RuntimeError) else type(error).__name__,
                 'registrationPosts': 0, 'accountProfilesOpened': 0}
    work = args.work.resolve()
    if work.is_relative_to(ROOT.resolve()) or work.is_relative_to(Path('D:/codex-work').resolve()):
        work.mkdir(parents=True, exist_ok=True)
        report = work / 'report.json'
        report.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(state, ensure_ascii=False))
    return 0 if state.get('passed') else 2


if __name__ == '__main__':
    raise SystemExit(main())

"""Offline layout/build contracts; no native execution or registration I/O."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import registration_runtime as contract

WORK = contract.ROOT / '_work/registration-runtime-tests'


def load_tool(name):
    path = contract.ROOT / 'tools' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    # CLI modules import the sibling helper; make that import explicit without
    # executing any tool entrypoint or adding the whole runtime to sys.path.
    with patch.dict('sys.modules', {'registration_runtime': contract}):
        spec.loader.exec_module(module)
    return module


class RegistrationRuntimeTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='case-', dir=WORK)
        self.addCleanup(self.directory.cleanup)
        self.runtime = Path(self.directory.name) / 'runtime'
        self.runtime.mkdir()
        self.native = self.runtime / contract.NATIVE_PATH
        self.dependency = self.runtime / contract.DEPENDENCY_PATH
        self.leaf = self.runtime / contract.LEAF_PATH
        self.provenance = self.runtime / contract.PROVENANCE_PATH
        for path in (self.native, self.dependency, self.leaf, self.provenance):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.native.write_bytes(b'local-native-fixture')
        self.dependency.write_bytes(b'local-dependency-fixture')
        self.write_jar()
        self.native_patch = patch.object(contract, 'NATIVE_SHA256', contract.digest(self.native))
        self.dependency_patch = patch.object(contract, 'DEPENDENCY_SHA256', contract.digest(self.dependency))
        self.bytes_patch = patch.object(contract, 'NATIVE_BYTES', self.native.stat().st_size)
        for change in (self.native_patch, self.dependency_patch, self.bytes_patch):
            change.start()
            self.addCleanup(change.stop)
        self.write_record()

    def write_jar(self, *, extra=None, major=52):
        with zipfile.ZipFile(self.leaf, 'w') as jar:
            jar.writestr(contract.CLASS_PREFIX + '.class', b'\xca\xfe\xba\xbe\x00\x00' + major.to_bytes(2, 'big'))
            if extra:
                jar.writestr(extra, b'fixture')

    def write_record(self):
        self.record = {
            'schemaVersion': 1, 'entrypoint': contract.ENTRYPOINT, 'javaRelease': 8,
            'files': {name: {'sha256': contract.digest(self.runtime / name), 'bytes': (self.runtime / name).stat().st_size}
                      for name in (contract.LEAF_PATH, contract.NATIVE_PATH, contract.DEPENDENCY_PATH)},
            'source': {'path': contract.LEAF_SOURCE.relative_to(contract.ROOT).as_posix(),
                       'sha256': contract.digest(contract.LEAF_SOURCE)},
            'nativeSource': {'apkSha256': contract.APK_SHA256, 'member': contract.APK_MEMBER,
                             'abi': 'aarch64', 'librarySha256': contract.NATIVE_SHA256},
            'upstreamLicense': {'status': contract.LICENSE_STATUS, 'distributionApproved': False, 'grantIncluded': False},
        }
        self.save_record()

    def save_record(self):
        self.provenance.write_text(json.dumps(self.record), encoding='utf-8')

    def test_valid_component_layout_and_unapproved_provenance(self):
        result = contract.verify_layout(self.runtime)
        self.assertFalse(result['upstreamLicense']['distributionApproved'])

    def test_each_required_component_is_mandatory(self):
        for name in contract.REQUIRED:
            file = self.runtime / name
            data = file.read_bytes()
            file.unlink()
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'REGISTRATION_RUNTIME_MISSING'):
                contract.verify_layout(self.runtime)
            file.write_bytes(data)

    def test_native_hash_change_is_not_a_new_accepted_library(self):
        self.native.write_bytes(b'changed-fixture')
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_NATIVE_HASH'):
            contract.verify_layout(self.runtime)

    def test_dependency_hash_change_is_rejected(self):
        self.dependency.write_bytes(b'changed-dependency')
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_DEPENDENCY_HASH'):
            contract.verify_layout(self.runtime)

    def test_component_record_hash_must_match_actual_file(self):
        self.record['files'][contract.LEAF_PATH]['sha256'] = '0' * 64
        self.save_record()
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_PROVENANCE_HASH'):
            contract.verify_layout(self.runtime)

    def test_signer_dependency_and_test_classes_cannot_enter_leaf(self):
        for extra in ('com/hongguo/sign/DomesticSigner.class', 'com/github/unidbg/AndroidEmulator.class',
                      contract.CLASS_PREFIX + 'OfflineTest.class'):
            self.write_jar(extra=extra)
            with self.subTest(extra=extra), self.assertRaisesRegex(RuntimeError, 'REGISTRATION_LEAF_CONTENTS'):
                contract.verify_layout(self.runtime)

    def test_host_jdk_only_class_is_rejected(self):
        self.write_jar(major=55)
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_LEAF_JAVA_RELEASE'):
            contract.verify_layout(self.runtime)

    def test_upstream_provenance_does_not_forge_a_license_grant(self):
        for key in ('distributionApproved', 'grantIncluded'):
            self.record['upstreamLicense'][key] = True
            self.save_record()
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, 'REGISTRATION_PROVENANCE_LICENSE'):
                contract.verify_layout(self.runtime)
            self.record['upstreamLicense'][key] = False

    def test_apk_member_and_hash_are_fixed(self):
        self.record['nativeSource']['member'] = 'lib/x86/libEncryptor.so'
        self.save_record()
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_PROVENANCE_NATIVE_SOURCE'):
            contract.verify_layout(self.runtime)

    def test_current_leaf_source_is_bound_to_the_record(self):
        self.record['source']['sha256'] = '0' * 64
        self.save_record()
        with self.assertRaisesRegex(RuntimeError, 'REGISTRATION_PROVENANCE_SOURCE'):
            contract.verify_layout(self.runtime)

    def test_bootstrap_requires_the_same_registration_files(self):
        bootstrap = load_tool('bootstrap-runtime')
        self.assertTrue(set(contract.REQUIRED).issubset(bootstrap.REQUIRED))
        with patch.object(bootstrap, 'REQUIRED', (*contract.REQUIRED, contract.DEPENDENCY_PATH)):
            bootstrap.verify_layout(self.runtime)

    def test_wrong_explicit_source_fails_before_compilation_or_copying(self):
        prepare = load_tool('prepare-registration-runtime')
        apk = self.runtime.parent / 'wrong.apk'
        apk.write_bytes(b'wrong-public-fixture')
        prepare.DEPENDENCY_SHA256 = contract.DEPENDENCY_SHA256
        with patch.object(prepare.subprocess, 'run') as run, self.assertRaisesRegex(RuntimeError, 'REGISTRATION_SOURCE_APK_HASH'):
            prepare.prepare(self.runtime, apk=apk)
        run.assert_not_called()
        self.assertEqual(self.native.read_bytes(), b'local-native-fixture')

    def test_leaf_build_uses_workspace_cache_not_runtime(self):
        source = (contract.ROOT / 'tools/build-tt-encrypt-leaf.py').read_text(encoding='utf-8')
        self.assertIn("ROOT / '_work' / 'tt-encrypt-leaf-build'", source)
        self.assertNotIn("target.parent / 'tt-encrypt-leaf-build'", source)
        self.assertIn('TemporaryDirectory', source)

    def test_domestic_builder_scope_excludes_registration_sources(self):
        source = (contract.ROOT / 'tools/build-domestic-signer.py').read_text(encoding='utf-8')
        self.assertIn("native/sign/src/com/hongguo/sign", source)
        self.assertNotIn("(ROOT/'native/sign/src').rglob", source)

    def test_prepare_runtime_reuses_only_complete_verified_components(self):
        prepare = load_tool('prepare_runtime')
        destination = self.runtime.parent / 'destination'
        dependency = destination / contract.DEPENDENCY_PATH
        dependency.parent.mkdir(parents=True, exist_ok=True)
        dependency.write_bytes(self.dependency.read_bytes())
        prepare.prepare_registration(self.runtime, destination)
        self.assertEqual(contract.verify_layout(destination)['files'], self.record['files'])

    def test_prepare_runtime_missing_source_does_not_silently_skip_registration(self):
        prepare = load_tool('prepare_runtime')
        with self.assertRaisesRegex(RuntimeError, 'registration-apk'):
            prepare.prepare_registration(self.runtime.parent / 'empty-source', self.runtime.parent / 'empty-runtime')

    def test_packaging_validates_layout_before_archiving(self):
        source = (contract.ROOT / 'tools/package-runtime.py').read_text(encoding='utf-8')
        self.assertLess(source.index('bootstrap.verify_layout(runtime)'), source.index('with zipfile.ZipFile'))
        self.assertIn('zipfile.ZipInfo', source)


if __name__ == '__main__':
    unittest.main()

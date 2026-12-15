"""Registration I/O is injected; no real profile, endpoint or signer is used."""
import json
import gzip
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid
import types
from urllib.parse import parse_qs, urlsplit

from service.device_identity import DeviceIdentityStore, IdentityError, RegistrationResult
from service.device_registration import DeviceRegistrar, IdentityWorker, CandidateValidator, CandidateTransport, NativeRegistrationEncoder


WORK = Path(__file__).resolve().parents[2] / '_work' / 'device-registration-tests'


class DeviceRegistrationTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='case-', dir=WORK)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_encoder_preflight_requires_local_files_and_matching_library(self):
        runtime = self.root / 'runtime'
        library = runtime / 'capture/registration/libEncryptor.so'
        leaf = runtime / 'sign/registration-encoder.jar'
        dependency = runtime / 'sign/unidbg-sign.jar'
        java = runtime / 'jre/bin' / ('java.exe' if os.name == 'nt' else 'java')
        for path in (library, leaf, dependency, java):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'local-fixture')
        expected = hashlib.sha256(b'local-fixture').hexdigest()
        with patch('service.device_registration._ENCRYPTOR_HASH', expected):
            encoder = NativeRegistrationEncoder(runtime, self.root / 'data')
            self.assertTrue(encoder.available())
            leaf.unlink()
            self.assertFalse(encoder.available())
            leaf.write_bytes(b'local-fixture')
            library.write_bytes(b'changed-local-fixture')
            self.assertFalse(encoder.available())

    def test_registration_uses_seed_and_frozen_profile_without_accounts(self):
        seen = []
        def encode(payload):
            seen.append(json.loads(gzip.decompress(payload)))
            return b'encoded-fixture'
        def post(url, payload, headers):
            self.assertTrue(payload == b'encoded-fixture')
            self.assertNotIn('cookie', {key.lower() for key in headers})
            self.assertNotIn('x-tt-token', {key.lower() for key in headers})
            self.assertIn('tt_data=a', url)
            return 200, {'device_id_str': '210', 'install_id_str': '310'}
        registrar = DeviceRegistrar(self.root, encode=encode, post=post)
        profile = {'aid': '8662', 'version_code': '74732', 'version_name': '7.4.7.32', 'channel': 'fixture'}
        store = DeviceIdentityStore(self.root / 'data', profile=profile)
        committed = store.ensure_identity(registrar)
        self.assertEqual(seen[0]['magic_tag'], 'ss_app_log')
        self.assertTrue(seen[0]['header']['cdid'] == committed['cdid'])
        self.assertEqual(seen[0]['header']['version_code'], 74732)
        self.assertNotIn('device_id', seen[0]['header'])
        self.assertNotIn('install_id', seen[0]['header'])

    def test_production_registration_uses_new_anonymous_json_profile(self):
        seen = []
        def post(url, payload, headers):
            seen.append((url, json.loads(payload), headers))
            return 200, {'device_id_str': '210', 'install_id_str': '310'}
        registrar = DeviceRegistrar(self.root, post=post)
        self.assertTrue(registrar.available())
        committed = DeviceIdentityStore(self.root / 'data').ensure_identity(registrar)
        self.assertEqual(committed['device_id'], '210')
        self.assertEqual(committed['iid'], '310')
        url, body, headers = seen[0]
        self.assertEqual(url, 'https://log.snssdk.com/service/2/device_register/?aid=8662&app_name=novelread')
        self.assertEqual(body['magic_tag'], 'ss_app_log')
        self.assertEqual(body['header']['device_model'], '25053RT47C')
        self.assertEqual(body['header']['device_brand'], 'Redmi')
        self.assertEqual(body['header']['device_manufacturer'], 'Xiaomi')
        self.assertEqual(body['header']['channel'], 'update_64')
        self.assertEqual(body['header']['os_version'], '16')
        self.assertEqual(body['header']['os_api'], 36)
        self.assertEqual(body['header']['version_code'], 73932)
        self.assertEqual(body['header']['cdid'], committed['cdid'])
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertNotIn('Cookie', headers)

    def test_registered_candidate_retries_validation_without_registering_again(self):
        registrations, validations = [], []
        def register(seed):
            registrations.append(1)
            return RegistrationResult.from_response({'device_id': '210', 'install_id': '310'}, http_status=200)
        def validate(candidate):
            validations.append(1)
            return len(validations) == 2
        worker = IdentityWorker(DeviceIdentityStore(self.root / 'data'), register, validate, delays=(0,))
        worker.start()
        self.assertTrue(worker.wait(3))
        self.assertEqual(worker.store.status()['phase'], 'committed')
        self.assertEqual(len(registrations), 1)
        self.assertEqual(len(validations), 2)
        worker.close()

    def test_close_after_encoding_prevents_a_new_registration_post(self):
        entered, release = threading.Event(), threading.Event()
        posts = []
        class Encoder:
            def __call__(self, payload):
                entered.set()
                release.wait(2)
                return b'encoded-fixture'
            def close(self):
                release.set()
        registrar = DeviceRegistrar(self.root, encode=Encoder(), post=lambda *args: posts.append(1))
        worker = IdentityWorker(DeviceIdentityStore(self.root / 'cancel'), registrar, lambda candidate: True, delays=())
        worker.start()
        self.assertTrue(entered.wait(2))
        worker.close()
        self.assertTrue(worker.wait(2))
        self.assertEqual(posts, [])
        self.assertNotEqual(worker.store.status()['phase'], 'committed')

    def test_candidate_probe_rejects_boolean_and_float_business_success(self):
        candidate = {'device_id': '210', 'iid': '310', 'cdid': str(uuid.uuid4())}
        for invalid in (False, 0.0):
            response = types.SimpleNamespace(status_code=200, json=lambda: {'code': invalid})
            sdk = types.SimpleNamespace(CFG={'base_query': {}, 'session_headers': {}}, HOST='fixture.invalid',
                                        sign=lambda *args: {}, http_request=lambda *args, **kwargs: response)
            with self.subTest(kind=type(invalid).__name__), self.assertRaises(IdentityError):
                CandidateTransport(sdk, candidate)('GET', '/reading/user/info/v')

    def test_candidate_probe_cannot_override_identity_with_query_or_mutate_profile(self):
        seen = []
        candidate = {'device_id': '210', 'iid': '310', 'cdid': str(uuid.uuid4()),
                     'protocol_profile': {'version_code': '74732'}}
        response = types.SimpleNamespace(status_code=200, json=lambda: {'code': 0})
        def http(method, url, **kwargs):
            seen.append(parse_qs(urlsplit(url).query))
            return response
        sdk = types.SimpleNamespace(CFG={'base_query': {}, 'session_headers': {}}, HOST='fixture.invalid',
                                    sign=lambda *args: {}, http_request=http)
        transport = CandidateTransport(sdk, candidate)
        candidate['protocol_profile']['version_code'] = '99999'
        with self.assertRaises(IdentityError):
            transport('GET', '/reading/user/info/v', query={'device_id': '999'})
        transport('GET', '/reading/user/info/v')
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]['version_code'], ['74732'])


if __name__ == '__main__':
    unittest.main()

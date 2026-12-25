"""Offline independent-device lifecycle tests; identifiers are generated fixtures."""
from pathlib import Path
import ast
import copy
from contextlib import contextmanager
import hashlib
import json
import io
import multiprocessing
import os
import requests
import sys
import tempfile
import threading
import types
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
import traceback
from unittest.mock import Mock, patch

from service.device_identity import DeviceIdentityStore, IdentityError, RegistrationResult


WORK = Path(__file__).resolve().parents[2] / "_work" / "device-identity-tests"


def _process_identity_case(directory, calls_path, start, results, crash_after_candidate=False):
    """Spawned-process fixture; imports only this offline state machine."""
    network_attempts = []
    def denied(*args, **kwargs):
        network_attempts.append(True)
        raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
    with patch('socket.socket', denied), patch('socket.create_connection', denied):
        try:
            if not start.wait(10):
                raise RuntimeError('FIXTURE_START_TIMEOUT')
            def register(seed):
                with Path(calls_path).open('ab') as handle:
                    handle.write(b'1')
                    handle.flush()
                    os.fsync(handle.fileno())
                return RegistrationResult.from_response({'device_id': '7011', 'install_id': '7101'}, http_status=200)
            def validate(candidate):
                if crash_after_candidate:
                    os._exit(73)
                return True
            store = DeviceIdentityStore(directory, lock_timeout=10, profile={'version_code': '74732'})
            value = store.ensure_identity(register, validate, require_session_validation=True)
            results.put({'ok': True, 'phase': store.status()['phase'],
                         'registrationAttempts': store.status()['registrationAttempts'],
                         'snapshotHash': hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest(),
                         'networkAttempts': len(network_attempts)})
        except BaseException as error:
            results.put({'ok': False, 'errorType': type(error).__name__,
                         'networkAttempts': len(network_attempts)})


class DeviceIdentityTests(unittest.TestCase):
    def setUp(self):
        self.network_attempts = []
        def denied(*args, **kwargs):
            self.network_attempts.append(True)
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        for name in ('socket.socket', 'socket.create_connection'):
            network = patch(name, denied)
            network.start()
            self.addCleanup(network.stop)
        self.addCleanup(lambda: self.assertEqual(len(self.network_attempts), 0))
        WORK.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="case-", dir=WORK)
        self.root = Path(self.directory.name).resolve()
        self.assertTrue(WORK.resolve() in self.root.parents)
        self.addCleanup(self.directory.cleanup)
        self.registrations = []

    @staticmethod
    def reseal(record):
        payload = json.dumps({key: value for key, value in record.items() if key != 'identity_integrity'},
                             ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('utf-8')
        record['identity_integrity'] = hashlib.sha256(payload).hexdigest()
        return json.dumps(record).encode('utf-8')

    def register(self, seed):
        self.registrations.append(dict(seed))
        number = len(self.registrations)
        return RegistrationResult.from_response(
            {"device_id": number + 10, "install_id": number + 100}, http_status=200)

    def test_separate_installations_commit_independent_identity_and_reuse_it(self):
        first = DeviceIdentityStore(self.root / "one")
        second = DeviceIdentityStore(self.root / "two")
        one = first.ensure_identity(self.register)
        two = second.ensure_identity(self.register)
        self.assertFalse(one["device_id"] == two["device_id"])
        self.assertFalse(one["iid"] == two["iid"])
        self.assertFalse(one["cdid"] == two["cdid"])
        again = DeviceIdentityStore(self.root / "one").ensure_identity(self.register)
        self.assertTrue(one == again)
        self.assertEqual(len(self.registrations), 2)
        self.assertEqual(first.status()["phase"], "committed")

    def test_registration_persists_klink_egdi_for_followup_requests(self):
        directory = self.root / "klink"
        token = "K" * 56

        def register(seed):
            return RegistrationResult.from_response(
                {"device_id": "6011", "install_id": "6101", "klink_egdi": token},
                http_status=200)

        committed = DeviceIdentityStore(directory).ensure_identity(register)
        self.assertEqual(token, committed["klink_egdi"])
        reloaded = DeviceIdentityStore(directory).ensure_identity(register)
        self.assertEqual(token, reloaded["klink_egdi"])
        record = json.loads((directory / "desktop-device.json").read_text(encoding="utf-8"))
        self.assertEqual(token, record["klink_egdi"])
        with self.assertRaises(IdentityError) as failure:
            RegistrationResult.from_response(
                {"device_id": "6011", "install_id": "6101", "klink_egdi": "bad\nvalue"},
                http_status=200)
        self.assertEqual(failure.exception.code, "REGISTRATION_REJECTED")

    def legacy(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        previous = {"device_id": "401", "iid": "501", "cdid": str(uuid.uuid4()),
                    "registered": True, "source": "bundled",
                    "normal_session_id": str(uuid.uuid4()) + "#1",
                    "cold_start_session_id": str(uuid.uuid4())}
        (directory / "desktop-device.json").write_text(json.dumps(previous), encoding="utf-8")
        return previous

    def test_failed_migration_validation_keeps_previous_active_and_retries_candidate(self):
        directory = self.root / "migration"
        previous = self.legacy(directory)
        first = DeviceIdentityStore(directory)
        with self.assertRaises(IdentityError) as failure:
            first.ensure_identity(self.register, lambda candidate: False, require_session_validation=True)
        self.assertEqual(failure.exception.code, "SESSION_VALIDATION_FAILED")
        pending = json.loads(first.path.read_text(encoding="utf-8"))
        self.assertTrue(pending["device_id"] == previous["device_id"])
        self.assertTrue(pending["iid"] == previous["iid"])
        self.assertEqual(first.status()["phase"], "pending_validation")
        again = DeviceIdentityStore(directory).ensure_identity(
            self.register, lambda candidate: True, require_session_validation=True)
        self.assertEqual(len(self.registrations), 1)
        self.assertFalse(again["device_id"] == previous["device_id"])
        self.assertEqual(DeviceIdentityStore(directory).status()["phase"], "committed")

    def test_protocol_sessions_are_generated_once_and_legacy_values_are_preserved(self):
        first = DeviceIdentityStore(self.root / "fresh")
        initial = first.ensure_identity(self.register)
        self.assertTrue(bool(initial.get("normal_session_id")))
        self.assertTrue(bool(initial.get("cold_start_session_id")))
        protocol = first.protocol_identity()
        again = first.ensure_session_ids()
        for key in ("device_id", "iid", "cdid", "normal_session_id", "cold_start_session_id"):
            self.assertTrue(initial[key] == protocol[key] == again[key])
        old = self.legacy(self.root / "legacy")
        migrated = DeviceIdentityStore(self.root / "legacy").ensure_identity(self.register)
        self.assertTrue(migrated["normal_session_id"] == old["normal_session_id"])
        self.assertTrue(migrated["cold_start_session_id"] == old["cold_start_session_id"])

    def vendor_functions(self, directory):
        source = Path(__file__).resolve().parents[1] / "vendor" / "desktop_account.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        wanted = {"_identity_store", "_write_device", "load_device", "_session_ids", "device_issue"}
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
        namespace = {"DEVICE_PATH": str(directory / "desktop-device.json"), "_DATA_DIR": str(directory),
                     "DeviceIdentityStore": DeviceIdentityStore, "IdentityError": IdentityError,
                     "os": os, "json": json, "io": io, "DEVICE_HINT": "identity pending",
                     "identity_loader": None, "identity_runtime_available": None,
                     "_device_lock": threading.RLock(),
                     "_from_bundled": lambda: None}
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(source), "exec"), namespace)
        return namespace

    def test_vendor_reads_committed_snapshot_and_cannot_overwrite_its_receipt(self):
        directory = self.root / "vendor"
        store = DeviceIdentityStore(directory)
        expected = store.ensure_identity(self.register)
        vendor = self.vendor_functions(directory)
        loaded = vendor["load_device"]()
        self.assertTrue(loaded["device_id"] == expected["device_id"])
        self.assertTrue(vendor["_write_device"](loaded))
        self.assertTrue(vendor["_session_ids"]()["normal_session_id"] == expected["normal_session_id"])
        self.assertTrue(store.load_identity()["iid"] == expected["iid"])
        self.assertEqual(store.status()["phase"], "committed")
        rejected = {**loaded, "device_id": "777"}
        self.assertFalse(vendor["_write_device"](rejected))
        self.assertTrue(store.load_identity()["device_id"] == expected["device_id"])

    def test_vendor_does_not_treat_shared_legacy_or_missing_identity_as_ready(self):
        for directory in (self.root / "missing", self.root / "legacy"):
            if directory.name == "legacy":
                self.legacy(directory)
            vendor = self.vendor_functions(directory)
            loaded = vendor["load_device"]()
            self.assertIs(loaded.get("registered"), False)
            self.assertTrue(vendor["device_issue"]()[0])
            self.assertFalse(vendor["_write_device"]({"device_id": "777", "iid": "888"}))

    @contextmanager
    def runtime_without_encoder(self):
        """Exercise the real provider and account module with an empty runtime."""
        service = Path(__file__).resolve().parents[1]
        vendor = types.ModuleType('vendor')
        vendor.__path__ = [str(service / 'vendor')]
        vendor.hongguo = types.SimpleNamespace(_API_HOSTS=())
        modules = {'vendor': vendor, 'vendor.hongguo': vendor.hongguo, 'requests': requests}
        with patch.object(sys, 'path', [str(service), *sys.path]), patch.dict(os.environ), \
                patch.dict(sys.modules, modules):
            sys.modules.pop('vendor.desktop_account', None)
            import provider
            with patch.object(provider, 'SessionVault') as vault, \
                    patch.object(provider, 'OfficialWebSearch'), \
                    patch.object(provider, 'cached_playback_hosts', return_value=()), \
                    patch.object(threading.Thread, 'start'), \
                    patch.object(provider, 'IdentityWorker') as worker, \
                    patch('subprocess.Popen', side_effect=AssertionError('OFFLINE_TEST_PROCESS_FORBIDDEN')):
                vault.return_value.load.side_effect = dict
                app = provider.Provider.from_runtime(self.root, self.root / 'empty-runtime', '')
                try:
                    self.assertIs(app.device_identity_worker, worker.return_value)
                    worker.assert_called_once()
                    self.assertIs(app.sdk.identity_loader.__self__, app.device_identity_store)
                    self.assertEqual(app.sdk.identity_loader.__name__, "active_identity")
                    self.assertIs(app.sdk.committed_identity_loader.__self__, app.device_identity_store)
                    self.assertEqual(app.sdk.committed_identity_loader.__name__, "committed_identity")
                    self.assertIs(app.account.identity_loader.__self__, app.device_identity_store)
                    self.assertEqual(app.account.identity_loader.__name__, "active_identity")
                    yield app
                finally:
                    app.close()
                vault.return_value.save.assert_not_called()
                vault.return_value.clear.assert_not_called()

    def test_missing_runtime_keeps_pending_seed_and_reports_no_background_retry(self):
        with self.runtime_without_encoder() as app:
            status = app.device_identity_store.status()
            self.assertEqual(status['phase'], 'pending_registration')
            self.assertEqual(status['registrationAttempts'], 0)
            persisted = app.device_identity_store.path.read_bytes()
            self.assertTrue(bool(persisted))
            session = app.account.public_session({})
            self.assertFalse(session['deviceReady'])
            self.assertNotIn('后台', session['deviceHint'])
            self.assertIn('稍后重试', session['deviceHint'])
            self.assertEqual(app.session(), {
                'loggedIn': False, 'uid': '', 'nickname': '', 'avatar': '', 'mobile': '',
            })
            for availability in (True, False, None):
                with patch.object(app.account, 'identity_runtime_available', availability):
                    if availability is False:
                        self.assertIs(app.session().get('deviceInitializationPaused'), True)
                    else:
                        self.assertNotIn('deviceInitializationPaused', app.session())
            for fields in ({'loggedIn': True, 'deviceReady': False}, {'loggedIn': False},
                           {'loggedIn': False, 'deviceReady': True}):
                with patch.object(app.account, 'public_session', return_value={**fields, 'deviceHint': 'untrusted'}):
                    public = app.session()
                    self.assertNotIn('deviceInitializationPaused', public)
                    self.assertNotIn('deviceHint', public)
        with self.runtime_without_encoder() as app:
            self.assertTrue(app.device_identity_store.path.read_bytes() == persisted)
            self.assertEqual(app.device_identity_store.status()['registrationAttempts'], 0)

    def test_missing_runtime_preserves_pending_validation_and_its_attempt_count(self):
        store = DeviceIdentityStore(self.root)
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register, lambda candidate: False)
        self.assertEqual(store.status()['phase'], 'pending_validation')
        persisted = store.path.read_bytes()
        with self.runtime_without_encoder() as app:
            self.assertTrue(app.device_identity_store.path.read_bytes() == persisted)
            self.assertEqual(app.device_identity_store.status()['registrationAttempts'], 1)
            self.assertIn('稍后重试', app.account.device_issue()[1])
            self.assertNotIn('deviceInitializationPaused', app.session())

    def test_missing_runtime_preserves_independent_identity_and_disables_bundled_loader(self):
        store = DeviceIdentityStore(self.root)
        expected = store.ensure_identity(self.register)
        persisted = store.path.read_bytes()
        with self.runtime_without_encoder() as app:
            self.assertTrue(app.device_identity_store.path.read_bytes() == persisted)
            self.assertTrue(app.account.load_device() == expected)
            self.assertEqual(app.account.device_issue(), (False, ''))
            self.assertNotIn('deviceInitializationPaused', app.session())
            with patch('builtins.open') as reader:
                self.assertTrue(app.account._from_bundled() is None)
                reader.assert_not_called()

    def test_missing_runtime_returns_only_local_hint_for_device_errors(self):
        with self.runtime_without_encoder() as app:
            from provider import ProviderError
            mobile = '13' + '0' * 9
            with patch.object(app.account, 'log_event'), \
                    patch.object(app.account, '_call', side_effect=AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')):
                for action, code in ((lambda: app.send_code(mobile), 'SMS_SEND_FAILED'),
                                     (lambda: app.login(mobile, '0' * 6), 'LOGIN_FAILED')):
                    with self.assertRaises(ProviderError) as failure:
                        action()
                    self.assertEqual(failure.exception.code, code)
                    self.assertEqual(failure.exception.message, app.account.device_issue()[1])
            with patch.object(app.account, 'send_code', return_value={'ok': False, 'error': 'untrusted'}):
                with self.assertRaises(ProviderError) as failure:
                    app.send_code(mobile)
                self.assertNotIn('untrusted', failure.exception.message)
                self.assertNotIn('组件', failure.exception.message)

    def test_shared_ids_are_rejected_even_on_a_fresh_install(self):
        store = DeviceIdentityStore(self.root / "shared", forbidden_identities=[{"device_id": "11", "iid": "101"}])
        with self.assertRaises(IdentityError) as failure:
            store.ensure_identity(self.register)
        self.assertEqual(failure.exception.code, "REGISTRATION_REJECTED")
        self.assertEqual(store.status()["phase"], "pending_registration")

    def test_pending_keeps_active_profile_until_candidate_is_validated(self):
        directory = self.root / "profile"
        previous = self.legacy(directory)
        old_profile = {"version_code": "73932", "version_name": "7.3.9.32"}
        new_profile = {"version_code": "74732", "version_name": "7.4.7.32"}
        store = DeviceIdentityStore(directory, profile=new_profile, legacy_profile=old_profile)
        store.prepare(require_session_validation=True)
        active = store.active_identity()
        self.assertTrue(active["device_id"] == previous["device_id"])
        self.assertTrue(active["protocol_profile"] == old_profile)
        with self.assertRaises(IdentityError) as pending:
            store.committed_identity()
        self.assertEqual(pending.exception.code, "IDENTITY_NOT_COMMITTED")
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register, lambda candidate: False, require_session_validation=True)
        self.assertTrue(store.active_identity()["device_id"] == previous["device_id"])
        self.assertTrue(store.active_identity()["protocol_profile"] == old_profile)
        with self.assertRaises(IdentityError):
            store.committed_identity()
        committed = store.ensure_identity(self.register, lambda candidate: True, require_session_validation=True)
        self.assertTrue(committed["protocol_profile"] == new_profile)
        self.assertEqual(store.committed_identity(), committed)
        restarted = DeviceIdentityStore(directory, profile={"version_code": "99999"}).load_identity()
        self.assertTrue(restarted["protocol_profile"] == new_profile)
        self.assertTrue(restarted["device_id"] == committed["device_id"])
        self.assertEqual(len(self.registrations), 1)

    def test_revision_one_identity_rotates_once_and_preserves_sessions(self):
        directory = self.root / 'revision-migration'
        old_profile = {'version_code': '73932', 'version_name': '7.3.9.32'}
        original = DeviceIdentityStore(directory, profile=old_profile).ensure_identity(self.register)
        self.assertEqual(len(self.registrations), 1)
        record = json.loads(DeviceIdentityStore(directory).path.read_text(encoding='utf-8'))
        record['identity_state']['registry_revision'] = 1
        payload = self.reseal(record)
        (directory / 'desktop-device.json').write_bytes(payload)
        (directory / 'desktop-device.json.bak').write_bytes(payload)

        new_profile = {'version_code': '73932', 'version_name': '7.3.9.32', 'channel': 'update_64'}
        store = DeviceIdentityStore(directory, profile=new_profile)
        store.prepare(require_session_validation=True)
        self.assertEqual(store.status()['phase'], 'pending_registration')
        active = store.active_identity()
        self.assertEqual(active['device_id'], original['device_id'])
        self.assertEqual(active['protocol_profile'], old_profile)
        migration = json.loads(store.path.read_text(encoding='utf-8'))['identity_state']
        self.assertEqual(migration['registry_revision'], 3)
        self.assertEqual(migration['migrated_from_revision'], 1)

        committed = store.ensure_identity(self.register, lambda candidate: True,
                                          require_session_validation=True)
        self.assertEqual(len(self.registrations), 2)
        self.assertNotEqual(committed['device_id'], original['device_id'])
        self.assertNotEqual(committed['iid'], original['iid'])
        self.assertEqual(committed['protocol_profile'], new_profile)
        self.assertEqual(committed['normal_session_id'], original['normal_session_id'])
        self.assertEqual(committed['cold_start_session_id'], original['cold_start_session_id'])
        repeated = DeviceIdentityStore(directory, profile=new_profile).ensure_identity(self.register)
        self.assertEqual(repeated['device_id'], committed['device_id'])
        self.assertEqual(len(self.registrations), 2)

    def test_revision_two_identity_rotates_to_revision_three_once(self):
        directory = self.root / 'revision-two-migration'
        old_profile = {'version_code': '73932', 'version_name': '7.3.9.32'}
        original = DeviceIdentityStore(directory, profile=old_profile).ensure_identity(self.register)
        record = json.loads(DeviceIdentityStore(directory).path.read_text(encoding='utf-8'))
        record['identity_state']['registry_revision'] = 2
        payload = self.reseal(record)
        (directory / 'desktop-device.json').write_bytes(payload)
        (directory / 'desktop-device.json.bak').write_bytes(payload)

        new_profile = {'version_code': '74732', 'version_name': '7.4.7.32',
                       'channel': 'seo_laxin_pc_android'}
        store = DeviceIdentityStore(directory, profile=new_profile)
        store.prepare(require_session_validation=True)
        self.assertEqual(store.status()['phase'], 'pending_registration')
        self.assertEqual(store.active_identity()['device_id'], original['device_id'])
        migration = json.loads(store.path.read_text(encoding='utf-8'))['identity_state']
        self.assertEqual(migration['registry_revision'], 3)
        self.assertEqual(migration['migrated_from_revision'], 2)

        committed = store.ensure_identity(self.register, lambda candidate: True,
                                          require_session_validation=True)
        self.assertEqual(len(self.registrations), 2)
        self.assertNotEqual(committed['device_id'], original['device_id'])
        self.assertNotEqual(committed['iid'], original['iid'])
        self.assertEqual(committed['protocol_profile'], new_profile)
        self.assertEqual(committed['normal_session_id'], original['normal_session_id'])
        self.assertEqual(committed['cold_start_session_id'], original['cold_start_session_id'])
        repeated = DeviceIdentityStore(directory, profile=new_profile).ensure_identity(self.register)
        self.assertEqual(repeated['device_id'], committed['device_id'])
        self.assertEqual(len(self.registrations), 2)

    def test_registration_failure_does_not_expose_callback_error_or_rotate_seed(self):
        store = DeviceIdentityStore(self.root / 'failed')
        seeds = []
        private = 'fixture-private-' + uuid.uuid4().hex
        def unavailable(seed):
            seeds.append(dict(seed))
            raise RuntimeError(private)
        for _ in range(2):
            try:
                store.ensure_identity(unavailable)
            except IdentityError as error:
                output = ''.join(traceback.format_exception(error))
                self.assertFalse(private in output)
            else:
                self.fail('Failed registrar must not commit')
        self.assertTrue(seeds[0] == seeds[1])
        self.assertEqual(store.status()['phase'], 'pending_registration')
        self.assertFalse(store.status()['hasActive'])

    def test_lock_close_error_is_safe_and_releases_the_local_gate(self):
        store = DeviceIdentityStore(self.root / 'lock-error', lock_timeout=0)
        real_open = Path.open
        class Handle:
            def __init__(self, original):
                self.original = original
            def __getattr__(self, name):
                return getattr(self.original, name)
            def close(self):
                self.original.close()
                raise OSError('fixture-private-close')
        def fake_open(path, *args, **kwargs):
            opened = real_open(path, *args, **kwargs)
            return Handle(opened) if path == store.lock_path else opened
        with patch.object(Path, 'open', fake_open):
            with self.assertRaises(IdentityError) as failure:
                store.prepare()
        self.assertEqual(failure.exception.code, 'IDENTITY_STORAGE_UNAVAILABLE')
        store.prepare()
        self.assertEqual(store.status()['phase'], 'pending_registration')

    def test_concurrent_store_instances_only_register_one_candidate(self):
        directory = self.root / 'concurrent'
        stores = [DeviceIdentityStore(directory) for _ in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            identities = list(pool.map(lambda store: store.ensure_identity(self.register), stores))
        self.assertEqual(len(self.registrations), 1)
        self.assertTrue(all(value == identities[0] for value in identities))

    def test_crash_after_backup_commit_recovers_without_registration_or_validation(self):
        directory = self.root / 'interrupted'
        store = DeviceIdentityStore(directory)
        write = store._atomic_write
        def interrupted(target, payload):
            if target == store.path and json.loads(payload)['identity_state']['phase'] == 'committed':
                raise OSError('fixture-interrupted')
            return write(target, payload)
        with patch.object(store, '_atomic_write', interrupted):
            with self.assertRaises(IdentityError):
                store.ensure_identity(self.register)
        def forbidden(*args):
            self.fail('Persisted committed candidate must not perform I/O again')
        restored = DeviceIdentityStore(directory)
        result = restored.ensure_identity(forbidden, forbidden)
        self.assertEqual(len(self.registrations), 1)
        self.assertTrue(bool(result['device_id']))
        self.assertEqual(restored.status()['phase'], 'committed')
        self.assertTrue(restored.path.read_bytes() == restored.backup_path.read_bytes())

    def test_corrupt_primary_recovers_backup_and_unsupported_schema_blocks(self):
        store = DeviceIdentityStore(self.root / 'recovery')
        expected = store.ensure_identity(self.register)
        store.path.write_bytes(b'invalid-fixture')
        self.assertTrue(store.load_identity() == expected)
        self.assertTrue(store.path.read_bytes() == store.backup_path.read_bytes())
        changed = json.loads(store.path.read_text(encoding='utf-8'))
        changed['identity_state']['schema_version'] = 999
        store.path.write_text(json.dumps(changed), encoding='utf-8')
        self.assertEqual(store.status()['errorCode'], 'IDENTITY_SCHEMA_UNSUPPORTED')
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register)
        self.assertEqual(len(self.registrations), 1)

    def test_registration_rejects_failed_empty_and_conflicting_response_ids(self):
        invalid = [
            ({'device_id': 0, 'install_id': 3}, 200),
            ({'device_id': 2, 'install_id': 0}, 200),
            ({'device_id': True, 'install_id': 3}, 200),
            ({'device_id': 2, 'install_id': 3}, 503),
            ({'device_id': 2, 'install_id': 3, 'code': 7}, 200),
            ({'device_id': 2, 'install_id': 3, 'error_code': 7}, 200),
            ({'device_id': 2, 'device_id_str': '4', 'install_id': 3}, 200),
            ({'device_id': 2, 'install_id': 3, 'install_id_str': '4'}, 200),
            ({}, 200), ([], 200),
        ]
        for index, (response, status) in enumerate(invalid):
            with self.subTest(index=index), self.assertRaises(IdentityError):
                RegistrationResult.from_response(response, http_status=status)

    def test_status_never_contains_identity_values_and_app_upgrade_does_not_reallocate(self):
        directory = self.root / 'upgrade'
        original = DeviceIdentityStore(directory, profile={'version_code': '74732'}).ensure_identity(self.register)
        store = DeviceIdentityStore(directory, profile={'version_code': '99999'})
        again = store.ensure_identity(self.register)
        self.assertTrue(original == again)
        self.assertEqual(len(self.registrations), 1)
        public = json.dumps(store.status())
        for key in ('device_id', 'iid', 'cdid', 'installation_id', 'normal_session_id', 'cold_start_session_id'):
            self.assertFalse(original[key] in public)

    def test_validation_callback_cannot_mutate_candidate_protocol_profile(self):
        store = DeviceIdentityStore(self.root / 'immutable', profile={'version_code': '74732'})
        def mutate(candidate):
            candidate['protocol_profile']['version_code'] = '99999'
            return True
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register, mutate)
        saved = json.loads(store.path.read_text(encoding='utf-8'))
        self.assertEqual(saved['identity_state']['registration_profile']['version_code'], '74732')
        result = store.ensure_identity(self.register, lambda candidate: True)
        self.assertEqual(result['protocol_profile']['version_code'], '74732')
        self.assertEqual(len(self.registrations), 1)

    def test_three_registration_attempt_budget_survives_restart_and_same_seed(self):
        directory = self.root / 'budget'
        seen = []
        def rejected(seed):
            seen.append(dict(seed))
            raise RuntimeError('fixture-network-failed')
        for _ in range(6):
            with self.assertRaises(IdentityError):
                DeviceIdentityStore(directory).ensure_identity(rejected)
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(seed == seen[0] for seed in seen))
        public = DeviceIdentityStore(directory).status()
        self.assertEqual(public['registrationAttempts'], 3)
        self.assertEqual(public['registrationLimit'], 3)
        self.assertEqual(public['errorCode'], 'REGISTRATION_LIMIT_REACHED')

    def test_exhausted_budget_is_observable_without_a_fourth_callback(self):
        store = DeviceIdentityStore(self.root / 'budget-status')
        calls = []
        def rejected(seed):
            calls.append(dict(seed))
            raise RuntimeError('fixture-rejection')
        for _ in range(3):
            with self.assertRaises(IdentityError):
                store.ensure_identity(rejected)
        self.assertEqual(len(calls), 3)
        self.assertEqual(store.status()['registrationAttempts'], 3)
        self.assertEqual(store.status()['errorCode'], 'REGISTRATION_LIMIT_REACHED')

    def test_persisted_error_code_is_checked_before_public_status(self):
        store = DeviceIdentityStore(self.root / 'invalid-error-code')
        store.prepare()
        record = json.loads(store.path.read_text(encoding='utf-8'))
        marker = 'fixture-' + uuid.uuid4().hex
        record['identity_state']['error_code'] = marker
        payload = self.reseal(record)
        store.path.write_bytes(payload)
        store.backup_path.write_bytes(payload)
        public = store.status()
        self.assertEqual(public['errorCode'], 'IDENTITY_CORRUPT')
        self.assertFalse(marker in json.dumps(public))

    def test_commit_guard_error_is_safe_and_keeps_previous_active(self):
        directory = self.root / 'guard-failure'
        previous = self.legacy(directory)
        store = DeviceIdentityStore(directory)
        marker = 'fixture-' + uuid.uuid4().hex
        @contextmanager
        def failed_guard():
            raise RuntimeError(marker)
            yield
        try:
            store.ensure_identity(self.register, lambda candidate: True,
                                  require_session_validation=True, commit_guard=failed_guard)
        except Exception as error:
            self.assertTrue(isinstance(error, IdentityError), 'Guard must use a fixed safe error')
            self.assertFalse(marker in ''.join(traceback.format_exception(error)))
        else:
            self.fail('Guard rejection must not commit')
        self.assertTrue(store.active_identity()['device_id'] == previous['device_id'])
        self.assertEqual(store.status()['phase'], 'pending_validation')
        self.assertEqual(len(self.registrations), 1)

    def test_status_uses_current_snapshot_instead_of_stale_instance_error(self):
        directory = self.root / 'stale-status'
        first = DeviceIdentityStore(directory)
        def failed(seed):
            raise RuntimeError('fixture-failure')
        with self.assertRaises(IdentityError):
            first.ensure_identity(failed)
        second = DeviceIdentityStore(directory)
        with self.assertRaises(IdentityError):
            second.ensure_identity(self.register, lambda candidate: False)
        self.assertEqual(first.status()['errorCode'], 'SESSION_VALIDATION_FAILED')
        second.ensure_identity(self.register, lambda candidate: True)
        self.assertEqual(first.status()['phase'], 'committed')
        self.assertEqual(first.status()['errorCode'], '')

    def test_recovery_rejects_snapshots_from_different_installations(self):
        primary = DeviceIdentityStore(self.root / 'primary-install')
        primary.ensure_identity(self.register)
        unrelated = DeviceIdentityStore(self.root / 'unrelated-install')
        unrelated.prepare()
        record = json.loads(unrelated.path.read_text(encoding='utf-8'))
        record['identity_state']['generation'] = 100
        primary.backup_path.write_bytes(self.reseal(record))
        with self.assertRaises(IdentityError) as failure:
            DeviceIdentityStore(primary.directory).ensure_identity(self.register)
        self.assertEqual(failure.exception.code, 'IDENTITY_CORRUPT')
        self.assertEqual(len(self.registrations), 1)

    def test_recovery_rejects_higher_generation_that_regresses_a_commit(self):
        store = DeviceIdentityStore(self.root / 'phase-regression')
        store.prepare()
        pending = json.loads(store.path.read_text(encoding='utf-8'))
        store.ensure_identity(self.register)
        committed = json.loads(store.path.read_text(encoding='utf-8'))
        pending['identity_state']['generation'] = committed['identity_state']['generation'] + 1
        store.backup_path.write_bytes(self.reseal(pending))
        with self.assertRaises(IdentityError) as failure:
            DeviceIdentityStore(store.directory).ensure_identity(self.register)
        self.assertEqual(failure.exception.code, 'IDENTITY_CORRUPT')
        self.assertEqual(len(self.registrations), 1)

    def test_recovery_rejects_incompatible_valid_candidate_snapshots(self):
        mutations = {
            'profile': lambda record: record['identity_state']['registration_profile'].update(version_code='99999'),
            'budget': lambda record: record['identity_state'].update(registration_attempts=0),
            'candidate': lambda record: record['identity_state']['candidate'].update(device_id='901'),
            'session': lambda record: record.update(normal_session_id=str(uuid.uuid4()) + '#1'),
            'validation': lambda record: record['identity_state'].update(session_validation_required=False),
            'legacy': lambda record: record.update(device_id='902'),
            'active': lambda record: record.update(registered=False),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                directory = self.root / ('history-' + name)
                self.legacy(directory)
                store = DeviceIdentityStore(directory, profile={'version_code': '74732'})
                with self.assertRaises(IdentityError):
                    store.ensure_identity(self.register, lambda candidate: False, require_session_validation=True)
                newer = copy.deepcopy(json.loads(store.path.read_text(encoding='utf-8')))
                newer['identity_state']['generation'] += 1
                mutate(newer)
                store.backup_path.write_bytes(self.reseal(newer))
                self.assertEqual(DeviceIdentityStore(directory).status()['errorCode'], 'IDENTITY_CORRUPT')

    def test_recovery_rejects_committed_identity_change_in_a_newer_generation(self):
        store = DeviceIdentityStore(self.root / 'changed-commit')
        store.ensure_identity(self.register)
        newer = json.loads(store.path.read_text(encoding='utf-8'))
        newer['identity_state']['generation'] += 1
        newer['device_id'] = '903'
        store.backup_path.write_bytes(self.reseal(newer))
        self.assertEqual(DeviceIdentityStore(store.directory).status()['errorCode'], 'IDENTITY_CORRUPT')

    def test_interrupted_storage_matrix_preserves_account_and_resume_rules(self):
        expected = {
            ('seed', 'backup'): (1, 1, 1), ('seed', 'primary'): (1, 1, 1),
            ('reservation', 'backup'): (1, 1, 1), ('reservation', 'primary'): (1, 1, 2),
            ('candidate', 'backup'): (2, 1, 2), ('candidate', 'primary'): (1, 1, 1),
            ('commit', 'backup'): (1, 2, 1), ('commit', 'primary'): (1, 1, 1),
        }
        for (stage, copy_name), (registration_count, validation_count, reservations) in expected.items():
            with self.subTest(stage=stage, copy=copy_name):
                directory = self.root / (stage + '-' + copy_name)
                previous = self.legacy(directory)
                account_path = directory / 'account-fixture.bin'
                account_bytes = b'ordinary-account-fixture-' + os.urandom(32)
                account_path.write_bytes(account_bytes)
                store = DeviceIdentityStore(directory, profile={'version_code': '74732'})
                registrations, validations, injected = [], [], []
                def register(seed):
                    registrations.append(dict(seed))
                    return RegistrationResult.from_response({'device_id': '8011', 'install_id': '8101'}, http_status=200)
                def validate(candidate):
                    validations.append(dict(candidate))
                    return True
                write = store._atomic_write
                def interrupted(target, payload):
                    state = json.loads(payload)['identity_state']
                    current = ('seed' if state['phase'] == 'pending_registration' and state.get('registration_attempts', 0) == 0
                               else 'reservation' if state['phase'] == 'pending_registration'
                               else 'candidate' if state['phase'] == 'pending_validation' else 'commit')
                    selected = store.backup_path if copy_name == 'backup' else store.path
                    if not injected and current == stage and target == selected:
                        injected.append(True)
                        raise OSError('fixture-interruption')
                    return write(target, payload)
                with patch.object(store, '_atomic_write', interrupted):
                    with self.assertRaises(IdentityError) as failure:
                        store.ensure_identity(register, validate, require_session_validation=True)
                self.assertEqual(failure.exception.code, 'IDENTITY_STORAGE_UNAVAILABLE')
                self.assertEqual(len(injected), 1)
                self.assertTrue(account_path.read_bytes() == account_bytes)
                resumed = DeviceIdentityStore(directory, profile={'version_code': '99999'})
                committed = resumed.ensure_identity(register, validate, require_session_validation=True)
                self.assertEqual(len(registrations), registration_count)
                self.assertEqual(len(validations), validation_count)
                self.assertTrue(all(seed == registrations[0] for seed in registrations))
                self.assertEqual(committed['protocol_profile']['version_code'], '74732' if stage != 'seed' or copy_name != 'backup' else '99999')
                self.assertEqual(resumed.status()['registrationAttempts'], reservations)
                self.assertEqual(resumed.status()['errorCode'], '')
                for key in ('normal_session_id', 'cold_start_session_id'):
                    self.assertTrue(committed[key] == previous[key])
                self.assertTrue(account_path.read_bytes() == account_bytes)
                self.assertTrue(resumed.path.read_bytes() == resumed.backup_path.read_bytes())

    def test_cross_process_lock_allocates_one_candidate(self):
        context = multiprocessing.get_context('spawn')
        directory = self.root / 'process-lock'
        directory.mkdir()
        calls = directory / 'registrar-calls.bin'
        start, results = context.Event(), context.Queue()
        self.addCleanup(results.close)
        processes = [context.Process(target=_process_identity_case, args=(directory, calls, start, results)) for _ in range(4)]
        def cleanup():
            for process in processes:
                if process.pid is not None:
                    if process.is_alive():
                        process.terminate()
                    process.join(5)
        self.addCleanup(cleanup)
        for process in processes:
            process.start()
        start.set()
        observed = [results.get(timeout=15) for _ in processes]
        for process in processes:
            process.join(15)
            self.assertEqual(process.exitcode, 0)
        self.assertTrue(all(value.get('ok') for value in observed))
        self.assertTrue(all(value.get('networkAttempts') == 0 for value in observed))
        self.assertEqual(len({value['snapshotHash'] for value in observed}), 1)
        self.assertEqual(calls.stat().st_size, 1)
        self.assertTrue(all(value['registrationAttempts'] == 1 for value in observed))

    def test_process_exit_after_candidate_releases_lock_and_does_not_register_again(self):
        context = multiprocessing.get_context('spawn')
        directory = self.root / 'process-exit'
        previous = self.legacy(directory)
        account_path = directory / 'account-fixture.bin'
        account_bytes = b'ordinary-account-fixture-' + os.urandom(32)
        account_path.write_bytes(account_bytes)
        calls = directory / 'registrar-calls.bin'
        start, results = context.Event(), context.Queue()
        self.addCleanup(results.close)
        process = context.Process(target=_process_identity_case, args=(directory, calls, start, results, True))
        def cleanup():
            if process.is_alive():
                process.terminate()
            process.join(5)
        self.addCleanup(cleanup)
        process.start()
        start.set()
        process.join(15)
        self.assertEqual(process.exitcode, 73)
        restored = DeviceIdentityStore(directory, lock_timeout=0)
        self.assertEqual(restored.status()['phase'], 'pending_validation')
        self.assertTrue(restored.active_identity()['device_id'] == previous['device_id'])
        def forbidden(seed):
            self.fail('Persisted candidate must not allocate again')
        value = restored.ensure_identity(forbidden, lambda candidate: True, require_session_validation=True)
        self.assertEqual(calls.stat().st_size, 1)
        for key in ('normal_session_id', 'cold_start_session_id'):
            self.assertTrue(value[key] == previous[key])
        self.assertTrue(account_path.read_bytes() == account_bytes)

    def test_last_budget_candidate_can_validate_and_commit_after_restarts(self):
        directory = self.root / 'last-candidate'
        calls = []
        def register(seed):
            calls.append(dict(seed))
            if len(calls) < 3:
                raise RuntimeError('fixture-retry')
            return RegistrationResult.from_response({'device_id': '9011', 'install_id': '9101'}, http_status=200)
        for _ in range(2):
            with self.assertRaises(IdentityError):
                DeviceIdentityStore(directory, profile={'version_code': '74732'}).ensure_identity(register)
        for _ in range(4):
            with self.assertRaises(IdentityError):
                DeviceIdentityStore(directory, profile={'version_code': '99999'}).ensure_identity(register, lambda candidate: False)
        store = DeviceIdentityStore(directory)
        value = store.ensure_identity(register, lambda candidate: True)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(seed == calls[0] for seed in calls))
        self.assertEqual(value['protocol_profile']['version_code'], '74732')
        self.assertEqual(store.status()['phase'], 'committed')
        self.assertEqual(store.status()['registrationAttempts'], 3)

    def test_invalid_budget_values_block_without_callbacks(self):
        for index, invalid in enumerate((True, -1, 4, '1', 0.5, None)):
            with self.subTest(index=index):
                store = DeviceIdentityStore(self.root / ('invalid-budget-' + str(index)))
                store.prepare()
                record = json.loads(store.path.read_text(encoding='utf-8'))
                record['identity_state']['registration_attempts'] = invalid
                payload = self.reseal(record)
                store.path.write_bytes(payload)
                store.backup_path.write_bytes(payload)
                with self.assertRaises(IdentityError) as failure:
                    store.ensure_identity(self.register)
                self.assertEqual(failure.exception.code, 'IDENTITY_CORRUPT')
        self.assertEqual(len(self.registrations), 0)

    def test_existing_candidate_without_budget_field_survives_upgrade(self):
        store = DeviceIdentityStore(self.root / 'old-candidate', profile={'version_code': '74732'})
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register, lambda candidate: False)
        record = json.loads(store.path.read_text(encoding='utf-8'))
        record['identity_state'].pop('registration_attempts')
        payload = self.reseal(record)
        store.path.write_bytes(payload)
        store.backup_path.write_bytes(payload)
        restarted = DeviceIdentityStore(store.directory, profile={'version_code': '99999'})
        value = restarted.ensure_identity(self.register, lambda candidate: True)
        self.assertEqual(len(self.registrations), 1)
        self.assertEqual(value['protocol_profile']['version_code'], '74732')
        self.assertEqual(restarted.status()['phase'], 'committed')
        self.assertEqual(restarted.status()['registrationAttempts'], 0)

    def test_damaged_independent_receipt_cannot_be_reinterpreted_as_legacy(self):
        for name in ('missing-state', 'missing-state-and-integrity'):
            with self.subTest(name=name):
                store = DeviceIdentityStore(self.root / name)
                store.ensure_identity(self.register)
                record = json.loads(store.path.read_text(encoding='utf-8'))
                record.pop('identity_state')
                if name == 'missing-state-and-integrity':
                    record.pop('identity_integrity')
                payload = json.dumps(record).encode()
                store.path.write_bytes(payload)
                store.backup_path.write_bytes(payload)
                with self.assertRaises(IdentityError) as failure:
                    DeviceIdentityStore(store.directory).ensure_identity(self.register)
                self.assertEqual(failure.exception.code, 'IDENTITY_CORRUPT')
        self.assertEqual(len(self.registrations), 2)

    def test_unreadable_copy_is_not_overwritten_by_older_readable_state(self):
        store = DeviceIdentityStore(self.root / 'unreadable-newer-copy')
        store.prepare()
        old_primary = store.path.read_bytes()
        write = store._atomic_write
        def interrupted(target, payload):
            if target == store.path and json.loads(payload)['identity_state']['phase'] == 'pending_validation':
                raise OSError('fixture-primary-interrupted')
            return write(target, payload)
        with patch.object(store, '_atomic_write', interrupted), self.assertRaises(IdentityError):
            store.ensure_identity(self.register, lambda candidate: True)
        newest = store.backup_path.read_bytes()
        # Simulate a stale readable copy and a temporarily inaccessible durable
        # candidate; it must not be replaced by the stale pending seed.
        store.path.write_bytes(old_primary)
        real_open = Path.open
        def denied(path, *args, **kwargs):
            if path == store.backup_path and args and args[0] == 'rb':
                raise PermissionError('fixture-unreadable-backup')
            return real_open(path, *args, **kwargs)
        with patch.object(Path, 'open', denied):
            with self.assertRaises(IdentityError) as failure:
                DeviceIdentityStore(store.directory).ensure_identity(self.register)
        self.assertEqual(failure.exception.code, 'IDENTITY_STORAGE_UNAVAILABLE')
        self.assertEqual(len(self.registrations), 1)
        self.assertTrue(store.backup_path.read_bytes() == newest)

    def test_both_corrupt_copies_fail_without_registration_or_account_changes(self):
        directory = self.root / 'both-corrupt'
        previous = self.legacy(directory)
        account_path = directory / 'account-fixture.bin'
        account_bytes = b'ordinary-account-fixture-' + os.urandom(32)
        account_path.write_bytes(account_bytes)
        store = DeviceIdentityStore(directory)
        store.prepare(require_session_validation=True)
        store.path.write_bytes(b'fixture-corrupt-primary')
        store.backup_path.write_bytes(b'fixture-corrupt-backup')
        with self.assertRaises(IdentityError) as failure:
            DeviceIdentityStore(directory).ensure_identity(self.register, lambda candidate: True)
        self.assertEqual(failure.exception.code, 'IDENTITY_CORRUPT')
        self.assertEqual(len(self.registrations), 0)
        self.assertTrue(account_path.read_bytes() == account_bytes)
        self.assertEqual(store.status()['phase'], 'blocked')

    def test_legacy_recovery_preserves_sessions_if_only_backup_is_valid(self):
        directory = self.root / 'pending-backup'
        previous = self.legacy(directory)
        store = DeviceIdentityStore(directory)
        with self.assertRaises(IdentityError):
            store.ensure_identity(self.register, lambda candidate: False, require_session_validation=True)
        store.path.write_bytes(b'fixture-corrupt-primary')
        restored = DeviceIdentityStore(directory)
        self.assertEqual(restored.status()['phase'], 'pending_validation')
        self.assertTrue(restored.active_identity()['device_id'] == previous['device_id'])
        value = restored.ensure_identity(self.register, lambda candidate: True, require_session_validation=True)
        self.assertEqual(len(self.registrations), 1)
        for key in ('normal_session_id', 'cold_start_session_id'):
            self.assertTrue(value[key] == previous[key])

    def test_commit_guard_identity_error_suppresses_private_exception_context(self):
        directory = self.root / 'guard-chained-error'
        previous = self.legacy(directory)
        store = DeviceIdentityStore(directory)
        marker = 'fixture-private-' + uuid.uuid4().hex
        @contextmanager
        def failed_guard():
            try:
                raise RuntimeError(marker)
            except RuntimeError:
                raise IdentityError('SESSION_VALIDATION_FAILED')
            yield
        with self.assertRaises(IdentityError) as failure:
            store.ensure_identity(self.register, lambda candidate: True,
                                  require_session_validation=True, commit_guard=failed_guard)
        self.assertEqual(failure.exception.code, 'SESSION_VALIDATION_FAILED')
        self.assertFalse(marker in ''.join(traceback.format_exception(failure.exception)))
        self.assertEqual(store.status()['phase'], 'pending_validation')
        self.assertTrue(store.active_identity()['device_id'] == previous['device_id'])
        self.assertEqual(len(self.registrations), 1)

    def test_commit_guard_exit_failure_keeps_commit_and_does_not_repeat_callback(self):
        store = DeviceIdentityStore(self.root / 'guard-exit-error')
        marker = 'fixture-private-' + uuid.uuid4().hex
        @contextmanager
        def failed_exit():
            yield
            raise RuntimeError(marker)
        with self.assertRaises(IdentityError) as failure:
            store.ensure_identity(self.register, lambda candidate: True,
                                  require_session_validation=True, commit_guard=failed_exit)
        self.assertFalse(marker in ''.join(traceback.format_exception(failure.exception)))
        self.assertEqual(store.status()['phase'], 'committed')
        self.assertEqual(store.status()['errorCode'], '')
        def forbidden(*args):
            self.fail('Guard exit failure must not rewind a durable commit')
        restored = DeviceIdentityStore(store.directory)
        restored.ensure_identity(forbidden, forbidden, require_session_validation=True)
        self.assertEqual(len(self.registrations), 1)


if __name__ == "__main__":
    unittest.main()

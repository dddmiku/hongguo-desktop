"""离线测试已公开版本安装包、热更新包与更新清单的验收脚本。

主题：tools/verify-current-release.py 的发布核对合同。

参考来源：tools/test_verify_current_release.py 既有断言与 2026-12-19 热更新
发布验收要求。

流程：构造隔离验收夹具 → mock GitHub API 与 Git → 校验正常验收通过 →
篡改版本、摘要、热更新字段、额外资产和清单并断言拒绝。

参数与依赖：仅使用 Python 标准库；测试不读取凭据、不访问网络。
"""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import publish


class VerifyCurrentReleaseTests(unittest.TestCase):
    commit = 'a' * 40
    version = '1.1.0'
    api = 'https://api.github.com/repos/' + publish.REPO
    repo = 'https://github.com/' + publish.REPO

    def mock(self, obj, name, *args, **kwargs):
        change = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def setUp(self):
        self.auth = self.mock(publish, 'token', side_effect=AssertionError('credential access on import'))
        self.http = self.mock(publish, 'request', side_effect=AssertionError('HTTP on import'))
        spec = importlib.util.spec_from_file_location('pc_verifier', ROOT / 'tools/verify-current-release.py')
        self.verifier = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.verifier)
        self.auth.assert_not_called()
        self.http.assert_not_called()
        self.auth.side_effect = None
        self.auth.return_value = 'fixture'
        self.http.side_effect = self.respond
        (ROOT / '_work').mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=ROOT / '_work')
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.mock(publish, 'ROOT', root)
        self.mock(publish, 'VERSION', self.version)
        self.inspect = self.mock(publish, 'verify_installer')
        self.git = self.mock(publish.subprocess, 'check_output', side_effect=[b'', 'main', self.commit])
        self.data = b'MZ approved installer'
        self.digest = hashlib.sha256(self.data).hexdigest()
        name = 'hongguo-1.1.0-setup.exe'
        self.installer = root / 'isolated' / name
        self.installer.parent.mkdir()
        self.installer.write_bytes(self.data)
        self.old = root / 'release' / name
        self.old.parent.mkdir()
        self.old.write_bytes(b'x' * len(self.data))
        (root / 'docs').mkdir()
        notes = '红果桌面 1.1.0 · 测试\n'
        (root / 'docs/release-notes.md').write_text(notes, encoding='utf-8')
        (root / 'package.json').write_text(json.dumps({
            'version': self.version, 'devDependencies': {'electron': '45.4.1'}}), encoding='utf-8')
        (root / 'runtime-manifest.json').write_text(json.dumps({
            'version': '1.0.0', 'sha256': 'a' * 64, 'size': 1}), encoding='utf-8')
        for rel, data in (('out/main.cjs', b'main bundle'), ('out/preload.cjs', b'preload bundle'),
                          ('dist/index.html', b'<html></html>'), ('service/gateway.py', b"print('ok')"),
                          ('assets/icon.png', b'png icon')):
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.args = ['--installer', str(self.installer), '--sha256', self.digest.upper(),
                     '--source-commit', self.commit]
        base = self.repo + '/releases/download/v1.1.0/'
        self.base = base
        self.download = base + name
        self.feed_url = base + 'latest.json'
        self.asset = {'name': name, 'state': 'uploaded', 'size': len(self.data),
                      'digest': 'sha256:' + self.digest, 'browser_download_url': self.download}
        self.hot_name = 'hongguo-hot-1.1.0.zip'
        self.hot_url = base + self.hot_name
        self.hot_path = self.installer.parent / self.hot_name
        self.platform = {'version': self.version, 'sha256': self.digest,
                         'size': len(self.data), 'url': self.download}
        self.hot_data = b''
        self.hot_digest = ''
        self.hot_manifest = {}
        self.hot_asset = {}
        self.refresh_hot()
        self.release = {'tag_name': 'v1.1.0', 'draft': False, 'prerelease': False,
                        'assets': [self.asset, self.hot_asset,
                                   {'name': 'latest.json', 'state': 'uploaded',
                                                'browser_download_url': self.feed_url}]}
        self.feed = {'version': self.version, 'sha256': self.digest, 'notes': notes,
                     'platforms': {'windows-x86_64': self.platform},
                     'migration': {'repository': self.repo, 'preservesLegacyData': True}}
        self.ref = self.api + '/git/ref/tags/v1.1.0'
        self.responses = {self.api + '/releases/latest': self.release,
                          self.ref: {'object': {'type': 'commit', 'sha': self.commit}},
                          self.feed_url: self.feed, self.download: self.data,
                          self.hot_url: self.hot_data}
        self.sums_url = base + 'SHA256SUMS.txt'
        self.sync_metadata()

    def refresh_hot(self):
        result = publish.build_hot_archive(publish.ROOT, self.hot_path, self.version)
        self.hot_data = self.hot_path.read_bytes()
        self.hot_digest = hashlib.sha256(self.hot_data).hexdigest()
        self.hot_manifest = publish.verify_hot_archive(self.hot_path, expected_version=self.version)
        if self.hot_digest != result['sha256']:
            raise AssertionError('hot fixture digest changed while reading')
        self.hot_asset = {'name': self.hot_name, 'state': 'uploaded', 'size': len(self.hot_data),
                          'digest': 'sha256:' + self.hot_digest, 'browser_download_url': self.hot_url}
        self.platform.update({
            'runtimeKey': self.hot_manifest['runtimeKey'],
            'hot': {'protocol': self.hot_manifest['protocol'], 'version': self.version,
                    'url': self.hot_url, 'sha256': self.hot_digest, 'size': len(self.hot_data)},
        })
        if hasattr(self, 'responses'):
            self.responses[self.hot_url] = self.hot_data
        if hasattr(self, 'release'):
            self.release['assets'] = [
                self.hot_asset if item.get('name') == self.hot_name else item
                for item in self.release['assets']
            ]

    def sync_metadata(self, runtime=None, newline='\n'):
        feed_bytes = json.dumps(self.feed, ensure_ascii=False, indent=2).replace('\n', newline).encode('utf-8')
        sums = self.digest + '  ' + self.installer.name + '\n' + self.hot_digest + '  ' + self.hot_name
        if runtime is not None:
            sums += '\n' + hashlib.sha256(runtime).hexdigest() + '  runtime-win-x64.zip'
        self.sums = sums.replace('\n', newline).encode('utf-8')
        self.release['assets'] = [item for item in self.release['assets']
                                  if item['name'] not in ('latest.json', 'SHA256SUMS.txt')]
        for name, data, url in (('latest.json', feed_bytes, self.feed_url),
                                ('SHA256SUMS.txt', self.sums, self.sums_url)):
            self.release['assets'].append({'name': name, 'state': 'uploaded', 'size': len(data),
                                          'digest': 'sha256:' + hashlib.sha256(data).hexdigest(),
                                          'browser_download_url': url})
        self.responses[self.sums_url] = self.sums

    def add_runtime(self):
        data = b'approved runtime archive'
        digest = hashlib.sha256(data).hexdigest()
        archive = self.installer.parent / 'runtime-win-x64.zip'
        archive.write_bytes(data)
        (publish.ROOT / 'runtime-manifest.json').write_text(json.dumps({
            'version': self.version, 'sha256': digest, 'size': len(data)}), encoding='utf-8')
        self.refresh_hot()
        url = self.repo + '/releases/download/v1.1.0/' + archive.name
        remote = {'name': archive.name, 'state': 'uploaded', 'size': len(data),
                  'digest': 'sha256:' + digest, 'browser_download_url': url}
        self.release['assets'].append(remote)
        self.responses[url] = data
        self.sync_metadata(data)
        return remote, url, data

    def respond(self, method, url, secret=None):
        self.assertEqual(method, 'GET')
        self.assertEqual(secret, 'fixture' if url.startswith(self.api + '/') else None)
        return 200, self.responses[url]

    def test_cli_uses_explicit_installer_even_when_default_path_has_same_name_and_size(self):
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.verifier.main(self.args)
        result = json.loads(output.getvalue())
        self.inspect.assert_called_once_with(self.installer)
        self.assertEqual(result['sourceCommit'], self.commit)
        self.assertEqual(result['sha256'], self.digest)
        self.assertTrue(result['downloadAndFeedVerified'])
        self.assertEqual({request.args[1] for request in self.http.call_args_list}, set(self.responses))

    def test_annotated_tag_and_json_bytes(self):
        self.responses[self.api + '/git/tags/' + 'b' * 40] = self.responses[self.ref]
        self.responses[self.ref] = {'object': {'type': 'tag', 'sha': 'b' * 40}}
        self.responses[self.feed_url] = json.dumps(self.feed).encode()
        self.verifier.verify(self.installer, self.digest, self.commit)

    def test_missing_arguments_never_read_credentials(self):
        with patch('sys.stderr', new_callable=io.StringIO), self.assertRaises(SystemExit):
            self.verifier.main([])
        self.auth.assert_not_called()
        self.http.assert_not_called()

    def test_same_filename_wrong_bytes_fail_locally(self):
        with self.assertRaisesRegex(RuntimeError, '摘要'):
            self.verifier.verify(self.old, self.digest, self.commit)
        self.auth.assert_not_called()
        self.http.assert_not_called()

    def test_wrong_local_commit_stops_before_auth(self):
        self.git.side_effect = [b'', 'main', self.commit, self.commit, 'src/App.tsx\n']
        with self.assertRaisesRegex(RuntimeError, 'HEAD'):
            self.verifier.verify(self.installer, self.digest, 'b' * 40)
        self.auth.assert_not_called()
        self.http.assert_not_called()

    def test_release_tag_asset_and_feed_must_match(self):
        for field, changes in ((self.release, {'tag_name': 'v1.0.0'}), (self.release, {'draft': True}),
                               (self.release, {'prerelease': True}),
                               (self.responses[self.ref]['object'], {'sha': 'c' * 40}),
                               (self.asset, {'digest': 'sha256:' + '0' * 64}),
                               (self.asset, {'browser_download_url': 'https://example.invalid/old.exe'}),
                               (self.release, {'assets': self.release['assets'] + [self.asset]}),
                               (self.hot_asset, {'digest': 'sha256:' + '0' * 64}),
                               (self.hot_asset, {'size': 1}),
                               (self.hot_asset, {'browser_download_url': 'https://example.invalid/hot.zip'}),
                               (self.feed, {'version': '1.0.0'}), (self.feed, {'sha256': '0' * 64}),
                               (self.platform, {'size': 2}), (self.platform, {'url': 'wrong'}),
                               (self.platform, {'sha256': '0' * 64}), (self.platform, {'version': '1.0.0'}),
                               (self.platform, {'runtimeKey': '0' * 64}),
                               (self.platform['hot'], {'protocol': 2}),
                               (self.platform['hot'], {'sha256': '0' * 64}),
                               (self.platform['hot'], {'size': 1}),
                               (self.platform['hot'], {'version': '1.0.0'}),
                               (self.platform['hot'], {'url': 'wrong'}),
                               (self.feed['migration'], {'repository': 'wrong'}),
                               (self.responses, {self.download: self.old.read_bytes()}),
                               (self.responses, {self.hot_url: b'x' * len(self.hot_data)})):
            self.git.side_effect = [b'', 'main', self.commit]
            with self.subTest(field=list(changes)), patch.dict(field, changes), self.assertRaises(RuntimeError):
                self.verifier.verify(self.installer, self.digest, self.commit)

    def test_published_extra_deliverables_are_rejected_before_downloads(self):
        self.release['assets'].append({'name': 'old-setup.exe'})
        with self.assertRaisesRegex(RuntimeError, '额外'):
            self.verifier.verify(self.installer, self.digest, self.commit)
        self.assertFalse(any(call.args[1] in (self.download, self.hot_url, self.feed_url, self.sums_url)
                             for call in self.http.call_args_list))

    def test_unrelated_documentation_is_allowed(self):
        self.release['assets'].append({'name': 'manual.txt'})
        self.verifier.verify(self.installer, self.digest, self.commit)

    def test_checksum_asset_is_required_and_checked_byte_for_byte(self):
        for changes in ({self.sums_url: b'wrong checksum'},):
            self.git.side_effect = [b'', 'main', self.commit]
            with patch.dict(self.responses, changes), self.assertRaises(RuntimeError):
                self.verifier.verify(self.installer, self.digest, self.commit)
        self.git.side_effect = [b'', 'main', self.commit]
        self.release['assets'] = [item for item in self.release['assets'] if item['name'] != 'SHA256SUMS.txt']
        with self.assertRaisesRegex(RuntimeError, '缺失'):
            self.verifier.verify(self.installer, self.digest, self.commit)

    def test_feed_asset_size_and_digest_are_verified(self):
        remote = next(item for item in self.release['assets'] if item['name'] == 'latest.json')
        for changes in ({'size': 1}, {'digest': 'sha256:' + '0' * 64}):
            self.git.side_effect = [b'', 'main', self.commit]
            with patch.dict(remote, changes), self.assertRaisesRegex(RuntimeError, '摘要'):
                self.verifier.verify(self.installer, self.digest, self.commit)

    def test_current_runtime_asset_and_download_are_verified(self):
        remote, url, data = self.add_runtime()
        self.verifier.verify(self.installer, self.digest, self.commit)
        for field, changes in ((remote, {'digest': 'sha256:' + '0' * 64}),
                               (self.responses, {url: b'x' * len(data)})):
            self.git.side_effect = [b'', 'main', self.commit]
            with patch.dict(field, changes), self.assertRaises(RuntimeError):
                self.verifier.verify(self.installer, self.digest, self.commit)
        self.git.side_effect = [b'', 'main', self.commit]
        self.release['assets'].remove(remote)
        with self.assertRaisesRegex(RuntimeError, '缺失'):
            self.verifier.verify(self.installer, self.digest, self.commit)

    def test_hot_asset_and_download_are_required_and_verified(self):
        result = self.verifier.verify(self.installer, self.digest, self.commit)
        self.assertTrue(result['hotArchiveVerified'])
        original = list(self.release['assets'])
        self.release['assets'] = [item for item in self.release['assets'] if item['name'] != self.hot_name]
        self.git.side_effect = [b'', 'main', self.commit]
        with self.assertRaisesRegex(RuntimeError, '缺失'):
            self.verifier.verify(self.installer, self.digest, self.commit)
        self.release['assets'] = original + [dict(self.hot_asset)]
        self.git.side_effect = [b'', 'main', self.commit]
        with self.assertRaisesRegex(RuntimeError, '额外|缺失|重复'):
            self.verifier.verify(self.installer, self.digest, self.commit)

    def test_windows_publisher_crlf_metadata_is_verified_exactly(self):
        _, _, data = self.add_runtime()
        self.sync_metadata(data, newline='\r\n')
        result = self.verifier.verify(self.installer, self.digest, self.commit)
        self.assertTrue(result['checksumsVerified'])
        self.assertTrue(result['runtimeArchiveVerified'])

    def test_metadata_variants_do_not_accept_arbitrary_whitespace(self):
        remote = next(item for item in self.release['assets'] if item['name'] == 'latest.json')
        invalid = json.dumps(self.feed, ensure_ascii=False, indent=2).replace('\n', '\r', 1).encode('utf-8')
        remote.update(size=len(invalid), digest='sha256:' + hashlib.sha256(invalid).hexdigest())
        with self.assertRaisesRegex(RuntimeError, '摘要'):
            self.verifier.verify(self.installer, self.digest, self.commit)

    def test_readonly_verifier_maintenance_keeps_original_build_commit(self):
        head = 'b' * 40
        self.git.side_effect = [b'', 'main', head, head,
            'tools/verify-current-release.py\ntools/test_verify_current_release.py\n', b'', 'main', head]
        result = self.verifier.verify(self.installer, self.digest, self.commit)
        self.assertEqual(result['sourceCommit'], self.commit)
        self.assertTrue(result['downloadAndFeedVerified'])

    def test_readonly_maintenance_cannot_accept_application_source_changes(self):
        head = 'b' * 40
        self.git.side_effect = [b'', 'main', head, head, 'src/App.tsx\n']
        with self.assertRaisesRegex(RuntimeError, 'HEAD'):
            self.verifier.verify(self.installer, self.digest, self.commit)
        self.auth.assert_not_called()
        self.http.assert_not_called()

    def test_publisher_still_requires_exact_head_after_verifier_maintenance(self):
        self.git.side_effect = [b'', 'main', 'b' * 40]
        with self.assertRaisesRegex(RuntimeError, 'HEAD'):
            publish.preflight(self.installer, self.digest, self.commit)
        self.auth.assert_not_called()
        self.http.assert_not_called()


if __name__ == '__main__':
    unittest.main()

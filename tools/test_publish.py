"""离线测试发布预检、草稿续传、热更新包字段与清单写入。

主题：tools/publish.py 的 GitHub 发布合同。

参考来源：tools/test_publish.py 既有安全断言与 2026-12-19 热更新发布要求。

流程：构造本地安装包和热更新源目录 → mock GitHub API → 验证预检/上传/
续传/拒绝覆盖 → 断言 latest.json、SHA256SUMS.txt 与发布资产一致。

参数与依赖：仅使用 Python 标准库；测试不读取凭据、不访问 GitHub。
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("publisher_under_test", ROOT / "tools/publish.py")
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


class GitHub:
    def __init__(self, release=None):
        self.release = copy.deepcopy(release)
        self.calls = []
        self.fail_upload = False
        self.publish_after_lookup = False
        self.hidden_draft = False
        self.main_sha = "b" * 40
        self.tag_sha = "a" * 40
        self.tag_type = "commit"
        self.tag_target = None

    def request(self, method, url, secret=None, data=None, raw=None, content_type=None):
        self.calls.append((method, url, copy.deepcopy(data)))
        if method == "GET" and "/releases/tags/" in url:
            if self.hidden_draft:
                return 404, {}
            value = copy.deepcopy(self.release)
            if self.publish_after_lookup and self.release:
                self.release["draft"] = False
            return (200, value) if value else (404, {})
        if method == "GET" and "/releases?" in url:
            return 200, [copy.deepcopy(self.release)] if self.release else []
        if method == "GET" and url.endswith("/branches/main"):
            return 200, {"commit": {"sha": self.main_sha}}
        if method == "GET" and "/git/ref/tags/" in url:
            return 200, {"object": {"sha": self.tag_sha, "type": self.tag_type}}
        if method == "GET" and "/git/tags/" in url:
            return 200, {"object": {"sha": self.tag_target, "type": "commit"}}
        if method == "PATCH" and "/git/refs/tags/" in url:
            self.tag_sha = data["sha"]
            return 200, {"object": {"sha": self.tag_sha, "type": "commit"}}
        if method == "GET" and url.endswith("/releases/42"):
            return 200, copy.deepcopy(self.release)
        if method == "GET" and url == "https://api.github.com/repos/" + P.REPO:
            return 200, {"default_branch": "main"}
        if method == "POST" and url.endswith("/releases"):
            self.release = {"id": 42, "tag_name": data["tag_name"], "draft": True,
                            "upload_url": "https://uploads.example/releases/42{?name}", "assets": []}
            return 201, copy.deepcopy(self.release)
        if method == "POST" and "?name=" in url:
            if self.fail_upload:
                return 503, {}
            name = url.split("?name=")[-1]
            asset = {"id": len(self.release["assets"]) + 100, "name": name, "size": len(raw),
                     "digest": "sha256:" + hashlib.sha256(raw).hexdigest(), "state": "uploaded"}
            self.release["assets"].append(asset)
            return 201, copy.deepcopy(asset)
        if method == "DELETE" and "/releases/assets/" in url:
            identifier = int(url.rsplit("/", 1)[-1])
            self.release["assets"] = [asset for asset in self.release["assets"] if asset["id"] != identifier]
            return 204, {}
        if method == "PATCH" and url.endswith("/releases/42"):
            self.release.update(data)
            self.release["html_url"] = "https://github.com/" + P.REPO + "/releases/tag/" + self.release["tag_name"]
            return 200, copy.deepcopy(self.release)
        raise AssertionError("Unexpected API path: " + method + " " + url)


class PublishTests(unittest.TestCase):
    def setUp(self):
        # These are offline API assertions; fake publication messages are noise
        # and must not depend on the Windows runner's console code page.
        printer = patch.object(P, "print", create=True)
        printer.start()
        self.addCleanup(printer.stop)
        work = ROOT / "_work"
        work.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="publisher-test-", dir=work)
        self.root = Path(self.directory.name)
        self.asset = self.root / "hongguo-1.1.0-setup.exe"
        self.asset.write_bytes(b"synthetic-installer")
        (self.root / "package.json").write_text(json.dumps({
            "version": "1.1.0", "devDependencies": {"electron": "45.4.1"}}), encoding="utf-8")
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.0.0", "sha256": "a" * 64, "size": 1}), encoding="utf-8")
        for rel, data in (("out/main.cjs", b"main bundle"), ("out/preload.cjs", b"preload bundle"),
                          ("dist/index.html", b"<html></html>"), ("service/gateway.py", b"print('ok')"),
                          ("assets/icon.png", b"png icon")):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.source_copies = {}
        for packaged_name, source_path in P.LICENSE_RESOURCES.items():
            target = self.root / source_path
            target.parent.mkdir(parents=True, exist_ok=True)
            data = (ROOT / source_path).read_bytes()
            target.write_bytes(data)
            self.source_copies[packaged_name] = data

    def tearDown(self):
        self.directory.cleanup()

    def release(self, draft=True, assets=None):
        return {"id": 42, "tag_name": "v1.1.0", "draft": draft,
                "upload_url": "https://uploads.example/releases/42{?name}", "assets": assets or []}

    def remote_asset(self, good=True):
        return {"id": 11, "name": self.asset.name, "size": self.asset.stat().st_size,
                "digest": "sha256:" + (hashlib.sha256(self.asset.read_bytes()).hexdigest() if good else "0" * 64),
                "state": "uploaded"}

    def run_release(self, github):
        with patch.object(P, "request", side_effect=github.request):
            return P.make_release(P.REPO, [self.asset], "new notes", "fixture", version="1.1.0")

    def candidate(self, asset=None):
        asset = asset or self.asset
        return {"installer": asset, "sha256": hashlib.sha256(asset.read_bytes()).hexdigest(),
                "source_commit": "a" * 40}

    def local_release(self):
        (self.root / "docs").mkdir()
        (self.root / "docs/release-notes.md").write_text("红果桌面 1.1.0 · 测试\n", encoding="utf-8")
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.0.0", "sha256": "a" * 64, "size": 1}), encoding="utf-8")
        old = self.root / "release" / self.asset.name
        old.parent.mkdir()
        old.write_bytes(b"old build")
        return old

    def archive_fixture(self, identity=b'{"registered":false}', missing=(), empty=(), overrides=None):
        payloads = {P.BUNDLED_DEVICE: identity}
        payloads.update({name: b"x" for name in P.REQUIRED_RESOURCES})
        payloads.update(self.source_copies)
        payloads.update(overrides or {})
        for name in empty:
            payloads[name] = b""

        def archive(operation, kind, path, *members, stdout=None):
            if kind == "nsis":
                self.assertEqual(path, self.asset)
                if operation == "x":
                    stdout.write(b"inner")
                    return None
                return b"Path = $PLUGINSDIR\\app-64.7z\r\nSize = 5\r\n\r\n"
            self.assertEqual(kind, "7z")
            self.assertEqual(path.read_bytes(), b"inner")
            if operation == "x":
                self.assertEqual(len(members), 1)
                return payloads[members[0]]
            return b"".join(
                ("Path = %s\r\nSize = %d\r\n\r\n" % (name, len(payloads[name]))).encode()
                for name in members if name not in missing)
        return patch.object(P, "_archive", side_effect=archive)

    def test_installer_gate_reads_nested_payload_and_cleans_staging(self):
        with patch.object(P, "ROOT", self.root), self.archive_fixture() as archive:
            P.verify_installer(self.asset)
            self.assertEqual(archive.call_count, 4 + len(P.LICENSE_RESOURCES))
            self.assertFalse(any((self.root / "_work").iterdir()))

    def test_gate_refuses_shared_or_invalid_bundled_identity_before_credentials(self):
        self.local_release()
        for identity in (b'{"registered":true}', b'{"registered":false,"iid":null}', b'[]', b'{',
                         b'{"registered":false,"source":{"install_id":null}}',
                         b'{"registered":true,"registered":false}',
                         b'{"registered":false,"source":"unreviewed data"}',
                         b'{"registered":false,"source":"old","source":"per-install-registration-required"}'):
            with self.subTest(identity=identity), patch.object(P, "ROOT", self.root), \
                 patch.object(P, "VERSION", "1.1.0"), self.archive_fixture(identity), \
                 patch.object(P, "token") as credentials, patch.object(P, "request") as request, \
                 self.assertRaisesRegex(RuntimeError, "设备配置"):
                P.publish(**self.candidate())
            credentials.assert_not_called()
            request.assert_not_called()
            self.assertFalse(any((self.root / "_work").iterdir()))

    def test_gate_accepts_explicit_empty_configuration(self):
        with patch.object(P, "ROOT", self.root), self.archive_fixture(
                b'{"registered":false,"source":"per-install-registration-required"}'):
            P.verify_installer(self.asset)

    def test_gate_rechecks_approved_bytes_after_archive_inspection(self):
        self.local_release()
        expected = self.candidate()

        def replace_installer(path):
            path.write_bytes(b"x" * path.stat().st_size)

        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
             patch.object(P, "token") as credentials, patch.object(P, "request") as request, \
             patch.object(P, "verify_installer", side_effect=replace_installer), \
             patch.object(P.subprocess, "check_output", side_effect=[b"", "main", "a" * 40]), \
             patch.object(P, "make_release") as make, self.assertRaisesRegex(RuntimeError, "摘要与验收记录不符"):
            P.publish(**expected)
        credentials.assert_not_called()
        request.assert_not_called()
        make.assert_not_called()
        self.assertFalse((self.root / "latest.json").exists())

    def test_gate_refuses_each_missing_runtime_even_with_complete_unpacked_directory(self):
        self.local_release()
        for name in P.REQUIRED_RESOURCES:
            sibling = self.root / "win-unpacked" / name
            sibling.parent.mkdir(parents=True, exist_ok=True)
            sibling.write_bytes(b"present outside of the installer")
        for name in P.REQUIRED_RESOURCES:
            with self.subTest(name=name), patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
                 self.archive_fixture(missing=[name]), patch.object(P, "token") as credentials, \
                 patch.object(P, "request") as request, self.assertRaisesRegex(RuntimeError, "运行时"):
                P.push_source(**self.candidate())
            credentials.assert_not_called()
            request.assert_not_called()
            self.assertFalse(any((self.root / "_work").iterdir()))

    def test_release_never_falls_back_to_same_version_installer(self):
        old = self.local_release()
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
             patch.object(P, "make_release") as make, patch.object(P.subprocess, "check_output") as git:
            with self.assertRaisesRegex(RuntimeError, "--installer"):
                P.publish("fixture")
            for changes in ({"installer": old}, {"installer": self.root / "missing" / old.name},
                            {"installer": self.root / "hongguo-1.0.0-setup.exe"}, {"sha256": ""},
                            {"source_commit": "main"}):
                with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                    P.publish("fixture", **{**self.candidate(), **changes})
        git.assert_not_called()
        make.assert_not_called()
        self.assertFalse((old.parent / "latest.json").exists())

    def test_cli_rejects_dirty_wrong_branch_or_wrong_head_before_credentials_and_writes(self):
        self.local_release()
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), self.archive_fixture(), \
             patch.object(P, "token") as credentials, patch.object(P, "request") as request, \
             patch.object(P.subprocess, "run") as run, patch.object(P.subprocess, "check_output") as git:
            for action in ("push", "release"):
                for replies in ([b"?? unknown\n"], [b" M file\n"], [b"M  file\n"],
                                [b"", "feature"], [b"", "main", "b" * 40]):
                    git.side_effect = replies
                    with self.subTest(action=action, replies=replies), self.assertRaises(RuntimeError):
                        P.main([action, "--installer", str(self.asset), "--sha256", self.candidate()["sha256"],
                                "--source-commit", "a" * 40])
                    self.assertIn("--untracked-files=all", git.call_args_list[0].args[0])
                    git.reset_mock()
        credentials.assert_not_called()
        request.assert_not_called()
        run.assert_not_called()
        self.assertFalse((self.root / "latest.json").exists())

    def test_check_is_offline_and_push_only_sends_verified_commit(self):
        self.local_release()
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), self.archive_fixture(), \
             patch.object(P, "token") as credentials, patch.object(P, "request") as request, \
             patch.object(P, "git_auth_env"), patch.object(P, "proxy", return_value=None), \
             patch.object(P.subprocess, "run") as run, patch.object(P.subprocess, "check_output") as git:
            git.side_effect = [b"", "main", "a" * 40] * 2
            P.main(["check", "--installer", str(self.asset), "--sha256", self.candidate()["sha256"],
                    "--source-commit", "a" * 40])
            credentials.assert_not_called()
            request.assert_not_called()
            run.assert_not_called()
            P.push_source("fixture", **self.candidate())
            run.assert_called_once()
            args = run.call_args.args[0]
            self.assertIn("push", args)
            self.assertIn("a" * 40 + ":refs/heads/main", args)
            self.assertFalse({"init", "add", "commit", "--force"}.intersection(args))
        self.assertFalse((self.root / "latest.json").exists())

    def test_wrong_installer_digest_cannot_reach_credentials_or_push(self):
        old = self.local_release()
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
             patch.object(P, "token") as credentials, patch.object(P, "request") as request, \
             patch.object(P.subprocess, "run") as run, patch.object(P.subprocess, "check_output") as git:
            for action in ("check", "push", "release"):
                with self.subTest(action=action), self.assertRaisesRegex(RuntimeError, "摘要与验收记录不符"):
                    P.main([action, "--installer", str(old), "--sha256", self.candidate()["sha256"],
                            "--source-commit", "a" * 40])
        git.assert_not_called()
        run.assert_not_called()
        credentials.assert_not_called()
        request.assert_not_called()

    def test_installer_replaced_during_upload_does_not_reach_network(self):
        github = GitHub(self.release())
        approved = self.candidate()["sha256"]

        def replace_during_lookup(*args, **kwargs):
            self.asset.write_bytes(b"x" * self.asset.stat().st_size)
            return github.request(*args, **kwargs)

        with patch.object(P, "request", side_effect=replace_during_lookup), \
             self.assertRaisesRegex(RuntimeError, "预检后发布资产已变化"):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0",
                           expected_digests={self.asset.name: approved})
        self.assertTrue(all(method == "GET" for method, _, _ in github.calls))
        self.assertTrue(github.release["draft"])

    def test_transient_read_connection_failure_is_retried(self):
        response = MagicMock(); response.__enter__.return_value = response
        response.status = 200; response.read.return_value = b'{"ok":true}'
        opener = MagicMock()
        opener.open.side_effect = [P.urllib.error.URLError("TLS connection interrupted"), response]
        with patch.object(P, "proxy", return_value=None), patch.object(P.urllib.request, "build_opener", return_value=opener), patch.object(P.time, "sleep"):
            self.assertEqual(P.request("GET", "https://api.github.com/test"), (200, {"ok":True}))
        self.assertEqual(opener.open.call_count, 2)

    def test_interrupted_write_is_not_blindly_replayed(self):
        opener = MagicMock(); opener.open.side_effect = P.urllib.error.URLError("TLS connection interrupted")
        with patch.object(P, "proxy", return_value=None), patch.object(P.urllib.request, "build_opener", return_value=opener), self.assertRaises(P.urllib.error.URLError):
            P.request("POST", "https://api.github.com/test", data={"draft":True})
        self.assertEqual(opener.open.call_count, 1)

    def test_current_version_runtime_archive_requires_matching_manifest_size_and_digest(self):
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            archive = Path(folder) / "runtime-win-x64.zip"
            archive.write_bytes(b"synthetic runtime archive")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            manifest = {"sha256": digest, "size": archive.stat().st_size}
            P.verify_runtime_archive(manifest, archive)
            invalid_manifests = (
                {**manifest, "sha256": "0" * 64},
                {**manifest, "size": manifest["size"] + 1},
                {**manifest, "size": True},
                {"size": manifest["size"]},
            )
            for invalid in invalid_manifests:
                with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                    P.verify_runtime_archive(invalid, archive)
            with self.assertRaisesRegex(RuntimeError, "尚未归档"):
                P.verify_runtime_archive(manifest, Path(folder) / "missing.zip")

    def test_current_version_publish_stops_before_release_when_runtime_archive_mismatches(self):
        release_dir = self.root / "release"
        release_dir.mkdir()
        (release_dir / "hongguo-1.1.0-setup.exe").write_bytes(self.asset.read_bytes())
        archive = release_dir / "runtime-win-x64.zip"
        archive.write_bytes(b"synthetic archive from another build")
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.1.0", "size": archive.stat().st_size, "sha256": "0" * 64
        }), encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs/release-notes.md").write_text(
            "红果桌面 1.1.0 · 2026-11-18 · 测试\n\n- 测试版本。", encoding="utf-8")
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
             patch.object(P, "make_release") as make:
            with self.assertRaisesRegex(RuntimeError, "摘要与清单不符"):
                P.publish("fixture", **self.candidate(release_dir / self.asset.name))
        make.assert_not_called()

    def test_new_release_is_verified_before_publication(self):
        github = GitHub()
        self.run_release(github)
        self.assertFalse(github.release["draft"])
        self.assertEqual(github.release["body"], "new notes")
        self.assertEqual(len(github.release["assets"]), 1)

    def test_existing_matching_draft_asset_is_reused(self):
        github = GitHub(self.release(assets=[self.remote_asset()]))
        self.run_release(github)
        self.assertFalse(any(method in ("DELETE", "POST") for method, _, _ in github.calls))
        self.assertFalse(github.release["draft"])

    def test_draft_hidden_by_tag_endpoint_is_found_in_listing(self):
        github = GitHub(self.release(assets=[self.remote_asset()]))
        github.hidden_draft = True
        self.run_release(github)
        self.assertFalse(any(method in ("DELETE", "POST") for method, _, _ in github.calls))
        self.assertFalse(github.release["draft"])

    def test_replacement_draft_tag_matches_pushed_source(self):
        github = GitHub(self.release(assets=[self.remote_asset()]))
        with patch.object(P, "request", side_effect=github.request):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0", source_commit=github.main_sha)
        self.assertEqual(github.tag_sha, github.main_sha)
        self.assertEqual(github.release["target_commitish"], github.main_sha)

    def test_correct_annotated_draft_tag_is_preserved(self):
        github = GitHub(self.release(assets=[self.remote_asset()]))
        github.tag_type = "tag"
        github.tag_sha = "c" * 40
        github.tag_target = github.main_sha
        with patch.object(P, "request", side_effect=github.request):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0",
                           source_commit=github.main_sha)
        self.assertEqual(github.tag_sha, "c" * 40)
        self.assertFalse(any(method == "PATCH" and "/git/refs/tags/" in url
                             for method, url, _ in github.calls))
        self.assertFalse(github.release["draft"])

    def test_wrong_annotated_draft_tag_is_not_rewritten(self):
        github = GitHub(self.release(assets=[self.remote_asset()]))
        github.tag_type = "tag"
        github.tag_sha = "c" * 40
        github.tag_target = "d" * 40
        with patch.object(P, "request", side_effect=github.request), self.assertRaises(RuntimeError):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0",
                           source_commit=github.main_sha)
        self.assertTrue(github.release["draft"])
        self.assertFalse(any(method == "PATCH" for method, _, _ in github.calls))

    def test_unpushed_source_cannot_publish_draft(self):
        github = GitHub(self.release(assets=[self.remote_asset(False)]))
        with patch.object(P, "request", side_effect=github.request), self.assertRaisesRegex(RuntimeError, "尚未推送"):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0", source_commit="c" * 40)
        self.assertTrue(github.release["draft"])
        self.assertTrue(all(method == "GET" for method, _, _ in github.calls))

    def test_mismatching_draft_asset_is_replaced_and_other_assets_stay(self):
        other = {"id": 12, "name": "manual.txt", "size": 1, "digest": "unrelated"}
        github = GitHub(self.release(assets=[self.remote_asset(False), other]))
        self.run_release(github)
        self.assertEqual(len([asset for asset in github.release["assets"] if asset["name"] == self.asset.name]), 1)
        self.assertIn(other, github.release["assets"])
        self.assertTrue(any(method == "DELETE" and url.endswith("/11") for method, url, _ in github.calls))

    def test_stale_draft_deliverables_block_before_upload_or_replacement(self):
        for name in ("old.EXE", "old.APK", "old.msi", "other.zip", "build.TAR.GZ", "old.7z",
                     "old.exe.blockmap", "latest-old.json", "latest.yml", "updates.YAML",
                     "SHA256SUMS.txt", "legacy-SHA256SUMS.txt", "old.exe.sha512", "checksums.txt"):
            with self.subTest(name=name):
                draft = self.release(assets=[self.remote_asset(False), {"id": 12, "name": name}])
                github = GitHub(draft)
                with self.assertRaisesRegex(RuntimeError, "额外"):
                    self.run_release(github)
                self.assertEqual(github.release, draft)
                self.assertTrue(all(method == "GET" for method, _, _ in github.calls))

    def test_stale_draft_deliverable_added_after_upload_blocks_publication(self):
        github = GitHub(self.release())

        def respond(method, url, *args, **kwargs):
            result = github.request(method, url, *args, **kwargs)
            if method == "POST" and "?name=" in url:
                github.release["assets"].append({"name": "legacy-latest.json"})
            return result

        with patch.object(P, "request", side_effect=respond), self.assertRaisesRegex(RuntimeError, "额外"):
            P.make_release(P.REPO, [self.asset], "notes", "fixture", version="1.1.0")
        self.assertTrue(github.release["draft"])
        self.assertFalse(any(method in ("DELETE", "PATCH") for method, _, _ in github.calls))

    def test_ci_verifies_only_exact_current_installer_before_selecting_it(self):
        release = self.root / "release"
        release.mkdir()
        (release / "hongguo-1.0.0-setup.exe").write_bytes(b"old installer")
        installer = release / self.asset.name
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), \
             patch.object(P, "verify_installer") as verify:
            with self.assertRaisesRegex(RuntimeError, "安装包"):
                P.verified_ci_installer()
            verify.assert_not_called()
            installer.write_bytes(b"current installer")
            verify.side_effect = RuntimeError("缺件")
            with self.assertRaisesRegex(RuntimeError, "缺件"):
                P.verified_ci_installer()
            verify.assert_called_once_with(installer)
            verify.reset_mock()
            verify.side_effect = None
            self.assertEqual(P.verified_ci_installer(), installer)
            verify.assert_called_once_with(installer)

    def test_packaged_runtime_requires_every_domestic_dependency_and_provenance(self):
        names = (r"resources\runtime\sign\domestic-sign.jar",
                 r"resources\runtime\capture\domestic\libmetasec_ml.so",
                 r"resources\runtime\capture\domestic\libc++_shared.so",
                 r"resources\runtime\capture\domestic\sdk-metadata.bin",
                 r"resources\runtime\licenses\registration-encoder.json",
                 r"resources\LICENSES\GPL-3.0-only.txt")
        for name in names:
            with self.subTest(resource=name), patch.object(P, "ROOT", self.root), \
                 self.archive_fixture(missing=(name,)), self.assertRaisesRegex(RuntimeError, "必需运行时"):
                P.verify_installer(self.asset)

    def test_packaged_licenses_must_be_nonempty_and_match_repository_bytes(self):
        for name in P.LICENSE_RESOURCES:
            for fixture, pattern in (({"missing": (name,)}, "必需运行时"),
                                     ({"empty": (name,)}, "必需运行时"),
                                     ({"overrides": {name: b"X" * len(self.source_copies[name])}}, "不一致")):
                with self.subTest(resource=name, fixture=fixture), \
                     patch.object(P, "ROOT", self.root), self.archive_fixture(**fixture), \
                     self.assertRaisesRegex(RuntimeError, pattern):
                    P.verify_installer(self.asset)

    def test_electron_builder_ships_licenses_outside_asar(self):
        config = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        entries = {(item["from"], item["to"]) for item in config["build"]["extraResources"]}
        self.assertIn(("LICENSES", "LICENSES"), entries)

    def test_public_version_is_never_modified(self):
        github = GitHub(self.release(draft=False, assets=[self.remote_asset(False)]))
        with self.assertRaisesRegex(RuntimeError, "拒绝覆盖"):
            self.run_release(github)
        self.assertEqual([call[0] for call in github.calls], ["GET"])

    def test_raw_upload_is_streamed_with_explicit_length(self):
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 201
        response.read.return_value = b'{}'
        with patch.object(P, 'proxy', return_value='http://127.0.0.1:7897'), \
                patch.object(P.urllib.request, 'build_opener', return_value=opener):
            status, _ = P.request('POST', 'https://uploads.github.com/repos/fixture/assets',
                                  'fixture', raw=b'installer payload')
        request = opener.open.call_args.args[0]
        self.assertEqual(status, 201)
        self.assertIsInstance(request.data, P.UploadStream)
        self.assertEqual(request.get_header('Content-length'), str(len(b'installer payload')))
        self.assertEqual(request.data.read(3), b'ins')
        self.assertEqual(request.data.read(), b'taller payload')
        self.assertNotIn('Authorization', request.headers)
        self.assertIn('Authorization', request.unredirected_hdrs)

    def test_interrupted_streamed_upload_is_not_replayed(self):
        opener = MagicMock()
        opener.open.side_effect = TimeoutError('fixture interrupted upload')
        with patch.object(P, 'proxy', return_value=None), \
                patch.object(P.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaises(TimeoutError):
                P.request('POST', 'https://uploads.github.com/repos/fixture/assets',
                          'fixture', raw=b'installer payload')
        opener.open.assert_called_once()

    def test_draft_that_became_public_is_not_modified(self):
        github = GitHub(self.release(assets=[self.remote_asset(False)]))
        github.publish_after_lookup = True
        with self.assertRaisesRegex(RuntimeError, "拒绝覆盖"):
            self.run_release(github)
        self.assertTrue(all(method == "GET" for method, _, _ in github.calls))

    def test_failed_upload_leaves_draft_for_retry(self):
        github = GitHub(self.release())
        github.fail_upload = True
        with self.assertRaisesRegex(RuntimeError, "上传资产失败"):
            self.run_release(github)
        self.assertTrue(github.release["draft"])
        self.assertFalse(any(method == "PATCH" for method, _, _ in github.calls))

    def test_matching_size_without_digest_is_not_trusted(self):
        remote = self.remote_asset()
        remote.pop("digest")
        github = GitHub(self.release(assets=[remote]))
        self.run_release(github)
        self.assertTrue(any(method == "DELETE" for method, _, _ in github.calls))

    def test_pc_release_is_independent_of_retired_repository_and_tv(self):
        release_dir = self.root / "release"
        release_dir.mkdir()
        (release_dir / self.asset.name).write_bytes(b"old build")
        (self.root / "docs").mkdir()
        current_notes = "红果桌面 1.1.0 · 2026-11-18 · 评论加载修复\n\n- 修复当前版本评论加载。\n\n下载 hongguo-1.1.0-setup.exe 覆盖安装。"
        old_notes = "红果桌面 1.0.0 · 2026-11-16 · 播放优化\n\n- 旧版本播放调整。\n\n下载 hongguo-1.0.0-setup.exe 覆盖安装。"
        (self.root / "docs/release-notes.md").write_text(current_notes + "\n\n" + old_notes, encoding="utf-8")
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.0.0", "sha256": "a" * 64, "size": 1}), encoding="utf-8")
        tv = {"version": "1.0.9", "url": "https://github.com/fixture/tv.apk", "sha256": "a" * 64, "size": 900}
        previous = {"version": "1.9.10", "platforms": {"android-tv": tv, "windows-x86_64": {"version": "1.9.10"}}}
        old = copy.deepcopy(previous)
        with patch.object(P, "ROOT", self.root), patch.object(P, "VERSION", "1.1.0"), patch.object(P, "legacy_feed", return_value=previous), patch.object(P, "make_release") as make:
            with patch.object(P.subprocess, "check_output", side_effect=[b"", "main", "a" * 40]), self.archive_fixture():
                P.publish("fixture", **self.candidate())
        feed = json.loads((self.root / "latest.json").read_text(encoding="utf-8"))
        self.assertFalse((release_dir / "latest.json").exists())
        self.assertEqual(make.call_args.args[1][0], self.asset)
        self.assertEqual(feed["sha256"], self.candidate()["sha256"])
        self.assertEqual(make.call_args.kwargs["source_commit"], self.candidate()["source_commit"])
        self.assertEqual(set(feed["platforms"]),{"windows-x86_64"})
        self.assertEqual(feed["version"], "1.1.0")
        self.assertEqual(feed["notes"].strip(), current_notes)
        self.assertEqual(make.call_args.args[2].strip(), current_notes)
        self.assertNotIn("红果桌面 1.0.0", feed["notes"])
        self.assertNotIn("hongguo-1.0.0-setup.exe", make.call_args.args[2])
        self.assertIn("/v1.1.0/hongguo-1.1.0-setup.exe", feed["platforms"]["windows-x86_64"]["url"])
        hot_name = "hongguo-hot-1.1.0.zip"
        hot_path = self.root / hot_name
        hot_digest = hashlib.sha256(hot_path.read_bytes()).hexdigest()
        platform = feed["platforms"]["windows-x86_64"]
        self.assertEqual(platform["runtimeKey"], P.hot_runtime_key(self.root))
        self.assertEqual(platform["hot"], {
            "protocol": 1, "version": "1.1.0",
            "url": "https://github.com/" + P.REPO + "/releases/download/v1.1.0/" + hot_name,
            "sha256": hot_digest, "size": hot_path.stat().st_size,
        })
        self.assertEqual(previous, old)
        self.assertEqual(make.call_args.args[0],P.REPO)
        self.assertEqual([asset.name for asset in make.call_args.args[1]], [
            "hongguo-1.1.0-setup.exe", "hongguo-hot-1.1.0.zip", "latest.json", "SHA256SUMS.txt"
        ])
        sums = (self.root / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn(hot_digest + "  " + hot_name, sums)

    def test_current_release_notes_selects_requested_version_between_other_versions(self):
        notes = self.root / "release-notes.md"
        current = "红果桌面 1.1.0 · 2026-11-18 · 评论修复\n\n- 当前版本评论正文。"
        notes.write_text("红果桌面 1.2.0 · 2026-11-19 · 后续版本\n\n- 后续版本内容。\n\n" + current
                         + "\n\n红果桌面 1.0.0 · 2026-11-16 · 旧版本\n\n- 旧版本内容。", encoding="utf-8")
        self.assertEqual(P.current_release_notes(notes, "1.1.0").strip(), current)

    def test_current_release_notes_rejects_missing_version(self):
        notes = self.root / "release-notes.md"
        notes.write_text("红果桌面 1.0.0 · 2026-11-16 · 旧版本\n\n- 旧版本内容。", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            P.current_release_notes(notes, "1.1.0")

    def test_current_release_notes_rejects_duplicate_version_sections(self):
        notes = self.root / "release-notes.md"
        section = "红果桌面 1.1.0 · 2026-11-18 · 评论修复\n\n- 当前版本内容。"
        notes.write_text(section + "\n\n" + section, encoding="utf-8")
        with self.assertRaises(RuntimeError):
            P.current_release_notes(notes, "1.1.0")

    def test_retired_repository_publication_is_blocked(self):
        with patch.object(P,"request") as remote,self.assertRaisesRegex(RuntimeError,"停止维护"):
            P.publish("fixture",legacy=True)
        remote.assert_not_called()


if __name__ == "__main__":
    unittest.main()

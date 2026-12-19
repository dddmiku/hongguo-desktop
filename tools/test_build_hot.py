"""离线测试热更新 ZIP 的构建边界、确定性、安全路径与摘要校验。

主题：tools/build-hot.py 的 hot_runtime_key、build_hot_archive 与
verify_hot_archive。

参考来源：2026-12-19 热更新发布契约与 tools/test_publish.py 的离线夹具风格。

流程：创建受控源目录 → 断言排除项与清单摘要 → 重建比对字节一致 →
破坏文件、路径、协议和必需文件并断言校验失败。

参数与依赖：仅使用 Python 标准库，临时目录位于仓库 _work 下，不访问网络或凭据。
"""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("build_hot_under_test", ROOT / "tools/build-hot.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)


class BuildHotTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "_work").mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="build-hot-test-", dir=ROOT / "_work")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "package.json").write_text(json.dumps({
            "version": "1.2.3", "devDependencies": {"electron": "45.4.1"}}), encoding="utf-8")
        self.runtime_digest = "1" * 64
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.0.0", "sha256": self.runtime_digest, "size": 10}), encoding="utf-8")
        files = {
            "out/main.cjs": b"main bundle",
            "out/preload.cjs": b"preload bundle",
            "out/loader.cjs": b"not hot-updatable loader",
            "out/main.cjs.map": b"map",
            "dist/index.html": b"<html>app</html>",
            "dist/assets/app.js": b"console.log('app')",
            "dist/assets/app.js.map": b"map",
            "service/gateway.py": b"print('gateway')\n",
            "service/catalog_store.py": b"DATA = {}\n",
            "service/__pycache__/gateway.cpython-313.pyc": b"cache",
            "service/tests/test_gateway.py": b"assert True\n",
            "assets/icon.png": b"\x89PNG\r\n\x1a\nicon",
            "assets/brand.png": b"\x89PNG\r\n\x1a\nbrand",
        }
        for rel, data in files.items():
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.files = files

    def build(self, name="hongguo-hot-1.2.3.zip"):
        output = self.root / "release" / name
        return B.build_hot_archive(self.root, output, "1.2.3"), output

    def rewrite_zip(self, path, transform):
        with zipfile.ZipFile(path, "r") as source:
            entries = {item.filename: source.read(item) for item in source.infolist()}
        transform(entries)
        temp = path.with_suffix(".rewritten.zip")
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as target:
            for name, data in entries.items():
                target.writestr(name, data)
        temp.replace(path)

    def test_runtime_key_matches_shared_contract_and_changes_with_runtime(self):
        expected = hashlib.sha256(
            ("hongguo-hot-runtime-v1\nelectron:45.4.1\nruntime:" + self.runtime_digest).encode("utf-8")
        ).hexdigest()
        self.assertEqual(B.hot_runtime_key(self.root), expected)
        (self.root / "runtime-manifest.json").write_text(json.dumps({
            "version": "1.0.0", "sha256": "2" * 64, "size": 10}), encoding="utf-8")
        self.assertNotEqual(B.hot_runtime_key(self.root), expected)
        (self.root / "runtime-manifest.json").write_text(json.dumps({"version": "1.0.0"}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "运行键"):
            B.hot_runtime_key(self.root)

    def test_builds_bounded_manifest_and_excludes_non_hot_files(self):
        result, output = self.build()
        self.assertEqual(result["version"], "1.2.3")
        self.assertEqual(result["protocol"], 1)
        self.assertEqual(result["runtimeKey"], B.hot_runtime_key(self.root))
        self.assertEqual(result["path"], output)
        self.assertEqual(result["size"], output.stat().st_size)
        self.assertEqual(result["sha256"], hashlib.sha256(output.read_bytes()).hexdigest())
        with zipfile.ZipFile(output) as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(names, set(manifest["files"]) | {"manifest.json"})
            for excluded in ("out/loader.cjs", "out/main.cjs.map", "dist/assets/app.js.map",
                             "service/__pycache__/gateway.cpython-313.pyc",
                             "service/tests/test_gateway.py"):
                self.assertNotIn(excluded, names)
            for rel, digest in manifest["files"].items():
                self.assertEqual(hashlib.sha256(archive.read(rel)).hexdigest(), digest)
            self.assertEqual(manifest["files"]["out/main.cjs"],
                             hashlib.sha256(self.files["out/main.cjs"]).hexdigest())
        self.assertFalse(list(output.parent.glob("*.part")))

    def test_rebuild_is_byte_identical(self):
        first, first_path = self.build("first.zip")
        second, second_path = self.build("second.zip")
        self.assertEqual(first_path.read_bytes(), second_path.read_bytes())
        self.assertEqual(first["sha256"], second["sha256"])

    def test_required_files_must_exist_and_be_nonempty(self):
        for rel in B.REQUIRED_FILES:
            with self.subTest(rel=rel):
                target = self.root / rel
                original = target.read_bytes()
                target.write_bytes(b"")
                with self.assertRaisesRegex(RuntimeError, "必需文件"):
                    self.build()
                target.unlink()
                with self.assertRaisesRegex(RuntimeError, "必需文件"):
                    self.build()
                target.write_bytes(original)

    def test_verify_rejects_tampered_file_missing_or_extra_entries(self):
        _, output = self.build()
        B.verify_hot_archive(output, expected_version="1.2.3")
        with self.assertRaisesRegex(RuntimeError, "版本"):
            B.verify_hot_archive(output, expected_version="1.2.4")
        with self.assertRaisesRegex(RuntimeError, "运行键"):
            B.verify_hot_archive(output, expected_runtime_key="0" * 64)
        original = output.read_bytes()

        self.rewrite_zip(output, lambda entries: entries.__setitem__("out/main.cjs", b"tampered"))
        with self.assertRaisesRegex(RuntimeError, "摘要校验失败"):
            B.verify_hot_archive(output)
        output.write_bytes(original)

        self.rewrite_zip(output, lambda entries: entries.pop("dist/index.html"))
        with self.assertRaisesRegex(RuntimeError, "清单不一致"):
            B.verify_hot_archive(output)
        output.write_bytes(original)

        self.rewrite_zip(output, lambda entries: entries.__setitem__("extra.txt", b"extra"))
        with self.assertRaisesRegex(RuntimeError, "清单不一致|不允许"):
            B.verify_hot_archive(output)
        output.write_bytes(original)
        B.verify_hot_archive(output)

    def test_verify_rejects_unsafe_paths_and_forbidden_manifest_entries(self):
        _, output = self.build()
        def add_entry(name):
            self.rewrite_zip(output, lambda entries: entries.__setitem__(name, b"bad"))
        for name in ("../escape.txt", "/absolute.txt", "C:/drive.txt", "out/../escape.txt",
                     "out/loader.cjs", "dist/app.js.map", "service/__pycache__/x.pyc"):
            with self.subTest(name=name):
                base = output.read_bytes()
                add_entry(name)
                with self.assertRaises(RuntimeError):
                    B.verify_hot_archive(output)
                output.write_bytes(base)

    def test_verify_rejects_manifest_protocol_and_missing_required_listing(self):
        _, output = self.build()
        original = output.read_bytes()

        def break_manifest(entries):
            manifest = json.loads(entries["manifest.json"])
            manifest["protocol"] = 2
            entries["manifest.json"] = json.dumps(manifest).encode("utf-8")

        self.rewrite_zip(output, break_manifest)
        with self.assertRaisesRegex(RuntimeError, "协议"):
            B.verify_hot_archive(output)
        output.write_bytes(original)

        def remove_required(entries):
            manifest = json.loads(entries["manifest.json"])
            manifest["files"].pop("out/preload.cjs")
            entries["manifest.json"] = json.dumps(manifest).encode("utf-8")
            entries.pop("out/preload.cjs")

        self.rewrite_zip(output, remove_required)
        with self.assertRaisesRegex(RuntimeError, "必需文件"):
            B.verify_hot_archive(output)


if __name__ == "__main__":
    unittest.main()

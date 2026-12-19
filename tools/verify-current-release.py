"""Verify a published Windows build against its original acceptance record.

主题：hongguo-desktop 当前公开版本的安装包、热更新 ZIP、latest.json 与
SHA256SUMS.txt 逐字节验收。

参考来源：tools/publish.py 的发布资产与清单格式、tools/build-hot.py 的热更新
清单校验，以及 2026-12-19 热更新发布验收要求。

流程：本地预检并重建期望资产 → 核对公开 release 标签、资产列表和源码标签 →
逐项校验大小与 SHA-256 → 下载并比对安装包、热更新包、更新清单和校验清单 →
输出 JSON 验收结果。

参数与依赖：--installer、--sha256、--source-commit 必须来自同一份构建验收记录；
依赖 Python 标准库、本地 Git 与 GitHub API。
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

import publish

API = 'https://api.github.com/repos/' + publish.REPO
REPOSITORY = 'https://github.com/' + publish.REPO


def read(url, secret=None):
    status, value = publish.request('GET', url, secret)
    if status != 200:
        raise RuntimeError('获取发布信息或下载资产失败，HTTP ' + str(status))
    return value


def document(url, secret=None):
    value = read(url, secret)
    if isinstance(value, bytes):
        try:
            value = json.loads(value)
        except ValueError:
            raise RuntimeError('发布信息或更新清单不是有效的 JSON') from None
    if not isinstance(value, dict):
        raise RuntimeError('发布信息或更新清单格式不正确')
    return value


def verify_tag(tag, source_commit, secret):
    ref = document(API + '/git/ref/tags/' + tag, secret)
    if publish.resolve_tag_commit(publish.REPO, ref, secret) != source_commit:
        raise RuntimeError('发布标签与构建提交不一致')


def asset(release, base, name):
    assets = release.get('assets')
    if not isinstance(assets, list):
        raise RuntimeError('发布资产列表无效')
    matches = [item for item in assets if isinstance(item, dict) and item.get('name') == name]
    if (len(matches) != 1 or matches[0].get('state') != 'uploaded'
            or matches[0].get('browser_download_url') != base + name):
        raise RuntimeError('发布资产缺失、重复或地址不符：' + name)
    return matches[0]


def verified_asset(release, base, name, size, digest):
    remote = asset(release, base, name)
    if remote.get('size') != size or remote.get('digest') != 'sha256:' + digest:
        raise RuntimeError('公开资产大小或摘要与验收记录不符：' + name)
    return remote


def verified_text_asset(release, base, name, text):
    """Accept only the two exact outputs of Path.write_text on LF/CRLF hosts."""
    remote = asset(release, base, name)
    # json.dumps contains literal line breaks for indentation; escaped line
    # breaks within notes stay unchanged. No arbitrary whitespace is accepted.
    for data in (text.encode('utf-8'), text.replace('\n', '\r\n').encode('utf-8')):
        if remote.get('size') == len(data) and remote.get('digest') == 'sha256:' + hashlib.sha256(data).hexdigest():
            return remote, data
    raise RuntimeError('公开资产大小或摘要与验收记录不符：' + name)


def acceptance_preflight(installer, sha256, source_commit):
    """Keep mutation gates strict; permit only later fixes to this read-only verifier."""
    try:
        return publish.preflight(installer, sha256, source_commit)
    except RuntimeError as error:
        # This is the final preflight check, after bytes, runtime, notes, clean
        # worktree and main have all been checked. Never bypass any earlier gate.
        if str(error) != '构建提交与当前 HEAD 不符':
            raise
        try:
            head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=publish.ROOT,
                                           text=True, stderr=subprocess.PIPE).strip()
            changed = set(subprocess.check_output(['git', 'diff', '--name-only', source_commit, head, '--'],
                                                  cwd=publish.ROOT, text=True, stderr=subprocess.PIPE).splitlines())
        except (OSError, subprocess.SubprocessError):
            raise RuntimeError('构建提交与当前 HEAD 不符，无法核对验收工具维护改动') from None
        allowed = {'tools/verify-current-release.py', 'tools/test_verify_current_release.py'}
        if changed - allowed:
            raise RuntimeError('构建提交与当前 HEAD 不符，应用构建输入已变化') from None
        # All application/build inputs are byte-identical to the original build
        # commit. The remote tag is still verified against source_commit below.
        return publish.preflight(installer, sha256, head)


def download(remote, size, digest):
    data = read(remote['browser_download_url'])
    if not isinstance(data, bytes) or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError('下载的资产与验收记录不符：' + remote['name'])
    return data


def verify(installer, sha256, source_commit):
    assets, digests, notes = acceptance_preflight(installer, sha256, source_commit)
    local = assets[0]
    digest = digests[local.name]
    size = local.stat().st_size
    version = publish.VERSION
    tag = 'v' + version
    base = REPOSITORY + '/releases/download/' + tag + '/'
    secret = publish.token()
    release = document(API + '/releases/latest', secret)
    if (release.get('tag_name') != tag or release.get('draft') is not False
            or release.get('prerelease') is not False):
        raise RuntimeError('当前公开版本与验收版本不一致')
    remote_assets = release.get('assets')
    if not isinstance(remote_assets, list) or any(not isinstance(item, dict)
            or not isinstance(item.get('name'), str) for item in remote_assets):
        raise RuntimeError('发布资产列表无效')
    publish._reject_extra_assets(remote_assets, {path.name for path in assets} | {'latest.json', 'SHA256SUMS.txt'})
    verify_tag(tag, source_commit, secret)
    hot_matches = [path for path in assets if path.name == publish.hot_asset_name(version)]
    if len(hot_matches) != 1:
        raise RuntimeError('热更新包未包含在当前验收资产中')
    hot_local = hot_matches[0]
    hot_manifest = publish.verify_hot_archive(hot_local, expected_version=version)
    platform = {'version': version, 'sha256': digest, 'size': size, 'url': base + local.name,
                'runtimeKey': hot_manifest['runtimeKey'],
                'hot': {'protocol': hot_manifest['protocol'], 'version': version,
                        'url': base + hot_local.name, 'sha256': digests[hot_local.name],
                        'size': hot_local.stat().st_size}}
    expected_feed = {'version': version, 'sha256': digest, 'notes': notes,
                     'platforms': {'windows-x86_64': platform},
                     'migration': {'repository': REPOSITORY, 'preservesLegacyData': True}}
    feed_text = json.dumps(expected_feed, ensure_ascii=False, indent=2)
    feed_asset, _ = verified_text_asset(release, base, 'latest.json', feed_text)
    feed = document(feed_asset['browser_download_url'])
    if (feed.get('version') != version or feed.get('sha256') != digest or feed.get('notes') != notes
            or feed.get('platforms') != {'windows-x86_64': platform}
            or feed.get('migration') != {'repository': REPOSITORY, 'preservesLegacyData': True}):
        raise RuntimeError('PC 更新清单与验收版本不一致')
    sums_text = '\n'.join(digests[path.name] + '  ' + path.name for path in assets)
    sums_asset, sums = verified_text_asset(release, base, 'SHA256SUMS.txt', sums_text)
    sums_digest = hashlib.sha256(sums).hexdigest()
    if download(sums_asset, len(sums), sums_digest) != sums:
        raise RuntimeError('公开校验清单与验收记录不符')
    for path in assets:
        binary_size, binary_digest = path.stat().st_size, digests[path.name]
        binary = verified_asset(release, base, path.name, binary_size, binary_digest)
        download(binary, binary_size, binary_digest)
    return {'repository': publish.REPO, 'tag': tag, 'version': version, 'sourceCommit': source_commit,
            'bytes': size, 'sha256': digest, 'downloadAndFeedVerified': True,
            'checksumsVerified': True, 'deliveryAssetsVerified': len(assets),
            'hotArchiveVerified': True,
            'runtimeArchiveVerified': any(path.name == 'runtime-win-x64.zip' for path in assets)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--installer', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--source-commit', required=True)
    args = parser.parse_args(argv)
    print(json.dumps(verify(args.installer, args.sha256, args.source_commit), ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        raise SystemExit(str(error)) from None

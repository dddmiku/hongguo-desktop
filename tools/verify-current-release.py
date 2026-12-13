"""Verify a published Windows build against its original acceptance record."""
import argparse
import hashlib
import json
from pathlib import Path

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


def download(remote, size, digest):
    data = read(remote['browser_download_url'])
    if not isinstance(data, bytes) or len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise RuntimeError('下载的资产与验收记录不符：' + remote['name'])
    return data


def verify(installer, sha256, source_commit):
    assets, digests, notes = publish.preflight(installer, sha256, source_commit)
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
    platform = {'version': version, 'sha256': digest, 'size': size, 'url': base + local.name}
    expected_feed = {'version': version, 'sha256': digest, 'notes': notes,
                     'platforms': {'windows-x86_64': platform},
                     'migration': {'repository': REPOSITORY, 'preservesLegacyData': True}}
    feed_bytes = json.dumps(expected_feed, ensure_ascii=False, indent=2).encode('utf-8')
    feed_asset = verified_asset(release, base, 'latest.json', len(feed_bytes), hashlib.sha256(feed_bytes).hexdigest())
    feed = document(feed_asset['browser_download_url'])
    if (feed.get('version') != version or feed.get('sha256') != digest or feed.get('notes') != notes
            or feed.get('platforms') != {'windows-x86_64': platform}
            or feed.get('migration') != {'repository': REPOSITORY, 'preservesLegacyData': True}):
        raise RuntimeError('PC 更新清单与验收版本不一致')
    sums = '\n'.join(digests[path.name] + '  ' + path.name for path in assets).encode('utf-8')
    sums_digest = hashlib.sha256(sums).hexdigest()
    sums_asset = verified_asset(release, base, 'SHA256SUMS.txt', len(sums), sums_digest)
    if download(sums_asset, len(sums), sums_digest) != sums:
        raise RuntimeError('公开校验清单与验收记录不符')
    for path in assets:
        binary_size, binary_digest = path.stat().st_size, digests[path.name]
        binary = verified_asset(release, base, path.name, binary_size, binary_digest)
        download(binary, binary_size, binary_digest)
    return {'repository': publish.REPO, 'tag': tag, 'version': version, 'sourceCommit': source_commit,
            'bytes': size, 'sha256': digest, 'downloadAndFeedVerified': True,
            'checksumsVerified': True, 'deliveryAssetsVerified': len(assets),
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

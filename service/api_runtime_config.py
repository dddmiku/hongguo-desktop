"""Best-effort, data-only playback host updates from the public project manifest."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import urllib.request
try:
    import network
except ImportError:
    from . import network

MANIFEST_URL = "https://raw.githubusercontent.com/dddmiku/hongguo-desktop/main/service/api-runtime.json"
MANIFEST_HOST = "raw.githubusercontent.com"
CACHE_NAME = "api-host-cache.json"
CACHE_TTL_SECONDS = 6 * 60 * 60
MAX_MANIFEST_BYTES = 8192
MAX_REMOTE_HOSTS = 8
_OFFICIAL_HOST = re.compile(r"(?:api[a-z0-9-]*\.fqnovel\.com|reading\.snssdk\.com)\Z", re.ASCII)


def _valid_host(value):
    return isinstance(value, str) and len(value) <= 253 and value == value.strip().lower() and bool(_OFFICIAL_HOST.fullmatch(value))


def _clean_hosts(values, *, limit):
    if not isinstance(values, list) or len(values) > limit:
        return None
    result=[]
    for value in values:
        if not _valid_host(value):
            return None
        if value not in result:
            result.append(value)
    return result


def _read_cache(path):
    try:
        value=json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value,dict) or value.get("schemaVersion") != 1:
            return None
        revision=value.get("revision");fetched=value.get("fetchedAt")
        hosts=_clean_hosts(value.get("playbackHosts"),limit=MAX_REMOTE_HOSTS)
        if isinstance(revision,bool) or not isinstance(revision,int) or revision < 1:
            return None
        if isinstance(fetched,bool) or not isinstance(fetched,(int,float)) or fetched < 0 or hosts is None:
            return None
        return {"schemaVersion":1,"revision":revision,"fetchedAt":float(fetched),"playbackHosts":hosts}
    except (OSError,ValueError,TypeError):
        return None


def cached_playback_hosts(data_dir, builtin_hosts):
    """Use a validated, last-known config immediately; never block app startup."""
    builtin=_clean_hosts(list(builtin_hosts or []),limit=64) or []
    cache=_read_cache(Path(data_dir)/CACHE_NAME)
    learned=cache["playbackHosts"] if cache else []
    return list(dict.fromkeys(learned+builtin))


def load_playback_hosts(data_dir, builtin_hosts, *, opener=None, now=None):
    """Refresh stale host priority; failure preserves validated cache and baked-in hosts."""
    data_dir=Path(data_dir)
    builtin=_clean_hosts(list(builtin_hosts or []),limit=64) or []
    path=data_dir/CACHE_NAME
    cached=_read_cache(path)
    current=float(time.time() if now is None else now)
    age=current-float(cached["fetchedAt"]) if cached else float("inf")
    if cached and 0 <= age < CACHE_TTL_SECONDS:
        return list(dict.fromkeys(cached["playbackHosts"]+builtin))
    fetcher=opener or _open_manifest
    try:
        response=fetcher(MANIFEST_URL)
        with response as reply:
            if int(getattr(reply,"status",0)) != 200:
                raise ValueError("manifest status invalid")
            final_url=reply.geturl()
            parsed_url=urlsplit(final_url) if isinstance(final_url,str) else None
            if (parsed_url is None or parsed_url.hostname != MANIFEST_HOST or parsed_url.scheme != "https"
                    or parsed_url.path != "/dddmiku/hongguo-desktop/main/service/api-runtime.json"
                    or parsed_url.username or parsed_url.password or parsed_url.port):
                raise ValueError("manifest redirect rejected")
            raw=reply.read(MAX_MANIFEST_BYTES+1)
        if len(raw)>MAX_MANIFEST_BYTES:
            raise ValueError("manifest oversized")
        value=json.loads(raw.decode("utf-8"))
        if not isinstance(value,dict) or value.get("schemaVersion") != 1:
            raise ValueError("manifest schema invalid")
        revision=value.get("revision")
        hosts=_clean_hosts(value.get("playbackHosts"),limit=MAX_REMOTE_HOSTS)
        if isinstance(revision,bool) or not isinstance(revision,int) or revision<1 or not hosts:
            raise ValueError("manifest values invalid")
        if cached and revision < cached["revision"]:
            raise ValueError("manifest rollback rejected")
        record={"schemaVersion":1,"revision":revision,"fetchedAt":current,"playbackHosts":hosts}
        data_dir.mkdir(parents=True,exist_ok=True)
        pending=path.with_suffix(path.suffix+".partial")
        try:
            pending.write_text(json.dumps(record,separators=(",",":")),encoding="utf-8")
            os.replace(pending,path)
        finally:
            pending.unlink(missing_ok=True)
        learned=hosts
    except Exception:
        learned=cached["playbackHosts"] if cached else []
    return list(dict.fromkeys(learned+builtin))


def _open_manifest(url):
    request=urllib.request.Request(url,headers={"Accept":"application/json","User-Agent":"hongguo-desktop-api-config"})
    opener=urllib.request.build_opener(network.urllib_proxy_handler())
    return opener.open(request,timeout=2.5)

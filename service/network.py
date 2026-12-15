"""Verified HTTP sessions using the user's Windows certificate trust settings."""
import os
import ssl
import sys
import urllib.request

import requests
from requests.sessions import Session as RequestsSession


class SystemTrustAdapter(requests.adapters.HTTPAdapter):
    """Keep Requests' CA bundle and include roots already trusted by Windows.

    Requests normally uses its packaged certifi bundle, which does not include
    a locally installed debugging proxy CA. The standard SSL context loads the
    Windows ROOT/CA stores; adding certifi preserves the existing public roots.
    Explicit per-request CA bundles keep their normal Requests semantics.
    """
    def __init__(self, *args, **kwargs):
        self._system_context = None
        if sys.platform == "win32":
            self._system_context = ssl.create_default_context()
            self._system_context.load_verify_locations(cafile=requests.certs.where())
        super().__init__(*args, **kwargs)

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host, options = super().build_connection_pool_key_attributes(request, verify, cert)
        if verify is True and self._system_context is not None:
            options["ssl_context"] = self._system_context
        return host, options


PROXY_MODES = {"direct", "system"}


def proxy_mode():
    """Desktop network policy. Missing or invalid values stay on the safe direct route."""
    value = str(os.environ.get("HG_PROXY_MODE", "direct")).strip().lower()
    return value if value in PROXY_MODES else "direct"


def configure_session(session, *, local=False):
    """Apply the desktop proxy policy to an existing requests session.

    Direct mode disables environment and Windows registry proxy discovery.
    System mode keeps Requests' normal discovery so Windows/environment proxies
    and the associated CA bundle settings continue to work. Owned loopback
    services always stay direct.
    """
    mode = "direct" if local else proxy_mode()
    session.trust_env = mode == "system"
    if mode != "system":
        try:
            session.proxies = {}
        except (AttributeError, TypeError):
            pass
    # Sessions created directly by protocol leaves must use the same verified
    # TLS adapter as create_session(), especially under an HTTPS proxy.
    # Compare the concrete class from requests.sessions, not requests.Session:
    # protocol tests commonly patch the latter with a fixture object.
    if isinstance(session, RequestsSession):
        _mount_adapters(session)
    return session


def _mount_adapters(session):
    if not callable(getattr(session, "mount", None)):
        return
    session.mount("http://", requests.adapters.HTTPAdapter(
        pool_connections=16, pool_maxsize=32, max_retries=0))
    session.mount("https://", SystemTrustAdapter(
        pool_connections=16, pool_maxsize=32, max_retries=0))


def create_session(*, local=False):
    """Create a session honoring the desktop direct/system proxy policy."""
    session = requests.Session()
    configure_session(session, local=local)
    return session


def urllib_proxy_handler(*, local=False):
    """urllib opener proxy handler matching the same policy."""
    if local or proxy_mode() != "system":
        return urllib.request.ProxyHandler({})
    return urllib.request.ProxyHandler()

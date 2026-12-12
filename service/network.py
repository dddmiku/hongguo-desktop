"""Verified HTTP sessions using the user's Windows certificate trust settings."""
import ssl
import sys

import requests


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


def create_session(*, local=False):
    """Public requests honor proxies; owned loopback services stay direct."""
    session = requests.Session()
    session.trust_env = not local
    session.mount("http://", requests.adapters.HTTPAdapter(
        pool_connections=16, pool_maxsize=32, max_retries=0))
    session.mount("https://", SystemTrustAdapter(
        pool_connections=16, pool_maxsize=32, max_retries=0))
    return session

/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component derived from the THL portable
 * reference implementation; modified for this project on 2026-12-15.
 * See THIRD_PARTY_NOTICES.md for upstream attribution, corresponding source
 * and build information.
 */
package com.hongguo.sign;

import java.util.LinkedHashMap;

/** Adapts the pure-Java portable v5 signer to the loopback HTTP endpoint. */
final class PortableV5Backend implements V5SigningEndpoint.Backend {
    private final PortableV5Signer signer;

    PortableV5Backend() {
        this(new PortableV5Signer());
    }

    PortableV5Backend(PortableV5Signer signer) {
        if (signer == null) throw new IllegalArgumentException("Invalid signer");
        this.signer = signer;
    }

    @Override
    public V5SigningEndpoint.SignedResult sign(String baseUrl,
                                               LinkedHashMap<String, String> query,
                                               byte[] body, long nowMillis, String deviceId) {
        PortableV5Signer.Result result = signer.sign(baseUrl, query, body, nowMillis, deviceId);
        return new V5SigningEndpoint.SignedResult(result.getUrl(),
                new LinkedHashMap<String, String>(result.getHeaders()));
    }
}

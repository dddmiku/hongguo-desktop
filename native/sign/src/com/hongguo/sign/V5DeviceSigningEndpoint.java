/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component; modified for this project on 2026-12-25.
 * See LICENSES/GPL-3.0-only.txt for the full license text.
 */
package com.hongguo.sign;

import com.sun.net.httpserver.HttpExchange;

import java.io.IOException;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Loopback-only HTTP adapter for modern real-device V5 playback signing
 * ({@code POST /sign-v5-device}).
 *
 * <p>The request uses the same strict private JSON contract as {@code /sign-v5}:
 * a canonical HTTPS playback URL (no {@code ts}/{@code _rticket}) plus headers
 * limited to {@code x-ss-stub} when a body is present. URL and query validation
 * is shared with {@link V5SigningEndpoint.Request}; the bearer-token, loopback
 * Host/origin and content-type checks are shared through
 * {@link LoopbackHttpSupport#validateHeaders}.
 *
 * <p>Signing uses the real-device envelope profile
 * ({@link DeviceV5Signer#DEVICE_FIELD21}, {@code realDevice=true}, zero flags).
 * The response is limited to the tuned URL and the three signer-owned security
 * headers (plus {@code x-ss-stub} for bodies); the signer's {@code Content-Type}
 * is dropped. Errors are fixed strings and never echo request values, identities,
 * cookies or signatures.
 */
public final class V5DeviceSigningEndpoint {
    private static final String PATH = "/sign-v5-device";
    private static final String RUNTIME_SUFFIX = "&_rticket=";
    private static final String[] REQUIRED_HEADERS = {"x-khronos", "x-helios", "x-medusa"};
    private static final Backend DEFAULT_BACKEND = new Backend() {
        @Override
        public DeviceV5Signer.Request sign(String baseUrl, LinkedHashMap<String, String> query,
                                           byte[] body, long nowMillis) {
            return DeviceV5Signer.signPlayback(baseUrl, query, body, nowMillis,
                    DeviceV5Signer.DEVICE_FIELD21, true, DeviceV5Signer.FLAGS_ZERO);
        }
    };
    private static volatile Backend backend;
    private static volatile LoopbackHttpSupport.Guard guard;

    private V5DeviceSigningEndpoint() { }

    interface Backend {
        DeviceV5Signer.Request sign(String baseUrl, LinkedHashMap<String, String> query,
                                    byte[] body, long nowMillis) throws Exception;
    }

    /** Production wiring: the built-in real-device signer behind the shared guard. */
    static void configure(LoopbackHttpSupport.Guard requestGuard) {
        configure(DEFAULT_BACKEND, requestGuard);
    }

    static void configure(Backend signer, LoopbackHttpSupport.Guard requestGuard) {
        if (signer == null || requestGuard == null) {
            throw new IllegalArgumentException("Invalid signer");
        }
        backend = signer;
        guard = requestGuard;
    }

    public static void handle(HttpExchange exchange) {
        byte[] incoming = null;
        try {
            byte[] response;
            boolean ownedResponse = false;
            int status = route(exchange);
            if (status == 0) {
                try {
                    LoopbackHttpSupport.verifyDeclaredLength(
                            exchange, HeaderContract.MAX_REQUEST_BYTES);
                    incoming = LoopbackHttpSupport.readLimited(
                            exchange.getRequestBody(), HeaderContract.MAX_REQUEST_BYTES);
                    response = signRaw(incoming);
                    ownedResponse = true;
                    status = 200;
                } catch (InvalidRequest ignored) {
                    status = 400;
                    response = LoopbackHttpSupport.fixedResponse(status);
                } catch (IOException ignored) {
                    status = 400;
                    response = LoopbackHttpSupport.fixedResponse(status);
                } catch (IllegalStateException ignored) {
                    status = 503;
                    response = LoopbackHttpSupport.fixedResponse(status);
                }
            } else {
                response = LoopbackHttpSupport.fixedResponse(status);
            }
            LoopbackHttpSupport.writeResponse(exchange, status, response, ownedResponse);
        } finally {
            if (incoming != null) Arrays.fill(incoming, (byte) 0);
            exchange.close();
        }
    }

    private static int route(HttpExchange exchange) {
        if (!PATH.equals(exchange.getRequestURI().getPath())
                || exchange.getRequestURI().getRawQuery() != null) return 404;
        if (!"POST".equals(exchange.getRequestMethod())) return 405;
        return LoopbackHttpSupport.validateHeaders(exchange, guard);
    }

    static byte[] signRaw(byte[] raw) {
        HeaderContract.SigningRequest parsed;
        try {
            parsed = HeaderContract.parseRequest(raw);
        } catch (IllegalArgumentException error) {
            throw new InvalidRequest();
        }
        byte[] body = null;
        try {
            // Only x-ss-stub is accepted for bodies; any other request header,
            // including Content-Type, is rejected as unexpected.
            if (!parsed.v5HeadersOnly()) throw new InvalidRequest();
            body = parsed.bodyForV5();
            V5SigningEndpoint.Request request;
            try {
                // Shared strict URL/query validation: trusted HTTPS host and
                // playback path, canonical query encoding, device_id present,
                // no ts/_rticket in the input. The shared parser reports invalid
                // input through its own private runtime exception type, so any
                // runtime failure here is an invalid request.
                request = V5SigningEndpoint.Request.parse(parsed.url(), body);
            } catch (RuntimeException error) {
                throw new InvalidRequest();
            }
            try {
                return signAndEncode(request);
            } finally {
                request.close();
            }
        } finally {
            if (body != null) Arrays.fill(body, (byte) 0);
            parsed.close();
        }
    }

    private static byte[] signAndEncode(V5SigningEndpoint.Request request) {
        Backend signer = backend;
        if (signer == null) throw new IllegalStateException("Signing failed");
        DeviceV5Signer.Request signed;
        try {
            signed = signer.sign(request.baseUrl, request.query, request.body,
                    System.currentTimeMillis());
        } catch (Exception error) {
            throw new IllegalStateException("Signing failed");
        }
        if (signed == null || signed.headers == null) throw new IllegalStateException("Signing failed");
        try {
            return encodeValidated(request, signed);
        } finally {
            signed.headers.clear();
        }
    }

    private static byte[] encodeValidated(V5SigningEndpoint.Request request,
                                          DeviceV5Signer.Request result) {
        String finalUrl = result.url;
        String prefix = request.rawUrl + RUNTIME_SUFFIX;
        if (finalUrl == null || !finalUrl.startsWith(prefix)) invalidResponse();
        String ticket = finalUrl.substring(prefix.length());
        if (!digits(ticket, 16)) invalidResponse();

        Map<String, String> normalized = new HashMap<String, String>();
        for (Map.Entry<String, String> entry : result.headers.entrySet()) {
            String name = entry.getKey();
            String value = entry.getValue();
            if (name == null || value == null) invalidResponse();
            String lower = name.toLowerCase(Locale.ROOT);
            if (normalized.put(lower, value) != null || !validHeaderValue(value)) invalidResponse();
        }
        // The signer emits Content-Type for bodies; it is dropped and never part
        // of the response contract. Any other unexpected name is rejected below.
        String contentType = normalized.remove("content-type");
        if (contentType != null && !"application/json; charset=utf-8".equals(contentType)) {
            invalidResponse();
        }
        int expectedSize = request.body == null ? REQUIRED_HEADERS.length : REQUIRED_HEADERS.length + 1;
        if (normalized.size() != expectedSize) invalidResponse();
        for (String required : REQUIRED_HEADERS) {
            if (!normalized.containsKey(required)) invalidResponse();
        }
        if (!digits(normalized.get("x-khronos"), 12)) invalidResponse();
        validateBinaryHeader(normalized.get("x-helios"), 36);
        validateBinaryHeader(normalized.get("x-medusa"), 100);
        if (request.body != null) {
            if (!md5Hex(request.body).equals(normalized.get("x-ss-stub"))) invalidResponse();
        } else if (normalized.containsKey("x-ss-stub")) {
            invalidResponse();
        }

        LinkedHashMap<String, String> outputHeaders = new LinkedHashMap<String, String>();
        outputHeaders.put("x-khronos", normalized.get("x-khronos"));
        outputHeaders.put("x-helios", normalized.get("x-helios"));
        outputHeaders.put("x-medusa", normalized.get("x-medusa"));
        if (request.body != null) outputHeaders.put("x-ss-stub", normalized.get("x-ss-stub"));
        return toJson(finalUrl, outputHeaders);
    }

    private static void validateBinaryHeader(String value, int minimumBytes) {
        byte[] decoded = decodeBase64(value);
        try {
            if (decoded.length < minimumBytes) invalidResponse();
        } finally {
            Arrays.fill(decoded, (byte) 0);
        }
    }

    private static byte[] decodeBase64(String value) {
        try {
            byte[] decoded = Base64.getDecoder().decode(value);
            if (!Base64.getEncoder().encodeToString(decoded).equals(value)) invalidResponse();
            return decoded;
        } catch (IllegalArgumentException error) {
            invalidResponse();
            return null;
        }
    }

    private static byte[] toJson(String url, Map<String, String> headers) {
        StringBuilder json = new StringBuilder(512);
        json.append("{\"url\":");
        appendJsonString(json, url);
        json.append(",\"headers\":{");
        boolean first = true;
        for (Map.Entry<String, String> entry : headers.entrySet()) {
            if (!first) json.append(',');
            first = false;
            appendJsonString(json, entry.getKey());
            json.append(':');
            appendJsonString(json, entry.getValue());
        }
        json.append("}}");
        return json.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8);
    }

    private static void appendJsonString(StringBuilder output, String value) {
        output.append('"');
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            switch (character) {
                case '"': output.append("\\\""); break;
                case '\\': output.append("\\\\"); break;
                case '\b': output.append("\\b"); break;
                case '\f': output.append("\\f"); break;
                case '\n': output.append("\\n"); break;
                case '\r': output.append("\\r"); break;
                case '\t': output.append("\\t"); break;
                default:
                    if (character < 0x20 || character > 0x7e) {
                        output.append(String.format(Locale.ROOT, "\\u%04x", (int) character));
                    } else {
                        output.append(character);
                    }
            }
        }
        output.append('"');
    }

    private static boolean validHeaderValue(String value) {
        if (value.length() > 8192) return false;
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character < 0x20 || character == 0x7f) return false;
        }
        return true;
    }

    private static boolean digits(String value, int maxLength) {
        if (value == null || value.length() == 0 || value.length() > maxLength) return false;
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character < '0' || character > '9') return false;
        }
        return true;
    }

    private static String md5Hex(byte[] body) {
        try {
            byte[] digest = MessageDigest.getInstance("MD5").digest(body);
            char[] output = new char[digest.length * 2];
            final char[] hex = "0123456789ABCDEF".toCharArray();
            for (int index = 0; index < digest.length; index++) {
                output[index * 2] = hex[(digest[index] >>> 4) & 15];
                output[index * 2 + 1] = hex[digest[index] & 15];
            }
            Arrays.fill(digest, (byte) 0);
            return new String(output);
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException("Signing failed");
        }
    }

    private static void invalidResponse() {
        throw new IllegalStateException("Signing failed");
    }

    private static final class InvalidRequest extends RuntimeException {
        private InvalidRequest() {
            super(null, null, false, false);
        }
    }
}

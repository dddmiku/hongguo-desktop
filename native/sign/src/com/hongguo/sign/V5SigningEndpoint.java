/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component derived from the THL portable
 * reference implementation; modified for this project on 2026-12-15.
 * See THIRD_PARTY_NOTICES.md for upstream attribution, corresponding source
 * and build information.
 */
package com.hongguo.sign;

import com.sun.net.httpserver.HttpExchange;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.Base64;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Loopback-only pure-Java HTTP adapter for portable v5 playback signing.
 *
 * This class deliberately has no unidbg, Metasec or account dependency. The
 * request uses the same strict private JSON contract as /sign; the response is
 * limited to the tuned URL and signer-owned headers. Errors are fixed strings
 * and never echo request values, identities, cookies or signatures.
 */
public final class V5SigningEndpoint {
    private static volatile Backend backend;
    private static volatile LoopbackHttpSupport.Guard guard;
    private static final String[] REQUIRED_HEADERS = {
        "x-argus", "x-gorgon", "x-helios", "x-khronos", "x-ladon", "x-medusa", "x-ss-req-ticket"
    };

    private V5SigningEndpoint() { }

    interface Backend {
        SignedResult sign(String baseUrl, LinkedHashMap<String, String> query, byte[] body,
                          long nowMillis, String deviceId) throws Exception;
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
        if (!"/sign-v5".equals(exchange.getRequestURI().getPath())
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
            if (!parsed.v5HeadersOnly()) throw new InvalidRequest();
            body = parsed.bodyForV5();
            Request request;
            try {
                request = Request.parse(parsed.url(), body);
            } catch (IllegalArgumentException error) {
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

    private static byte[] signAndEncode(Request request) {
        Backend signer = backend;
        if (signer == null) throw new IllegalStateException("Signing failed");
        SignedResult signed;
        try {
            signed = signer.sign(request.baseUrl, request.query, request.body,
                    System.currentTimeMillis(), request.deviceId);
        } catch (Exception error) {
            throw new IllegalStateException("Signing failed");
        }
        if (signed == null) throw new IllegalStateException("Signing failed");
        try {
            return encodeValidated(request, signed);
        } finally {
            signed.close();
        }
    }

    private static byte[] encodeValidated(Request request, SignedResult result) {
        String finalUrl = result.url;
        if (finalUrl == null || !finalUrl.startsWith(request.rawUrl + "&")) invalidResponse();
        String tail = finalUrl.substring(request.rawUrl.length() + 1);
        int amp = tail.indexOf("&_rticket=");
        if (amp < 0 || !tail.startsWith("ts=")) invalidResponse();
        String timestamp = tail.substring(3, amp);
        String ticket = tail.substring(amp + "&_rticket=".length());
        if (!digits(timestamp, 12) || !digits(ticket, 16)) invalidResponse();

        Map<String, String> normalized = new HashMap<String, String>();
        if (result.headers == null) invalidResponse();
        for (String name : result.headers.keySet()) {
            String value = result.headers.get(name);
            if (name == null || value == null) invalidResponse();
            String lower = name.toLowerCase(Locale.ROOT);
            if (normalized.put(lower, value) != null || !validHeaderValue(value)) invalidResponse();
        }
        for (String required : REQUIRED_HEADERS) {
            if (!normalized.containsKey(required)) invalidResponse();
        }
        int expectedSize = request.body == null ? REQUIRED_HEADERS.length : REQUIRED_HEADERS.length + 1;
        if (normalized.size() != expectedSize) invalidResponse();
        if (!timestamp.equals(normalized.get("x-khronos"))
                || !ticket.equals(normalized.get("x-ss-req-ticket"))) invalidResponse();
        if (!isHex(normalized.get("x-gorgon"), 52)) invalidResponse();
        long epoch = Long.parseLong(timestamp);
        validateEpochHeaders(normalized, epoch);
        validateBinaryHeader(normalized.get("x-helios"), 36);
        validateBinaryHeader(normalized.get("x-medusa"), 100);
        if (request.body != null) {
            String expectedStub = md5Hex(request.body);
            if (!expectedStub.equals(normalized.get("x-ss-stub"))) invalidResponse();
        } else if (normalized.containsKey("x-ss-stub")) {
            invalidResponse();
        }

        LinkedHashMap<String, String> outputHeaders = new LinkedHashMap<String, String>();
        outputHeaders.put("x-ss-req-ticket", ticket);
        if (request.body != null) outputHeaders.put("x-ss-stub", normalized.get("x-ss-stub"));
        for (String name : new String[] {"x-gorgon", "x-khronos", "x-ladon", "x-argus",
                "x-helios", "x-medusa"}) {
            outputHeaders.put(name, normalized.get(name));
        }
        return toJson(finalUrl, outputHeaders);
    }

    private static void validateEpochHeaders(Map<String, String> headers, long epoch) {
        byte[] argus = decodeBase64(headers.get("x-argus"));
        byte[] ladon = decodeBase64(headers.get("x-ladon"));
        if (argus.length != 4 || ladon.length != 4) invalidResponse();
        long little = Integer.toUnsignedLong(
                ByteBuffer.wrap(argus).order(ByteOrder.LITTLE_ENDIAN).getInt());
        long big = Integer.toUnsignedLong(
                ByteBuffer.wrap(ladon).order(ByteOrder.BIG_ENDIAN).getInt());
        Arrays.fill(argus, (byte) 0);
        Arrays.fill(ladon, (byte) 0);
        if (little != epoch || big != epoch) invalidResponse();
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
        return json.toString().getBytes(StandardCharsets.UTF_8);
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

    private static boolean isHex(String value, int length) {
        if (value == null || value.length() != length) return false;
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (!((character >= '0' && character <= '9')
                    || (character >= 'a' && character <= 'f')
                    || (character >= 'A' && character <= 'F'))) return false;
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

    private static String encodeComponent(String value) {
        byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
        StringBuilder output = new StringBuilder(bytes.length);
        final char[] hex = "0123456789ABCDEF".toCharArray();
        for (byte raw : bytes) {
            int character = raw & 255;
            if ((character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z')
                    || (character >= '0' && character <= '9') || character == '-' || character == '_'
                    || character == '.' || character == '~' || character == '*') {
                output.append((char) character);
            } else {
                output.append('%').append(hex[character >>> 4]).append(hex[character & 15]);
            }
        }
        return output.toString();
    }

    private static String decodeComponent(String raw) {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream(raw.length());
        for (int index = 0; index < raw.length();) {
            char character = raw.charAt(index);
            if (character == '%') {
                if (index + 2 >= raw.length()) invalid();
                int high = Character.digit(raw.charAt(index + 1), 16);
                int low = Character.digit(raw.charAt(index + 2), 16);
                if (high < 0 || low < 0) invalid();
                bytes.write((high << 4) | low);
                index += 3;
                continue;
            }
            int codePoint = raw.codePointAt(index);
            if (codePoint >= 0xd800 && codePoint <= 0xdfff) invalid();
            byte[] encoded = new String(Character.toChars(codePoint)).getBytes(StandardCharsets.UTF_8);
            bytes.write(encoded, 0, encoded.length);
            index += Character.charCount(codePoint);
        }
        try {
            return StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(bytes.toByteArray())).toString();
        } catch (CharacterCodingException error) {
            invalid();
            return null;
        }
    }

    private static boolean validQueryText(String value) {
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character < 0x20 || character == 0x7f) return false;
        }
        return true;
    }

    private static void invalid() {
        throw new InvalidRequest();
    }

    private static void invalidResponse() {
        throw new IllegalStateException("Signing failed");
    }

    private static final class InvalidRequest extends RuntimeException {
        private InvalidRequest() {
            super(null, null, false, false);
        }
    }

    static final class SignedResult implements AutoCloseable {
        String url;
        Map<String, String> headers;

        SignedResult(String url, Map<String, String> headers) {
            this.url = url;
            this.headers = headers;
        }

        @Override
        public void close() {
            url = null;
            if (headers != null) headers.clear();
            headers = null;
        }
    }

    static final class Request implements AutoCloseable {
        final String rawUrl;
        final String baseUrl;
        final LinkedHashMap<String, String> query;
        final byte[] body;
        final String deviceId;

        private Request(String rawUrl, String baseUrl, LinkedHashMap<String, String> query,
                        byte[] body, String deviceId) {
            this.rawUrl = rawUrl;
            this.baseUrl = baseUrl;
            this.query = query;
            this.body = body;
            this.deviceId = deviceId;
        }

        static Request parse(String rawUrl, byte[] body) {
            if (rawUrl == null || rawUrl.length() == 0
                    || rawUrl.length() > HeaderContract.MAX_URL_CHARS
                    || rawUrl.indexOf('#') >= 0) invalid();
            final URI uri;
            try {
                uri = new URI(rawUrl);
            } catch (URISyntaxException error) {
                invalid();
                return null;
            }
            if (!"https".equals(uri.getScheme()) || !HeaderContract.isTrustedHost(uri.getHost())
                    || uri.getRawUserInfo() != null || uri.getRawFragment() != null
                    || (uri.getPort() != -1 && uri.getPort() != 443)) invalid();
            if (!HeaderContract.isTrustedPlaybackPath(uri.getRawPath(), uri.getPath())) invalid();
            int question = rawUrl.indexOf('?');
            if (question <= 0 || rawUrl.indexOf('?', question + 1) >= 0) invalid();
            String rawQuery = uri.getRawQuery();
            if (rawQuery == null || rawQuery.length() == 0) invalid();
            LinkedHashMap<String, String> query = new LinkedHashMap<String, String>();
            StringBuilder rebuilt = new StringBuilder();
            String[] components = rawQuery.split("&", -1);
            for (String component : components) {
                int equals = component.indexOf('=');
                if (component.length() == 0 || equals <= 0) invalid();
                String rawName = component.substring(0, equals);
                String rawValue = component.substring(equals + 1);
                String name = decodeComponent(rawName);
                String value = decodeComponent(rawValue);
                if (name.length() == 0 || !validQueryText(name) || !validQueryText(value)
                        || "ts".equals(name) || "_rticket".equals(name)
                        || query.containsKey(name)) invalid();
                if (!encodeComponent(name).equals(rawName)
                        || !encodeComponent(value).equals(rawValue)) invalid();
                query.put(name, value);
                if (rebuilt.length() != 0) rebuilt.append('&');
                rebuilt.append(rawName).append('=').append(rawValue);
            }
            if (!rebuilt.toString().equals(rawQuery)) invalid();
            String deviceId = query.get("device_id");
            if (!HeaderContract.validDeviceId(deviceId)) invalid();
            return new Request(rawUrl, rawUrl.substring(0, question), query, body, deviceId);
        }

        @Override
        public void close() {
            query.clear();
            if (body != null) Arrays.fill(body, (byte) 0);
        }
    }
}

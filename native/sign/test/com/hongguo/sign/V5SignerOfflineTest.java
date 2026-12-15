package com.hongguo.sign;

import java.io.File;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Deterministic golden-vector and pure-Java portability tests for the portable v5 signer. */
public final class V5SignerOfflineTest {
    private static final String[] SIGNED_NAMES = {
        "x-gorgon", "x-khronos", "x-ladon", "x-argus",
        "x-helios", "x-medusa", "x-ss-req-ticket", "x-ss-stub"
    };

    private static void check(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
    }

    private static final class GoldenRandom implements PortableV5Signer.RandomSource {
        int nextBytesCalls;
        int nextDoubleCalls;

        @Override
        public void nextBytes(byte[] target) {
            check(target.length == 4, "RANDOM_BUFFER_LENGTH");
            Arrays.fill(target, (byte) 0x42);
            nextBytesCalls++;
        }

        @Override
        public double nextDouble() {
            nextDoubleCalls++;
            return 0.5d;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) throw new IllegalArgumentException("ARGS");
        String fixture = new String(Files.readAllBytes(new File(args[0]).toPath()),
                StandardCharsets.UTF_8);
        long now = Long.parseLong(number(fixture, "now"));
        String deviceId = string(fixture, "device_id");
        String body = string(fixture, "body");
        String expectedUrl = string(fixture, "url");
        LinkedHashMap<String, String> query = queryFromUrl(expectedUrl);
        List<String> keyOrder = keyOrder(fixture);
        check(new ArrayList<String>(query.keySet()).equals(keyOrder), "KEY_ORDER");
        check("1234567890123456".equals(deviceId), "FIXTURE_DEVICE");
        Map<String, String> expectedHeaders = new LinkedHashMap<String, String>();
        for (String name : SIGNED_NAMES) expectedHeaders.put(name, string(fixture, name));
        check(expectedHeaders.size() == 8 && expectedHeaders.get("x-ss-stub") != null, "FIXTURE_HEADERS");

        String baseUrl = expectedUrl.substring(0, expectedUrl.indexOf('?'));
        GoldenRandom random = new GoldenRandom();
        PortableV5Signer signer = new PortableV5Signer(random);
        PortableV5Signer.Result result = signer.sign(baseUrl, query, body.getBytes(StandardCharsets.UTF_8),
                now, deviceId);
        check(expectedUrl.equals(result.url), "GOLDEN_URL");
        for (String name : SIGNED_NAMES) {
            if (!expectedHeaders.get(name).equals(result.headers.get(name))) {
                String expectedValue = expectedHeaders.get(name);
                String actualValue = result.headers.get(name);
                int difference = 0;
                while (difference < expectedValue.length() && difference < actualValue.length()
                        && expectedValue.charAt(difference) == actualValue.charAt(difference)) {
                    difference++;
                }
                throw new AssertionError("GOLDEN_HEADER_" + name + "_AT_" + difference
                        + "_LENGTHS_" + expectedValue.length() + "_" + actualValue.length());
            }
        }
        check(expectedHeaders.equals(result.headers), "GOLDEN_HEADERS");
        check(result.headers.size() == 8, "GOLDEN_HEADER_COUNT");
        check(random.nextBytesCalls == 3 && random.nextDoubleCalls == 2, "RANDOM_DRAW_ORDER");
        check(result.epochSeconds == 1800000000L, "GOLDEN_EPOCH");
        check(result.requestTicketMillis == 1800000000003L, "GOLDEN_TICKET");
        check(result.branch == result.selector % 3 && result.branch != 1, "GOLDEN_BRANCH");
        check(expectedUrl.endsWith("ts=1800000000&_rticket=1800000000003"), "GOLDEN_TAIL");

        GoldenRandom backendRandom = new GoldenRandom();
        PortableV5Backend backend = new PortableV5Backend(new PortableV5Signer(backendRandom));
        V5SigningEndpoint.SignedResult adapted = backend.sign(baseUrl, query,
                body.getBytes(StandardCharsets.UTF_8), now, deviceId);
        check(expectedUrl.equals(adapted.url), "BACKEND_URL");
        check(expectedHeaders.equals(adapted.headers), "BACKEND_HEADERS");
        adapted.close();

        bodyVariants(baseUrl, query, now, deviceId);
        sm3AndEncoding();
        System.out.println("{\"passed\":true,\"golden\":true}");
    }

    private static void bodyVariants(String baseUrl, LinkedHashMap<String, String> query,
                                     long now, String deviceId) {
        PortableV5Signer signer = new PortableV5Signer(new GoldenRandom());
        PortableV5Signer.Result noBody = signer.sign(baseUrl, query, null, now, deviceId);
        check(!noBody.headers.containsKey("x-ss-stub") && noBody.headers.size() == 7, "NULL_BODY_NO_STUB");
        check(noBody.headers.get("x-ss-req-ticket").equals(
                noBody.url.substring(noBody.url.lastIndexOf("_rticket=") + "_rticket=".length())),
                "NULL_BODY_TICKET");
        check(noBody.headers.get("x-khronos").equals(
                noBody.url.substring(noBody.url.lastIndexOf("ts=") + 3,
                        noBody.url.lastIndexOf("&_rticket="))), "NULL_BODY_TS");
        check(noBody.branch == noBody.selector % 3 && noBody.branch != 1, "NULL_BODY_BRANCH");

        PortableV5Signer.Result empty = signer.sign(baseUrl, query, new byte[0], now, deviceId);
        check(empty.headers.size() == 8, "EMPTY_BODY_STUB");
        check(md5Hex(new byte[0]).equals(empty.headers.get("x-ss-stub")), "EMPTY_BODY_MD5");
        check(!empty.headers.get("x-medusa").equals(noBody.headers.get("x-medusa")), "BODY_BOUND_MEDUSA");
        check(!empty.headers.get("x-gorgon").equals(noBody.headers.get("x-gorgon")), "BODY_BOUND_GORGON");
    }

    private static void sm3AndEncoding() {
        check("66c7f0f462eeedd9d1f2d46bdc10e4e24167c4875cf2f7a2297da02b8f4ba8e0".equals(
                Sm3.hex(Sm3.digestUtf8("abc"))), "SM3_ABC");
        check("1ab21d8355cfa17f8e61194831e81a8f22bec8c728fefb747ed035eb5082aa2b".equals(
                Sm3.hex(Sm3.digest(new byte[0]))), "SM3_EMPTY");
        check("!*'()~".length() == 6, "ENCODING_FIXTURE");
        check("%21*%27%28%29~".equals(PortableV5Signer.encodeQueryComponent("!*'()~")),
                "QUERY_ENCODING");
        check("%E4%B8%AD%E6%96%87".equals(PortableV5Signer.encodeQueryComponent("中文")),
                "UTF8_ENCODING");
    }

    private static LinkedHashMap<String, String> queryFromUrl(String url) throws Exception {
        String raw = url.substring(url.indexOf('?') + 1);
        LinkedHashMap<String, String> query = new LinkedHashMap<String, String>();
        for (String component : raw.split("&", -1)) {
            int equals = component.indexOf('=');
            check(equals > 0, "QUERY_COMPONENT");
            String name = URLDecoder.decode(component.substring(0, equals), "UTF-8");
            if ("ts".equals(name) || "_rticket".equals(name)) continue;
            query.put(name, URLDecoder.decode(component.substring(equals + 1), "UTF-8"));
        }
        return query;
    }

    private static List<String> keyOrder(String json) {
        int marker = json.indexOf("\"keyOrder\"");
        int start = json.indexOf('[', marker);
        int end = json.indexOf(']', start);
        check(marker >= 0 && start > marker && end > start, "KEY_ORDER_FIXTURE");
        Matcher matcher = Pattern.compile("\"((?:\\\\.|[^\"\\\\])*)\"").matcher(
                json.substring(start + 1, end));
        List<String> keys = new ArrayList<String>();
        while (matcher.find()) keys.add(unescape(matcher.group(1)));
        return keys;
    }

    private static String number(String json, String key) {
        Matcher matcher = Pattern.compile("\"" + Pattern.quote(key) + "\"\\s*:\\s*([0-9]+)")
                .matcher(json);
        check(matcher.find(), "NUMBER_" + key);
        return matcher.group(1);
    }

    private static String string(String json, String key) {
        Matcher matcher = Pattern.compile("\"" + Pattern.quote(key)
                + "\"\\s*:\\s*\"((?:\\\\.|[^\"\\\\])*)\"").matcher(json);
        check(matcher.find(), "STRING_" + key);
        return unescape(matcher.group(1));
    }

    private static String unescape(String value) {
        StringBuilder output = new StringBuilder(value.length());
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character != '\\') {
                output.append(character);
                continue;
            }
            char escaped = value.charAt(++index);
            switch (escaped) {
                case '"': output.append('"'); break;
                case '\\': output.append('\\'); break;
                case '/': output.append('/'); break;
                case 'b': output.append('\b'); break;
                case 'f': output.append('\f'); break;
                case 'n': output.append('\n'); break;
                case 'r': output.append('\r'); break;
                case 't': output.append('\t'); break;
                case 'u':
                    output.append((char) Integer.parseInt(value.substring(index + 1, index + 5), 16));
                    index += 4;
                    break;
                default: throw new AssertionError("ESCAPE");
            }
        }
        return output.toString();
    }

    private static String md5Hex(byte[] bytes) {
        try {
            byte[] digest = MessageDigest.getInstance("MD5").digest(bytes);
            StringBuilder output = new StringBuilder();
            for (byte value : digest) output.append(String.format(Locale.ROOT, "%02X", value & 255));
            return output.toString();
        } catch (Exception error) {
            throw new AssertionError(error);
        }
    }
}

package com.hongguo.sign;

import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Offline tests for the modern real-device V5 signer and loopback
 * {@code /sign-v5-device} endpoint. No real identity, account or network is used.
 */
public final class DeviceV5SignerOfflineTest {
    private static final String TEST_TOKEN =
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    private static final String AUTH = "Bearer " + TEST_TOKEN;
    private static final String PATH = "/sign-v5-device";
    private static final String BASE_PATH = "/novel/player/video_model/v1/";
    private static final String BASE = "https://reading.snssdk.com" + BASE_PATH;
    // Current-app profile + committed identity (public protocol fields, no credentials).
    private static final String QUERY =
            "aid=8662&app_name=novelread&version_code=74732&version_name=7.4.7.32"
            + "&update_version_code=74732&manifest_version_code=74732&os=android&ssmix=a"
            + "&channel=update_64&device_platform=android&device_type=25053RT47C"
            + "&device_brand=Redmi&os_version=16&os_api=36&ac=wifi&language=zh"
            + "&host_abi=arm64-v8a&device_id=1234567890123456&iid=1234567890123457"
            + "&cdid=11111111-2222-4333-8444-555555555555";
    private static final String GOLDEN_URL = BASE + "?" + QUERY + "&_rticket=1798000000134";
    private static final long GOLDEN_NOW = 1798000000123L;
    private static final String GOLDEN_BODY_B64 =
            "H4sIAAAAAAAACk3OwQqDMBAE0H/Zcw5RY635mSWYTVlYk5BEQaT/XqhFeh0eM3PCzp4SsgcL02MenkbruTe6G/XQjxOoG2A7MoHVCjztvBAK7SRgjYJI5NGJ4GU9BY7cOEWwrWz0A2s26IRfEWxwUknBVglTxSzuoHKnV0kW10IqK9hO90ZBTVtZ6DsXSlrx7ze8P0157X3HAAAA";
    private static final byte[] SMALL_BODY = "{\"fixture\":true}".getBytes(StandardCharsets.UTF_8);
    private static final String TAB_QUERY =
            "aid=8662&app_name=novelread&version_code=74732&version_name=7.4.7.32"
            + "&update_version_code=74732&manifest_version_code=74732&os=android&ssmix=a"
            + "&channel=update_64&device_platform=android&device_type=25053RT47C"
            + "&device_brand=Redmi&os_version=16&os_api=36&ac=wifi&language=zh"
            + "&host_abi=arm64-v8a&device_id=1234567890123456&iid=1234567890123457"
            + "&cdid=11111111-2222-4333-8444-555555555555&video_id=7693840092401503257"
            + "&video_id_type=0&device_level=1&need_all_video_definition=1&need_mp4_align=0"
            + "&use_os_player=0&video_platform=1024&source=0&from_video_id=";
    private static final String TAB_URL = "https://api5-normal-sinfonlineb.fqnovel.com"
            + "/reading/bookapi/video_tab/multi_video_model/v1/?" + TAB_QUERY;

    private static int tests;

    private interface Body {
        void run() throws Exception;
    }

    private static void check(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
    }

    private static void test(String label, Body body) throws Exception {
        body.run();
        tests++;
        System.out.println("PASS " + label);
    }

    public static void main(String[] args) throws Exception {
        LoopbackHttpSupport.configureTimeouts();
        LoopbackHttpSupport.Guard guard = LoopbackHttpSupport.newGuard(
                TEST_TOKEN.getBytes(StandardCharsets.US_ASCII));
        V5DeviceSigningEndpoint.configure(guard);
        ExecutorService transport = LoopbackHttpSupport.newTransportExecutor();
        ExecutorService workers = LoopbackHttpSupport.newSigningExecutor("test-v5-device");
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext(PATH, LoopbackHttpSupport.isolate(V5DeviceSigningEndpoint::handle, workers));
        server.setExecutor(transport);
        server.start();
        int port = server.getAddress().getPort();
        try {
            test("golden_vector_matches_js_signer", () -> goldenVector());
            test("current_app_body_request", () -> currentAppRequest(port));
            test("video_tab_null_body_request", () -> videoTabRequest(port));
            test("request_validation", () -> requestValidation(port));
            test("invalid_signer_output_rejected", () -> invalidSignerOutput(port, guard));
            test("concurrent_requests", () -> concurrentRequests(port));
        } finally {
            server.stop(0);
            transport.shutdownNow();
            workers.shutdownNow();
        }
        System.out.println("{\"passed\":true,\"tests\":" + tests + "}");
    }

    // ----- direct signer -----

    private static void goldenVector() {
        byte[] body = Base64.getDecoder().decode(GOLDEN_BODY_B64);
        byte[] bodyMd5 = md5(body);
        LinkedHashMap<String, String> values = currentAppValues();
        String encoded = DeviceV5Signer.encode(values);
        check(encoded.equals(QUERY), "ENCODE_MATCHES_CANONICAL_QUERY");
        String withTicket = encoded + "&_rticket=1798000000134";
        check(DeviceV5Signer.branchClass(withTicket, body, GOLDEN_NOW / 1000) == 12,
                "DIGEST_CLASS_12");
        DeviceV5Signer.Request signed = DeviceV5Signer.signPlayback(
                BASE, values, body, GOLDEN_NOW, DeviceV5Signer.DEVICE_FIELD21, true,
                DeviceV5Signer.FLAGS_ZERO);
        check(GOLDEN_URL.equals(signed.url), "JAVA_URL_MATCHES_JS_GOLDEN_VECTOR");
        check(new ArrayList<String>(signed.headers.keySet()).equals(Arrays.asList(
                "x-khronos", "x-helios", "x-medusa", "Content-Type", "x-ss-stub")),
                "SIGNER_HEADER_ORDER");
        check("1798000000".equals(signed.headers.get("x-khronos")), "SIGNER_KHRONOS");
        check("application/json; charset=utf-8".equals(signed.headers.get("Content-Type")),
                "SIGNER_CONTENT_TYPE");
        check(hexUpper(bodyMd5).equals(signed.headers.get("x-ss-stub")), "SIGNER_STUB");
        check(Base64.getDecoder().decode(signed.headers.get("x-helios")).length == 36,
                "SIGNER_HELIOS_LENGTH");
        check(Base64.getDecoder().decode(signed.headers.get("x-medusa")).length >= 100,
                "SIGNER_MEDUSA_LENGTH");
        // A null body must not emit x-ss-stub/Content-Type.
        DeviceV5Signer.Request get = DeviceV5Signer.signPlayback(
                "https://api5-normal-sinfonlineb.fqnovel.com/reading/bookapi/video_tab/multi_video_model/v1/",
                parseQuery(TAB_QUERY), null, GOLDEN_NOW, DeviceV5Signer.DEVICE_FIELD21, true,
                DeviceV5Signer.FLAGS_ZERO);
        check(get.url.startsWith("https://api5-normal-sinfonlineb.fqnovel.com/reading/bookapi/video_tab/multi_video_model/v1/?" + TAB_QUERY + "&_rticket="),
                "GET_URL_SUFFIX");
        check(Arrays.asList("x-khronos", "x-helios", "x-medusa").equals(
                new ArrayList<String>(get.headers.keySet())), "GET_HAS_NO_STUB");
    }

    // ----- endpoint happy paths -----

    private static void currentAppRequest(int port) throws Exception {
        byte[] body = SMALL_BODY;
        String stub = hexUpper(md5(body));
        String rawUrl = BASE + "?" + QUERY;
        Reply reply = send(port, "POST", PATH, AUTH, "application/json; charset=utf-8",
                payload(rawUrl, stub, body), null);
        check(reply.status == 200, "CURRENT_APP_200 actual=" + reply.status + " body=" + reply.text());
        check("application/json".equals(reply.contentType), "RESPONSE_JSON_CONTENT_TYPE");
        check("no-store".equals(reply.cacheControl), "RESPONSE_NO_STORE");
        Map<String, String> parsed = parseSignedResponse(reply.text());
        String finalUrl = parsed.get("url");
        check(finalUrl.startsWith(rawUrl + "&_rticket="), "URL_PREFIX_FIXED_QUERY");
        String ticket = finalUrl.substring(rawUrl.length() + "&_rticket=".length());
        check(ticket.matches("[0-9]{1,16}"), "TICKET_DIGITS");
        check(parsed.get("x-khronos").matches("[0-9]{1,12}"), "KHRONOS_DIGITS");
        check(Base64.getDecoder().decode(parsed.get("x-helios")).length >= 36, "HELIOS_BYTES");
        check(Base64.getDecoder().decode(parsed.get("x-medusa")).length >= 100, "MEDUSA_BYTES");
        check(stub.equals(parsed.get("x-ss-stub")), "STUB_EQUALS_MD5_BODY");
        check(parsed.size() == 5, "ONLY_URL_AND_FOUR_HEADERS");
        String text = reply.text();
        check(text.startsWith("{\"url\":\""), "JSON_SHAPE");
        check(text.indexOf("\"x-khronos\"") < text.indexOf("\"x-helios\"")
                && text.indexOf("\"x-helios\"") < text.indexOf("\"x-medusa\"")
                && text.indexOf("\"x-medusa\"") < text.indexOf("\"x-ss-stub\""), "HEADER_ORDER");
        check(!text.contains("Content-Type") && !text.contains("content-type"),
                "SIGNER_CONTENT_TYPE_DROPPED");
        check(!text.contains("cookie") && !text.contains("Cookie"), "NO_ECHO");
    }

    private static void videoTabRequest(int port) throws Exception {
        Reply reply = send(port, "POST", PATH, AUTH, "application/json",
                payload(TAB_URL, null, null), null);
        check(reply.status == 200, "VIDEO_TAB_200 actual=" + reply.status + " body=" + reply.text());
        Map<String, String> parsed = parseSignedResponse(reply.text());
        String finalUrl = parsed.get("url");
        check(finalUrl.startsWith(TAB_URL + "&_rticket="), "TAB_URL_PREFIX");
        check(finalUrl.substring(TAB_URL.length() + "&_rticket=".length()).matches("[0-9]{1,16}"),
                "TAB_TICKET_DIGITS");
        check(!parsed.containsKey("x-ss-stub"), "TAB_NO_STUB");
        check(parsed.size() == 4, "TAB_ONLY_URL_AND_THREE_HEADERS");
        check(parsed.get("x-khronos").matches("[0-9]{1,12}"), "TAB_KHRONOS");
        check(Base64.getDecoder().decode(parsed.get("x-helios")).length >= 36, "TAB_HELIOS");
        check(Base64.getDecoder().decode(parsed.get("x-medusa")).length >= 100, "TAB_MEDUSA");
    }

    // ----- request validation -----

    private static void requestValidation(int port) throws Exception {
        String rawUrl = BASE + "?" + QUERY;
        String stub = hexUpper(md5(SMALL_BODY));
        byte[] valid = payload(rawUrl, stub, SMALL_BODY);
        String invalidRequest = "{\"error\":\"Invalid signing request\"}";

        Reply missingAuth = send(port, "POST", PATH, null, "application/json", valid, null);
        check(missingAuth.status == 401 && missingAuth.text().equals("{\"error\":\"Unauthorized\"}"),
                "MISSING_AUTH_401");
        Reply wrongAuth = send(port, "POST", PATH, "Bearer ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
                "application/json", valid, null);
        check(wrongAuth.status == 401, "WRONG_AUTH_401");
        Reply get = send(port, "GET", PATH, AUTH, null, null, null);
        check(get.status == 405 && get.text().equals("{\"error\":\"Method not allowed\"}"),
                "GET_405");
        Reply query = send(port, "POST", PATH + "?x=1", AUTH, "application/json", valid, null);
        check(query.status == 404, "PATH_QUERY_404");
        Reply trailing = send(port, "POST", PATH + "/", AUTH, "application/json", valid, null);
        check(trailing.status == 404, "TRAILING_SLASH_404");
        Reply plain = send(port, "POST", PATH, AUTH, "text/plain", valid, null);
        check(plain.status == 400, "TRANSPORT_CONTENT_TYPE_400");
        Reply origin = send(port, "POST", PATH, AUTH, "application/json", valid,
                "Origin: http://127.0.0.1\r\n");
        check(origin.status == 403, "ORIGIN_403");
        Reply badHost = send(port, "POST", PATH, AUTH, "application/json", valid,
                "Host: localhost\r\n");
        check(badHost.status == 403, "BAD_HOST_403");

        // Request JSON header allow-list: only x-ss-stub for bodies.
        String[][] headerCases = {
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub + "\",\"Content-Type\":\"application/json\"},\"body_base64\":\"" + b64(SMALL_BODY) + "\"}", "REJECT_CONTENT_TYPE_HEADER"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub + "\",\"cookie\":\"x\"},\"body_base64\":\"" + b64(SMALL_BODY) + "\"}", "REJECT_COOKIE_HEADER"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{},\"body_base64\":\"" + b64(SMALL_BODY) + "\"}", "REJECT_BODY_WITHOUT_STUB"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"00000000000000000000000000000000\"},\"body_base64\":\"" + b64(SMALL_BODY) + "\"}", "REJECT_WRONG_STUB"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub + "\"}}", "REJECT_STUB_WITHOUT_BODY"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub + "\",\"cookie\":\"x\"},\"body_base64\":\"not-base64!\"}", "REJECT_BAD_BODY_BASE64"},
                {"{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub + "\",\"x-extra\":\"1\"},\"body_base64\":\"" + b64(SMALL_BODY) + "\"}", "REJECT_UNEXPECTED_HEADER"},
        };
        for (String[] item : headerCases) {
            Reply reply = send(port, "POST", PATH, AUTH, "application/json",
                    item[0].getBytes(StandardCharsets.UTF_8), null);
            check(reply.status == 400 && reply.text().equals(invalidRequest),
                    item[1] + " actual=" + reply.status + " body=" + reply.text());
        }

        // URL / query validation shared with /sign-v5.
        String[] expectedName = {"ts", "_rticket", "device_id", "host", "path", "encoding", "missingQuery", "duplicateDeviceId"};
        String[] badUrls = {
                BASE + "?" + QUERY + "&ts=123",
                BASE + "?" + QUERY + "&_rticket=123",
                BASE + "?" + "aid=8662",
                "https://evil.example.com" + BASE_PATH + "?" + QUERY,
                BASE.replace("/novel/player/video_model/v1/", "/novel/player/unknown/v1/") + "?" + QUERY,
                BASE + "?" + QUERY.replace("version_name=7.4.7.32", "version_name=7%2E4%2E7%2E32"),
                BASE,
                BASE + "?" + QUERY + "&device_id=1234567890123456",
        };
        for (int index = 0; index < badUrls.length; index++) {
            try {
                Reply reply = send(port, "POST", PATH, AUTH, "application/json",
                        payload(badUrls[index], null, null), null);
                check(reply.status == 400 && reply.text().equals(invalidRequest),
                        "BAD_URL_" + expectedName[index] + " actual=" + reply.status + " body=" + reply.text());
            } catch (AssertionError | IOException error) {
                throw new AssertionError("BAD_URL_" + expectedName[index] + " [" + badUrls[index] + "] " + error, error);
            }
        }
        String rawJsonTooBig = "{\"url\":\"" + rawUrl + "\",\"headers\":{\"x-ss-stub\":\"" + stub
                + "\"},\"body_base64\":\"" + b64(SMALL_BODY) + "\"";
        Reply malformed = send(port, "POST", PATH, AUTH, "application/json",
                rawJsonTooBig.getBytes(StandardCharsets.UTF_8), null);
        check(malformed.status == 400 && malformed.text().equals(invalidRequest), "MALFORMED_JSON_400");
        Reply validAgain = send(port, "POST", PATH, AUTH, "application/json", valid, null);
        check(validAgain.status == 200, "VALID_AFTER_INVALID_200");
    }

    // ----- signer output validation -----

    private static void invalidSignerOutput(int port, LoopbackHttpSupport.Guard guard) throws Exception {
        String rawUrl = BASE + "?" + QUERY;
        String stub = hexUpper(md5(SMALL_BODY));
        byte[] body = payload(rawUrl, stub, SMALL_BODY);
        String failed = "{\"error\":\"Signing failed\"}";
        String[] modes = {"bad_url_suffix", "bad_ticket_digits", "ticket_too_long", "url_reordered",
                "missing_khronos", "bad_khronos", "short_helios", "short_medusa", "bad_stub",
                "extra_header", "bad_content_type", "missing_stub", "body_without_stub",
                "noncanonical_base64", "null_helios", "backend_throws"};
        for (String mode : modes) {
            V5DeviceSigningEndpoint.configure(new MutatingBackend(mode), guard);
            Reply reply = send(port, "POST", PATH, AUTH, "application/json", body, null);
            check(reply.status == 503 && reply.text().equals(failed),
                    "SIGNER_OUTPUT_" + mode + " actual=" + reply.status + " body=" + reply.text());
        }
        // Null body: a stub header or a stray header must be rejected too.
        byte[] nullBody = payload(TAB_URL, null, null);
        for (String mode : new String[] {"null_body_with_stub", "extra_header"}) {
            V5DeviceSigningEndpoint.configure(new MutatingBackend(mode), guard);
            Reply reply = send(port, "POST", PATH, AUTH, "application/json", nullBody, null);
            check(reply.status == 503 && reply.text().equals(failed),
                    "NULL_BODY_" + mode + " actual=" + reply.status + " body=" + reply.text());
        }
        V5DeviceSigningEndpoint.configure(guard);
        Reply restored = send(port, "POST", PATH, AUTH, "application/json", body, null);
        check(restored.status == 200, "DEFAULT_BACKEND_RESTORED_200");
    }

    private static final class MutatingBackend implements V5DeviceSigningEndpoint.Backend {
        private final String mode;

        MutatingBackend(String mode) { this.mode = mode; }

        @Override
        public DeviceV5Signer.Request sign(String baseUrl, LinkedHashMap<String, String> query,
                                           byte[] body, long nowMillis) {
            if ("backend_throws".equals(mode)) throw new IllegalStateException("fixture failure");
            DeviceV5Signer.Request valid = DeviceV5Signer.signPlayback(baseUrl, query, body, nowMillis,
                    DeviceV5Signer.DEVICE_FIELD21, true, DeviceV5Signer.FLAGS_ZERO);
            String url = valid.url;
            LinkedHashMap<String, String> headers = new LinkedHashMap<String, String>(valid.headers);
            String ticket = url.substring(url.lastIndexOf("&_rticket=") + "&_rticket=".length());
            switch (mode) {
                case "bad_url_suffix": url = url + "x"; break;
                case "bad_ticket_digits": url = url.substring(0, url.length() - ticket.length()) + "12a4"; break;
                case "ticket_too_long": url = url + "0000"; break;
                case "url_reordered":
                    url = baseUrl + "?_rticket=" + ticket + "&" + DeviceV5Signer.encode(query);
                    break;
                case "missing_khronos": headers.remove("x-khronos"); break;
                case "bad_khronos": headers.put("x-khronos", "17980000x0"); break;
                case "short_helios": headers.put("x-helios", Base64.getEncoder().encodeToString(new byte[35])); break;
                case "short_medusa": headers.put("x-medusa", Base64.getEncoder().encodeToString(new byte[99])); break;
                case "bad_stub": headers.put("x-ss-stub", "00000000000000000000000000000000"); break;
                case "extra_header": headers.put("x-extra", "1"); break;
                case "bad_content_type": headers.put("Content-Type", "text/plain"); break;
                case "missing_stub": headers.remove("x-ss-stub"); break;
                case "body_without_stub": headers.remove("x-ss-stub"); headers.remove("Content-Type"); break;
                case "null_body_with_stub": headers.put("x-ss-stub", hexUpper(md5(new byte[0]))); break;
                case "noncanonical_base64":
                    headers.put("x-helios", Base64.getEncoder().encodeToString(new byte[40]).replace("=", ""));
                    break;
                case "null_helios": headers.put("x-helios", null); break;
                default: break;
            }
            return new DeviceV5Signer.Request(url, headers, body);
        }
    }

    private static void concurrentRequests(int port) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(6);
        List<Future<Integer>> futures = new ArrayList<Future<Integer>>();
        for (int index = 0; index < 6; index++) {
            futures.add(pool.submit(new Callable<Integer>() {
                @Override
                public Integer call() throws Exception {
                    String rawUrl = BASE + "?" + QUERY;
                    Reply reply = send(port, "POST", PATH, AUTH, "application/json",
                            payload(rawUrl, hexUpper(md5(SMALL_BODY)), SMALL_BODY), null);
                    if (reply.status == 200) parseSignedResponse(reply.text());
                    return reply.status;
                }
            }));
        }
        try {
            for (Future<Integer> future : futures) check(future.get(30, TimeUnit.SECONDS) == 200, "CONCURRENT_200");
        } finally {
            pool.shutdownNow();
        }
    }

    // ----- helpers -----

    private static LinkedHashMap<String, String> currentAppValues() {
        LinkedHashMap<String, String> values = new LinkedHashMap<String, String>();
        values.put("aid", "8662");
        values.put("app_name", "novelread");
        values.put("version_code", "74732");
        values.put("version_name", "7.4.7.32");
        values.put("update_version_code", "74732");
        values.put("manifest_version_code", "74732");
        values.put("os", "android");
        values.put("ssmix", "a");
        values.put("channel", "update_64");
        values.put("device_platform", "android");
        values.put("device_type", "25053RT47C");
        values.put("device_brand", "Redmi");
        values.put("os_version", "16");
        values.put("os_api", "36");
        values.put("ac", "wifi");
        values.put("language", "zh");
        values.put("host_abi", "arm64-v8a");
        values.put("device_id", "1234567890123456");
        values.put("iid", "1234567890123457");
        values.put("cdid", "11111111-2222-4333-8444-555555555555");
        return values;
    }

    private static LinkedHashMap<String, String> parseQuery(String query) {
        LinkedHashMap<String, String> values = new LinkedHashMap<String, String>();
        for (String pair : query.split("&", -1)) {
            int equals = pair.indexOf('=');
            if (equals > 0) values.put(pair.substring(0, equals), pair.substring(equals + 1));
        }
        return values;
    }

    private static byte[] payload(String url, String stub, byte[] body) {
        String headers = stub == null ? "{}" : "{\"x-ss-stub\":\"" + stub + "\"}";
        String json = "{\"url\":\"" + url + "\",\"headers\":" + headers
                + (body == null ? "" : ",\"body_base64\":\"" + b64(body) + "\"") + "}";
        return json.getBytes(StandardCharsets.UTF_8);
    }

    private static Map<String, String> parseSignedResponse(String text) {
        check(text.startsWith("{\"url\":\"") && text.endsWith("\"}}"), "RESPONSE_ENVELOPE");
        Map<String, String> out = new LinkedHashMap<String, String>();
        Matcher matcher = Pattern.compile("\"([a-zA-Z0-9_-]+)\":\"([^\"]*)\"").matcher(text);
        while (matcher.find()) {
            String key = matcher.group(1);
            String value = matcher.group(2);
            check(out.put(key, value) == null, "DUPLICATE_JSON_FIELD " + key);
        }
        check(out.containsKey("url") && out.containsKey("x-khronos")
                && out.containsKey("x-helios") && out.containsKey("x-medusa"), "REQUIRED_JSON_FIELDS");
        return out;
    }

    private static final class Reply {
        final int status;
        final String contentType;
        final String cacheControl;
        final byte[] body;

        Reply(int status, String contentType, String cacheControl, byte[] body) {
            this.status = status;
            this.contentType = contentType;
            this.cacheControl = cacheControl;
            this.body = body;
        }

        String text() { return new String(body, StandardCharsets.UTF_8); }
    }

    private static Reply send(int port, String method, String path, String authorization,
                              String contentType, byte[] body, String extraHeaders) throws IOException {
        Socket socket = new Socket("127.0.0.1", port);
        socket.setSoTimeout(20000);
        try {
            StringBuilder head = new StringBuilder();
            head.append(method).append(' ').append(path).append(" HTTP/1.1\r\n");
            if (extraHeaders == null || !extraHeaders.startsWith("Host:")) {
                head.append("Host: 127.0.0.1:").append(port).append("\r\n");
            }
            head.append("Connection: close\r\n");
            if (authorization != null) head.append("Authorization: ").append(authorization).append("\r\n");
            if (contentType != null) head.append("Content-Type: ").append(contentType).append("\r\n");
            if (body != null) head.append("Content-Length: ").append(body.length).append("\r\n");
            if (extraHeaders != null) head.append(extraHeaders);
            head.append("\r\n");
            OutputStream output = socket.getOutputStream();
            output.write(head.toString().getBytes(StandardCharsets.ISO_8859_1));
            if (body != null) output.write(body);
            output.flush();
            ByteArrayOutputStream raw = new ByteArrayOutputStream();
            InputStream input = socket.getInputStream();
            byte[] block = new byte[4096];
            int count;
            while ((count = input.read(block)) > 0) raw.write(block, 0, count);
            byte[] all = raw.toByteArray();
            byte[] marker = "\r\n\r\n".getBytes(StandardCharsets.ISO_8859_1);
            int split = indexOf(all, marker);
            check(split > 0, "HTTP_RESPONSE_SPLIT " + new String(all, StandardCharsets.ISO_8859_1));
            String headerText = new String(all, 0, split, StandardCharsets.ISO_8859_1);
            String[] lines = headerText.split("\r\n");
            int status = Integer.parseInt(lines[0].split(" ")[1]);
            String contentTypeHeader = null, cacheControl = null;
            for (int index = 1; index < lines.length; index++) {
                int colon = lines[index].indexOf(':');
                if (colon < 0) continue;
                String name = lines[index].substring(0, colon).trim().toLowerCase(Locale.ROOT);
                String value = lines[index].substring(colon + 1).trim();
                if ("content-type".equals(name)) contentTypeHeader = value;
                if ("cache-control".equals(name)) cacheControl = value;
            }
            return new Reply(status, contentTypeHeader, cacheControl,
                    Arrays.copyOfRange(all, split + marker.length, all.length));
        } finally {
            socket.close();
        }
    }

    private static int indexOf(byte[] data, byte[] pattern) {
        outer:
        for (int i = 0; i + pattern.length <= data.length; i++) {
            for (int j = 0; j < pattern.length; j++) {
                if (data[i + j] != pattern[j]) continue outer;
            }
            return i;
        }
        return -1;
    }

    private static String b64(byte[] data) { return Base64.getEncoder().encodeToString(data); }

    private static byte[] md5(byte[] data) {
        try {
            return MessageDigest.getInstance("MD5").digest(data);
        } catch (Exception impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static String hexUpper(byte[] data) {
        char[] hex = "0123456789ABCDEF".toCharArray();
        char[] out = new char[data.length * 2];
        for (int i = 0; i < data.length; i++) {
            out[i * 2] = hex[(data[i] >>> 4) & 15];
            out[i * 2 + 1] = hex[data[i] & 15];
        }
        return new String(out);
    }
}


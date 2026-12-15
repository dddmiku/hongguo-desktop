package com.hongguo.sign;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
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
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Offline loopback-only HTTP contract tests; no real identity or network endpoint is used. */
public final class V5SigningEndpointOfflineTest {
    private static final String BASE_PATH = "/novel/player/multi_video_model/v1/";
    private static final String BASE_QUERY =
            "aid=8662&resolution=1280*2772&device_id=1234567890123456&note=%21*%27%28%29";
    private static final String HOST = "api5-normal-sinfonlineb.fqnovel.com";
    private static final String BASE_URL = "https://" + HOST + BASE_PATH + "?" + BASE_QUERY;
    private static final String BODY =
            "{\"biz_param\":{\"video_platform\":1024},\"mixed_video_id_map\":{\"1004\":[\"12345678\"]}}";
    private static final String TS = "1800000000";
    private static final String TICKET = "1800000000003";
    private static final String TEST_TOKEN =
            "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

    private static void check(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
    }

    private static final class FixtureBackend implements V5SigningEndpoint.Backend {
        int calls;
        String baseUrl;
        LinkedHashMap<String, String> query;
        byte[] body;
        long nowMillis;
        String deviceId;
        RuntimeException failure;
        boolean badTicket;
        boolean omitGorgon;
        boolean badStub;

        @Override
        public V5SigningEndpoint.SignedResult sign(String baseUrl,
                                                   LinkedHashMap<String, String> query,
                                                   byte[] body, long nowMillis, String deviceId) {
            calls++;
            this.baseUrl = baseUrl;
            this.query = new LinkedHashMap<String, String>(query);
            this.body = body == null ? null : body.clone();
            this.nowMillis = nowMillis;
            this.deviceId = deviceId;
            if (failure != null) throw failure;
            String rawQuery = encodeQuery(query);
            String url = baseUrl + "?" + rawQuery + "&ts=" + TS + "&_rticket=" + TICKET;
            Map<String, String> headers = new LinkedHashMap<String, String>();
            headers.put("x-khronos", TS);
            headers.put("x-gorgon", omitGorgon ? null : "0123456789abcdef0123456789abcdef0123456789abcdef0123");
            headers.put("x-argus", Base64.getEncoder().encodeToString(
                    ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt((int) Long.parseLong(TS)).array()));
            headers.put("x-ladon", Base64.getEncoder().encodeToString(
                    ByteBuffer.allocate(4).order(ByteOrder.BIG_ENDIAN).putInt((int) Long.parseLong(TS)).array()));
            headers.put("x-helios", Base64.getEncoder().encodeToString(new byte[36]));
            headers.put("x-medusa", Base64.getEncoder().encodeToString(new byte[100]));
            headers.put("x-ss-req-ticket", badTicket ? "1800000000004" : TICKET);
            if (body != null) {
                headers.put("x-ss-stub", badStub ? "00000000000000000000000000000000" : md5(body));
            } else if (badStub) {
                headers.put("x-ss-stub", md5(new byte[0]));
            }
            return new V5SigningEndpoint.SignedResult(url, headers);
        }
    }

    private static final class Reply {
        final int status;
        final byte[] body;
        final String cacheControl;

        Reply(int status, byte[] body, String cacheControl) {
            this.status = status;
            this.body = body;
            this.cacheControl = cacheControl;
        }

        String text() {
            return new String(body, StandardCharsets.UTF_8);
        }
    }

    public static void main(String[] args) throws Exception {
        timeoutConfiguration();
        FixtureBackend backend = new FixtureBackend();
        LoopbackHttpSupport.Guard guard = LoopbackHttpSupport.newGuard(
                TEST_TOKEN.getBytes(StandardCharsets.US_ASCII));
        V5SigningEndpoint.configure(backend, guard);
        ExecutorService transport = LoopbackHttpSupport.newTransportExecutor();
        ExecutorService v5Workers = LoopbackHttpSupport.newSigningExecutor("test-v5");
        ExecutorService legacyWorkers = LoopbackHttpSupport.newSigningExecutor("test-sign");
        final BlockingQueue<Object[]> legacyQueue = new ArrayBlockingQueue<Object[]>(8);
        Thread legacyConsumer = new Thread(new Runnable() {
            @Override
            public void run() {
                consumeLegacyQueue(legacyQueue);
            }
        }, "test-legacy-consumer");
        legacyConsumer.setDaemon(true);
        legacyConsumer.start();
        check(transport != v5Workers && v5Workers != legacyWorkers && transport != legacyWorkers,
                "EXECUTORS_ARE_DISTINCT");
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/sign-v5",
                LoopbackHttpSupport.isolate(V5SigningEndpoint::handle, v5Workers));
        server.createContext("/sign", LoopbackHttpSupport.isolate(
                exchange -> DomesticSigner.handleLegacySign(exchange, guard, legacyQueue),
                legacyWorkers));
        server.createContext("/legacy-test", LoopbackHttpSupport.isolate(
                new LegacySlowHandler(guard), legacyWorkers));
        server.setExecutor(transport);
        server.start();
        int port = server.getAddress().getPort();
        try {
            String endpoint = "http://127.0.0.1:" + port + "/sign-v5";
            validPostRequest(endpoint, backend);
            validGetRequest(endpoint, backend);
            securityChecks(port, endpoint, backend);
            legacySignChecks(port);
            invalidRequests(endpoint, backend);
            backendFailures(endpoint, backend);
            concurrentRequests(endpoint);
            readonlyOverflow();
            slowConnectionsDoNotBlockOtherEndpoint(port, endpoint);
        } finally {
            server.stop(0);
            legacyConsumer.interrupt();
            transport.shutdownNow();
            v5Workers.shutdownNow();
            legacyWorkers.shutdownNow();
        }
        System.out.println("{\"passed\":true,\"tests\":9}");
    }

    private static void timeoutConfiguration() {
        LoopbackHttpSupport.configureTimeouts();
        check("40".equals(System.getProperty("sun.net.httpserver.maxReqTime")),
                "MAX_REQ_TIME_CONFIGURED");
        check("40".equals(System.getProperty("sun.net.httpserver.maxRspTime")),
                "MAX_RSP_TIME_CONFIGURED");
    }

    private static final class LegacySlowHandler implements HttpHandler {
        private final LoopbackHttpSupport.Guard guard;

        LegacySlowHandler(LoopbackHttpSupport.Guard guard) {
            this.guard = guard;
        }

        @Override
        public void handle(HttpExchange exchange) throws IOException {
            try {
                int failure = LoopbackHttpSupport.validateHeaders(exchange, guard);
                if (failure != 0) {
                    LoopbackHttpSupport.writeResponse(exchange, failure,
                            LoopbackHttpSupport.fixedResponse(failure), false);
                    return;
                }
                byte[] body = LoopbackHttpSupport.readLimited(
                        exchange.getRequestBody(), HeaderContract.MAX_REQUEST_BYTES);
                Arrays.fill(body, (byte) 0);
                LoopbackHttpSupport.writeResponse(exchange, 200,
                        LoopbackHttpSupport.fixedResponse(200), false);
            } catch (IOException ignored) {
                // Slow fixture sockets are intentionally closed by the test.
            } finally {
                exchange.close();
            }
        }
    }

    private static void consumeLegacyQueue(BlockingQueue<Object[]> queue) {
        while (!Thread.currentThread().isInterrupted()) {
            Object[] task = null;
            try {
                task = queue.poll(50L, TimeUnit.MILLISECONDS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
            if (task == null) continue;
            HeaderContract.SigningRequest request = (HeaderContract.SigningRequest) task[0];
            @SuppressWarnings("unchecked")
            CompletableFuture<Map<String, String>> future =
                    (CompletableFuture<Map<String, String>>) task[1];
            try {
                LinkedHashMap<String, String> headers = new LinkedHashMap<String, String>();
                headers.put("x-argus", "fixture-argus");
                headers.put("x-gorgon", "fixture-gorgon");
                headers.put("x-khronos", "fixture-khronos");
                future.complete(headers);
            } finally {
                request.close();
                Arrays.fill(task, null);
            }
        }
    }

    private static void validPostRequest(String endpoint, FixtureBackend backend) throws Exception {
        backend.calls = 0;
        backend.badTicket = backend.omitGorgon = backend.badStub = false;
        Reply reply = request(endpoint, "POST", validPayload().getBytes(StandardCharsets.UTF_8));
        check(reply.status == 200, "VALID_POST_STATUS");
        String json = reply.text();
        check("no-store".equals(reply.cacheControl), "NO_STORE_RESPONSE");
        check((BASE_URL + "&ts=" + TS + "&_rticket=" + TICKET).equals(field(json, "url")), "TUNED_URL");
        check(TICKET.equals(header(json, "x-ss-req-ticket")), "TICKET_HEADER");
        check(TS.equals(header(json, "x-khronos")), "KHRONOS_HEADER");
        check(md5(BODY.getBytes(StandardCharsets.UTF_8)).equals(header(json, "x-ss-stub")), "STUB_HEADER");
        check(field(json, "x-gorgon").length() == 52, "GORGON_HEADER");
        check(field(json, "x-helios").length() > 0 && field(json, "x-medusa").length() > 0, "BINARY_HEADERS");
        check(backend.calls == 1, "BACKEND_CALLED");
        check(("https://" + HOST + BASE_PATH).equals(backend.baseUrl), "BASE_URL_WITHOUT_QUERY");
        check("1280*2772".equals(backend.query.get("resolution")), "LITERAL_STAR");
        check("!*'()".equals(backend.query.get("note")), "DECODED_QUERY_VALUE");
        check("1234567890123456".equals(backend.deviceId), "DEVICE_ID");
        check(Arrays.equals(BODY.getBytes(StandardCharsets.UTF_8), backend.body), "EXACT_BODY");
        check(backend.nowMillis > 0, "NOW_MILLIS");
    }

    private static void validGetRequest(String endpoint, FixtureBackend backend) throws Exception {
        backend.calls = 0;
        backend.badTicket = backend.omitGorgon = backend.badStub = false;
        String getUrl = "https://reading.snssdk.com/reading/bookapi/video_tab/video_model/v1/"
                + "?aid=8662&device_id=1234567890123456&video_id=12345678&from_video_id=";
        String payload = "{\"url\":" + quote(getUrl) + ",\"headers\":{}}";
        Reply reply = request(endpoint, "POST", payload.getBytes(StandardCharsets.UTF_8));
        check(reply.status == 200, "VALID_GET_STATUS");
        String json = reply.text();
        check((getUrl + "&ts=" + TS + "&_rticket=" + TICKET).equals(field(json, "url")), "GET_TUNED_URL");
        check(!json.contains("x-ss-stub"), "GET_HAS_NO_STUB");
        check(backend.body == null, "GET_BODY_NULL");
    }

    private static void securityChecks(int port, String endpoint, FixtureBackend backend) throws Exception {
        backend.calls = 0;
        byte[] payload = validPayload().getBytes(StandardCharsets.UTF_8);
        String host = "127.0.0.1:" + port;
        Reply missingToken = rawRequest(port, "POST", "/sign-v5", host, null, null,
                "application/json", payload);
        check(missingToken.status == 401 && missingToken.text().equals("{\"error\":\"Unauthorized\"}"),
                "MISSING_TOKEN");
        Reply wrongToken = rawRequest(port, "POST", "/sign-v5", host,
                "Bearer 1111111111111111111111111111111111111111111111111111111111111111",
                null, "application/json", payload);
        check(wrongToken.status == 401, "WRONG_TOKEN");
        Reply badHost = rawRequest(port, "POST", "/sign-v5", "evil.example:" + port,
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(badHost.status == 403, "BAD_HOST");
        Reply noPortHost = rawRequest(port, "POST", "/sign-v5", "127.0.0.1",
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(noPortHost.status == 403, "HOST_REQUIRES_CURRENT_PORT");
        Reply localhostHost = rawRequest(port, "POST", "/sign-v5", "localhost:" + port,
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(localhostHost.status == 403, "HOST_REQUIRES_LITERAL_LOOPBACK");
        Reply origin = rawRequest(port, "POST", "/sign-v5", host,
                "Bearer " + TEST_TOKEN, "https://evil.example", "application/json", payload);
        check(origin.status == 403, "ORIGIN_REJECTED");
        Reply plainType = rawRequest(port, "POST", "/sign-v5", host,
                "Bearer " + TEST_TOKEN, null, "text/plain", payload);
        check(plainType.status == 400, "CONTENT_TYPE_REQUIRED");
        Reply missingType = rawRequest(port, "POST", "/sign-v5", host,
                "Bearer " + TEST_TOKEN, null, null, payload);
        check(missingType.status == 400, "MISSING_CONTENT_TYPE");
        Reply jsonCharset = rawRequest(port, "POST", "/sign-v5", host,
                "Bearer " + TEST_TOKEN, null, "application/json; charset=UTF-8", payload);
        check(jsonCharset.status == 200, "JSON_CONTENT_TYPE_WITH_CHARSET");
        Reply query = rawRequest(port, "POST", "/sign-v5?debug=1", host,
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(query.status == 404, "QUERY_NOT_ALLOWED");
        Reply declaredTooLarge = rawDeclaredLength(port, host, HeaderContract.MAX_REQUEST_BYTES + 1);
        check(declaredTooLarge.status == 400, "DECLARED_LENGTH_REJECTED");
        check(backend.calls == 1, "ONLY_AUTHORIZED_REQUEST_SIGNS");
    }

    private static void legacySignChecks(int port) throws Exception {
        String host = "127.0.0.1:" + port;
        String url = "https://reading.snssdk.com/reading/bookapi/bookmall/tab/v"
                + "?device_id=1234567890123456";
        byte[] payload = ("{\"url\":" + quote(url) + ",\"headers\":{}}")
                .getBytes(StandardCharsets.UTF_8);
        Reply valid = rawRequest(port, "POST", "/sign", host,
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(valid.status == 200, "LEGACY_VALID_STATUS");
        check(valid.text().contains("\"x-argus\":\"fixture-argus\""), "LEGACY_VALID_BODY");
        check(valid.text().contains("\"x-gorgon\":\"fixture-gorgon\""), "LEGACY_VALID_BODY_2");
        Reply missingToken = rawRequest(port, "POST", "/sign", host, null, null,
                "application/json", payload);
        check(missingToken.status == 401, "LEGACY_MISSING_TOKEN");
        Reply badHost = rawRequest(port, "POST", "/sign", "evil.example:" + port,
                "Bearer " + TEST_TOKEN, null, "application/json", payload);
        check(badHost.status == 403, "LEGACY_BAD_HOST");
        Reply origin = rawRequest(port, "POST", "/sign", host,
                "Bearer " + TEST_TOKEN, "https://evil.example", "application/json", payload);
        check(origin.status == 403, "LEGACY_ORIGIN_REJECTED");
        Reply wrongType = rawRequest(port, "POST", "/sign", host,
                "Bearer " + TEST_TOKEN, null, "text/plain", payload);
        check(wrongType.status == 400, "LEGACY_CONTENT_TYPE");
        Reply badUrl = rawRequest(port, "POST", "/sign", host,
                "Bearer " + TEST_TOKEN, null, "application/json",
                ("{\"url\":" + quote("https://attacker.example/reading/bookapi/bookmall/tab/v")
                        + ",\"headers\":{}}").getBytes(StandardCharsets.UTF_8));
        check(badUrl.status == 400, "LEGACY_HOST_ALLOWLIST");
        Reply wrongMethod = rawRequest(port, "GET", "/sign", host,
                "Bearer " + TEST_TOKEN, null, null, null);
        check(wrongMethod.status == 405, "LEGACY_METHOD_NOT_ALLOWED");
    }

    private static void invalidRequests(String endpoint, FixtureBackend backend) throws Exception {
        backend.calls = 0;
        Reply reply = request(endpoint, "GET", null);
        check(reply.status == 405 && reply.text().equals("{\"error\":\"Method not allowed\"}"), "METHOD");
        Reply wrongPath = request(endpoint.replace("/sign-v5", "/sign-v5/other"), "POST", null);
        check(wrongPath.status == 404 && wrongPath.text().equals("{\"error\":\"Not found\"}"), "EXACT_PATH");
        String valid = validPayload();
        String[] badPayloads = {
            "",
            "{",
            "{\"url\":\"x\"}",
            "{\"url\":" + quote(BASE_URL) + ",\"url\":" + quote(BASE_URL)
                    + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL) + ",\"headers\":{},\"extra\":1}",
            "{\"url\":" + quote(BASE_URL + "&ts=1&_rticket=2") + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("1280*2772", "1280%2A2772")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("&device_id=1234567890123456", "")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("device_id=1234567890123456", "device_id=0"))
                    + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("device_id=1234567890123456", "device_id=123456789"))
                    + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("device_id=1234567890123456", "device_id=1234567890123456789012345"))
                    + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("device_id=1234567890123456", "device_id=0123456789012345"))
                    + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace("https://", "http://")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace(HOST, "fixture.invalid")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace(HOST, "evil.fqnovel.com.example")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace(HOST, "-.fqnovel.com")) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL.replace(HOST, "fqnovel.com@evil.example")) + ",\"headers\":{}}",
            "{\"url\":" + quote("https://" + HOST + "/reading/bookapi/search/tab/v?"
                    + BASE_QUERY) + ",\"headers\":{}}",
            "{\"url\":" + quote("https://" + HOST + "/novel/player/multi_video_model/../evil/?"
                    + BASE_QUERY) + ",\"headers\":{}}",
            "{\"url\":" + quote("https://" + HOST + "/novel/player/multi_video_model/%2e%2e/evil/?"
                    + BASE_QUERY) + ",\"headers\":{}}",
            "{\"url\":" + quote("https://" + HOST + "/novel/player/video_model/v1/?device_id=1234567890123456&x="
                    + repeat('a', 8200)) + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL + "#fragment") + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL + "&aid=8662") + ",\"headers\":{}}",
            "{\"url\":" + quote(BASE_URL) + ",\"headers\":{\"x-ss-stub\":"
                    + quote(md5(BODY.getBytes(StandardCharsets.UTF_8)))
                    + "},\"body_base64\":\"\"}",
            "{\"url\":" + quote(BASE_URL) + ",\"headers\":{},\"body_base64\":"
                    + quote(Base64.getEncoder().encodeToString(BODY.getBytes(StandardCharsets.UTF_8))) + "}",
            "{\"url\":" + quote(BASE_URL) + ",\"headers\":{\"x-ss-stub\":\"00000000000000000000000000000000\"},\"body_base64\":"
                    + quote(Base64.getEncoder().encodeToString(BODY.getBytes(StandardCharsets.UTF_8))) + "}",
            "{\"url\":" + quote(BASE_URL) + ",\"headers\":{\"cookie\":\"fixture-cookie\"}}",
        };
        for (int index = 0; index < badPayloads.length; index++) {
            Reply bad = request(endpoint, "POST", badPayloads[index].getBytes(StandardCharsets.UTF_8));
            check(bad.status == 400, "BAD_REQUEST_" + index);
            check(bad.text().equals("{\"error\":\"Invalid signing request\"}"), "FIXED_BAD_REQUEST_" + index);
            check(!bad.text().contains("1234567890123456"), "NO_IDENTITY_ECHO_" + index);
        }
        check(backend.calls == 0, "INVALID_NEVER_SIGNS");
        byte[] oversized = new byte[HeaderContract.MAX_REQUEST_BYTES + 1];
        Arrays.fill(oversized, (byte) ' ');
        boolean rejected = false;
        try {
            V5SigningEndpoint.signRaw(oversized);
        } catch (RuntimeException expected) {
            rejected = true;
        }
        check(rejected, "TOO_LARGE");
        check(valid.length() > 0, "VALID_PAYLOAD_USED");
    }

    private static void backendFailures(String endpoint, FixtureBackend backend) throws Exception {
        String valid = validPayload();
        backend.failure = new IllegalStateException("fixture-backend-detail");
        Reply failed = request(endpoint, "POST", valid.getBytes(StandardCharsets.UTF_8));
        check(failed.status == 503 && failed.text().equals("{\"error\":\"Signing failed\"}"), "BACKEND_FAIL");
        check(!failed.text().contains("fixture-backend-detail"), "NO_BACKEND_ECHO");
        backend.failure = null;
        for (String mode : new String[] {"ticket", "gorgon", "stub"}) {
            backend.badTicket = "ticket".equals(mode);
            backend.omitGorgon = "gorgon".equals(mode);
            backend.badStub = "stub".equals(mode);
            Reply invalid = request(endpoint, "POST", valid.getBytes(StandardCharsets.UTF_8));
            check(invalid.status == 503 && invalid.text().equals("{\"error\":\"Signing failed\"}"),
                    "INVALID_SIGNATURE_" + mode);
        }
        backend.badTicket = backend.omitGorgon = backend.badStub = false;
    }

    private static void concurrentRequests(String endpoint) throws Exception {
        ExecutorService callers = Executors.newFixedThreadPool(4);
        try {
            List<Future<String>> results = new ArrayList<Future<String>>();
            for (int index = 0; index < 4; index++) {
                final String body = "{\"fixture\":" + index + "}";
                results.add(callers.submit(new Callable<String>() {
                    @Override
                    public String call() throws Exception {
                        String payload = "{\"url\":" + quote(BASE_URL) + ",\"headers\":{\"x-ss-stub\":"
                                + quote(md5(body.getBytes(StandardCharsets.UTF_8)))
                                + "},\"body_base64\":" + quote(Base64.getEncoder().encodeToString(
                                        body.getBytes(StandardCharsets.UTF_8))) + "}";
                        Reply reply = request(endpoint, "POST", payload.getBytes(StandardCharsets.UTF_8));
                        check(reply.status == 200, "CONCURRENT_STATUS");
                        return header(reply.text(), "x-ss-stub");
                    }
                }));
            }
            for (int index = 0; index < results.size(); index++) {
                String body = "{\"fixture\":" + index + "}";
                check(md5(body.getBytes(StandardCharsets.UTF_8)).equals(results.get(index).get()),
                        "CONCURRENT_STUB");
            }
        } finally {
            callers.shutdownNow();
        }
    }

    private static void readonlyOverflow() throws Exception {
        byte[] oversized = new byte[HeaderContract.MAX_REQUEST_BYTES + 1];
        Arrays.fill(oversized, (byte) ' ');
        boolean rejected = false;
        try (InputStream input = new java.io.ByteArrayInputStream(oversized)) {
            LoopbackHttpSupport.readLimited(input, HeaderContract.MAX_REQUEST_BYTES);
        } catch (IOException expected) {
            rejected = true;
        }
        check(rejected, "READ_LIMIT_REJECTED");
    }

    private static void slowConnectionsDoNotBlockOtherEndpoint(int port, String endpoint)
            throws Exception {
        List<Socket> slow = new ArrayList<Socket>();
        try {
            String host = "127.0.0.1:" + port;
            String headers = "POST /legacy-test HTTP/1.1\r\nHost: " + host
                    + "\r\nAuthorization: Bearer " + TEST_TOKEN
                    + "\r\nContent-Type: application/json\r\nContent-Length: 64"
                    + "\r\nConnection: close\r\n\r\n{";
            for (int index = 0; index < LoopbackHttpSupport.ENDPOINT_WORKERS * 2; index++) {
                Socket socket = new Socket();
                socket.connect(new InetSocketAddress("127.0.0.1", port), 3000);
                socket.setSoTimeout(5000);
                OutputStream output = socket.getOutputStream();
                output.write(headers.getBytes(StandardCharsets.US_ASCII));
                output.flush();
                slow.add(socket);
            }
            Socket halfOpen = new Socket();
            halfOpen.connect(new InetSocketAddress("127.0.0.1", port), 3000);
            halfOpen.setSoTimeout(5000);
            OutputStream halfOutput = halfOpen.getOutputStream();
            halfOutput.write(("POST /sign-v5 HTTP/1.1\r\nHost: " + host + "\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            halfOutput.flush();
            slow.add(halfOpen);
            Thread.sleep(300L);

            long started = System.nanoTime();
            Reply reply = request(endpoint, "POST",
                    validPayload().getBytes(StandardCharsets.UTF_8));
            long elapsedMillis = (System.nanoTime() - started) / 1000000L;
            check(reply.status == 200, "FAST_REQUEST_DURING_SLOW_CONNECTIONS");
            check(elapsedMillis < 3000L, "SLOW_CONNECTIONS_DO_NOT_BLOCK_V5");
        } finally {
            for (Socket socket : slow) {
                try {
                    socket.close();
                } catch (IOException ignored) {
                    // Cleanup only.
                }
            }
        }
    }

    private static String validPayload() {
        return "{\"url\":" + quote(BASE_URL) + ",\"headers\":{\"x-ss-stub\":"
                + quote(md5(BODY.getBytes(StandardCharsets.UTF_8)))
                + "},\"body_base64\":" + quote(Base64.getEncoder().encodeToString(
                        BODY.getBytes(StandardCharsets.UTF_8))) + "}";
    }

    private static Reply request(String endpoint, String method, byte[] body) throws Exception {
        java.net.URI uri = new java.net.URI(endpoint);
        return rawRequest(uri.getPort(), method, uri.getPath(),
                "127.0.0.1:" + uri.getPort(), "Bearer " + TEST_TOKEN,
                null, "application/json", body);
    }

    private static Reply rawRequest(int port, String method, String path, String host,
                                    String authorization, String origin, String contentType,
                                    byte[] body) throws Exception {
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 3000);
            socket.setSoTimeout(5000);
            StringBuilder request = new StringBuilder();
            request.append(method).append(' ').append(path).append(" HTTP/1.1\r\n");
            if (host != null) request.append("Host: ").append(host).append("\r\n");
            if (authorization != null) {
                request.append("Authorization: ").append(authorization).append("\r\n");
            }
            if (origin != null) request.append("Origin: ").append(origin).append("\r\n");
            if (contentType != null) {
                request.append("Content-Type: ").append(contentType).append("\r\n");
            }
            if (body != null) {
                request.append("Content-Length: ").append(body.length).append("\r\n");
            }
            request.append("Connection: close\r\n\r\n");
            OutputStream output = socket.getOutputStream();
            output.write(request.toString().getBytes(StandardCharsets.US_ASCII));
            if (body != null) output.write(body);
            output.flush();
            return readReply(socket.getInputStream());
        } finally {
            socket.close();
        }
    }

    private static Reply rawDeclaredLength(int port, String host, int declaredLength)
            throws Exception {
        Socket socket = new Socket();
        try {
            socket.connect(new InetSocketAddress("127.0.0.1", port), 3000);
            socket.setSoTimeout(5000);
            String request = "POST /sign-v5 HTTP/1.1\r\nHost: " + host
                    + "\r\nAuthorization: Bearer " + TEST_TOKEN
                    + "\r\nContent-Type: application/json\r\nContent-Length: " + declaredLength
                    + "\r\nConnection: close\r\n\r\n";
            OutputStream output = socket.getOutputStream();
            output.write(request.getBytes(StandardCharsets.US_ASCII));
            output.flush();
            return readReply(socket.getInputStream());
        } finally {
            socket.close();
        }
    }

    private static Reply readReply(InputStream input) throws IOException {
        String statusLine = readLine(input);
        check(statusLine != null && statusLine.startsWith("HTTP/"), "HTTP_STATUS_LINE");
        String[] statusParts = statusLine.split(" ", 3);
        check(statusParts.length >= 2, "HTTP_STATUS_PARSE");
        int status = Integer.parseInt(statusParts[1]);
        int contentLength = -1;
        String cacheControl = null;
        while (true) {
            String line = readLine(input);
            if (line == null || line.length() == 0) break;
            int colon = line.indexOf(':');
            if (colon > 0) {
                String name = line.substring(0, colon).trim().toLowerCase(Locale.ROOT);
                String value = line.substring(colon + 1).trim();
                if ("content-length".equals(name)) contentLength = Integer.parseInt(value);
                if ("cache-control".equals(name)) cacheControl = value;
            }
        }
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        if (contentLength >= 0) {
            byte[] buffer = new byte[Math.min(Math.max(contentLength, 1), 4096)];
            int remaining = contentLength;
            while (remaining > 0) {
                int count = input.read(buffer, 0, Math.min(buffer.length, remaining));
                if (count < 0) break;
                body.write(buffer, 0, count);
                remaining -= count;
            }
            Arrays.fill(buffer, (byte) 0);
        } else {
            byte[] buffer = new byte[2048];
            int count;
            while ((count = input.read(buffer)) > 0) body.write(buffer, 0, count);
            Arrays.fill(buffer, (byte) 0);
        }
        return new Reply(status, body.toByteArray(), cacheControl);
    }

    private static String readLine(InputStream input) throws IOException {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        while (true) {
            int value = input.read();
            if (value < 0) return output.size() == 0 ? null : output.toString("US-ASCII");
            if (value == '\n') {
                byte[] raw = output.toByteArray();
                int length = raw.length;
                if (length > 0 && raw[length - 1] == '\r') length--;
                return new String(raw, 0, length, StandardCharsets.US_ASCII);
            }
            output.write(value);
        }
    }

    private static String encodeQuery(LinkedHashMap<String, String> query) {
        StringBuilder output = new StringBuilder();
        for (Map.Entry<String, String> entry : query.entrySet()) {
            if (output.length() > 0) output.append('&');
            output.append(encode(entry.getKey())).append('=').append(encode(entry.getValue()));
        }
        return output.toString();
    }

    private static String encode(String value) {
        byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
        StringBuilder output = new StringBuilder();
        char[] hex = "0123456789ABCDEF".toCharArray();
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

    private static String repeat(char value, int count) {
        char[] chars = new char[count];
        Arrays.fill(chars, value);
        return new String(chars);
    }

    private static String md5(byte[] bytes) {
        try {
            byte[] digest = MessageDigest.getInstance("MD5").digest(bytes);
            char[] output = new char[digest.length * 2];
            char[] hex = "0123456789ABCDEF".toCharArray();
            for (int index = 0; index < digest.length; index++) {
                output[index * 2] = hex[(digest[index] >>> 4) & 15];
                output[index * 2 + 1] = hex[digest[index] & 15];
            }
            return new String(output);
        } catch (Exception error) {
            throw new AssertionError(error);
        }
    }

    private static String quote(String value) {
        StringBuilder output = new StringBuilder(value.length() + 8);
        output.append('"');
        for (int index = 0; index < value.length(); index++) {
            char character = value.charAt(index);
            if (character == '"' || character == '\\') output.append('\\').append(character);
            else if (character == '\n') output.append("\\n");
            else if (character == '\r') output.append("\\r");
            else if (character == '\t') output.append("\\t");
            else output.append(character);
        }
        return output.append('"').toString();
    }

    private static String field(String json, String key) {
        Matcher matcher = Pattern.compile("\"" + Pattern.quote(key) + "\":\"([^\"]*)\"").matcher(json);
        return matcher.find() ? matcher.group(1) : null;
    }

    private static String header(String json, String key) {
        return field(json, key);
    }
}

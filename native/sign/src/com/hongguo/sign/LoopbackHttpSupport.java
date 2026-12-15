/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component derived from the THL portable
 * reference implementation; modified for this project on 2026-12-15.
 * See THIRD_PARTY_NOTICES.md for upstream attribution, corresponding source
 * and build information.
 */
package com.hongguo.sign;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Shared transport policy for the loopback signing endpoints.
 *
 * The bearer token is read from stdin at startup and is never placed in the
 * command line, environment, logs, or error responses. Header-only slow
 * connections are bounded by sun.net.httpserver.maxReqTime; request bodies and
 * signing run on separate bounded per-endpoint pools so one endpoint cannot
 * starve the other.
 */
final class LoopbackHttpSupport {
    // Keep the JDK deadline above the legacy handler's 35-second future wait
    // so a valid slow legacy signature is not cut off before it can respond.
    static final long REQUEST_TIMEOUT_SECONDS = 40L;
    static final long RESPONSE_TIMEOUT_SECONDS = 40L;
    static final int ENDPOINT_WORKERS = 4;
    private static final int MIN_TOKEN_BYTES = 32;
    private static final int MAX_TOKEN_BYTES = 128;
    private static final byte[] BEARER_PREFIX =
            "Bearer ".getBytes(StandardCharsets.US_ASCII);
    private static final byte[] BAD_REQUEST = bytes(
            "{\"error\":\"Invalid signing request\"}");
    private static final byte[] UNAUTHORIZED = bytes(
            "{\"error\":\"Unauthorized\"}");
    private static final byte[] FORBIDDEN = bytes(
            "{\"error\":\"Forbidden\"}");
    private static final byte[] NOT_FOUND = bytes(
            "{\"error\":\"Not found\"}");
    private static final byte[] METHOD_NOT_ALLOWED = bytes(
            "{\"error\":\"Method not allowed\"}");
    private static final byte[] SIGNING_FAILED = bytes(
            "{\"error\":\"Signing failed\"}");

    private LoopbackHttpSupport() { }

    /** Immutable expected Authorization value; never exposes a String token. */
    static final class Guard {
        private final byte[] expectedAuthorization;

        Guard(byte[] token) {
            if (token == null || token.length < MIN_TOKEN_BYTES
                    || token.length > MAX_TOKEN_BYTES) {
                throw new IllegalArgumentException("Invalid authorization token");
            }
            for (byte value : token) {
                if (value < 0x21 || value > 0x7e) {
                    throw new IllegalArgumentException("Invalid authorization token");
                }
            }
            expectedAuthorization = new byte[BEARER_PREFIX.length + token.length];
            System.arraycopy(BEARER_PREFIX, 0, expectedAuthorization, 0, BEARER_PREFIX.length);
            System.arraycopy(token, 0, expectedAuthorization, BEARER_PREFIX.length, token.length);
        }

        boolean authorized(HttpExchange exchange) {
            List<String> values = exchange.getRequestHeaders().get("Authorization");
            if (values == null || values.size() != 1 || values.get(0) == null) return false;
            byte[] supplied = values.get(0).getBytes(StandardCharsets.UTF_8);
            try {
                return MessageDigest.isEqual(expectedAuthorization, supplied);
            } finally {
                Arrays.fill(supplied, (byte) 0);
            }
        }
    }

    /** Read one startup token line without echoing its contents. */
    static byte[] readStartupToken(InputStream input) throws IOException {
        if (input == null) throw new IOException("Authorization token input unavailable");
        byte[] work = new byte[MAX_TOKEN_BYTES + 1];
        int length = 0;
        try {
            while (true) {
                int value = input.read();
                if (value == -1 || value == '\n' || value == '\r') break;
                if (value < 0x21 || value > 0x7e || length >= MAX_TOKEN_BYTES) {
                    throw new IOException("Invalid authorization token");
                }
                work[length++] = (byte) value;
            }
            if (length < MIN_TOKEN_BYTES) throw new IOException("Invalid authorization token");
            return Arrays.copyOf(work, length);
        } finally {
            Arrays.fill(work, (byte) 0);
        }
    }

    static Guard newGuard(byte[] token) {
        try {
            return new Guard(token);
        } finally {
            if (token != null) Arrays.fill(token, (byte) 0);
        }
    }

    /** Returns 0 on success, otherwise the fixed error status to send. */
    static int validateHeaders(HttpExchange exchange, Guard guard) {
        if (guard == null) return 503;
        if (!hasExactLoopbackHost(exchange)) return 403;
        if (hasOrigin(exchange)) return 403;
        if (!guard.authorized(exchange)) return 401;
        if (!hasJsonContentType(exchange)) return 400;
        return 0;
    }

    private static boolean hasExactLoopbackHost(HttpExchange exchange) {
        List<String> values = exchange.getRequestHeaders().get("Host");
        if (values == null || values.size() != 1 || values.get(0) == null) return false;
        if (!exchange.getLocalAddress().getAddress().isLoopbackAddress()) return false;
        int port = exchange.getLocalAddress().getPort();
        if (port < 1 || port > 65535) return false;
        return ("127.0.0.1:" + port).equals(values.get(0));
    }

    private static boolean hasOrigin(HttpExchange exchange) {
        List<String> values = exchange.getRequestHeaders().get("Origin");
        return values != null && !values.isEmpty();
    }

    private static boolean hasJsonContentType(HttpExchange exchange) {
        List<String> values = exchange.getRequestHeaders().get("Content-Type");
        if (values == null || values.size() != 1 || values.get(0) == null) return false;
        String raw = values.get(0);
        for (int index = 0; index < raw.length(); index++) {
            char character = raw.charAt(index);
            if (character < 0x20 || character > 0x7e) return false;
        }
        int separator = raw.indexOf(';');
        String mediaType = (separator < 0 ? raw : raw.substring(0, separator)).trim();
        return "application/json".equals(mediaType.toLowerCase(Locale.ROOT));
    }

    /** Read at most {@code limit} bytes and wipe all working buffers. */
    static byte[] readLimited(InputStream input, int limit) throws IOException {
        if (limit < 0) throw new IllegalArgumentException("Invalid input limit");
        byte[] work = new byte[limit + 1];
        int length = 0;
        try {
            while (true) {
                int count = input.read(work, length, work.length - length);
                if (count < 0) return Arrays.copyOf(work, length);
                if (count == 0) continue;
                length += count;
                if (length > limit) throw new RequestTooLargeException();
            }
        } finally {
            Arrays.fill(work, (byte) 0);
        }
    }

    static void verifyDeclaredLength(HttpExchange exchange, int limit) throws IOException {
        List<String> values = exchange.getRequestHeaders().get("Content-Length");
        if (values == null || values.isEmpty()) return;
        if (values.size() != 1 || values.get(0) == null) throw new RequestTooLargeException();
        String raw = values.get(0).trim();
        if (raw.length() == 0 || raw.length() > 10) throw new RequestTooLargeException();
        long length = 0L;
        for (int index = 0; index < raw.length(); index++) {
            char character = raw.charAt(index);
            if (character < '0' || character > '9') throw new RequestTooLargeException();
            length = length * 10L + (character - '0');
            if (length > limit) throw new RequestTooLargeException();
        }
    }

    static byte[] fixedResponse(int status) {
        switch (status) {
            case 200: return new byte[0];
            case 400: return BAD_REQUEST;
            case 401: return UNAUTHORIZED;
            case 403: return FORBIDDEN;
            case 404: return NOT_FOUND;
            case 405: return METHOD_NOT_ALLOWED;
            case 503: return SIGNING_FAILED;
            default: throw new IllegalArgumentException("Unsupported status");
        }
    }

    static void writeResponse(HttpExchange exchange, int status, byte[] response,
                              boolean wipeResponse) {
        try {
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.getResponseHeaders().set("Cache-Control", "no-store");
            exchange.sendResponseHeaders(status, response.length);
            exchange.getResponseBody().write(response);
        } catch (IOException ignored) {
            // The caller disconnected or the process is shutting down.
        } finally {
            if (wipeResponse && response != null) Arrays.fill(response, (byte) 0);
        }
    }

    static void configureTimeouts() {
        System.setProperty("sun.net.httpserver.maxReqTime",
                Long.toString(REQUEST_TIMEOUT_SECONDS));
        System.setProperty("sun.net.httpserver.maxRspTime",
                Long.toString(RESPONSE_TIMEOUT_SECONDS));
        System.setProperty("sun.net.httpserver.nodelay", "true");
    }

    /**
     * Transport threads only accept/dispatch connections. Request bodies and
     * handlers run on a per-endpoint fixed pool so a slow request cannot occupy
     * the other endpoint's workers.
     */
    static ExecutorService newTransportExecutor() {
        return Executors.newCachedThreadPool(threadFactory("signer-transport"));
    }

    static ExecutorService newSigningExecutor(String name) {
        return new ThreadPoolExecutor(
                ENDPOINT_WORKERS, ENDPOINT_WORKERS, 0L, TimeUnit.MILLISECONDS,
                new ArrayBlockingQueue<Runnable>(ENDPOINT_WORKERS * 2),
                threadFactory("signer-" + name),
                new ThreadPoolExecutor.AbortPolicy());
    }

    static HttpHandler isolate(final HttpHandler handler, final ExecutorService workers) {
        if (handler == null || workers == null) {
            throw new IllegalArgumentException("Invalid endpoint handler");
        }
        return new HttpHandler() {
            @Override
            public void handle(final HttpExchange exchange) throws IOException {
                Future<?> completion;
                try {
                    completion = workers.submit(new Callable<Object>() {
                        @Override
                        public Object call() throws Exception {
                            handler.handle(exchange);
                            return null;
                        }
                    });
                } catch (RejectedExecutionException rejected) {
                    try {
                        writeResponse(exchange, 503, SIGNING_FAILED, false);
                    } finally {
                        exchange.close();
                    }
                    return;
                }
                try {
                    completion.get();
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    exchange.close();
                    throw new IllegalStateException("Request interrupted");
                } catch (ExecutionException failed) {
                    exchange.close();
                    Throwable cause = failed.getCause();
                    if (cause instanceof IOException) throw (IOException) cause;
                    if (cause instanceof Error) throw (Error) cause;
                    if (cause instanceof RuntimeException) throw (RuntimeException) cause;
                    throw new IllegalStateException("Request failed");
                }
            }
        };
    }

    private static ThreadFactory threadFactory(final String prefix) {
        final AtomicInteger sequence = new AtomicInteger();
        return new ThreadFactory() {
            @Override
            public Thread newThread(Runnable target) {
                Thread thread = new Thread(target, prefix + "-" + sequence.incrementAndGet());
                thread.setDaemon(true);
                return thread;
            }
        };
    }

    private static byte[] bytes(String value) {
        return value.getBytes(StandardCharsets.UTF_8);
    }

    static final class RequestTooLargeException extends IOException {
        private RequestTooLargeException() {
            super("Input too large");
        }
    }
}

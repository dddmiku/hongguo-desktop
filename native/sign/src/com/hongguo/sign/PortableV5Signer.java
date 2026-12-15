/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component derived from the THL portable
 * reference implementation; modified for this project on 2026-12-15.
 * See THIRD_PARTY_NOTICES.md for upstream attribution, corresponding source
 * and build information.
 */
package com.hongguo.sign;

import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Portable implementation of the v04.10.03 playback signing profile.
 *
 * <p>The signer is pure Java 8 and does not depend on Android APIs. It implements the protocol primitives used by the THL portable profile: query
 * branch tuning, PublicSha/PublicMd5 digest profiles, v5 packet encoding, and the
 * six security headers plus {@code x-ss-stub}/{@code x-ss-req-ticket}.
 *
 * <p>Instances are thread-safe: the profile counter is allocated atomically and the
 * default random source is synchronized. A custom {@link RandomSource} is called
 * under a per-signer lock so its draw order remains 3 x 4-byte draws followed by
 * gorgon then helios draws.
 */
public final class PortableV5Signer {
    private static final byte[] ZERO_BODY_HASH = new byte[16];
    private static final int SELECTOR_IV = 539167016;
    private static final int RAW_CHECKSUM_SEED = 539100192;
    private static final RandomSource DEFAULT_RANDOM = new SecureRandomSource();
    private static final char[] HEX_LOWER = "0123456789abcdef".toCharArray();
    private static final char[] HEX_UPPER = "0123456789ABCDEF".toCharArray();
    private static final char[] BASE64 =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".toCharArray();

    /** Query tuning policy. THL_HT is the production contract. */
    public enum TuningMode {
        /** Match THL Ht(): try offsets 0..31 and stop when selector % 3 != 1. */
        THL_HT,
        /** Optional diagnostic mode: try offsets 0..1023 until selector == 12. */
        SELECTOR_12
    }

    /** Injectable randomness; nextBytes is used for the three v5 randoms. */
    public interface RandomSource {
        void nextBytes(byte[] target);
        double nextDouble();
    }

    /** One ordered query parameter. Values are converted to strings. */
    public static final class QueryParam {
        public final String name;
        public final String value;

        public QueryParam(String name, String value) {
            if (name == null) throw new IllegalArgumentException("query name is null");
            this.name = name;
            this.value = value == null ? "" : value;
        }
    }

    /** Immutable result for one signed request. Header names are lowercase. */
    public static final class Result {
        public final String url;
        public final Map<String, String> headers;
        public final long epochSeconds;
        public final long requestTicketMillis;
        public final int selector;
        public final int branch;

        private Result(String url, Map<String, String> headers, long epochSeconds,
                       long requestTicketMillis, int selector, int branch) {
            this.url = url;
            this.headers = Collections.unmodifiableMap(new LinkedHashMap<>(headers));
            this.epochSeconds = epochSeconds;
            this.requestTicketMillis = requestTicketMillis;
            this.selector = selector;
            this.branch = branch;
        }

        public String getUrl() {
            return url;
        }

        public Map<String, String> getHeaders() {
            return headers;
        }
    }

    private final RandomSource randomSource;
    private final AtomicInteger sequence = new AtomicInteger();

    public PortableV5Signer() {
        this(DEFAULT_RANDOM);
    }

    public PortableV5Signer(RandomSource randomSource) {
        if (randomSource == null) throw new IllegalArgumentException("randomSource is null");
        this.randomSource = randomSource;
    }

    public Result sign(String baseUrl, Map<String, String> orderedQuery, byte[] body,
                       long nowMillis, String deviceId) {
        return sign(baseUrl, orderedQuery, body, nowMillis, deviceId, TuningMode.THL_HT);
    }

    public Result sign(String baseUrl, Map<String, String> orderedQuery, byte[] body,
                       long nowMillis, String deviceId, TuningMode tuningMode) {
        return sign(baseUrl, toParams(orderedQuery), body, nowMillis, deviceId, tuningMode);
    }

    public Result sign(String baseUrl, List<QueryParam> orderedQuery, byte[] body,
                       long nowMillis, String deviceId) {
        return sign(baseUrl, orderedQuery, body, nowMillis, deviceId, TuningMode.THL_HT);
    }

    public Result sign(String baseUrl, List<QueryParam> orderedQuery, byte[] body,
                       long nowMillis, String deviceId, TuningMode tuningMode) {
        String base = validateBaseUrl(baseUrl);
        String encodedPrefix = encodeQuery(orderedQuery);
        return signCore(base, encodedPrefix, body, nowMillis, deviceId, tuningMode);
    }

    /**
     * Convenience overload for callers that already have an encoded URL without
     * ts/_rticket. Non-reserved query tokens are preserved byte-for-byte.
     */
    public Result signUrl(String urlWithoutTsTicket, byte[] body, long nowMillis, String deviceId) {
        return signUrl(urlWithoutTsTicket, body, nowMillis, deviceId, TuningMode.THL_HT);
    }

    public Result signUrl(String urlWithoutTsTicket, byte[] body, long nowMillis,
                          String deviceId, TuningMode tuningMode) {
        if (urlWithoutTsTicket == null || urlWithoutTsTicket.isEmpty()) {
            throw new IllegalArgumentException("url is empty");
        }
        if (urlWithoutTsTicket.indexOf('#') >= 0) {
            throw new IllegalArgumentException("url fragment is not supported");
        }
        int question = urlWithoutTsTicket.indexOf('?');
        String base = question < 0 ? urlWithoutTsTicket : urlWithoutTsTicket.substring(0, question);
        if (base.isEmpty()) throw new IllegalArgumentException("baseUrl is empty");
        String rawQuery = question < 0 ? "" : urlWithoutTsTicket.substring(question + 1);
        return signCore(base, stripReservedQuery(rawQuery), body, nowMillis, deviceId, tuningMode);
    }

    private Result signCore(String baseUrl, String rawPrefixWithoutReserved, byte[] body,
                            long nowMillis, String deviceId, TuningMode tuningMode) {
        validateDeviceId(deviceId);
        if (tuningMode == null) throw new IllegalArgumentException("tuningMode is null");
        if (nowMillis < 0L) throw new IllegalArgumentException("nowMillis is negative");
        long epochSeconds = nowMillis / 1000L;
        if (epochSeconds > 0xffffffffL) {
            throw new IllegalArgumentException("epoch out of range");
        }
        byte[] bodyHash = body == null ? ZERO_BODY_HASH.clone() : md5(body);
        String prefixWithTs = rawPrefixWithoutReserved.isEmpty()
                ? "ts=" + epochSeconds
                : rawPrefixWithoutReserved + "&ts=" + epochSeconds;
        int maxOffset = tuningMode == TuningMode.SELECTOR_12 ? 1023 : 31;

        String finalQuery = null;
        int finalSelector = -1;
        byte[] finalQueryDigest = null;
        long finalTicket = -1L;
        for (int offset = 0; offset <= maxOffset; offset++) {
            long ticket = nowMillis + offset;
            if (ticket < nowMillis) throw new IllegalArgumentException("ticket overflow");
            String candidateQuery = prefixWithTs + "&_rticket=" + ticket;
            byte[] queryDigest = Sm3.digest(candidateQuery.getBytes(StandardCharsets.UTF_8));
            int selector = selectorFromDigest(queryDigest, bodyHash, epochSeconds);
            int branch = selector % 3;
            boolean accepted = tuningMode == TuningMode.SELECTOR_12
                    ? selector == 12
                    : branch != 1;
            if (accepted) {
                finalQuery = candidateQuery;
                finalSelector = selector;
                finalQueryDigest = queryDigest;
                finalTicket = ticket;
                break;
            }
        }
        if (finalQuery == null) {
            throw new IllegalStateException("unable to tune request ticket for " + tuningMode);
        }

        int branch = finalSelector % 3;
        byte[] head = branch == 0
                ? publicShaHead(finalQueryDigest, bodyHash, epochSeconds, finalSelector)
                : publicMd5Head(finalQueryDigest, bodyHash, epochSeconds, finalSelector);
        int checksum = rawChecksum(head, RAW_CHECKSUM_SEED, 8);
        checksum = (checksum & ~4 & ~32) ^ 0x01000000;
        byte[] digest = new byte[20];
        System.arraycopy(head, 0, digest, 0, 16);
        writeLe32(checksum, digest, 16);

        int[] randoms = new int[3];
        int gorgonRandom;
        long heliosRandom;
        synchronized (randomSource) {
            byte[] randomBytes = new byte[4];
            for (int i = 0; i < 3; i++) {
                randomSource.nextBytes(randomBytes);
                randoms[i] = readLe32(randomBytes, 0) & 0x7fffffff;
            }
            double gorgonDouble = randomSource.nextDouble();
            double heliosDouble = randomSource.nextDouble();
            gorgonRandom = (int) boundedFloor(gorgonDouble, 65536L);
            heliosRandom = boundedFloor(heliosDouble, 4294967296L);
        }

        int counter = nextCounter();
        byte[] proto = buildProto(digest, finalQueryDigest, randoms[0], epochSeconds, deviceId, counter);
        String medusa = buildMedusa(finalQuery, finalQueryDigest, bodyHash, digest, proto, randoms, epochSeconds);
        String gorgon = buildGorgon(finalQuery, bodyHash, epochSeconds, gorgonRandom);
        String helios = buildHelios(epochSeconds, heliosRandom);

        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("x-khronos", Long.toString(epochSeconds));
        headers.put("x-ladon", base64(be32(epochSeconds)));
        headers.put("x-argus", base64(le32(epochSeconds)));
        headers.put("x-helios", helios);
        headers.put("x-gorgon", gorgon);
        headers.put("x-medusa", medusa);
        if (body != null) headers.put("x-ss-stub", upperHex(bodyHash));
        headers.put("x-ss-req-ticket", Long.toString(finalTicket));

        return new Result(baseUrl + "?" + finalQuery, headers, epochSeconds,
                finalTicket, finalSelector, branch);
    }

    private int nextCounter() {
        while (true) {
            int current = sequence.get();
            if (current >= Integer.MAX_VALUE) {
                throw new IllegalStateException("signing counter exhausted");
            }
            if (sequence.compareAndSet(current, current + 1)) return current + 1;
        }
    }

    private static long boundedFloor(double value, long bound) {
        if (Double.isNaN(value) || value < 0.0d || value >= 1.0d) {
            throw new IllegalArgumentException("random double must be in [0,1)");
        }
        long picked = (long) Math.floor(value * (double) bound);
        if (picked < 0L || picked >= bound) {
            throw new IllegalArgumentException("random double out of range");
        }
        return picked;
    }

    private static List<QueryParam> toParams(Map<String, String> orderedQuery) {
        if (orderedQuery == null || orderedQuery.isEmpty()) return Collections.emptyList();
        List<QueryParam> out = new ArrayList<>(orderedQuery.size());
        for (Map.Entry<String, String> entry : orderedQuery.entrySet()) {
            out.add(new QueryParam(entry.getKey(), entry.getValue()));
        }
        return out;
    }

    private static String encodeQuery(List<QueryParam> params) {
        if (params == null || params.isEmpty()) return "";
        StringBuilder out = new StringBuilder();
        for (QueryParam param : params) {
            if (param == null) throw new IllegalArgumentException("query parameter is null");
            if ("ts".equals(param.name) || "_rticket".equals(param.name)) {
                throw new IllegalArgumentException("ordered query must not contain ts or _rticket");
            }
            if (out.length() > 0) out.append('&');
            out.append(encodeQueryComponent(param.name));
            out.append('=');
            out.append(encodeQueryComponent(param.value));
        }
        return out.toString();
    }

    private static String stripReservedQuery(String rawQuery) {
        if (rawQuery == null || rawQuery.isEmpty()) return "";
        List<String> kept = new ArrayList<>();
        for (String token : rawQuery.split("&", -1)) {
            if (token.isEmpty()) continue;
            int equal = token.indexOf('=');
            String rawName = equal < 0 ? token : token.substring(0, equal);
            if ("ts".equals(rawName) || "_rticket".equals(rawName)) continue;
            kept.add(token);
        }
        StringBuilder out = new StringBuilder();
        for (String token : kept) {
            if (out.length() > 0) out.append('&');
            out.append(token);
        }
        return out.toString();
    }

    static String encodeQueryComponent(String value) {
        if (value == null) value = "";
        StringBuilder out = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char ch = value.charAt(i);
            if ((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z')
                    || (ch >= '0' && ch <= '9') || ch == '-' || ch == '_' || ch == '.'
                    || ch == '~' || ch == '*') {
                out.append(ch);
            } else if (ch < 0x80) {
                appendPercent(out, ch);
            } else if (ch <= 0x7ff) {
                appendPercent(out, 0xc0 | (ch >>> 6));
                appendPercent(out, 0x80 | (ch & 0x3f));
            } else if (Character.isHighSurrogate(ch)) {
                if (i + 1 >= value.length() || !Character.isLowSurrogate(value.charAt(i + 1))) {
                    throw new IllegalArgumentException("lone surrogate in query");
                }
                int codePoint = Character.toCodePoint(ch, value.charAt(++i));
                appendPercent(out, 0xf0 | (codePoint >>> 18));
                appendPercent(out, 0x80 | ((codePoint >>> 12) & 0x3f));
                appendPercent(out, 0x80 | ((codePoint >>> 6) & 0x3f));
                appendPercent(out, 0x80 | (codePoint & 0x3f));
            } else if (Character.isLowSurrogate(ch)) {
                throw new IllegalArgumentException("lone surrogate in query");
            } else {
                appendPercent(out, 0xe0 | (ch >>> 12));
                appendPercent(out, 0x80 | ((ch >>> 6) & 0x3f));
                appendPercent(out, 0x80 | (ch & 0x3f));
            }
        }
        return out.toString();
    }

    private static void appendPercent(StringBuilder out, int value) {
        out.append('%');
        out.append(HEX_UPPER[(value >>> 4) & 15]);
        out.append(HEX_UPPER[value & 15]);
    }

    private static String validateBaseUrl(String baseUrl) {
        if (baseUrl == null || baseUrl.isEmpty()) throw new IllegalArgumentException("baseUrl is empty");
        if (baseUrl.indexOf('?') >= 0 || baseUrl.indexOf('#') >= 0) {
            throw new IllegalArgumentException("baseUrl must not contain query or fragment");
        }
        return baseUrl;
    }

    private static void validateDeviceId(String deviceId) {
        if (!HeaderContract.validDeviceId(deviceId)) {
            throw new IllegalArgumentException("invalid device_id");
        }
    }

    static int selector(String query, byte[] bodyHash16, long epochSeconds) {
        byte[] queryDigest = Sm3.digest(query.getBytes(StandardCharsets.UTF_8));
        return selectorFromDigest(queryDigest, bodyHash16, epochSeconds);
    }

    private static int selectorFromDigest(byte[] queryDigest, byte[] bodyHash16, long epochSeconds) {
        int state = mixSelector(SELECTOR_IV, queryDigest);
        state = mixSelector(state, bodyHash16);
        byte[] epochBytes = le32(epochSeconds);
        state = mixSelector(state, epochBytes);
        return state & 15;
    }

    private static int mixSelector(int state, byte[] data) {
        int value = state;
        for (int i = 0; i < data.length; i++) {
            if ((i & 1) == 0) {
                value = (value >>> 4) ^ value ^ (value << 6) ^ (data[i] & 255);
            } else {
                value = ~((value >>> 7) ^ value ^ ((value << 12) | (data[i] & 255)));
            }
        }
        return value;
    }

    private static byte[] publicShaHead(byte[] queryDigest, byte[] bodyHash,
                                        long epochSeconds, int selector) {
        int profile = selector / 3;
        int seed = V5ProfileConstants.PUBLIC_SHA_SEEDS[profile];
        int f = (seed + (int) epochSeconds + 1) & 255;
        int h = seed + (int) epochSeconds;
        int[] x = new int[64];
        for (int i = 0; i < x.length; i++) {
            x[i] = Integer.rotateRight(V5ProfileConstants.PUBLIC_SHA_X[i], f);
        }
        int y = (h + 2) & 7;
        byte[] mask = new byte[4];
        for (int i = 0; i < 4; i++) {
            int value = V5ProfileConstants.PUBLIC_SHA_MASK[i];
            mask[i] = (byte) (((value | (value << 8)) >>> y) & 255);
        }
        byte[] input = new byte[64];
        System.arraycopy(queryDigest, 0, input, 0, 32);
        System.arraycopy(bodyHash, 0, input, 32, 16);
        writeLe32((int) epochSeconds, input, 48);
        System.arraycopy(mask, 0, input, 52, 4);
        input[62] = 0x01;
        input[63] = (byte) 0xa0;

        int[] words = new int[128];
        for (int i = 0; i < 16; i++) words[i] = readBe32(input, i * 4);
        int g = words[0];
        for (int k = 0; k < 112; k++) {
            int t = words[k + 1];
            int b = words[k + 14];
            int a = Integer.rotateLeft(t, 14) ^ Integer.rotateLeft(t, 25) ^ (t >>> 3);
            int d = Integer.rotateLeft(b, 13) ^ Integer.rotateLeft(b, 15) ^ (b >>> 10);
            words[16 + k] = g + words[k + 9] + a + d;
            g = t;
        }

        int[] v = new int[8];
        for (int i = 0; i < 8; i++) {
            v[i] = Integer.rotateRight(V5ProfileConstants.PUBLIC_SHA_V[i], h & 31);
        }
        int[] schedule = V5ProfileConstants.PUBLIC_SHA_SCHEDULES[profile];
        int[] r = v.clone();
        long roundBase = seed & 0xffffffffL;
        for (int k = 0; k < schedule[0]; k++) {
            int t = (int) (roundBase + k);
            int b = words[t & 127];
            int a = ((r[schedule[3]] ^ r[schedule[4]]) & r[schedule[1]]) ^ r[schedule[3]];
            int d = Integer.rotateLeft(r[schedule[1]], 26)
                    ^ Integer.rotateLeft(r[schedule[1]], 21)
                    ^ Integer.rotateLeft(r[schedule[1]], 7);
            int w = b + a + d + x[t & 63] + r[schedule[5]];
            int hRound = Integer.rotateLeft(r[schedule[2]], 30)
                    ^ Integer.rotateLeft(r[schedule[2]], 19)
                    ^ Integer.rotateLeft(r[schedule[2]], 10);
            int o = (r[schedule[2]] & r[schedule[6]])
                    | ((r[schedule[2]] | r[schedule[6]]) & r[schedule[7]]);
            int p = hRound + o;
            int q = r[schedule[9]];
            int last = r[7];
            System.arraycopy(r, 0, r, 1, 7);
            r[0] = last;
            r[schedule[10]] = p + w;
            r[schedule[8]] = q + w;
        }

        byte[] block = new byte[32];
        for (int i = 0; i < 8; i++) writeBe32(r[i] + v[i], block, i * 4);
        byte[] out = new byte[16];
        for (int i = 0; i < 16; i++) out[i] = (byte) (block[i] ^ block[i + 16]);
        return out;
    }

    private static byte[] publicMd5Head(byte[] queryDigest, byte[] bodyHash,
                                        long epochSeconds, int selector) {
        int mapped = (selector & 13) * 86;
        int profile = ((mapped >>> 15) & 255) + ((mapped >>> 8) & 255);
        int seed = V5ProfileConstants.PUBLIC_MD5_SEEDS[profile];
        int s = (seed + (int) epochSeconds + 1) & 255;
        int u = seed + (int) epochSeconds;
        int f = (u + 5) & 7;
        byte[] mask = new byte[8];
        for (int i = 0; i < 8; i++) {
            int value = V5ProfileConstants.PUBLIC_MD5_MASK[i];
            mask[i] = (byte) (((value | (value << 8)) >>> f) & 255);
        }
        byte[] data = new byte[64];
        System.arraycopy(queryDigest, 0, data, 0, 32);
        System.arraycopy(bodyHash, 0, data, 32, 16);
        writeLe32((int) epochSeconds, data, 48);
        System.arraycopy(mask, 0, data, 52, 8);
        data[60] = (byte) 0xa0;
        data[61] = 0x01;
        return publicMd5Mi(data, u, V5ProfileConstants.PUBLIC_MD5_TABLES[profile], s);
    }

    private static byte[] publicMd5Mi(byte[] data, int e, int[] table, int n) {
        int[] constants = new int[64];
        for (int i = 0; i < constants.length; i++) {
            constants[i] = Integer.rotateRight(V5ProfileConstants.PUBLIC_MD5_OI[i], n);
        }
        int[] initial = new int[4];
        for (int i = 0; i < 4; i++) {
            initial[i] = Integer.rotateRight(V5ProfileConstants.PUBLIC_MD5_INITIAL[i], e);
        }
        int finalRotate = (e + 6) & 255;
        int[] finalConstants = new int[4];
        for (int i = 0; i < 4; i++) {
            finalConstants[i] = Integer.rotateRight(V5ProfileConstants.PUBLIC_MD5_FINAL[i], finalRotate);
        }
        int[] words = new int[16];
        for (int i = 0; i < 16; i++) words[i] = readLe32(data, i * 4);

        int u = initial[0];
        int f = initial[1];
        int h = initial[2];
        int d = initial[3];
        for (int round = 0; round < 4; round++) {
            int base = round * 16;
            int[] shifts = MD5_ROUND_SHIFTS[round];
            for (int g = 0; g < 16; g++) {
                int v = g & 3;
                int word = words[table[base + g]];
                int constant = constants[base + g];
                int next;
                if (v == 0) {
                    next = md5Step(round, u, f, h, d, word, shifts[g], constant);
                    u = next;
                } else if (v == 1) {
                    next = md5Step(round, d, u, f, h, word, shifts[g], constant);
                    d = next;
                } else if (v == 2) {
                    next = md5Step(round, h, d, u, f, word, shifts[g], constant);
                    h = next;
                } else {
                    next = md5Step(round, f, h, d, u, word, shifts[g], constant);
                    f = next;
                }
            }
        }
        byte[] out = new byte[16];
        writeLe32((initial[0] + u) ^ finalConstants[0], out, 0);
        writeLe32((initial[1] + f) ^ finalConstants[1], out, 4);
        writeLe32((initial[2] + h) ^ finalConstants[2], out, 8);
        writeLe32((initial[3] + d) ^ finalConstants[3], out, 12);
        return out;
    }

    private static final int[][] MD5_ROUND_SHIFTS = {
        {7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22, 7, 12, 17, 22},
        {5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20, 5, 9, 14, 20},
        {4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23, 4, 11, 16, 23},
        {6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21, 6, 10, 15, 21}
    };

    private static int md5Step(int round, int e, int t, int n, int i,
                               int word, int shift, int constant) {
        int f;
        if (round == 0) {
            f = (t & n) | ((~t) & i);
        } else if (round == 1) {
            f = (t & i) | (n & (~i));
        } else if (round == 2) {
            f = t ^ n ^ i;
        } else {
            f = n ^ (t | (~i));
        }
        return t + Integer.rotateLeft(e + f + word + constant, shift);
    }

    private static byte[] buildProto(byte[] digest, byte[] queryDigest, int random0,
                                     long epochSeconds, String deviceId, int counter) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(192);
        writeBytesField(out, 1, V5ProfileConstants.MAGIC);
        writeSIntField(out, 2, 5L);
        writeSIntField(out, 3, random0);
        writeBytesField(out, 4, "8662".getBytes(StandardCharsets.UTF_8));
        writeBytesField(out, 5, deviceId.getBytes(StandardCharsets.UTF_8));
        writeBytesField(out, 6, V5ProfileConstants.CONFIG_ID.getBytes(StandardCharsets.UTF_8));
        writeBytesField(out, 8, V5ProfileConstants.SDK_VERSION.getBytes(StandardCharsets.UTF_8));
        writeSIntField(out, 9, V5ProfileConstants.SDK_PROFILE_CODE);
        writeBytesField(out, 10, new byte[8]);
        writeSIntField(out, 12, epochSeconds);
        writeBytesField(out, 13, digest);
        writeBytesField(out, 14, Arrays.copyOf(queryDigest, 6));

        ByteArrayOutputStream state = new ByteArrayOutputStream(16);
        writeSIntField(state, 1, counter);
        writeSIntField(state, 2, 694367L);
        writeSIntField(state, 3, 694367L);
        writeSIntField(state, 5, 694367L);
        writeBytesField(out, 15, state.toByteArray());
        writeSIntField(out, 17, epochSeconds);
        return out.toByteArray();
    }

    private static void writeSIntField(ByteArrayOutputStream out, int field, long value) {
        writeVarint(out, ((long) field) << 3);
        long zigzag = (value << 1) ^ (value >> 63);
        writeVarint(out, zigzag);
    }

    private static void writeBytesField(ByteArrayOutputStream out, int field, byte[] value) {
        writeVarint(out, (((long) field) << 3) | 2L);
        writeVarint(out, value.length);
        out.write(value, 0, value.length);
    }

    private static void writeVarint(ByteArrayOutputStream out, long value) {
        long remaining = value;
        while ((remaining & ~0x7fL) != 0L) {
            out.write((int) ((remaining & 0x7fL) | 0x80L));
            remaining >>>= 7;
        }
        out.write((int) remaining);
    }

    private static String buildMedusa(String query, byte[] queryDigest, byte[] bodyHash,
                                      byte[] digest, byte[] proto, int[] randoms,
                                      long epochSeconds) {
        int nonce = randoms[1];
        byte[] material = V5ProfileConstants.KEY_MATERIAL;
        byte[] streamInput = new byte[68];
        System.arraycopy(material, 0, streamInput, 0, 32);
        writeLe32(nonce, streamInput, 32);
        System.arraycopy(material, 0, streamInput, 36, 32);
        byte[] streamDigest = Sm3.digest(streamInput);
        int high = (nonce >>> 16) & 255;
        int streamKeyValue = ~(((high << 11) | (nonce >>> 24)) ^ (high >>> 5) ^ high);
        byte[] streamKey = le32(streamKeyValue);
        int prefixFlag = rawChecksum(material, 0, material.length) & 255;

        byte[] xi = xmxor(proto, streamDigest);
        byte[] mixed = new byte[8 + xi.length];
        System.arraycopy(xi, 0, mixed, 8, xi.length);
        reverse(mixed);
        for (int i = 0; i < mixed.length; i++) {
            mixed[i] ^= streamKey[3 - (i & 3)];
        }

        int flags = ((queryDigest[0] & 63) << 14)
                | 0x18000001
                | ((digest[0] & 63) << 8);
        byte[] data = new byte[9 + mixed.length + 2];
        data[0] = (byte) prefixFlag;
        writeLe32(randoms[2], data, 1);
        writeLe32(flags, data, 5);
        System.arraycopy(mixed, 0, data, 9, mixed.length);
        data[9 + mixed.length] = (byte) (nonce >>> 16);
        data[10 + mixed.length] = (byte) (nonce >>> 24);

        byte[] extracted = extract(data);
        byte[] key = Arrays.copyOfRange(material, 0, 16);
        byte[] iv = Arrays.copyOfRange(material, 16, 32);
        byte[] coded = cipher(extracted, md5(key), md5(iv), (int) (epochSeconds & 3L));

        byte[] header = new byte[20];
        header[0] = 5;
        System.arraycopy(V5ProfileConstants.MAGIC, 0, header, 4, 16);
        int epochBits = (int) epochSeconds;
        for (int i = 0; i < 20; i += 4) {
            writeLe32(readLe32(header, i) ^ epochBits, header, i);
        }
        byte[] meta = new byte[4];
        meta[0] = (byte) nonce;
        meta[1] = (byte) (nonce >>> 8);
        meta[3] = (byte) (coded.length - 31);
        byte[] embedded = embed(data, coded);

        ByteArrayOutputStream packet = new ByteArrayOutputStream(256);
        packet.write(header, 0, header.length);
        packet.write(meta, 0, meta.length);
        packet.write(coded, 31, coded.length - 31);
        packet.write(embedded, 0, embedded.length);
        return base64(packet.toByteArray());
    }

    private static byte[] xmxor(byte[] source, byte[] streamKey) {
        byte[] output = new byte[source.length];
        for (int a = 0; a < source.length; a++) {
            int c = (a * 4) & 28;
            int s = streamKey[c] & 255;
            int u = streamKey[c + 1] & 255;
            int rotated = ((source[a] & 255) << 4) | ((source[a] & 255) >>> 4);
            int f = ((rotated & 255) + s) & 255;
            f = (~f) ^ u;
            f = (((f & 255) << 3) | ((f & 255) >>> 5)) & 255;
            f = (f + u) & 255;
            f = (f ^ s) & 255;
            output[source.length - 1 - a] = (byte) ((~f) & 255);
        }
        int n = (output[output.length - 1] & 255) ^ (output[output.length - 2] & 255);
        int oldFirst = output[0] & 255;
        output[0] = (byte) (((~n) + oldFirst) & 255);
        output[1] = (byte) ((((output[0] & 255) ^ (output[output.length - 1] & 255) ^ 254)
                + (output[1] & 255)) & 255);
        int t1 = output[1] & 255;
        int value = (n - oldFirst)
                ^ (((t1 << 3) | (t1 >>> 5)) & 255)
                ^ 2;
        output[2] = (byte) (((output[2] & 255) + value) & 255);
        for (int a = 0; a < output.length - 4; a++) {
            int t = output[a + 2] & 255;
            int c = ((((t << 3) | (t >>> 5)) & 255)
                    ^ (output[a + 1] & 255)
                    ^ (a + 3));
            output[a + 3] = (byte) (((~c) + (output[a + 3] & 255)) & 255);
        }
        output[output.length - 1] ^= output[output.length - 2];
        int sum = 0;
        for (int a = 0; a < output.length - 1; a++) sum += output[a + 1] & 255;
        output[0] = (byte) ((((output[0] & 255) ^ (output[1] & 255)) + sum) & 255);
        return output;
    }

    private static void reverse(byte[] data) {
        for (int i = 0, j = data.length - 1; i < j; i++, j--) {
            byte value = data[i];
            data[i] = data[j];
            data[j] = value;
        }
    }

    private static byte[] extract(byte[] data) {
        byte[] out = new byte[31];
        int index = 0;
        int words = data.length / 8;
        for (int plane = 0; plane < V5ProfileConstants.PLANES.length; plane++) {
            int[] mapping = V5ProfileConstants.PLANES[plane];
            for (int word = 0; word < words; word++) {
                int value = 0;
                for (int d = 0; d < 8; d++) {
                    int sourceBit = mapping[d];
                    int bit = ((data[word * 8 + (sourceBit >>> 3)] & 255) >>> (sourceBit & 7)) & 1;
                    value |= bit << d;
                }
                out[index++] = (byte) value;
                if (index == out.length) return out;
            }
        }
        throw new IllegalStateException("v5 packet too short for extraction");
    }

    private static byte[] embed(byte[] data, byte[] coded) {
        byte[] out = data.clone();
        int index = 0;
        int words = data.length / 8;
        for (int plane = 0; plane < V5ProfileConstants.PLANES.length; plane++) {
            int[] mapping = V5ProfileConstants.PLANES[plane];
            for (int word = 0; word < words; word++) {
                for (int d = 0; d < 8; d++) {
                    int sourceBit = mapping[d];
                    int at = word * 8 + (sourceBit >>> 3);
                    int mask = 1 << (sourceBit & 7);
                    int bit = ((coded[index] & 255) >>> d) & 1;
                    out[at] = (byte) ((out[at] & ~mask) | (bit * mask));
                }
                index++;
                if (index == 31) return out;
            }
        }
        return out;
    }

    private static byte[] cipher(byte[] data, byte[] key, byte[] iv, int profile) {
        int padding = 16 - (data.length % 16);
        byte[] input = new byte[data.length + padding];
        System.arraycopy(data, 0, input, 0, data.length);
        Arrays.fill(input, data.length, input.length, (byte) padding);
        byte[] output = new byte[input.length];
        byte[] previous = iv.clone();
        byte[] blockInput = new byte[16];
        for (int offset = 0; offset < input.length; offset += 16) {
            for (int i = 0; i < 16; i++) {
                blockInput[i] = (byte) (input[offset + i] ^ previous[i]);
            }
            previous = block(blockInput, key, profile);
            System.arraycopy(previous, 0, output, offset, 16);
        }
        return output;
    }

    private static byte[] expand(byte[] key, byte[] substitution, int scalar) {
        byte[] output = new byte[48];
        for (int i = 0; i < 16; i++) {
            output[i] = (byte) ((key[i] & 255) ^ ((scalar >>> ((i % 4) * 8)) & 255));
        }
        int counter = 8;
        for (int word = 4; word < 12; word++) {
            int previous = 4 * (word - 1);
            int a = output[previous] & 255;
            int b = output[previous + 1] & 255;
            int c = output[previous + 2] & 255;
            int d = output[previous + 3] & 255;
            if ((word % 4) == 0) {
                int oldA = a;
                int oldB = b;
                int oldC = c;
                int oldD = d;
                a = ((scalar >>> (counter & 24)) ^ (substitution[oldB] & 255)) & 255;
                b = substitution[oldC] & 255;
                c = substitution[oldD] & 255;
                d = substitution[oldA] & 255;
            }
            counter += 2;
            output[previous + 4] = (byte) (a ^ (output[previous - 12] & 255));
            output[previous + 5] = (byte) (b ^ (output[previous - 11] & 255));
            output[previous + 6] = (byte) (c ^ (output[previous - 10] & 255));
            output[previous + 7] = (byte) (d ^ (output[previous - 9] & 255));
        }
        return output;
    }

    private static byte[] block(byte[] data, byte[] key, int profile) {
        byte[] substitution = V5ProfileConstants.hex(V5ProfileConstants.CIPHER_SBOX_HEX[profile]);
        byte[] expanded = expand(key, substitution, V5ProfileConstants.CIPHER_SCALARS[profile]);
        int[] permutation = V5ProfileConstants.CIPHER_PERM[profile];
        int[] middle = V5ProfileConstants.CIPHER_MIDDLE[profile];
        int[] shift = V5ProfileConstants.CIPHER_SHIFT[profile];
        int[] state = new int[16];
        for (int i = 0; i < 16; i++) state[i] = data[i] & 255;

        addRoundKey(state, expanded, permutation, 0);
        for (int round = 1; round <= 2; round++) {
            int[] next = new int[16];
            for (int i = 0; i < 16; i++) {
                next[i] = substitution[state[shift[i]]] & 255;
            }
            state = next;
            if (round == 1) {
                next = new int[16];
                for (int i = 0; i < 16; i++) {
                    next[i] = state[(i / 4) * 4 + middle[i % 4]];
                }
                state = next;
                for (int c = 0; c < 4; c++) {
                    int total = state[c] ^ state[4 + c] ^ state[8 + c] ^ state[12 + c];
                    int first = state[c];
                    for (int r = 0; r < 3; r++) {
                        state[r * 4 + c] ^= total ^ xtime(state[r * 4 + c] ^ state[(r + 1) * 4 + c]);
                    }
                    state[12 + c] ^= total ^ xtime(state[12 + c] ^ first);
                }
            }
            addRoundKey(state, expanded, permutation, round * 4);
        }
        byte[] out = new byte[16];
        for (int r = 0; r < 4; r++) {
            for (int c = 0; c < 4; c++) {
                out[r * 4 + c] = (byte) (state[r * 4 + c] ^ (expanded[(4 + r) * 4 + c] & 255));
            }
        }
        return out;
    }

    private static void addRoundKey(int[] state, byte[] keys, int[] permutation, int startWord) {
        for (int r = 0; r < 4; r++) {
            for (int c = 0; c < 4; c++) {
                state[r * 4 + c] ^= keys[(startWord + r) * 4 + permutation[c]] & 255;
            }
        }
    }

    private static int xtime(int value) {
        return ((value << 1) ^ ((value & 128) != 0 ? 27 : 0)) & 255;
    }

    private static String buildGorgon(String query, byte[] bodyHash, long epochSeconds, int rand16) {
        byte[] queryDigest = md5(query.getBytes(StandardCharsets.UTF_8));
        byte[] input = new byte[20];
        System.arraycopy(queryDigest, 0, input, 0, 4);
        System.arraycopy(bodyHash, 0, input, 4, 4);
        writeLe32(V5ProfileConstants.SDK_PROFILE_CODE, input, 12);
        writeBe32(epochSeconds, input, 16);

        byte[] key = {
                74, 64, 22, (byte) ((rand16 >>> 8) & 255),
                71, 108, 1, (byte) (rand16 & 255)
        };
        int[] state = new int[256];
        for (int i = 0; i < 256; i++) state[i] = i;
        int j = 0;
        for (int i = 0; i < 256; i++) {
            j = (j + state[i] + (key[i % key.length] & 255)) & 255;
            state[i] = state[j];
        }
        int cursor = 0;
        j = 0;
        byte[] transformed = new byte[20];
        for (int i = 0; i < input.length; i++) {
            cursor++;
            int a = state[cursor];
            j += a;
            int c = state[j & 255];
            state[cursor] = c;
            transformed[i] = (byte) ((input[i] & 255) ^ state[(c + c) & 255]);
        }
        for (int i = 0; i < transformed.length; i++) {
            int rotated = ((transformed[i] & 255) >>> 4) | ((transformed[i] & 255) << 4);
            rotated &= 255;
            int next = i + 1 < transformed.length ? transformed[i + 1] & 255 : transformed[0] & 255;
            int reversed = reverseBits8((next ^ rotated) & 255);
            transformed[i] = (byte) (~(reversed ^ 20));
        }
        byte[] packet = new byte[26];
        packet[0] = (byte) 0x84;
        packet[1] = 0x04;
        packet[2] = (byte) rand16;
        packet[3] = (byte) (rand16 >>> 8);
        packet[4] = 0x40;
        packet[5] = 0x01;
        System.arraycopy(transformed, 0, packet, 6, 20);
        return hexLower(packet);
    }

    private static int reverseBits8(int value) {
        int result = 0;
        for (int bit = 0; bit < 8; bit++) {
            result = (result << 1) | ((value >>> bit) & 1);
        }
        return result;
    }

    private static String buildHelios(long epochSeconds, long random32) {
        byte[] seedInput = new byte[8];
        writeLe32((int) random32, seedInput, 0);
        seedInput[4] = '8';
        seedInput[5] = '6';
        seedInput[6] = '6';
        seedInput[7] = '2';
        byte[] ascii = hexLower(md5(seedInput)).getBytes(StandardCharsets.US_ASCII);
        long[] o = new long[4];
        for (int i = 0; i < 4; i++) o[i] = readLe64(ascii, i * 8);
        long[] a = new long[35];
        long c = o[0];
        long s = o[1];
        a[0] = o[0];
        long q0 = o[2];
        long q1 = o[3];
        for (int d = 0; d < 34; d++) {
            long x = Long.rotateRight(s, 8) + c;
            x ^= d;
            long pushed = x;
            long next = pushed ^ Long.rotateRight(c, 61);
            a[d + 1] = next;
            s = q0;
            q0 = q1;
            q1 = pushed;
            c = next;
        }

        byte[] message = (epochSeconds + "-" + V5ProfileConstants.CONFIG_ID + "-8662")
                .getBytes(StandardCharsets.US_ASCII);
        int pad = 16 - (message.length % 16);
        byte[] padded = new byte[message.length + pad];
        System.arraycopy(message, 0, padded, 0, message.length);
        Arrays.fill(padded, message.length, padded.length, (byte) pad);

        ByteArrayOutputStream out = new ByteArrayOutputStream(4 + padded.length);
        writeLe32((int) random32, out);
        for (int offset = 0; offset < padded.length; offset += 16) {
            long x = readLe64(padded, offset);
            long y = readLe64(padded, offset + 8);
            for (int f = 0; f < 34; f++) {
                y = a[f] ^ (x + Long.rotateRight(y, 8));
                x = y ^ Long.rotateRight(x, 61);
            }
            writeLe64(x, out);
            writeLe64(y, out);
        }
        return base64(out.toByteArray());
    }

    private static int rawChecksum(byte[] data, int seed, int count) {
        int e = seed;
        int limit = Math.min(count, data.length);
        for (int i = 0; i < limit; i++) {
            int n = (i & 1) == 0 ? (e >>> 3) ^ e : (e >>> 5) ^ e;
            int v;
            if ((i & 1) == 0) {
                v = (data[i] & 255) ^ (e << 7);
            } else {
                v = ~((data[i] & 255) | (e << 11));
            }
            e = v ^ n;
        }
        return e;
    }

    private static byte[] md5(byte[] data) {
        try {
            return MessageDigest.getInstance("MD5").digest(data);
        } catch (NoSuchAlgorithmException error) {
            throw new IllegalStateException("MD5 unavailable", error);
        }
    }

    private static int readLe32(byte[] source, int offset) {
        return (source[offset] & 255)
                | ((source[offset + 1] & 255) << 8)
                | ((source[offset + 2] & 255) << 16)
                | ((source[offset + 3] & 255) << 24);
    }

    private static int readBe32(byte[] source, int offset) {
        return ((source[offset] & 255) << 24)
                | ((source[offset + 1] & 255) << 16)
                | ((source[offset + 2] & 255) << 8)
                | (source[offset + 3] & 255);
    }

    private static long readLe64(byte[] source, int offset) {
        long value = 0L;
        for (int i = 0; i < 8; i++) {
            value |= ((long) (source[offset + i] & 255)) << (i * 8);
        }
        return value;
    }

    private static void writeLe32(int value, byte[] target, int offset) {
        target[offset] = (byte) value;
        target[offset + 1] = (byte) (value >>> 8);
        target[offset + 2] = (byte) (value >>> 16);
        target[offset + 3] = (byte) (value >>> 24);
    }

    private static void writeBe32(long value, byte[] target, int offset) {
        target[offset] = (byte) (value >>> 24);
        target[offset + 1] = (byte) (value >>> 16);
        target[offset + 2] = (byte) (value >>> 8);
        target[offset + 3] = (byte) value;
    }

    private static void writeLe32(int value, ByteArrayOutputStream out) {
        out.write(value & 255);
        out.write((value >>> 8) & 255);
        out.write((value >>> 16) & 255);
        out.write((value >>> 24) & 255);
    }

    private static void writeLe64(long value, ByteArrayOutputStream out) {
        for (int i = 0; i < 8; i++) out.write((int) ((value >>> (i * 8)) & 255L));
    }

    private static byte[] le32(long value) {
        byte[] out = new byte[4];
        writeLe32((int) value, out, 0);
        return out;
    }

    private static byte[] be32(long value) {
        byte[] out = new byte[4];
        writeBe32(value, out, 0);
        return out;
    }

    private static String hexLower(byte[] bytes) {
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int value = bytes[i] & 255;
            out[i * 2] = HEX_LOWER[value >>> 4];
            out[i * 2 + 1] = HEX_LOWER[value & 15];
        }
        return new String(out);
    }

    private static String upperHex(byte[] bytes) {
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int value = bytes[i] & 255;
            out[i * 2] = HEX_UPPER[value >>> 4];
            out[i * 2 + 1] = HEX_UPPER[value & 15];
        }
        return new String(out);
    }

    private static String base64(byte[] bytes) {
        StringBuilder out = new StringBuilder(((bytes.length + 2) / 3) * 4);
        for (int i = 0; i < bytes.length; i += 3) {
            int a = bytes[i] & 255;
            boolean haveB = i + 1 < bytes.length;
            boolean haveC = i + 2 < bytes.length;
            int b = haveB ? bytes[i + 1] & 255 : 0;
            int c = haveC ? bytes[i + 2] & 255 : 0;
            int value = (a << 16) | (b << 8) | c;
            out.append(BASE64[(value >>> 18) & 63]);
            out.append(BASE64[(value >>> 12) & 63]);
            out.append(haveB ? BASE64[(value >>> 6) & 63] : '=');
            out.append(haveC ? BASE64[value & 63] : '=');
        }
        return out.toString();
    }

    private static final class SecureRandomSource implements RandomSource {
        private final SecureRandom random = new SecureRandom();

        @Override
        public synchronized void nextBytes(byte[] target) {
            random.nextBytes(target);
        }

        @Override
        public synchronized double nextDouble() {
            return random.nextDouble();
        }
    }
}

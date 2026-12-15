/*
 * SPDX-License-Identifier: GPL-3.0-only
 * Part of the V5 playback signing component derived from the THL portable
 * reference implementation; modified for this project on 2026-12-15.
 * See THIRD_PARTY_NOTICES.md for upstream attribution, corresponding source
 * and build information.
 */
package com.hongguo.sign;

import java.nio.charset.StandardCharsets;

/**
 * Minimal pure-Java SM3 implementation.
 *
 * <p>The playback v5 profile only needs SM3 for URL and stream-bound digests. Android's
 * platform provider does not expose SM3 consistently, so the signer keeps its own
 * implementation and stays portable to a desktop JVM.
 */
public final class Sm3 {
    private Sm3() { }

    private static final int[] IV = {
            0x7380166f, 0x4914b2b9, 0x172442d7, 0xda8a0600,
            0xa96f30bc, 0x163138aa, 0xe38dee4d, 0xb0fb0e4e
    };
    private static final int[] T = {
            0x79cc4519, 0x7a879d8a
    };

    public static byte[] digest(byte[] input) {
        if (input == null) throw new IllegalArgumentException("input is null");
        int bitLengthGroups = (input.length + 9 + 63) / 64;
        byte[] padded = new byte[bitLengthGroups * 64];
        System.arraycopy(input, 0, padded, 0, input.length);
        padded[input.length] = (byte) 0x80;
        long bitLength = ((long) input.length) * 8L;
        for (int i = 0; i < 8; i++) {
            padded[padded.length - 1 - i] = (byte) (bitLength >>> (i * 8));
        }

        int[] state = IV.clone();
        for (int offset = 0; offset < padded.length; offset += 64) {
            compress(state, padded, offset);
        }
        byte[] output = new byte[32];
        for (int i = 0; i < state.length; i++) {
            output[i * 4] = (byte) (state[i] >>> 24);
            output[i * 4 + 1] = (byte) (state[i] >>> 16);
            output[i * 4 + 2] = (byte) (state[i] >>> 8);
            output[i * 4 + 3] = (byte) state[i];
        }
        return output;
    }

    public static String hex(byte[] bytes) {
        if (bytes == null) throw new IllegalArgumentException("bytes is null");
        char[] table = "0123456789abcdef".toCharArray();
        char[] out = new char[bytes.length * 2];
        for (int i = 0; i < bytes.length; i++) {
            int value = bytes[i] & 255;
            out[i * 2] = table[value >>> 4];
            out[i * 2 + 1] = table[value & 15];
        }
        return new String(out);
    }

    private static void compress(int[] state, byte[] block, int offset) {
        int[] w = new int[68];
        for (int i = 0; i < 16; i++) {
            w[i] = readBigEndianInt(block, offset + i * 4);
        }
        for (int i = 16; i < 68; i++) {
            int x = w[i - 16] ^ w[i - 9] ^ Integer.rotateLeft(w[i - 3], 15);
            w[i] = x ^ Integer.rotateLeft(x, 15) ^ Integer.rotateLeft(x, 23)
                    ^ Integer.rotateLeft(w[i - 13], 7) ^ w[i - 6];
        }

        int a = state[0];
        int b = state[1];
        int c = state[2];
        int d = state[3];
        int e = state[4];
        int f = state[5];
        int g = state[6];
        int h = state[7];
        for (int j = 0; j < 64; j++) {
            int rotatedA = Integer.rotateLeft(a, 12);
            int ss1 = Integer.rotateLeft(rotatedA + e + Integer.rotateLeft(T[j < 16 ? 0 : 1], j), 7);
            int ss2 = ss1 ^ rotatedA;
            int ff = j < 16 ? (a ^ b ^ c) : ((a & b) | (a & c) | (b & c));
            int gg = j < 16 ? (e ^ f ^ g) : ((e & f) | ((~e) & g));
            int tt1 = ff + d + ss2 + (w[j] ^ w[j + 4]);
            int tt2 = gg + h + ss1 + w[j];
            d = c;
            c = Integer.rotateLeft(b, 9);
            b = a;
            a = tt1;
            h = g;
            g = Integer.rotateLeft(f, 19);
            f = e;
            e = tt2 ^ Integer.rotateLeft(tt2, 9) ^ Integer.rotateLeft(tt2, 17);
        }
        state[0] ^= a;
        state[1] ^= b;
        state[2] ^= c;
        state[3] ^= d;
        state[4] ^= e;
        state[5] ^= f;
        state[6] ^= g;
        state[7] ^= h;
    }

    private static int readBigEndianInt(byte[] source, int offset) {
        return ((source[offset] & 255) << 24)
                | ((source[offset + 1] & 255) << 16)
                | ((source[offset + 2] & 255) << 8)
                | (source[offset + 3] & 255);
    }

    /** UTF-8 convenience used by tests and callers that already hold text. */
    public static byte[] digestUtf8(String text) {
        if (text == null) throw new IllegalArgumentException("text is null");
        return digest(text.getBytes(StandardCharsets.UTF_8));
    }
}

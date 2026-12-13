package com.hongguo.registration;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.zip.GZIPInputStream;

/** Offline native invocation against fixed public JSON. No network calls. */
public final class TtEncryptLeafOfflineTest {
    interface Checked { void run() throws Exception; }

    private static void check(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
    }

    private static void rejects(Class<? extends Throwable> expected, Checked action, String label) throws Exception {
        try { action.run(); }
        catch (Throwable error) {
            check(expected.isInstance(error), label);
            return;
        }
        throw new AssertionError(label);
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 3) throw new IllegalArgumentException("ARGS");
        File library = new File(args[0]);
        File root = new File(args[1]);
        File output = new File(args[2]);
        // These are public fixture labels, not a real app/device registration.
        byte[] json = "{\"header\":{\"fixture\":\"offline-only\"},\"magic_tag\":\"ss_app_log\",\"_gen_time\":0}"
                .getBytes(StandardCharsets.UTF_8);
        byte[] gzip = TtEncryptLeaf.gzipJson(json);
        ByteArrayOutputStream decoded = new ByteArrayOutputStream();
        try (GZIPInputStream input = new GZIPInputStream(new ByteArrayInputStream(gzip))) {
            byte[] block = new byte[256];
            int count;
            while ((count = input.read(block)) >= 0) decoded.write(block, 0, count);
        }
        check(Arrays.equals(json, decoded.toByteArray()), "GZIP_ROUNDTRIP");
        rejects(IllegalArgumentException.class, () -> TtEncryptLeaf.gzipJson(null), "NULL_JSON");
        rejects(IllegalArgumentException.class, () -> TtEncryptLeaf.gzipJson(new byte[0]), "EMPTY_JSON");
        rejects(IllegalArgumentException.class,
                () -> TtEncryptLeaf.gzipJson(new byte[TtEncryptLeaf.MAX_JSON_BYTES + 1]), "LARGE_JSON");
        rejects(IllegalArgumentException.class,
                () -> TtEncryptLeaf.gzipJson(new byte[]{(byte) 0xc3, (byte) 0x28}), "INVALID_UTF8");

        TtEncryptLeaf leaf = new TtEncryptLeaf(library, root);
        byte[] first;
        byte[] second;
        try {
            rejects(IllegalArgumentException.class, () -> leaf.encrypt(null), "NULL_NATIVE");
            rejects(IllegalArgumentException.class, () -> leaf.encrypt(new byte[0]), "EMPTY_NATIVE");
            rejects(IllegalArgumentException.class, () -> leaf.encrypt(gzip, gzip.length - 1), "SHORT_LENGTH");
            rejects(IllegalArgumentException.class, () -> leaf.encrypt(gzip, gzip.length + 1), "LONG_LENGTH");
            byte[] original = gzip.clone();
            first = leaf.encrypt(gzip);
            check(Arrays.equals(original, gzip), "CALLER_INPUT_UNCHANGED");
            second = leaf.encodeRegistrationJson(json);
            check(first.length > 0 && second.length > 0, "NONEMPTY_NATIVE_OUTPUT");
            check(!Arrays.equals(first, gzip) && !Arrays.equals(first, json), "OUTPUT_IS_TRANSFORMED");
            AtomicBoolean foreignRejected = new AtomicBoolean();
            Thread foreign = new Thread(() -> {
                try { leaf.encrypt(gzip); }
                catch (IllegalStateException expected) { foreignRejected.set(true); }
            });
            foreign.start();
            foreign.join(5000);
            check(!foreign.isAlive() && foreignRejected.get(), "THREAD_CONFINEMENT");
        } finally {
            leaf.close();
        }
        leaf.close();
        rejects(IllegalStateException.class, () -> leaf.encrypt(gzip), "CLOSED_NATIVE");
        Files.write(output.toPath(), first);
        System.out.println("{\"passed\":true,\"nativeCalls\":2,\"jsonBytes\":" + json.length
                + ",\"gzipBytes\":" + gzip.length + ",\"cipherBytes\":" + first.length
                + ",\"repeatCipherBytes\":" + second.length
                + ",\"repeatCipherEqual\":" + Arrays.equals(first, second) + "}");
    }
}

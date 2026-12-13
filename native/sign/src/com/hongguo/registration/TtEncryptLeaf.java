package com.hongguo.registration;

import com.github.unidbg.AndroidEmulator;
import com.github.unidbg.arm.backend.Unicorn2Factory;
import com.github.unidbg.linux.android.AndroidEmulatorBuilder;
import com.github.unidbg.linux.android.AndroidResolver;
import com.github.unidbg.linux.android.dvm.AbstractJni;
import com.github.unidbg.linux.android.dvm.DalvikModule;
import com.github.unidbg.linux.android.dvm.DvmClass;
import com.github.unidbg.linux.android.dvm.DvmObject;
import com.github.unidbg.linux.android.dvm.VM;
import com.github.unidbg.linux.android.dvm.array.ByteArray;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintStream;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.zip.GZIPOutputStream;

/**
 * An isolated ARM64 encoding leaf, not an identity registrar or request signer.
 *
 * The supplied library owns the registered EncryptorUtil.ttEncrypt JNI method.
 * No account/profile file, metasec SDK, network client, or application class is
 * imported or invoked. A caller must supply a private working directory and
 * valid JSON bytes; this class validates UTF-8/size, not the JSON schema.
 *
 * Instances are confined to their creating thread because unidbg is not shared
 * between callers. Never print input, output, or native exception messages.
 */
public final class TtEncryptLeaf implements AutoCloseable {
    public static final int MAX_JSON_BYTES = 1024 * 1024;
    private static final int MAX_NATIVE_BYTES = 2 * 1024 * 1024;
    private static final String JNI_CLASS = "com/bytedance/frameworks/encryptor/EncryptorUtil";
    private static final String JNI_METHOD = "ttEncrypt([BI)[B";

    private final Thread owner = Thread.currentThread();
    private final AndroidEmulator emulator;
    private final VM vm;
    private final DvmClass encryptor;
    private boolean closed;

    public TtEncryptLeaf(File library, File workRoot) throws IOException {
        validateLibrary(library);
        File nativeLibrary = library.getCanonicalFile();
        if (workRoot == null) throw new IllegalArgumentException("ROOT_REQUIRED");
        File root = workRoot.getCanonicalFile();
        Files.createDirectories(root.toPath());
        if (!root.isDirectory()) throw new IOException("ROOT_UNAVAILABLE");
        AndroidEmulator created = AndroidEmulatorBuilder.for64Bit()
                .setProcessName("hongguo-tt-encrypt")
                .setRootDir(root)
                .addBackendFactory(new Unicorn2Factory(true))
                .build();
        try {
            created.getSyscallHandler().setVerbose(false);
            created.getMemory().setLibraryResolver(new AndroidResolver(23));
            VM createdVm = created.createDalvikVM();
            createdVm.setJni(new AbstractJni() { });
            createdVm.setVerbose(false);
            createdVm.setVerboseMethodOperation(false);
            createdVm.setVerboseFieldOperation(false);
            DvmClass createdClass = createdVm.resolveClass(JNI_CLASS);
            DalvikModule module = createdVm.loadLibrary(nativeLibrary, true);
            module.callJNI_OnLoad(created);
            this.emulator = created;
            this.vm = createdVm;
            this.encryptor = createdClass;
        } catch (RuntimeException | Error failure) {
            try { created.close(); } catch (IOException ignored) { }
            throw failure;
        }
    }

    /** Raw native transform. Use encodeRegistrationJson for a registration body. */
    public byte[] encrypt(byte[] input) {
        return encrypt(input, input == null ? 0 : input.length);
    }

    /** Reject caller length mistakes before touching native code. */
    public byte[] encrypt(byte[] input, int length) {
        requireOwner();
        if (input == null || length <= 0 || input.length != length || length > MAX_NATIVE_BYTES)
            throw new IllegalArgumentException("INPUT_LENGTH");
        byte[] ownedInput = input.clone();
        DvmObject<?> result = encryptor.callStaticJniMethodObject(emulator, JNI_METHOD,
                new ByteArray(vm, ownedInput), length);
        if (result == null || !(result.getValue() instanceof byte[]))
            throw new IllegalStateException("NATIVE_RESULT");
        byte[] output = (byte[]) result.getValue();
        if (output.length == 0 || output.length > MAX_NATIVE_BYTES + 4096)
            throw new IllegalStateException("NATIVE_RESULT_LENGTH");
        return output.clone();
    }

    /** JSON UTF-8 -> complete GZIP stream -> ttEncrypt, as bdinstall.d.h does. */
    public byte[] encodeRegistrationJson(byte[] jsonUtf8) throws IOException {
        requireOwner();
        return encrypt(gzipJson(jsonUtf8));
    }

    /** No identity generation or request-body schema mutation is performed here. */
    public static byte[] gzipJson(byte[] jsonUtf8) throws IOException {
        if (jsonUtf8 == null || jsonUtf8.length == 0 || jsonUtf8.length > MAX_JSON_BYTES)
            throw new IllegalArgumentException("JSON_LENGTH");
        try {
            StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(jsonUtf8));
        } catch (CharacterCodingException invalid) {
            throw new IllegalArgumentException("JSON_UTF8");
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        try (GZIPOutputStream gzip = new GZIPOutputStream(buffer)) {
            gzip.write(jsonUtf8);
        }
        return buffer.toByteArray();
    }

    private void requireOwner() {
        if (Thread.currentThread() != owner) throw new IllegalStateException("OWNER_THREAD");
        if (closed) throw new IllegalStateException("CLOSED");
    }

    private static void validateLibrary(File library) throws IOException {
        if (library == null || !library.isFile()) throw new IOException("LIBRARY_REQUIRED");
        byte[] header = new byte[20];
        int read = 0;
        try (InputStream input = Files.newInputStream(library.toPath())) {
            while (read < header.length) {
                int count = input.read(header, read, header.length - read);
                if (count < 0) break;
                read += count;
            }
        }
        // ELF64, little endian, EM_AARCH64=183. Do not claim ARM32/x86 support.
        if (read != header.length || header[0] != 0x7f || header[1] != 'E'
                || header[2] != 'L' || header[3] != 'F' || header[4] != 2
                || header[5] != 1 || (header[18] & 255) != 183 || header[19] != 0)
            throw new IllegalArgumentException("LIBRARY_NOT_ARM64_ELF");
    }

    @Override public void close() throws IOException {
        if (Thread.currentThread() != owner) throw new IllegalStateException("OWNER_THREAD");
        if (!closed) {
            closed = true;
            emulator.close();
        }
    }

    private static byte[] readBounded(InputStream input) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        byte[] chunk = new byte[8192];
        int count;
        while ((count = input.read(chunk)) >= 0) {
            if (bytes.size() + count > MAX_JSON_BYTES) throw new IllegalArgumentException("JSON_LENGTH");
            bytes.write(chunk, 0, count);
        }
        return bytes.toByteArray();
    }

    /**
     * One-shot binary CLI: java ... TtEncryptLeaf <arm64-so> <private-root>.
     * stdin is already-serialized JSON; stdout is ciphertext only. All library
     * diagnostics are discarded in this CLI, including on failure. stderr has
     * one fixed stage label, never a native message or data-dependent stack.
     */
    public static void main(String[] args) {
        PrintStream binaryOut = System.out;
        PrintStream fixedError = System.err;
        PrintStream discarded = new PrintStream(new OutputStream() {
            @Override public void write(int value) { }
            @Override public void write(byte[] value, int offset, int length) { }
        });
        System.setOut(discarded);
        System.setErr(discarded);
        String stage = "ARGS";
        int exit = 0;
        try {
            if (args.length != 2) throw new IllegalArgumentException("ARGS");
            stage = "INPUT";
            byte[] json = readBounded(System.in);
            byte[] gzip = gzipJson(json);
            stage = "NATIVE_LOAD";
            byte[] ciphertext;
            try (TtEncryptLeaf leaf = new TtEncryptLeaf(new File(args[0]), new File(args[1]))) {
                stage = "NATIVE_ENCODE";
                ciphertext = leaf.encrypt(gzip);
                stage = "NATIVE_CLOSE";
            }
            stage = "OUTPUT";
            binaryOut.write(ciphertext, 0, ciphertext.length);
            binaryOut.flush();
            if (binaryOut.checkError()) throw new IOException("OUTPUT");
        } catch (Throwable ignored) {
            fixedError.println("TT_ENCRYPT_ERROR:" + stage);
            fixedError.flush();
            exit = 2;
        } finally {
            System.setOut(binaryOut);
            System.setErr(fixedError);
            discarded.close();
        }
        if (exit != 0) System.exit(exit);
    }
}

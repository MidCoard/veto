package top.focess.veto.agent.capability;

import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.util.HexFormat;
import org.jspecify.annotations.NonNull;
import top.focess.veto.agent.drift.ReadHistory;

/** A read stream that cannot outlive its invocation or silently follow a replaced path. */
final class WorkspaceInputStream extends InputStream {
    private final @NonNull WorkspaceFileAccess access;
    private final @NonNull InputStream delegate;
    private final ReadHistory history;
    private final MessageDigest digest;
    private long consumed;
    private boolean readComplete;
    private boolean closed;

    WorkspaceInputStream(
            @NonNull WorkspaceFileAccess access,
            @NonNull InputStream delegate,
            ReadHistory history) {
        this.access = access;
        this.delegate = delegate;
        this.history = history;
        this.digest = history == null ? null : ReadHistory.digest();
    }

    @Override
    public int read() throws IOException {
        check();
        int value = delegate.read();
        if (value < 0) {
            recordCompleteRead();
        } else {
            count(1);
            if (digest != null) digest.update((byte) value);
        }
        return value;
    }

    @Override
    public int read(byte @NonNull [] bytes, int offset, int length) throws IOException {
        check();
        int count = delegate.read(bytes, offset, length);
        if (count < 0) {
            recordCompleteRead();
        } else if (count > 0) {
            count(count);
            if (digest != null) digest.update(bytes, offset, count);
        }
        return count;
    }

    @Override
    public int available() throws IOException {
        check();
        return delegate.available();
    }

    @Override
    public void close() throws IOException {
        if (!closed) {
            closed = true;
            delegate.close();
        }
    }

    private void check() throws IOException {
        if (closed) {
            throw new IOException("Stream is closed");
        }
        access.verify();
    }

    private void recordCompleteRead() throws IOException {
        if (readComplete || history == null || digest == null) return;
        access.verify();
        access.recordRead(history, consumed, HexFormat.of().formatHex(digest.digest()));
        readComplete = true;
    }

    private void count(int count) throws IOException {
        consumed += count;
        if (consumed > WorkspaceFileAccess.MAX_BYTES) {
            throw new IOException("Read exceeds 16 MiB (16,777,216 bytes)");
        }
    }
}

package top.focess.veto.sandbox;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledOnOs;
import org.junit.jupiter.api.condition.OS;
import org.junit.jupiter.api.io.TempDir;

class LinuxBubblewrapSandboxTest {

    @Test
    @EnabledOnOs(OS.LINUX)
    void availabilityFollowsTheConfiguredExecutable(@TempDir @NonNull Path root) throws Exception {
        Path launcher = root.resolve("launcher");
        Path renamed = root.resolve("renamed-launcher");
        var sandbox = new LinuxBubblewrapSandbox(launcher);

        assertFalse(sandbox.isAvailable());
        assertEquals(launcher, Files.createSymbolicLink(launcher, currentJavaExecutable()));
        assertTrue(sandbox.isAvailable());

        assertEquals(renamed, Files.move(launcher, renamed));
        assertFalse(sandbox.isAvailable());
        assertTrue(new LinuxBubblewrapSandbox(renamed).isAvailable());
    }

    @Test
    void commandUsesReadOnlyRootNamespacesWorkspaceBindAndInnerSeccomp(@TempDir @NonNull Path root)
            throws Exception {
        Path workspace = Files.createDirectory(root.resolve("workspace"));
        Path cwd = Files.createDirectories(workspace.resolve("nested"));
        Files.createDirectory(workspace.resolve(".agents"));
        Path launcher = currentJavaExecutable();
        LinuxBubblewrapSandbox sandbox = new LinuxBubblewrapSandbox(launcher);

        List<String> command =
                sandbox.wrap(
                        List.of("/usr/bin/printf", "ok"),
                        new SandboxProfile(workspace, 512, 100, 16, Duration.ofSeconds(30)),
                        cwd);

        assertEquals(launcher.toRealPath().toString(), command.getFirst());
        assertContainsSequence(command, "--ro-bind", "/", "/");
        assertContainsSequence(
                command,
                "--bind",
                workspace.toRealPath().toString(),
                workspace.toRealPath().toString());
        assertContainsSequence(
                command,
                "--ro-bind",
                workspace.resolve(".agents").toRealPath().toString(),
                workspace.resolve(".agents").toRealPath().toString());
        assertContainsSequence(command, "--chdir", cwd.toRealPath().toString());
        assertTrue(command.contains("--unshare-user"));
        assertTrue(command.contains("--unshare-pid"));
        assertTrue(command.contains("--unshare-ipc"));
        assertTrue(command.contains("--unshare-net"));
        assertContainsSequence(command, "--cap-drop", "ALL");
        assertTrue(command.contains(SandboxBootstrap.LINUX_CHILD_MARKER));
        assertContainsSequence(command, "/usr/bin/printf", "ok");
    }

    @Test
    void deniedPathsMaskHostDirectoriesAndWorkspaceFilesAfterBroadBinds(@TempDir @NonNull Path root)
            throws Exception {
        Path workspace = Files.createDirectory(root.resolve("workspace")).toRealPath();
        Path foreign = Files.createDirectory(root.resolve("foreign")).toRealPath();
        Path secret = Files.writeString(workspace.resolve(".env"), "secret").toRealPath();
        var profile =
                new SandboxProfile(
                        workspace, 512, 100, 16, Duration.ofSeconds(30), Set.of(foreign, secret));
        var command =
                new LinuxBubblewrapSandbox(currentJavaExecutable())
                        .wrap(List.of("python", "-c", "print('ok')"), profile, workspace);
        assertContainsSequence(
                command, "--tmpfs", foreign.toString(), "--remount-ro", foreign.toString());
        assertContainsSequence(command, "--ro-bind", "/dev/null", secret.toString());
        assertTrue(command.indexOf(foreign.toString()) > command.indexOf("--bind"));
        assertTrue(command.indexOf(secret.toString()) > command.indexOf("--bind"));
        assertEquals("secret", Files.readString(secret));
    }

    @Test
    void absentForeignPathMasksExistingAncestorAgainstLaterHostCreation(@TempDir @NonNull Path root)
            throws Exception {
        Path workspace = Files.createDirectory(root.resolve("workspace")).toRealPath();
        Path foreign = Files.createDirectory(root.resolve("foreign")).toRealPath();
        Path absent = foreign.resolve("future/secret.txt");
        var profile =
                new SandboxProfile(workspace, 512, 100, 16, Duration.ofSeconds(30), Set.of(absent));
        var command =
                new LinuxBubblewrapSandbox(currentJavaExecutable())
                        .wrap(List.of("python"), profile, workspace);
        assertContainsSequence(
                command, "--tmpfs", foreign.toString(), "--remount-ro", foreign.toString());
        assertTrue(Files.notExists(absent));
    }

    @Test
    void absentDeniedPathInWritableWorkspaceFailsClosedWithoutCreatingAPlaceholder(
            @TempDir @NonNull Path root) throws Exception {
        Path workspace = root.toRealPath();
        Path secret = workspace.resolve(".env");
        var profile =
                new SandboxProfile(workspace, 512, 100, 16, Duration.ofSeconds(30), Set.of(secret));
        assertThrows(
                SecurityException.class,
                () ->
                        new LinuxBubblewrapSandbox(currentJavaExecutable())
                                .wrap(List.of("python"), profile, workspace));
        assertTrue(Files.notExists(secret));
    }

    @Test
    void cwdOutsideWorkspaceFailsBeforeBubblewrapStarts(@TempDir @NonNull Path root)
            throws Exception {
        Path workspace = Files.createDirectory(root.resolve("workspace"));
        Path outside = Files.createDirectory(root.resolve("outside"));
        LinuxBubblewrapSandbox sandbox = new LinuxBubblewrapSandbox(currentJavaExecutable());

        assertThrows(
                SecurityException.class,
                () ->
                        sandbox.wrap(
                                List.of("echo", "no"),
                                new SandboxProfile(workspace, 512, 100, 16, Duration.ofSeconds(30)),
                                outside));
    }

    @Test
    void configuredLauncherInsideWorkspaceIsRejected(@TempDir @NonNull Path workspace)
            throws Exception {
        Path launcher = Files.createFile(workspace.resolve("bwrap"));
        LinuxBubblewrapSandbox sandbox = new LinuxBubblewrapSandbox(launcher);

        assertThrows(
                IllegalStateException.class,
                () ->
                        sandbox.wrap(
                                List.of("echo"),
                                new SandboxProfile(workspace, 512, 100, 16, Duration.ofSeconds(30)),
                                workspace));
    }

    private static @NonNull Path currentJavaExecutable() {
        String executable =
                System.getProperty("os.name", "").toLowerCase().contains("win")
                        ? "java.exe"
                        : "java";
        return Path.of(System.getProperty("java.home"), "bin", executable);
    }

    private static void assertContainsSequence(
            @NonNull List<@NonNull String> actual, String @NonNull ... expected) {
        for (int start = 0; start <= actual.size() - expected.length; start++) {
            boolean matches = true;
            for (int offset = 0; offset < expected.length; offset++) {
                if (!expected[offset].equals(actual.get(start + offset))) {
                    matches = false;
                    break;
                }
            }
            if (matches) {
                return;
            }
        }
        throw new AssertionError("Missing sequence " + List.of(expected) + " in " + actual);
    }
}

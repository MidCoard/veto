package top.focess.veto.agent.screening;

import static org.junit.jupiter.api.Assertions.*;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import top.focess.veto.agent.intercept.ToolExecutionPermit;
import top.focess.veto.agent.tool.NativeToolDefinition;
import top.focess.veto.agent.workspace.PathMode;
import top.focess.veto.agent.workspace.TrustMarker;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.agent.workspace.WorkspaceRoot;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.ParamCategory;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.llm.ToolCall;

@SuppressWarnings("initialization.field.uninitialized")
class DangerComputationTest {

    // JUnit's @TempDir may sit under a junction / 8.3 short-name (Windows: ADMINI~1) so its lexical
    // path differs from toRealPath(); the REAL-mode PathResolver canonicalizes candidates via
    // toRealPath(), so the root must be canonicalized to match (same accommodation as
    // PathResolverTest#canonicalizeTempDir). Without this, in-scope temp paths are misclassified
    // out-of-scope (CRITICAL) on Windows.
    @TempDir @NonNull Path root;

    @BeforeEach
    void canonicalizeRoot() throws Exception {
        root = root.toRealPath();
    }

    private final @NonNull DangerComputation dc = new DangerComputation();

    private @NonNull Workspace ws(@NonNull Path root) {
        return Workspace.single(root, PathMode.REAL);
    }

    private @NonNull NativeToolDefinition readDef() {
        return new NativeToolDefinition(
                "view_file",
                "read",
                ToolCapability.WORKSPACE_READ,
                Danger.SAFE,
                false,
                Object.class,
                ReadArgs.class,
                Map.of("path", ParamCategory.FILESYSTEM_PATH));
    }

    private @NonNull NativeToolDefinition writeDef() {
        return new NativeToolDefinition(
                "write_to_file",
                "write",
                ToolCapability.WORKSPACE_WRITE,
                Danger.ELEVATED,
                false,
                Object.class,
                WriteArgs.class,
                Map.of("path", ParamCategory.FILESYSTEM_PATH));
    }

    // minimal arg record classes for the defs
    public record ReadArgs(String path) {}

    public record WriteArgs(String path, String content) {}

    @Test
    void inProjectReadIsSafe() throws Exception {
        Files.createDirectories(root.resolve("src"));
        ToolCall call =
                new ToolCall("view_file", Map.of("path", root.resolve("src/Main.java").toString()));
        assertEquals(
                Danger.SAFE,
                dc.compute(
                        readDef(),
                        call,
                        ws(root),
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
    }

    @Test
    void explicitDefaultDangerIsTheFloorRegardlessOfCapability() throws Exception {
        NativeToolDefinition dangerousRead =
                new NativeToolDefinition(
                        "sensitive_read",
                        "read",
                        ToolCapability.WORKSPACE_READ,
                        Danger.DANGEROUS,
                        false,
                        Object.class,
                        ReadArgs.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        ToolCall call =
                new ToolCall(
                        "sensitive_read", Map.of("path", root.resolve("README.md").toString()));

        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        dangerousRead,
                        call,
                        ws(root),
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
    }

    @Test
    void outOfScopePathIsCritical() throws Exception {
        ToolCall call =
                new ToolCall(
                        "view_file", Map.of("path", root.resolve("../../etc/passwd").toString()));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        readDef(), call, ws(root), DeployerPolicy.SANDBOXED, ProtectedSet.empty()));
    }

    @Test
    void sandboxAllowsUnclaimedSiblingButPreservesSessionRootsAndTenantBoundary() throws Exception {
        Path selected = Files.createDirectory(root.resolve("selected"));
        Path sibling = Files.createDirectory(root.resolve("sibling"));
        var workspace = ws(selected);
        var definition = readDef();
        var call = new ToolCall("view_file", Map.of("path", sibling.toString()));
        var permit =
                ToolExecutionPermit.capture(
                                call,
                                definition,
                                workspace,
                                DeployerPolicy.SANDBOXED,
                                ProtectedSet.empty())
                        .withAccessScope(List.of(root), List.of());
        assertEquals(List.of(selected), permit.workspaceRoots());
        assertEquals(
                Danger.ELEVATED,
                dc.compute(
                        definition,
                        call,
                        workspace,
                        DeployerPolicy.SANDBOXED,
                        ProtectedSet.empty(),
                        permit));
        var occupied = permit.withAccessScope(List.of(root), List.of(sibling));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        definition,
                        call,
                        workspace,
                        DeployerPolicy.SANDBOXED,
                        ProtectedSet.empty(),
                        occupied));
        assertFalse(permit.sameTargets(occupied));
        var tenant =
                ToolExecutionPermit.capture(
                                call,
                                definition,
                                workspace,
                                DeployerPolicy.TENANT,
                                ProtectedSet.empty())
                        .withAccessScope(List.of(root), List.of());
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        definition,
                        call,
                        workspace,
                        DeployerPolicy.TENANT,
                        ProtectedSet.empty(),
                        tenant));
    }

    @Test
    void secretLocationReadIsDangerous() throws Exception {
        Path secret = root.resolve(".env");
        Files.writeString(secret, "KEY=v");
        ToolCall call = new ToolCall("view_file", Map.of("path", secret.toString()));
        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        readDef(),
                        call,
                        ws(root),
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
    }

    @Test
    void protectedPathUnderProtectSensitiveIsCritical() throws Exception {
        Path protectedFile = root.resolve(".ssh/id_rsa");
        Files.createDirectories(parentOf(protectedFile));
        Files.writeString(protectedFile, "k");
        ProtectedSet ps = new ProtectedSet(Set.of(root.resolve(".ssh")));
        ToolCall call = new ToolCall("view_file", Map.of("path", protectedFile.toString()));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(readDef(), call, ws(root), DeployerPolicy.PROTECTED, ps));
    }

    @Test
    void protectedPathHasNoEffectUnderFull() throws Exception {
        Path protectedFile = root.resolve(".ssh/id_rsa");
        Files.createDirectories(parentOf(protectedFile));
        Files.writeString(protectedFile, "k");
        ProtectedSet ps = new ProtectedSet(Set.of(root.resolve(".ssh")));
        ToolCall call = new ToolCall("view_file", Map.of("path", protectedFile.toString()));
        // under FULL the protected set is not consulted — but .ssh is also a secret-location →
        // DANGEROUS
        assertEquals(
                Danger.DANGEROUS,
                dc.compute(readDef(), call, ws(root), DeployerPolicy.FULL_ACCESS, ps));
    }

    @Test
    void writeIsElevatedBaseline() throws Exception {
        Files.createDirectories(root.resolve("src"));
        ToolCall call =
                new ToolCall(
                        "write_to_file",
                        Map.of("path", root.resolve("src/Main.java").toString(), "content", "x"));
        assertEquals(
                Danger.ELEVATED,
                dc.compute(
                        writeDef(),
                        call,
                        ws(root),
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
    }

    @Test
    void blacklistedExecutableIsCritical() throws Exception {
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "nc", "args", List.of("-l"))),
                                "cwd",
                                root.toString()));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        execDef, call, ws(root), DeployerPolicy.FULL_ACCESS, ProtectedSet.empty()));
    }

    @Test
    void pathQualifiedBlacklistedExecutableIsCritical() throws Exception {
        // A path-qualified blacklisted executable (/usr/bin/nc) must still classify CRITICAL
        // (grant-immune) after baseName normalization — not fall through to the grantable
        // DANGEROUS bucket. Regression guard for the deleted Gateway.baseName().
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "/usr/bin/nc", "args", List.of("-l"))),
                                "cwd",
                                root.toString()));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        execDef, call, ws(root), DeployerPolicy.FULL_ACCESS, ProtectedSet.empty()));
    }

    @Test
    void tenantPolicySharedGrantWriteIsCritical() throws Exception {
        Path ownedRoot = root.resolve("owned");
        Path sharedRoot = root.resolve("shared");
        Files.createDirectories(ownedRoot);
        Files.createDirectories(sharedRoot);

        WorkspaceRoot owned = WorkspaceRoot.of(ownedRoot, TrustMarker.OWNED);
        WorkspaceRoot shared = WorkspaceRoot.of(sharedRoot, TrustMarker.SHARED_GRANT);

        Workspace ws = new Workspace(List.of(owned, shared), PathMode.REAL, 0);

        // A write to owned is ELEVATED
        ToolCall writeOwnedCall =
                new ToolCall(
                        "write_to_file",
                        Map.of("path", ownedRoot.resolve("file.txt").toString(), "content", "x"));
        assertEquals(
                Danger.ELEVATED,
                dc.compute(
                        writeDef(),
                        writeOwnedCall,
                        ws,
                        DeployerPolicy.TENANT,
                        ProtectedSet.empty()));

        // A write to shared (SHARED_GRANT) under TENANT is CRITICAL
        ToolCall writeSharedCall =
                new ToolCall(
                        "write_to_file",
                        Map.of("path", sharedRoot.resolve("file.txt").toString(), "content", "x"));
        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        writeDef(),
                        writeSharedCall,
                        ws,
                        DeployerPolicy.TENANT,
                        ProtectedSet.empty()));

        // A read from shared (SHARED_GRANT) under TENANT is SAFE
        ToolCall readSharedCall =
                new ToolCall(
                        "view_file", Map.of("path", sharedRoot.resolve("file.txt").toString()));
        assertEquals(
                Danger.SAFE,
                dc.compute(
                        readDef(),
                        readSharedCall,
                        ws,
                        DeployerPolicy.TENANT,
                        ProtectedSet.empty()));
    }

    @Test
    void tenantProcessExecutionRefusesSharedOperationalRoot() throws Exception {
        Path ownedRoot = root.resolve("owned-exec");
        Path sharedRoot = root.resolve("shared-exec");
        Files.createDirectories(ownedRoot);
        Files.createDirectories(sharedRoot);
        Workspace workspace =
                new Workspace(
                        List.of(
                                WorkspaceRoot.of(ownedRoot, TrustMarker.OWNED),
                                WorkspaceRoot.of(sharedRoot, TrustMarker.SHARED_GRANT)),
                        PathMode.REAL,
                        1);
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "gradle", "args", List.of("test")))));

        assertEquals(
                Danger.CRITICAL,
                dc.compute(execDef, call, workspace, DeployerPolicy.TENANT, ProtectedSet.empty()));
    }

    @Test
    void processExecutionRefusesProtectedOperationalRoot() throws Exception {
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "gradle", "args", List.of("test")))));

        assertEquals(
                Danger.CRITICAL,
                dc.compute(
                        execDef,
                        call,
                        ws(root),
                        DeployerPolicy.PROTECTED,
                        new ProtectedSet(Set.of(root))));
    }

    @Test
    void curlIsDangerousNotCritical() throws Exception {
        // curl is off the blacklist: it stays DANGEROUS via the network-scan rule (HITL-gated,
        // grantable — e.g. a localhost API test) instead of auto-blocked CRITICAL.
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                "curl",
                                                "args",
                                                List.of("http://localhost:5188/"))),
                                "cwd",
                                root.toString()));
        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        execDef, call, ws(root), DeployerPolicy.FULL_ACCESS, ProtectedSet.empty()));
    }

    @Test
    void explicitNetworkRequestIsDangerousEvenForAllowlistedExecutable() throws Exception {
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "java", "args", List.of("-version"))),
                                "cwd",
                                root.toString(),
                                "network",
                                true));

        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        execDef, call, ws(root), DeployerPolicy.FULL_ACCESS, ProtectedSet.empty()));
    }

    @Test
    void processKillerIsDangerous() throws Exception {
        // Process termination (taskkill) is always a user decision: DANGEROUS (grantable), never
        // auto-approved and never CRITICAL.
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        ExecArgs.class,
                        Map.of());
        ToolCall call =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                "taskkill.exe",
                                                "args",
                                                List.of("/F", "/PID", "1234"))),
                                "cwd",
                                root.toString()));
        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        execDef, call, ws(root), DeployerPolicy.FULL_ACCESS, ProtectedSet.empty()));
    }

    public record ExecArgs(Map<String, Object> commands, String cwd) {}

    private static @NonNull Path parentOf(@NonNull Path path) {
        Path parent = path.getParent();
        if (parent == null) throw new AssertionError("expected parent for " + path);
        return parent;
    }

    @Test
    void uppercaseSecretAndCacheLocationsAreClassified() throws Exception {
        var secret = Files.createFile(root.resolve(".ENV"));
        var build = Files.createDirectory(root.resolve("BUILD"));
        var cached = Files.createFile(build.resolve("data.txt"));
        var workspace = ws(root);
        var definition = readDef();
        assertEquals(
                Danger.DANGEROUS,
                dc.compute(
                        definition,
                        new ToolCall("view_file", Map.of("path", secret.toString())),
                        workspace,
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
        assertEquals(
                Danger.ELEVATED,
                dc.compute(
                        definition,
                        new ToolCall("view_file", Map.of("path", cached.toString())),
                        workspace,
                        DeployerPolicy.FULL_ACCESS,
                        ProtectedSet.empty()));
    }
}

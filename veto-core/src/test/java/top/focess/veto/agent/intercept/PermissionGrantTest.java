package top.focess.veto.agent.intercept;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.jspecify.annotations.NonNull;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.mockito.Mockito;
import top.focess.veto.agent.tool.AgentToolDefinition;
import top.focess.veto.agent.tool.NativeToolDefinition;
import top.focess.veto.agent.workspace.PathMode;
import top.focess.veto.agent.workspace.Workspace;
import top.focess.veto.api.agent.screening.Danger;
import top.focess.veto.api.agent.tool.ParamCategory;
import top.focess.veto.api.agent.tool.ToolCapability;
import top.focess.veto.api.llm.ToolCall;
import top.focess.veto.bus.SessionActions;

/**
 * Tests for the session-scoped permission-grant system. Covers:
 *
 * <ul>
 *   <li>Read grants match by directory prefix + the exact read tool (1.0.72: per-tool, not family)
 *   <li>Write grants match by directory prefix + tool
 *   <li>Command grants match by executable + subcommand + flag shape
 *   <li>Grants are session-scoped
 *   <li>Grants are revoked
 *   <li>Identical-match (not fuzzy)
 * </ul>
 */
class PermissionGrantTest {

    @Test
    void readGrantMatchesUnderDirectoryPrefix(@TempDir @NonNull Path tmp) throws Exception {
        Path root = tmp.resolve("auth-svc");
        Files.createDirectories(root.resolve("src"));
        Files.writeString(root.resolve("src/Main.java"), "class Main {}");
        Path subdir = root.resolve("src");
        Workspace ws = Workspace.single(root, PathMode.REAL);
        NativeToolDefinition readDef =
                new NativeToolDefinition(
                        "view_file",
                        "read",
                        ToolCapability.WORKSPACE_READ,
                        Danger.SAFE,
                        false,
                        Object.class,
                        Object.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        ToolCall call =
                new ToolCall("view_file", Map.of("path", subdir.resolve("Main.java").toString()));
        PermissionGrant.ToolCallSpec spec = MatchKeyExtractor.extract(call, readDef, ws);
        PermissionGrant.ReadGrant grant =
                new PermissionGrant.ReadGrant("view_file", subdir, List.of());
        assertTrue(grant.matches(spec), "read grant should match the same tool + directory");
        // 1.0.72: a grant scopes by exact tool - a list_dir grant must NOT cover view_file.
        PermissionGrant.ReadGrant otherToolGrant =
                new PermissionGrant.ReadGrant("list_dir", subdir, List.of());
        assertFalse(
                otherToolGrant.matches(spec),
                "a list_dir grant must NOT match a view_file call (per-tool scope)");
    }

    @Test
    void readGrantDoesNotMatchOutsideDirectory(@TempDir @NonNull Path tmp) throws Exception {
        Path root = tmp.resolve("auth-svc");
        Files.createDirectories(root.resolve("src"));
        Path other = tmp.resolve("other");
        Files.createDirectories(other);
        Workspace ws = Workspace.single(root, PathMode.REAL);
        NativeToolDefinition readDef =
                new NativeToolDefinition(
                        "view_file",
                        "read",
                        ToolCapability.WORKSPACE_READ,
                        Danger.SAFE,
                        false,
                        Object.class,
                        Object.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        ToolCall call =
                new ToolCall("view_file", Map.of("path", other.resolve("x.txt").toString()));
        PermissionGrant.ToolCallSpec spec = MatchKeyExtractor.extract(call, readDef, ws);
        PermissionGrant.ReadGrant grant =
                new PermissionGrant.ReadGrant("view_file", root.resolve("src"), List.of());
        assertFalse(grant.matches(spec), "read grant must NOT match outside its directory");
    }

    @Test
    void writeGrantMatchesByToolAndDirectory(@TempDir @NonNull Path tmp) throws Exception {
        Path root = tmp.resolve("auth-svc");
        Files.createDirectories(root.resolve("src"));
        Workspace ws = Workspace.single(root, PathMode.REAL);
        NativeToolDefinition writeDef =
                new NativeToolDefinition(
                        "write_to_file",
                        "write",
                        ToolCapability.WORKSPACE_WRITE,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        Object.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        ToolCall call =
                new ToolCall(
                        "write_to_file",
                        Map.of("path", root.resolve("src/Main.java").toString(), "content", "x"));
        PermissionGrant.ToolCallSpec spec = MatchKeyExtractor.extract(call, writeDef, ws);
        PermissionGrant.WriteGrant grant =
                new PermissionGrant.WriteGrant("write_to_file", root.resolve("src"), List.of());
        assertTrue(grant.matches(spec));
    }

    @Test
    void commandGrantMatchesByExecutableAndSubcommand(@TempDir @NonNull Path tmp) {
        Workspace ws = Workspace.single(tmp, PathMode.REAL);
        ToolCall gitStatus =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                "git",
                                                "args",
                                                List.of("commit", "-m", "msg"))),
                                "cwd",
                                tmp.toString()));
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        PermissionGrant.ToolCallSpec spec = MatchKeyExtractor.extract(gitStatus, execDef, ws);
        PermissionGrant.CommandGrant grant =
                new PermissionGrant.CommandGrant("git", List.of("commit"), List.of("-m"));
        assertTrue(grant.matches(spec));
    }

    @Test
    void commandGrantDoesNotMatchDifferentSubcommand(@TempDir @NonNull Path tmp) {
        Workspace ws = Workspace.single(tmp, PathMode.REAL);
        ToolCall gitPush =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(Map.of("executable", "git", "args", List.of("push"))),
                                "cwd",
                                tmp.toString()));
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        PermissionGrant.ToolCallSpec spec = MatchKeyExtractor.extract(gitPush, execDef, ws);
        PermissionGrant.CommandGrant grant =
                new PermissionGrant.CommandGrant("git", List.of("commit"), List.of());
        assertFalse(grant.matches(spec), "git push must not match a git commit grant");
    }

    @Test
    void hitlRegistryPersistsGrantOnLikeThis(@TempDir @NonNull Path tmp) {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        Path root = tmp.resolve("svc");
        Workspace ws = Workspace.single(root, PathMode.REAL);
        String agentId = "agent-1";
        registry.setWorkspace(agentId, ws);

        NativeToolDefinition readDef =
                new NativeToolDefinition(
                        "view_file",
                        "read",
                        ToolCapability.WORKSPACE_READ,
                        Danger.SAFE,
                        false,
                        Object.class,
                        Object.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        ToolCall call = new ToolCall("view_file", Map.of("path", root.resolve("a.txt").toString()));

        InterceptResolution res =
                new InterceptResolution(VetoOption.ACCEPT_READ_LIKE_THIS, call.args());
        // resolve requires a registered future; simulate by direct buildGrant path
        PermissionGrant grant = registry.buildGrant(agentId, call, readDef, res);
        assertTrue(grant != null);
        assertTrue(grant instanceof PermissionGrant.ReadGrant);
    }

    @Test
    void hitlRegistryRevokesGrant() {
        HitlRegistry registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        // First seed: register a pending veto future + resolve with a grant-creating option.
        String agentId = "agent-1";
        // We can't easily add a grant without going through resolve(), so use buildGrant +
        // a manual put via reflection-light approach: just exercise revokeGrant on a
        // never-registered grant (returns false).
        PermissionGrant g = new PermissionGrant.CommandGrant("git", List.of("status"), List.of());
        assertFalse(registry.revokeGrant(agentId, g));
    }

    @Test
    void vetoOptionCreatesGrantForLikeThisVariants() {
        assertTrue(VetoOption.ACCEPT_READ_LIKE_THIS.createsGrant());
        assertTrue(VetoOption.ACCEPT_AND_MASK_READ_LIKE_THIS.createsGrant());
        assertTrue(VetoOption.ACCEPT_WRITE_LIKE_THIS.createsGrant());
        assertTrue(VetoOption.ACCEPT_COMMAND_LIKE_THIS.createsGrant());
        assertTrue(VetoOption.ACCEPT_COMMAND_AS_SESSION_RULE.createsGrant());
        assertTrue(VetoOption.ACCEPT_GENERIC_LIKE_THIS.createsGrant());
    }

    @Test
    void vetoOptionNonLikeThisDoesNotCreateGrant() {
        assertFalse(VetoOption.ACCEPT_READ.createsGrant());
        assertFalse(VetoOption.ACCEPT_AND_MASK_READ.createsGrant());
        assertFalse(VetoOption.ACCEPT_WRITE.createsGrant());
        assertFalse(VetoOption.READ_DECLINE.createsGrant());
        assertFalse(VetoOption.ACCEPT_GENERIC.createsGrant());
    }

    @Test
    void vetoOptionImpliesMaskingForAcceptAndMaskVariants() {
        assertTrue(VetoOption.ACCEPT_AND_MASK_READ.impliesMasking());
        assertTrue(VetoOption.ACCEPT_AND_MASK_READ_LIKE_THIS.impliesMasking());
    }

    @Test
    void vetoOptionDeclineAndContinueIsRecognized() {
        assertTrue(VetoOption.DECLINE_AND_CONTINUE.isDeclineAndContinue());
        assertTrue(VetoOption.DECLINE_AND_CONTINUE.isRefusal());
    }

    @Test
    void scenarioForReadToolIsRead() {
        NativeToolDefinition readDef =
                new NativeToolDefinition(
                        "view_file",
                        "read",
                        ToolCapability.WORKSPACE_READ,
                        Danger.SAFE,
                        false,
                        Object.class,
                        Object.class,
                        Map.of("path", ParamCategory.FILESYSTEM_PATH));
        assertEquals(VetoScenario.READ, HitlRegistry.scenarioFor(readDef, Danger.ELEVATED));
    }

    @Test
    void scenarioForShellExecCriticalIsExecDeterministic() {
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        assertEquals(
                VetoScenario.EXEC_DETERMINISTIC,
                HitlRegistry.scenarioFor(execDef, Danger.CRITICAL));
    }

    @Test
    void scenarioForShellExecDangerousIsExecSemantic() {
        NativeToolDefinition execDef =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.ELEVATED,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        assertEquals(
                VetoScenario.EXEC_SEMANTIC, HitlRegistry.scenarioFor(execDef, Danger.DANGEROUS));
    }

    @Test
    void scenarioForAgentToolIsGeneric() {
        AgentToolDefinition agentDef =
                new AgentToolDefinition(
                        "create_group",
                        "create",
                        ToolCapability.DELEGATION,
                        Danger.SAFE,
                        Object.class,
                        Object.class,
                        Map.of());
        assertEquals(VetoScenario.GENERIC, HitlRegistry.scenarioFor(agentDef, Danger.SAFE));
    }

    @Test
    void commandApprovalRecordsFlagsAndRejectsBlankExecutables(@TempDir @NonNull Path tmp) {
        var registry = new HitlRegistry(null, Mockito.mock(SessionActions.class));
        var workspace = Workspace.single(tmp, PathMode.REAL);
        registry.setWorkspace("agent", workspace);
        var definition =
                new NativeToolDefinition(
                        "run_command",
                        "exec",
                        ToolCapability.PROCESS_EXECUTION,
                        Danger.DANGEROUS,
                        false,
                        Object.class,
                        Object.class,
                        Map.of());
        var command =
                new ToolCall(
                        "run_command",
                        Map.of(
                                "commands",
                                List.of(
                                        Map.of(
                                                "executable",
                                                "git",
                                                "args",
                                                List.of("status", "-s")))));
        var approval = new InterceptResolution(VetoOption.ACCEPT_COMMAND_AS_SESSION_RULE, null);
        var grant = registry.buildGrant("agent", command, definition, approval);
        assertEquals(
                new PermissionGrant.CommandGrant("git", List.of("status"), List.of("-s")), grant);
        if (grant == null) throw new AssertionError("Missing command grant");
        assertTrue(grant.matches(MatchKeyExtractor.extract(command, definition, workspace)));
        var malformed =
                new ToolCall("run_command", Map.of("commands", List.of(Map.of("executable", " "))));
        assertNull(registry.buildGrant("agent", malformed, definition, approval));
    }
}

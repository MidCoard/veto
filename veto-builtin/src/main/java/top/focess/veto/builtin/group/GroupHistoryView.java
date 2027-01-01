package top.focess.veto.builtin.group;

import java.time.Instant;
import java.util.List;
import java.util.Map;
import org.jspecify.annotations.NonNull;

/** User-facing node results; completion does not imply independent verification. */
public record GroupHistoryView(
        @NonNull String id,
        @NonNull String leaderId,
        @NonNull String brief,
        @NonNull String state,
        @NonNull Instant createdAt,
        @NonNull List<Node> nodes,
        boolean historical,
        boolean live,
        @NonNull List<Change> changes,
        Map<String, String> mates) {
    public GroupHistoryView {
        mates = mates == null ? null : Map.copyOf(mates);
    }

    /** Older snapshots have an unknown roster, which differs from an empty team. */
    public GroupHistoryView(
            @NonNull String id,
            @NonNull String leaderId,
            @NonNull String brief,
            @NonNull String state,
            @NonNull Instant createdAt,
            @NonNull List<Node> nodes,
            boolean historical,
            boolean live,
            @NonNull List<Change> changes) {
        this(id, leaderId, brief, state, createdAt, nodes, historical, live, changes, null);
    }

    /**
     * Marks a non-live group that was still running as {@code INTERRUPTED}, flagging its unfinished
     * nodes; live and terminal snapshots are returned unchanged.
     */
    public @NonNull GroupHistoryView withoutRuntime() {
        if (live || (!state.equals("ACTIVE") && !state.equals("RECOVERING"))) return this;
        List<Node> interrupted = nodes.stream().map(Node::withoutRuntime).toList();
        return new GroupHistoryView(
                id,
                leaderId,
                brief,
                "INTERRUPTED",
                createdAt,
                interrupted,
                historical,
                false,
                changes,
                mates);
    }

    /** Presentation form of one DAG node, with its report text already resolved. */
    public record Node(
            @NonNull String id,
            @NonNull String description,
            String mateId,
            @NonNull String skillset,
            @NonNull List<String> dependencies,
            @NonNull String state,
            @NonNull String report,
            int retries,
            String requestId,
            String dispatchId) {
        /** Project runtime loss once, retaining any evidence from the previous attempt. */
        @NonNull Node withoutRuntime() {
            if (!state.equals("PENDING")
                    && !state.equals("RUNNING")
                    && !state.equals("CANCEL_REQUESTED")) return this;
            String notice =
                    "Runtime unavailable; this task was not replayed. Previous state: "
                            + state
                            + ". Execution outcome is unknown; inspect completed side effects"
                            + " before resuming.";
            return new Node(
                    id,
                    description,
                    mateId,
                    skillset,
                    dependencies,
                    "INTERRUPTED",
                    report.isEmpty() ? notice : notice + "\nPrevious report: " + report,
                    retries,
                    requestId,
                    dispatchId);
        }

        /** Compatibility constructor for nodes without request or dispatch identities. */
        public Node(
                @NonNull String id,
                @NonNull String description,
                String mateId,
                @NonNull String skillset,
                @NonNull List<String> dependencies,
                @NonNull String state,
                @NonNull String report,
                int retries) {
            this(
                    id,
                    description,
                    mateId,
                    skillset,
                    dependencies,
                    state,
                    report,
                    retries,
                    null,
                    null);
        }
    }

    /** One recorded group state transition with the node set observed at that moment. */
    public record Change(@NonNull Instant at, @NonNull String state, @NonNull List<Node> nodes) {}

    /** Projects a live group's DAG into presentation nodes. */
    public static @NonNull List<Node> nodes(@NonNull Group group) {
        return group.dag().nodes().stream()
                .map(
                        n ->
                                new Node(
                                        n.nodeId(),
                                        n.description(),
                                        n.assignedMateId(),
                                        n.requiredSkillset(),
                                        List.copyOf(n.dependsOn()),
                                        n.state() == DagNode.NodeState.VERIFIED
                                                ? "COMPLETED"
                                                : n.state().name(),
                                        n.result() instanceof DagNode.ResultSuccess r
                                                ? r.summary()
                                                : n.result() instanceof DagNode.ResultFailure r
                                                        ? r.feedback()
                                                        : "",
                                        n.retryCount(),
                                        n.requestId(),
                                        n.dispatchId()))
                .toList();
    }
}

package top.focess.veto.security;

import jakarta.annotation.PostConstruct;
import org.jspecify.annotations.NonNull;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import top.focess.veto.agent.screening.DeployerPolicy;
import top.focess.veto.agent.screening.DeployerPolicyConfiguration;
import top.focess.veto.util.Nullness;

/**
 * Reads the deployer-configured signup policy ({@code veto.security.signup.mode}) and validates it
 * against the deployer policy at startup.
 *
 * <p>The only hard coupling is: {@code deployer-policy=TENANT} requires a multi-user signup mode
 * ({@code public} or {@code invite}). Every other deployer policy supports all three signup modes
 * (single- or multi-user).
 */
@Component
public class SignupPolicy {

    private static final @NonNull Logger log =
            LoggerFactory.getLogger("top.focess.veto.security.SignupPolicy");

    private final @NonNull SignupMode mode;
    private final @NonNull DeployerPolicy deployerPolicy;

    /**
     * Parses the raw signup mode (blank defaults to {@link SignupMode#SOLO}) and reads the
     * deployment's bound policy.
     */
    public SignupPolicy(
            @Value("${veto.security.signup.mode}") @NonNull String modeRaw,
            @NonNull DeployerPolicyConfiguration deployment) {
        this.mode = parseMode(modeRaw);
        this.deployerPolicy = deployment.getDeployerPolicy();
    }

    /** The configured signup mode. */
    public @NonNull SignupMode mode() {
        return mode;
    }

    /**
     * Whether this deployment is multi-user (drives availability of {@code /user} admin command).
     */
    public boolean multiUser() {
        return mode.multiUser();
    }

    @PostConstruct
    void validate() {
        if (deployerPolicy == DeployerPolicy.TENANT && !mode.multiUser()) {
            throw new IllegalStateException(
                    "deployer-policy=TENANT requires a multi-user signup mode (public or invite), but "
                            + "veto.security.signup.mode was '"
                            + mode.name().toLowerCase()
                            + "'");
        }
        log.info(
                "Signup policy: mode={}, deployer-policy={}",
                mode.name().toLowerCase(),
                deployerPolicy);
    }

    private static @NonNull SignupMode parseMode(@NonNull String raw) {
        if (raw.isBlank()) {
            return SignupMode.SOLO;
        }
        try {
            return Nullness.requireNonNull(SignupMode.valueOf(raw.trim().toUpperCase()));
        } catch (IllegalArgumentException e) {
            throw new IllegalStateException(
                    "Unknown veto.security.signup.mode '"
                            + raw
                            + "'. Expected one of: solo, public, invite");
        }
    }
}

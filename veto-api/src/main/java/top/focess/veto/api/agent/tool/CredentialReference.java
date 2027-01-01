package top.focess.veto.api.agent.tool;

import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;
import org.jspecify.annotations.NonNull;

/** Marks one opaque argument that a network tool consumes for a fixed service after approval. */
@Target(ElementType.RECORD_COMPONENT)
@Retention(RetentionPolicy.RUNTIME)
public @interface CredentialReference {
    @NonNull String ID = "(?:cred_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}|s_[a-f0-9]{32})";
    @NonNull String PATTERN = "^(?:" + ID + "|\\[SECRET_REF:" + ID + "\\])$";

    /** The service is fixed by the tool implementation, never selected by the model. */
    @NonNull String service();
}

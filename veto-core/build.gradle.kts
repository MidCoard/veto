import org.springframework.boot.gradle.tasks.run.BootRun

plugins {
    java
    id("org.springframework.boot") version "3.5.16"
    id("io.spring.dependency-management") version "1.1.6"
    id("com.google.protobuf") version "0.10.0"
    id("com.diffplug.spotless") version "6.25.0"
    id("org.graalvm.buildtools.native") version "0.10.3"
}

group = "top.focess"
version = "1.0.100"

java {
    sourceCompatibility = JavaVersion.VERSION_25
    targetCompatibility = JavaVersion.VERSION_25
}

repositories {
    mavenLocal()
    mavenCentral()
}

dependencies {
    implementation(project(":veto-protocol"))
    implementation(project(":veto-plugin-runtime"))
    testImplementation(project(":veto-llm-providers"))
    testImplementation(project(":veto-builtin"))
    // Explicit integration fixtures only; production and zeroPluginTest exclude this plugin.
    testImplementation(project(":veto-secret-protection"))

    // JSpecify nullability contracts are part of normal compilation and reflection metadata.
    implementation("org.jspecify:jspecify:1.0.0")

    // Spring Boot
    implementation("org.springframework.boot:spring-boot-starter-web")
    implementation("org.springframework.boot:spring-boot-starter-security")
    testImplementation("org.springframework.security:spring-security-test")
    implementation("org.springframework.boot:spring-boot-starter-websocket")
    implementation("org.springframework.boot:spring-boot-starter-actuator")
    implementation("org.springframework.boot:spring-boot-starter-validation")
    implementation("org.springframework.boot:spring-boot-starter-data-jpa") {
        // Veto uses Spring's proxy-based transaction support, not AspectJ weaving. Excluding the
        // unused EPL-only aspect module keeps the runtime smaller and the AGPL dependency graph
        // license-compatible.
        exclude(group = "org.springframework", module = "spring-aspects")
    }

    // Log4j API class files retain these provided-scope annotations. Keep their metadata on the
    // compile classpath so javac can validate the dependency bytecode without classfile warnings.
    compileOnly("biz.aQute.bnd:biz.aQute.bnd.annotation:7.0.0")
    compileOnly("com.github.spotbugs:spotbugs-annotations:4.8.6")
    compileOnly("com.google.errorprone:error_prone_annotations:2.32.0")
    compileOnly("org.osgi:osgi.annotation:8.1.0")
    compileOnly("org.osgi:org.osgi.annotation.bundle:2.0.0")
    testCompileOnly("biz.aQute.bnd:biz.aQute.bnd.annotation:7.0.0")
    testCompileOnly("com.github.spotbugs:spotbugs-annotations:4.8.6")
    testCompileOnly("com.google.errorprone:error_prone_annotations:2.32.0")
    testCompileOnly("org.osgi:osgi.annotation:8.1.0")
    testCompileOnly("org.osgi:org.osgi.annotation.bundle:2.0.0")

    // gRPC
    implementation("io.grpc:grpc-netty-shaded:1.75.0")
    implementation("io.grpc:grpc-protobuf:1.75.0")
    implementation("io.grpc:grpc-stub:1.75.0")
    // Generated gRPC sources use @Generated only while compiling; the annotation is not needed at
    // runtime and should not be bundled into the application.
    compileOnly("javax.annotation:javax.annotation-api:1.3.2")

    // Protobuf
    implementation("com.google.protobuf:protobuf-java:4.28.2")

    // JSON Processing (from Spring Boot BOM)
    implementation("com.fasterxml.jackson.core:jackson-databind")
    implementation("com.fasterxml.jackson.datatype:jackson-datatype-jsr310")
    implementation("com.fasterxml.jackson.dataformat:jackson-dataformat-yaml")

    // Focess Command API
    implementation("top.focess:focess-command:2.2.1")
    implementation("top.focess:focess-scheduler:2.0.0")


    // Encryption
    implementation("org.bouncycastle:bcprov-jdk18on:1.84")

    // Keystead credential vault (Maven Central release)
    implementation("top.focess:keystead-core:0.5.4")

    // JNA (Java Native Access) for kernel-level sandbox substrate
    implementation("net.java.dev.jna:jna:5.14.0")
    implementation("net.java.dev.jna:jna-platform:5.14.0")

    // WebSocket Client
    implementation("org.java-websocket:Java-WebSocket:1.6.0")

    // Official LLM SDKs
    testImplementation("com.openai:openai-java:4.38.0")
    testImplementation("com.anthropic:anthropic-java:2.35.0")
    testImplementation("com.google.genai:google-genai:1.56.0")

    // Database
    implementation("io.projectreactor:reactor-core")
    runtimeOnly("org.postgresql:postgresql")
    testRuntimeOnly("com.h2database:h2")

    // Testing
    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testImplementation("com.tngtech.archunit:archunit-junit5:1.4.1")
}

protobuf {
    protoc {
        artifact = "com.google.protobuf:protoc:4.28.2"
    }
    plugins {
        create("grpc") {
            artifact = "io.grpc:protoc-gen-grpc-java:1.75.0"
        }
    }
    generateProtoTasks {
        all().forEach {
            it.plugins {
                create("grpc")
            }
        }
    }
}

// Build-time version source
// Generates top.focess.veto.VetoVersion (COMPONENT + VERSION) from project.version so the runtime
// can report its build version (e.g. in /version and the IPC handshake). Spotless targets src/**
// only, so generated sources under build/ are exempt from formatting.
val generatedVersionDir = layout.buildDirectory.dir("generated/sources/vetoVersion/java")
val generateVersion by tasks.registering {
    val pkg = "top.focess.veto"
    val component = project.name
    val versionStr = project.version.toString()
    inputs.property("component", component)
    inputs.property("version", versionStr)
    outputs.dir(generatedVersionDir)
    doLast {
        val pkgDir = generatedVersionDir.get().asFile.resolve(pkg.replace('.', '/'))
        pkgDir.mkdirs()
        val sb = StringBuilder()
        sb.append("package ").append(pkg).append(";\n\n")
        sb.append("import org.jspecify.annotations.NonNull;\n")
        sb.append("import ").append(pkg).append(".contract.Version;\n\n")
        sb.append("/** Build-time generated version descriptor. Do not edit by hand. */\n")
        sb.append("public final class VetoVersion {\n")
        sb.append("    private VetoVersion() {}\n\n")
        sb.append("    public static final @NonNull String COMPONENT = \"")
                .append(component)
                .append("\";\n\n")
        sb.append("    public static final @NonNull Version VERSION = Version.parse(\"")
                .append(versionStr)
                .append("\");\n")
        sb.append("}\n")
        pkgDir.resolve("VetoVersion.java").writeText(sb.toString())
    }
}
sourceSets {
    main {
        java.srcDir(generatedVersionDir)
    }
}
tasks.named<JavaCompile>("compileJava") {
    dependsOn(generateVersion)
}

spotless {
    java {
        googleJavaFormat("1.28.0").aosp()
        target("src/main/java/**/*.java", "src/test/java/**/*.java", "src/sft/java/**/*.java")
        removeUnusedImports()
        trimTrailingWhitespace()
        endWithNewline()
    }
}

springBoot {
    mainClass = "top.focess.veto.VetoApplication"
}

graalvmNative {
    binaries {
        named("main") {
            imageName.set("veto")
            mainClass.set("top.focess.veto.VetoApplication")
            buildArgs.add(
                "--initialize-at-build-time=" +
                    "ch.qos.logback.classic,ch.qos.logback.classic.spi," +
                    "ch.qos.logback.core,ch.qos.logback.core.spi,ch.qos.logback.core.status"
            )
        }
    }
}

tasks.named<BootRun>("bootRun") {
    workingDir(rootProject.projectDir)
    systemProperty("veto.observability.audit-log-path", rootProject.file("audit").absolutePath)
    jvmArgs("--enable-native-access=ALL-UNNAMED")
}

tasks.withType<JavaCompile> {
    options.encoding = "UTF-8"
    options.compilerArgs.add("-encoding")
    options.compilerArgs.add("UTF-8")
}

tasks.withType<Test> {
    useJUnitPlatform()
    systemProperty("veto.observability.audit-log-path", rootProject.file("work/tmp/audit-path/tests").absolutePath)
    // Mockito instruments bootstrap classes, so class-data sharing cannot apply to test JVMs.
    jvmArgs("--enable-native-access=ALL-UNNAMED", "-Xshare:off")
}

tasks.named<Test>("test") {
    dependsOn(rootProject.tasks.named("testPluginPackages"))
    val pluginDirectory =
        rootProject.layout.buildDirectory.dir("test-plugin-packages/${project.version}")
    inputs.dir(pluginDirectory)
    val pluginPackages = pluginDirectory.get().asFile.absolutePath
    systemProperty("veto.test.plugin-packages", pluginPackages)
    systemProperty("veto.plugins.directory", pluginPackages)
    exclude("**/ZeroPluginBootTest.class")
}
val zeroPluginTest by tasks.registering(Test::class) {
    description = "Boots and exercises the core workflow with no bundled plugin artifacts."
    testClassesDirs = sourceSets.test.get().output.classesDirs
    classpath = sourceSets.test.get().runtimeClasspath.filter {
        val path = it.absolutePath.replace('\\', '/')
        listOf("veto-builtin", "veto-llm-providers", "veto-secret-protection").none { module ->
            path.contains("/$module/") || it.name.startsWith("$module-")
        }
    }
    include("**/ZeroPluginBootTest.class")
    shouldRunAfter(tasks.test)
}
tasks.check { dependsOn(zeroPluginTest) }

// Offline tooling only; never included in runtimeClasspath or a plugin package.
val sft by sourceSets.creating {
    compileClasspath += sourceSets.main.get().output + sourceSets.main.get().compileClasspath
    runtimeClasspath += sourceSets.main.get().output
}
configurations[sft.implementationConfigurationName].extendsFrom(configurations.implementation.get())
sourceSets.test {
    compileClasspath += sft.output
    runtimeClasspath += sft.output
}
tasks.register<JavaExec>("screeningSft") {
    group = "model preparation"
    description = "Export screening annotations through the production prompt compiler."
    classpath = sft.runtimeClasspath
    mainClass.set("top.focess.veto.agent.screening.ScreeningSftTool")
    workingDir(rootProject.projectDir)
    maxHeapSize = "512m"
    inputs.file(providers.gradleProperty("screeningSftInput").map { rootProject.file(it) })
    outputs.file(providers.gradleProperty("screeningSftOutput").map { rootProject.file(it) })
    val scratch = rootProject.file("work/tmp/core-screening-sft")
    systemProperty("java.io.tmpdir", scratch.absolutePath)
    doFirst {
        scratch.mkdirs()
        args(providers.gradleProperty("screeningSftInput").get(),
            providers.gradleProperty("screeningSftOutput").get())
    }
}
tasks.check { dependsOn(sft.classesTaskName) }

val modelTraining by configurations.creating
dependencies { add(modelTraining.name, project(":veto-training")) }
tasks.register<JavaExec>("trainModel") {
    group = "model preparation"
    description = "Train and export the veto-core model through the shared Java API."
    classpath = modelTraining
    mainClass.set("top.focess.veto.training.TrainingCli")
    workingDir(rootProject.projectDir)
    doFirst {
        args(rootProject.projectDir.absolutePath,
            providers.gradleProperty("trainingConfig").getOrElse("veto-core/training/screening.properties"))
    }
}

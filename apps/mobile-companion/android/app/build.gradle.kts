import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val localProps = Properties().apply {
    val f = rootProject.file("local.properties")
    if (f.isFile) {
        f.inputStream().use { load(it) }
    }
}

fun signingProp(name: String, defaultValue: String? = null): String? {
    return System.getenv(name)?.takeIf { it.isNotBlank() }
        ?: (project.findProperty(name) as? String)?.takeIf { it.isNotBlank() }
        ?: localProps.getProperty(name)?.takeIf { it.isNotBlank() }
        ?: defaultValue
}

val uniffiRoot = rootProject.file("../../../build/mobile-uniffi/android")
val localJniLib = file("src/main/jniLibs/arm64-v8a/libopenmapzim_iroh.so")
val localUniffiKt = file("src/main/java/org/nosignalmesh/ffi/openmapzim_iroh.kt")

val worldBasemapOverride = (project.findProperty("worldBasemapPath") as? String)?.takeIf { it.isNotBlank() }
    ?: System.getenv("NOSIGNAL_WORLD_BASEMAP_PATH")?.takeIf { it.isNotBlank() }
val worldBasemapCandidates = buildList {
    if (worldBasemapOverride != null) {
        add(file(worldBasemapOverride))
    } else {
        add(rootProject.file("../../../dist/nosignal_basemap_world.zim"))
        add(rootProject.file("../../../../terrazim/dist/nosignal_basemap_world.zim"))
        add(rootProject.file("../../../dist/openmapzim_world_base.zim"))
        add(rootProject.file("../../../../terrazim/dist/openmapzim_world_base.zim"))
    }
}
val resolvedWorldBasemapFile = worldBasemapCandidates.firstOrNull { it.isFile }
val bundledBasemapAssetsDir = layout.buildDirectory.dir("generated/bundledBasemapAssets")

// Require explicit release signing config via environment variables or local.properties (never fallback to a personal keystore path)
val keystorePath = signingProp("NOSIGNAL_KEYSTORE_PATH")
val keystorePassword = signingProp("NOSIGNAL_KEYSTORE_PASSWORD")
val keyAliasProp = signingProp("NOSIGNAL_KEY_ALIAS", "nosignal")
val keyPasswordProp = signingProp("NOSIGNAL_KEY_PASSWORD", keystorePassword)
val unsignedReleaseRequested = (project.findProperty("unsignedRelease") as? String)
    ?.equals("true", ignoreCase = true) == true
val hasReleaseSigning = !unsignedReleaseRequested &&
    !keystorePath.isNullOrBlank() &&
    file(keystorePath).isFile &&
    !keystorePassword.isNullOrBlank() &&
    !keyAliasProp.isNullOrBlank() &&
    !keyPasswordProp.isNullOrBlank()

android {
    namespace = "org.nosignalmaps.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "org.nosignalmaps.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 10
        versionName = "0.1.3"

        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    flavorDimensions += "basemap"
    productFlavors {
        create("standard") {
            dimension = "basemap"
        }
        create("withWorldBasemap") {
            dimension = "basemap"
        }
    }

    sourceSets {
        getByName("main") {
            if (!localJniLib.exists() && file("${uniffiRoot}/jniLibs").exists()) {
                jniLibs.srcDir(file("${uniffiRoot}/jniLibs"))
            }
            if (!localUniffiKt.exists() && file("${uniffiRoot}/kotlin").exists()) {
                java.srcDir(file("${uniffiRoot}/kotlin"))
            }
        }
        getByName("withWorldBasemap") {
            assets.srcDir(bundledBasemapAssetsDir)
        }
    }

    androidResources {
        // ZIM tiles are already WebP/Zstd compressed; store uncompressed for fast AssetManager openFd & copy
        noCompress += "zim"
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    packaging {
        jniLibs {
            // Required for 16 KB page-size alignment and uncompressed .so mapping
            useLegacyPackaging = false
        }
        resources {
            excludes += setOf(
                "META-INF/LICENSE*",
                "META-INF/NOTICE*",
                "META-INF/AL2.0",
                "META-INF/LGPL2.1"
            )
        }
    }

    signingConfigs {
        create("release") {
            if (hasReleaseSigning) {
                storeFile = file(keystorePath!!)
                storePassword = keystorePassword
                keyAlias = keyAliasProp
                keyPassword = keyPasswordProp
                enableV2Signing = true
                enableV3Signing = true
            }
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
        }
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            }
        }
    }

    testOptions {
        unitTests {
            isReturnDefaultValues = true
        }
    }
}

dependencies {
    implementation(project(":capacitor-android"))
    implementation(project(":capacitor-filesystem"))
    implementation(project(":capacitor-share"))

    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.biometric:biometric:1.1.0")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("androidx.documentfile:documentfile:1.0.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")

    // UniFFI Kotlin JNA runtime (arm64-v8a slice filtered by abiFilters)
    implementation("net.java.dev.jna:jna:5.15.0@aar")

    // 100% offline QR scanner (ZERO Google Play Services / ZERO ML Kit)
    implementation("androidx.camera:camera-core:1.3.4")
    implementation("androidx.camera:camera-camera2:1.3.4")
    implementation("androidx.camera:camera-lifecycle:1.3.4")
    implementation("androidx.camera:camera-view:1.3.4")
    implementation("com.google.zxing:core:3.5.3")

    // JVM Unit Testing
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.8.1")
    testImplementation("org.json:json:20240303")
    testImplementation("net.java.dev.jna:jna:5.15.0")
}

val stageBundledWorldBasemap by tasks.registering {
    group = "nosignal"
    description = "Stages nosignal_basemap_world.zim (or legacy openmapzim_world_base.zim) into generated assets for the withWorldBasemap flavor."
    val outDirProvider = bundledBasemapAssetsDir
    if (resolvedWorldBasemapFile != null) {
        inputs.file(resolvedWorldBasemapFile)
    }
    outputs.dir(outDirProvider)

    doLast {
        val src = resolvedWorldBasemapFile
        if (src == null || !src.isFile) {
            val searched = worldBasemapCandidates.joinToString("\n  - ") { it.absolutePath }
            throw GradleException(
                "Missing bundled world basemap ZIM for withWorldBasemap flavor.\n" +
                    "Searched:\n  - $searched\n" +
                    "Pass -PworldBasemapPath=/path/to/nosignal_basemap_world.zim or set NOSIGNAL_WORLD_BASEMAP_PATH."
            )
        }
        val magic = ByteArray(4)
        val readCount = src.inputStream().use { it.read(magic) }
        if (readCount != 4 || !magic.contentEquals(byteArrayOf('Z'.code.toByte(), 'I'.code.toByte(), 'M'.code.toByte(), 4))) {
            throw GradleException(
                "Invalid OpenZIM magic header in ${src.absolutePath} (expected ZIM\\x04)."
            )
        }
        val outFile = outDirProvider.get().asFile.resolve("bundled_zims/nosignal_basemap_world.zim")
        outFile.parentFile.mkdirs()
        src.copyTo(outFile, overwrite = true)
        logger.lifecycle(
            "Staged bundled world basemap: ${src.absolutePath} -> ${outFile.absolutePath} (${outFile.length()} B)"
        )
    }
}

tasks.configureEach {
    if (
        name.contains("WithWorldBasemap", ignoreCase = true) &&
        (name.contains("assets", ignoreCase = true) || name.contains("lint", ignoreCase = true))
    ) {
        dependsOn(stageBundledWorldBasemap)
    }
}

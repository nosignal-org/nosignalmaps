import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Optional TAK.gov atak-gradle-takdev plugin when building with TAK SDK / TAK.gov signing
// apply(plugin = "atak-takdev-plugin")

val localProps = Properties().apply {
    val file = rootProject.file("local.properties")
    if (file.exists()) {
        file.inputStream().use { load(it) }
    }
}

val takApiVersion = providers.gradleProperty("takApiVersion").orElse("5.3.0").get()

android {
    namespace = "com.terrazim.atak"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.terrazim.atak"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "0.1.0"

        ndk {
            // ATAK 5.x EUDs and modern Android devices standardize on 64-bit ARM
            abiFilters += "arm64-v8a"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
        // Required for ATAK release ProGuard/R8 builds so Kotlin SAM lambdas survive obfuscation
        freeCompilerArgs += "-Xsam-conversions=class"
    }

    buildFeatures {
        buildConfig = true
    }

    bundle {
        storeArchive {
            // Required by TAK.gov plugin packaging / inner signing verification
            enable = false
        }
    }

    packaging {
        jniLibs {
            // Required for 16 KB page-size alignment on Android 15+ and direct mmap reads of .zim archives
            useLegacyPackaging = false
        }
        resources {
            excludes += setOf(
                "META-INF/DEPENDENCIES",
                "META-INF/LICENSE",
                "META-INF/LICENSE.txt",
                "META-INF/NOTICE",
                "META-INF/NOTICE.txt"
            )
        }
    }

    // TAK.gov atak-gradle-takdev signing & flavor configuration block
    // Accepts Gradle -P properties, local.properties, or environment variables (never commit secrets).
    signingConfigs {
        create("takgov") {
            val keystorePath = providers.gradleProperty("takDebugKeystore").orNull
                ?: localProps.getProperty("takDebugKeystore")
                ?: System.getenv("TAK_KEYSTORE_PATH")
            if (!keystorePath.isNullOrBlank()) {
                storeFile = file(keystorePath)
                storePassword = providers.gradleProperty("takDebugKeystorePassword").orNull
                    ?: localProps.getProperty("takDebugKeystorePassword")
                    ?: System.getenv("TAK_KEYSTORE_PASSWORD")
                    ?: "android"
                keyAlias = providers.gradleProperty("takDebugKeyAlias").orNull
                    ?: localProps.getProperty("takDebugKeyAlias")
                    ?: System.getenv("TAK_KEY_ALIAS")
                    ?: "androiddebugkey"
                keyPassword = providers.gradleProperty("takDebugKeyPassword").orNull
                    ?: localProps.getProperty("takDebugKeyPassword")
                    ?: System.getenv("TAK_KEY_PASSWORD")
                    ?: "android"
            }
        }
    }

    flavorDimensions += "application"
    productFlavors {
        create("civ") {
            dimension = "application"
            applicationIdSuffix = ".civ"
            manifestPlaceholders["atakApiVersion"] = "com.atakmap.app@$takApiVersion.CIV"
            buildConfigField("String", "TAK_PLUGIN_API", "\"com.atakmap.app@$takApiVersion.CIV\"")
        }
        create("mil") {
            dimension = "application"
            applicationIdSuffix = ".mil"
            manifestPlaceholders["atakApiVersion"] = "com.atakmap.app@$takApiVersion.MIL"
            buildConfigField("String", "TAK_PLUGIN_API", "\"com.atakmap.app@$takApiVersion.MIL\"")
        }
    }

    buildTypes {
        debug {
            isMinifyEnabled = false
            val ks = signingConfigs.findByName("takgov")
            if (ks?.storeFile != null) {
                signingConfig = ks
            }
        }
        release {
            isMinifyEnabled = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
            // Production APKs uploaded to TAK.gov Third-Party Signing Pipeline are re-signed with TAK.gov release certs
            val ks = signingConfigs.findByName("takgov")
            if (ks?.storeFile != null) {
                signingConfig = ks
            }
        }
    }
}

dependencies {
    implementation(project(":elevation-core"))

    // Official Kiwix Android AAR on Maven Central providing org.kiwix.libzim.* JNI bindings
    // (Archive, Entry, Item, Blob) and 16 KB (0x4000) ELF page-aligned arm64-v8a native libs.
    implementation("org.kiwix:libkiwix:2.7.0")

    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.webkit:webkit:1.11.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")

    // ATAK SDK compileOnly dependency (provided at runtime by host ATAK APK via atak-gradle-takdev).
    // Supports -PatakSdkDir=<dir> / ATAK_SDK_DIR env var, plugins/atak-terrazim/libs/main.jar, or app/libs/main.jar.
    val sdkDirProp = providers.gradleProperty("atakSdkDir")
        .orElse(localProps.getProperty("atakSdkDir") ?: System.getenv("ATAK_SDK_DIR") ?: "")
        .get()
    val atakSdkJar = listOfNotNull(
        sdkDirProp.takeIf { it.isNotBlank() }?.let { file("$it/main.jar") },
        rootProject.file("libs/main.jar"),
        project.file("libs/main.jar")
    ).firstOrNull { it.isFile }
    if (atakSdkJar != null) {
        compileOnly(files(atakSdkJar))
    }
}

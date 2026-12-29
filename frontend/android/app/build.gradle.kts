import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("kotlin-android")
    // The Flutter Gradle Plugin must be applied after the Android and
    // Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Google services (Firebase push). The plugin fails the whole build when android/app/google-services.json is missing,
// and that file is gitignored, so it is applied only when the file is there (CI writes it from a secret when one is
// set). Without it the app builds and runs with push notifications off: main.dart already catches the missing config.
if (file("google-services.json").exists()) {
    apply(plugin = "com.google.gms.google-services")
}

// Release signing: android/key.properties is written by CI (release-components.yml) from secrets and is gitignored.
// Updates only install over an existing app when signed with the SAME key, so keep this keystore safe.
val keyProps = Properties().apply {
    val f = rootProject.file("key.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.example.pai_mobile"
    compileSdk = 37
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
        isCoreLibraryDesugaringEnabled = true 
    }

    defaultConfig {
        applicationId = "com.example.pai_mobile"
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName

        // host JNI lib
        externalNativeBuild {
            cmake {
                // Kotlin DSL: method call with parentheses, comma-separated.
                cppFlags("-std=c++17", "-fexceptions")
            }
        }

        ndk {
            abiFilters += listOf("arm64-v8a", "armeabi-v7a", "x86_64")
        }
    }

    externalNativeBuild {
        cmake {
            // `path` is File? — wrap in file(...) explicitly.
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    // `packagingOptions` was deprecated in AGP 8; the new name is `packaging`.
    packaging {
        jniLibs {
            useLegacyPackaging = true
        }
    }

    sourceSets {
        // `main` on the container isn't callable in Kotlin DSL —
        // resolve it by name.
        getByName("main") {
            // `srcDir` (singular) accepts a path string.
            jniLibs.srcDir("src/main/jniLibs")
        }
    }

    signingConfigs {
        if (keyProps.isNotEmpty()) {
            create("release") {
                storeFile = file(keyProps.getProperty("storeFile"))
                storePassword = keyProps.getProperty("storePassword")
                keyAlias = keyProps.getProperty("keyAlias")
                keyPassword = keyProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            // Real release key when key.properties exists (CI); local builds fall back to debug signing and
            // cannot update an installed release build.
            signingConfig = if (keyProps.isNotEmpty()) signingConfigs.getByName("release")
                            else signingConfigs.getByName("debug")
            // R8 would rename/strip the classes downloaded plugins are compiled against: keep them (see the file).
            proguardFiles("proguard-rules.pro")
        }
    }
}

// Migrated from `android.kotlinOptions { jvmTarget = ... }`, which is
// deprecated. Equivalent, but uses the typed enum.
kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

flutter {
    source = "../.."
}

dependencies {
    coreLibraryDesugaring("com.android.tools:desugar_jdk_libs:2.1.4") 
    implementation(platform("com.google.firebase:firebase-bom:35.2.0"))
    implementation("com.google.firebase:firebase-analytics")
    implementation(project(":plugin-api"))
    // The system's own "turn on Location" box (LocationSwitch.kt); a phone without Play services gets the settings page.
    implementation("com.google.android.gms:play-services-location:21.3.0")

    // JVM unit tests (./gradlew :app:testDebugUnitTest): native result handling (src/test/kotlin/.../NativeResultsTest.kt).
    // The Android SDK's org.json is stubbed in unit tests, so the real library is added for them.
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
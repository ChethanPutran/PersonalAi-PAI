import java.util.Properties
import java.security.MessageDigest
import java.util.zip.ZipFile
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

// Speech recognition on the phone (lib/services/voice/device): Moonshine's C library, called from Dart over FFI.
// Its AAR is not an ordinary dependency: it brings its own small libonnxruntime.so, and the wake word's onnxruntime plugin
// brings another under the same name that is not interchangeable with it. So the two libraries are taken out of the AAR and
// Moonshine's runtime gets a name of its own (same length, so it can be replaced inside the files).
val moonshine: Configuration by configurations.creating { isTransitive = false }

abstract class MoonshineLibs : DefaultTask() {
    @get:InputFiles @get:PathSensitive(PathSensitivity.NONE)
    abstract val aar: ConfigurableFileCollection

    @get:Input
    abstract val sha256: Property<String>

    @get:OutputDirectory
    abstract val out: DirectoryProperty

    @TaskAction
    fun extract() {
        val oldName = "libonnxruntime.so"
        val newName = "libmoonshineor.so"
        val file = aar.singleFile
        val actual = MessageDigest.getInstance("SHA-256").digest(file.readBytes()).joinToString("") { "%02x".format(it) }
        check(actual == sha256.get()) { "moonshine-voice AAR has SHA-256 $actual, expected ${sha256.get()}" }
        val latin1 = Charsets.ISO_8859_1 // one character per byte, so the bytes come back unchanged
        ZipFile(file).use { zip ->
            for (abi in listOf("arm64-v8a", "armeabi-v7a", "x86_64")) {
                val dir = out.get().dir(abi).asFile.apply { mkdirs() }
                for (lib in listOf("libmoonshine.so", oldName)) {
                    val entry = checkNotNull(zip.getEntry("jni/$abi/$lib")) { "$lib for $abi is not in the AAR" }
                    val text = String(zip.getInputStream(entry).readBytes(), latin1)
                    check(oldName in text) { "$lib for $abi does not name $oldName" }
                    File(dir, if (lib == oldName) newName else lib).writeBytes(text.replace(oldName, newName).toByteArray(latin1))
                }
            }
        }
    }
}

val moonshineLibs = tasks.register<MoonshineLibs>("moonshineLibs") {
    aar.from(moonshine)
    sha256 = "65282ac1a1381ee99ecf1190f9059c9ef41684e8afb3fea90db8ca150865b52d"
}

androidComponents {
    onVariants { it.sources.jniLibs?.addGeneratedSourceDirectory(moonshineLibs, MoonshineLibs::out) }
}

dependencies {
    moonshine("ai.moonshine:moonshine-voice:0.1.6@aar")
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
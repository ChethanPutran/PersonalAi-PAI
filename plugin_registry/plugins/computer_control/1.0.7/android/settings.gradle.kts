pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
    plugins {
        id("com.android.library") version "8.6.0"
        id("org.jetbrains.kotlin.android") version "1.9.24"
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.PREFER_SETTINGS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "computer_control_android-kotlin"

include(":plugin-api")
// plugin-api lives in plugin_registry/interface/kotlin: plugin_registry/plugins/<id>/<version>/android -> 4 levels up to plugin_registry.
project(":plugin-api").projectDir = file("../../../../interface/kotlin")

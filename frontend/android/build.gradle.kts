allprojects {
    repositories {
        google()
        mavenCentral()
    }
}

plugins {
  // Add the dependency for the Google services Gradle plugin
  id("com.google.gms.google-services") version "4.6.0" apply false

}
val newBuildDir: Directory =
    rootProject.layout.buildDirectory
        .dir("../../build")
        .get()
rootProject.layout.buildDirectory.value(newBuildDir)

subprojects {
    val newSubprojectBuildDir: Directory = newBuildDir.dir(project.name)
    project.layout.buildDirectory.value(newSubprojectBuildDir)
}
// Some plugins pin an old compileSdk (flutter_pcm_sound: 33) that their own
// androidx dependencies reject; compile every Android library against 37.
// Must be registered before evaluationDependsOn forces evaluation.
subprojects {
    // afterEvaluate: a plugin's own android { compileSdk = 33 } runs after the
    // plugin is applied and would override a value set in withPlugin.
    afterEvaluate {
        if (plugins.hasPlugin("com.android.library")) {
            extensions.configure<com.android.build.api.dsl.LibraryExtension> {
                compileSdk = 37
            }
        }
    }
}
subprojects {
    project.evaluationDependsOn(":app")
}

tasks.register<Delete>("clean") {
    delete(rootProject.layout.buildDirectory)
}

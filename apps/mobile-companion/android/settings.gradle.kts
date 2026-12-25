pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.PREFER_SETTINGS)
    repositories {
        google()
        mavenCentral()
        maven { url = uri("https://jitpack.io") }
    }
}

rootProject.name = "NoSignalMapsAndroid"
include(":app")
include(":capacitor-android")
project(":capacitor-android").projectDir = file("../node_modules/@capacitor/android/capacitor")
include(":capacitor-filesystem")
project(":capacitor-filesystem").projectDir = file("../node_modules/@capacitor/filesystem/android")
include(":capacitor-share")
project(":capacitor-share").projectDir = file("../node_modules/@capacitor/share/android")

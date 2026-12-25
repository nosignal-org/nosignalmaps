pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        maven {
            url = uri("https://jitpack.io")
        }
        // TAK.gov / third-party TAK SDK repository (credentials provided via local.properties or CI env)
        val takUser = providers.gradleProperty("takrepo.user").orElse(System.getenv("TAKREPO_USER") ?: "").get()
        val takPass = providers.gradleProperty("takrepo.password").orElse(System.getenv("TAKREPO_PASSWORD") ?: "").get()
        if (takUser.isNotBlank() && takPass.isNotBlank()) {
            maven {
                name = "TakGovRepo"
                url = uri(providers.gradleProperty("takrepo.url").orElse("https://artifacts.tak.gov/artifactory/maven").get())
                credentials {
                    username = takUser
                    password = takPass
                }
            }
        }
    }
}

rootProject.name = "atak-terrazim"
include(":elevation-core")
include(":app")

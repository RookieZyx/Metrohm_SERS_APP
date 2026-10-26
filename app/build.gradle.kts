plugins {
    id("com.android.application")
    id("com.chaquo.python")
}

android {
    namespace = "ch.sers.android"
    compileSdk = 36

    defaultConfig {
        applicationId = "ch.sers.android"
        minSdk = 29
        targetSdk = 36
        versionCode = 1
        versionName = "0.0.5-m5"
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    buildFeatures { buildConfig = true }

    // web/ is the single copy of the UI: copied into the APK as assets/web/.
    sourceSets {
        getByName("main") { assets.directories.add(layout.buildDirectory.dir("generated/webAssets").get().asFile.path) }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

chaquopy {
    defaultConfig {
        version = "3.11"
        buildPython(rootDir.resolve(".venv/bin/python").path)
        pip {
            install("numpy")
            install("pyserial")
        }
    }
    sourceSets {
        getByName("main") { srcDir("../python") }
    }
}

val copyWebAssets by tasks.registering(Sync::class) {
    from(rootDir.resolve("web"))
    into(layout.buildDirectory.dir("generated/webAssets/web"))
}
tasks.matching { it.name.startsWith("merge") && it.name.endsWith("Assets") }
    .configureEach { dependsOn(copyWebAssets) }

dependencies {
    implementation("androidx.webkit:webkit:1.18.0")
    implementation("androidx.core:core:1.16.0") // FileProvider (share / export)
}

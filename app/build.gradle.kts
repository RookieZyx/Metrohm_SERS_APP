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
        versionName = "0.0.1-m0"
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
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

dependencies {
    implementation("androidx.webkit:webkit:1.18.0")
}

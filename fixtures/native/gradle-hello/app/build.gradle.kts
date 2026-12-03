plugins {
    id("com.android.application")
}

android {
    namespace = "org.droidlab.gradlehello"
    compileSdk = 35

    defaultConfig {
        applicationId = "org.droidlab.gradlehello"
        minSdk = 23
        targetSdk = 35
        versionCode = 1
        versionName = "1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
}

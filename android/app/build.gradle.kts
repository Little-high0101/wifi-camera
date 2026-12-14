// 说明：本机 Gradle 不可用（native-platform.dll 加载失败），实际构建走仓库根目录的
// build_apk.py（aapt2 + javac + d8 + zipalign + apksigner）。本文件仅保持 IDE 配置一致：
// 纯平台组件（无 AndroidX / Material 依赖），Java 源码位于 src/main/java/com/wificam/bridge/。
plugins {
    id("com.android.application")
}

android {
    namespace = "com.wificam.bridge"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.wificam.bridge"
        minSdk = 26          // Android 8.0；鸿蒙 4.2 底层为 Android 12 水平
        targetSdk = 34
        versionCode = 1
        versionName = "1.0.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

dependencies {
    // 纯平台组件：不引入 AndroidX / Material
}

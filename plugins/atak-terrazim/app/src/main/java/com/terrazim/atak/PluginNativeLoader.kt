package com.terrazim.atak

import android.content.Context
import android.os.Build
import java.io.File

/**
 * Plugin-local native library loader following ATAK SDK `plugintemplate` requirements and
 * Android 15+ 16 KB page alignment (`useLegacyPackaging = false`).
 *
 * Must live inside the plugin's own package/classloader so `System.load(...)` binds JNI symbols
 * inside the host ATAK process. When `extractNativeLibs=false` (`useLegacyPackaging = false`),
 * Android keeps 16 KB-aligned `.so` libraries uncompressed inside the APK rather than extracting
 * them to `nativeLibraryDir`, so this loader tries `nativeLibraryDir` first and then loads
 * directly via `${sourceDir}!/lib/<abi>/<lib>.so`.
 */
object PluginNativeLoader {

    @Volatile
    private var nativeLibDir: String? = null

    @Volatile
    private var apkSourceDir: String? = null

    @Synchronized
    fun init(context: Context) {
        if (nativeLibDir == null || apkSourceDir == null) {
            val appInfo = context.packageManager.getApplicationInfo(context.packageName, 0)
            nativeLibDir = appInfo.nativeLibraryDir
            apkSourceDir = appInfo.sourceDir
        }
    }

    fun loadLibrary(name: String) {
        val dir = nativeLibDir
        val sourceDir = apkSourceDir
        if (dir == null && sourceDir == null) {
            throw IllegalStateException("PluginNativeLoader.init(context) must be called first")
        }

        val mapped = System.mapLibraryName(name)
        if (dir != null) {
            val extracted = File(dir, mapped)
            if (extracted.isFile) {
                System.load(extracted.absolutePath)
                return
            }
        }

        if (sourceDir != null) {
            val abis = (Build.SUPPORTED_64_BIT_ABIS.toList() + Build.SUPPORTED_ABIS.toList())
                .distinct()
                .ifEmpty { listOf("arm64-v8a") }
            var lastErr: UnsatisfiedLinkError? = null
            for (abi in abis) {
                val apkLibPath = "$sourceDir!/lib/$abi/$mapped"
                try {
                    System.load(apkLibPath)
                    return
                } catch (err: UnsatisfiedLinkError) {
                    lastErr = err
                }
            }
            if (lastErr != null) {
                throw lastErr
            }
        }

        throw UnsatisfiedLinkError("Unable to load native library $mapped from plugin APK or nativeLibraryDir")
    }
}

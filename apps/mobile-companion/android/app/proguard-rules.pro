# UniFFI + JNA native bindings (libopenmapzim_iroh.so)
-keep class com.sun.jna.** { *; }
-keep class * implements com.sun.jna.** { *; }
-keepclassmembers class * extends com.sun.jna.Structure {
    public <fields>;
    public <methods>;
}
-keep class org.nosignalmesh.ffi.** { *; }
-keepclassmembers class org.nosignalmaps.app.NoSignalMeshBridge {
    private static native void nativeInitAndroidContext(android.content.Context);
}
-dontwarn com.sun.jna.**
-dontwarn java.awt.**
-dontwarn org.nosignalmesh.ffi.**

# Capacitor bridge & plugins
-keep @com.getcapacitor.annotation.CapacitorPlugin class * { *; }
-keepclassmembers class * {
    @com.getcapacitor.PluginMethod <methods>;
    @com.getcapacitor.annotation.ActivityCallback <methods>;
    @com.getcapacitor.annotation.PermissionCallback <methods>;
}
-keep class com.getcapacitor.** { *; }
-keep class com.capacitorjs.** { *; }
-keep class org.nosignalmaps.app.** { *; }

# AndroidX CameraX & WorkManager
-keep class androidx.camera.** { *; }
-keep class * extends androidx.work.ListenableWorker {
    public <init>(android.content.Context, androidx.work.WorkerParameters);
}

# Pure-Java ZXing QR core
-keep class com.google.zxing.** { *; }

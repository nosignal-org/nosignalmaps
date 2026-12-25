# TAK.gov Release ProGuard/R8 Rules for TerraZIM ATAK Plugin
# Aligned with ATAK CIV 5.5+ SDK proguard-gradle.txt / proguard-gradle-repackage.txt
-dontskipnonpubliclibraryclasses
-dontshrink
-dontoptimize
-repackageclasses atakplugin.terrazim

-renamesourcefileattribute SourceFile
-keepattributes SourceFile,LineNumberTable,Exceptions,InnerClasses,Signature,EnclosingMethod,*Annotation*

-keep class com.terrazim.atak.** { *; }
-keep class * implements gov.tak.api.plugin.IPlugin {
    public <init>(...);
}
-keep class * extends com.atak.plugins.impl.AbstractPluginTool { *; }
-keepclassmembers class com.terrazim.atak.TerraZimDropDownReceiver$AtakBridge {
    @android.webkit.JavascriptInterface <methods>;
}
-keep class org.kiwix.libzim.** { *; }
-keep class org.kiwix.libkiwix.** { *; }
-keepclasseswithmembernames class * {
    native <methods>;
}
-keep class * implements android.os.Parcelable {
    public static final android.os.Parcelable$Creator *;
}
-keepclassmembers class **.R$* {
    public static <fields>;
}
-keepclassmembers enum * {
    public static **[] values();
    public static ** valueOf(java.lang.String);
}
-keep,allowobfuscation @interface gov.tak.api.annotation.DontObfuscate
-keep @gov.tak.api.annotation.DontObfuscate class * { *; }
-keepclassmembers class * {
    @gov.tak.api.annotation.DontObfuscate *;
}
-keep class module-info

# Host ATAK API classes are compileOnly and provided by the host ATAK APK at runtime
-dontwarn com.atakmap.**
-dontwarn com.atak.plugins.**
-dontwarn gov.tak.**

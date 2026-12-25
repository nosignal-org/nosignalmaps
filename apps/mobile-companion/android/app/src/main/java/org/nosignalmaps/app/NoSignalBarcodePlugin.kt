package org.nosignalmaps.app

import android.Manifest
import android.app.Activity
import android.content.Intent
import androidx.activity.result.ActivityResult
import com.getcapacitor.JSObject
import com.getcapacitor.PermissionState
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.ActivityCallback
import com.getcapacitor.annotation.CapacitorPlugin
import com.getcapacitor.annotation.Permission
import com.getcapacitor.annotation.PermissionCallback
import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.common.BitMatrix
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import com.google.zxing.qrcode.QRCodeWriter

/**
 * 100% offline QR scanner Capacitor plugin backed by AndroidX CameraX + pure-Java `zxing:core`
 * (ZERO Google Play Services / ZERO ML Kit).
 */
@CapacitorPlugin(
    name = "NoSignalBarcode",
    permissions = [
        Permission(
            alias = "camera",
            strings = [Manifest.permission.CAMERA]
        )
    ]
)
class NoSignalBarcodePlugin : Plugin() {

    @PluginMethod
    fun scanQrTicket(call: PluginCall) {
        if (getPermissionState("camera") != PermissionState.GRANTED) {
            requestPermissionForAlias("camera", call, "onCameraPermissionResult")
            return
        }
        launchScanner(call)
    }

    @PermissionCallback
    private fun onCameraPermissionResult(call: PluginCall) {
        if (getPermissionState("camera") != PermissionState.GRANTED) {
            call.reject("Camera permission denied", "PERMISSION_DENIED")
            return
        }
        launchScanner(call)
    }

    private fun launchScanner(call: PluginCall) {
        val intent = Intent(context, QrScannerActivity::class.java)
        startActivityForResult(call, intent, "onQrScanResult")
    }

    @ActivityCallback
    private fun onQrScanResult(call: PluginCall?, result: ActivityResult) {
        if (call == null) return
        if (result.resultCode == Activity.RESULT_OK) {
            val rawValue = result.data?.getStringExtra(QrScannerActivity.EXTRA_QR_VALUE)
            if (!rawValue.isNullOrBlank()) {
                call.resolve(JSObject().put("rawValue", rawValue))
            } else {
                call.reject("QR scan returned empty payload", "SCAN_EMPTY")
            }
        } else {
            call.reject("QR scan cancelled", "SCAN_CANCELLED")
        }
    }

    /**
     * Pure-JVM ZXing QR decode/encode helpers used by both [QrScannerActivity] and offline JVM tests.
     */
    object OfflineQrCodec {
        private val decodeHints: Map<DecodeHintType, Any> = mapOf(
            DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
            DecodeHintType.TRY_HARDER to true,
            DecodeHintType.CHARACTER_SET to "UTF-8"
        )

        fun decodeYuvLuminance(yuv: ByteArray, width: Int, height: Int): String? {
            if (width <= 0 || height <= 0 || yuv.size < width * height) return null
            val source = PlanarYUVLuminanceSource(yuv, width, height, 0, 0, width, height, false)
            val bitmap = BinaryBitmap(HybridBinarizer(source))
            return runCatching { QRCodeReader().decode(bitmap, decodeHints).text }.getOrNull()
        }

        fun encodeQrMatrix(content: String, sizePx: Int = 360): BitMatrix {
            return QRCodeWriter().encode(content, BarcodeFormat.QR_CODE, sizePx, sizePx)
        }

        fun decodeBitMatrix(matrix: BitMatrix): String? {
            val w = matrix.width
            val h = matrix.height
            val pixels = IntArray(w * h)
            for (y in 0 until h) {
                val offset = y * w
                for (x in 0 until w) {
                    pixels[offset + x] = if (matrix.get(x, y)) 0xFF000000.toInt() else 0xFFFFFFFF.toInt()
                }
            }
            val source = RGBLuminanceSource(w, h, pixels)
            val bitmap = BinaryBitmap(HybridBinarizer(source))
            return runCatching { QRCodeReader().decode(bitmap, decodeHints).text }.getOrNull()
        }
    }
}

package org.nosignalmaps.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * AND-13: Verifies 100% offline ZXing `QRCodeReader` recovery across inline (~180 B),
 * manifest-pivot (~280 B), max-budget (520 B, V1–V15), legacy `terrazim://`, and `WIFI:` QRs.
 */
class OfflineQrDecodeTest {

    @Test
    fun decodesMissionAndWifiQrsAcrossBudgetTiers() {
        val inlineUri = "nosignalmaps://m?v=1&d=" + "A".repeat(157)
        assertEquals(180, inlineUri.length)

        val manifestPivotUri = "nosignalmaps://m?v=1&d=" + "B".repeat(257)
        assertEquals(280, manifestPivotUri.length)

        val maxCapUri = "nosignalmaps://m?v=1&d=" + "C".repeat(497)
        assertEquals(520, maxCapUri.length)

        val legacyUri = "terrazim://m?v=1&d=eJxLzs8tKEotLsjPSVUoSi0uyS9KBQBT8wfA"
        val wifiQr = NoSignalDropHotspotManager.formatWifiQrString(
            ssid = "NoSignalDrop_XP10",
            password = "FieldDrop!2026",
            security = "WPA2"
        )

        val payloads = listOf(inlineUri, manifestPivotUri, maxCapUri, legacyUri, wifiQr)
        for (payload in payloads) {
            val matrix = NoSignalBarcodePlugin.OfflineQrCodec.encodeQrMatrix(payload, sizePx = 420)
            val decodedFromMatrix = NoSignalBarcodePlugin.OfflineQrCodec.decodeBitMatrix(matrix)
            assertEquals("BitMatrix decode mismatch for len=${payload.length}", payload, decodedFromMatrix)

            // Also verify YUV luminance pipeline used by live CameraX ImageAnalysis frames
            val w = matrix.width
            val h = matrix.height
            val yPlane = ByteArray(w * h)
            for (y in 0 until h) {
                val row = y * w
                for (x in 0 until w) {
                    yPlane[row + x] = if (matrix.get(x, y)) 16.toByte() else 235.toByte()
                }
            }
            val decodedFromYuv = NoSignalBarcodePlugin.OfflineQrCodec.decodeYuvLuminance(yPlane, w, h)
            assertEquals("YUV decode mismatch for len=${payload.length}", payload, decodedFromYuv)
            assertTrue(payload.length <= 520)
        }
    }
}

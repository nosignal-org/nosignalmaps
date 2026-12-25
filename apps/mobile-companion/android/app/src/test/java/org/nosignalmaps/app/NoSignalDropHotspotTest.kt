package org.nosignalmaps.app

import android.Manifest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * AND-12: Verifies LocalOnlyHotspot runtime permission branching (API 31–32 vs API 33+),
 * stock-camera `WIFI:` QR escaping, and idle/battery power guardrails.
 */
class NoSignalDropHotspotTest {

    @Test
    fun permissionBranchingMatchesApiLevel() {
        assertEquals(
            Manifest.permission.NEARBY_WIFI_DEVICES,
            NoSignalDropHotspotManager.requiredHotspotPermission(33)
        )
        assertEquals(
            Manifest.permission.NEARBY_WIFI_DEVICES,
            NoSignalDropHotspotManager.requiredHotspotPermission(34)
        )
        assertEquals(
            Manifest.permission.ACCESS_FINE_LOCATION,
            NoSignalDropHotspotManager.requiredHotspotPermission(32)
        )
        assertEquals(
            Manifest.permission.ACCESS_FINE_LOCATION,
            NoSignalDropHotspotManager.requiredHotspotPermission(31)
        )
        assertEquals(
            Manifest.permission.ACCESS_FINE_LOCATION,
            NoSignalDropHotspotManager.requiredHotspotPermission(26)
        )
    }

    @Test
    fun escapesWifiQrSpecialCharactersAndSupportsOpenNetwork() {
        val qr = NoSignalDropHotspotManager.formatWifiQrString(
            ssid = "NoSignal;Drop:1,2\\3",
            password = "pass;word:99,0\\x",
            security = "WPA2"
        )
        assertEquals(
            "WIFI:T:WPA2;S:NoSignal\\;Drop\\:1\\,2\\\\3;P:pass\\;word\\:99\\,0\\\\x;;",
            qr
        )

        val openQr = NoSignalDropHotspotManager.formatWifiQrString(
            ssid = "FieldDrop",
            password = "",
            security = "nopass"
        )
        assertEquals("WIFI:T:nopass;S:FieldDrop;;", openQr)
    }

    @Test
    fun enforces600sIdleAnd20PctUnpluggedGuardrails() {
        val ok = NoSignalDropHotspotManager.evaluateGuardrails(
            idleSeconds = 120L,
            batteryPct = 55,
            isCharging = false
        )
        assertTrue(ok.allowSeeding)
        assertFalse(ok.shouldStop)

        val idleStop = NoSignalDropHotspotManager.evaluateGuardrails(
            idleSeconds = 600L,
            batteryPct = 80,
            isCharging = true
        )
        assertFalse(idleStop.allowSeeding)
        assertTrue(idleStop.shouldStop)
        assertTrue("idle_timeout_600s" in idleStop.reasons)

        val lowBattStop = NoSignalDropHotspotManager.evaluateGuardrails(
            idleSeconds = 10L,
            batteryPct = 19,
            isCharging = false
        )
        assertFalse(lowBattStop.allowSeeding)
        assertTrue(lowBattStop.shouldStop)
        assertTrue("low_battery_under_20pct" in lowBattStop.reasons)

        val lowBattCharging = NoSignalDropHotspotManager.evaluateGuardrails(
            idleSeconds = 10L,
            batteryPct = 15,
            isCharging = true
        )
        assertTrue(lowBattCharging.allowSeeding)
        assertFalse(lowBattCharging.shouldStop)
        assertTrue("low_battery_charging" in lowBattCharging.warnings)
    }
}

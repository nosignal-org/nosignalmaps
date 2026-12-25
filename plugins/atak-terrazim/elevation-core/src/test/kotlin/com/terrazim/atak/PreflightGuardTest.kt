package com.terrazim.atak

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class PreflightGuardTest {

    @Test
    fun testBuildEstimateAndSlicePayloadsIncludeLayersAndAreaMode() {
        val layers = listOf(
            PreflightLayerSpec(id = "terrain_base"),
            PreflightLayerSpec(id = "terrain_uhd", maxZoom = 17, paceRings = listOf("P"))
        )
        val bbox = doubleArrayOf(-119.62, 37.70, -119.50, 37.78)
        val estJson = PreflightGuard.buildEstimateRequestJson(
            areaMode = "current_view",
            bbox = bbox,
            layers = layers,
            maxZoom = 17
        )
        assertEquals("current_view", estJson.getString("area_mode"))
        assertEquals(2, estJson.getJSONArray("layers").length())
        assertEquals("terrain_uhd", estJson.getJSONArray("layers").getJSONObject(1).getString("id"))

        val sliceJson = PreflightGuard.buildSliceRequestJson(
            missionName = "Yosemite Ops",
            areaMode = "pace_polygon",
            bbox = bbox,
            layers = layers,
            maxZoom = 17
        )
        assertEquals("pace_polygon", sliceJson.getString("area_mode"))
        assertEquals("Yosemite Ops", sliceJson.getString("mission_name"))
        assertEquals(2, sliceJson.getJSONArray("layers").length())
    }

    @Test
    fun testParseEstimateJsonAndEvaluateCapacityHardBlockAndFat32() {
        val raw = """
            {
              "schema": "nosignalmaps.mission-estimate.v1",
              "area_mode": "full_region",
              "area_km2": 150000.0,
              "total_bytes": 4850000000,
              "estimated_zip_bytes": 4800000000,
              "max_single_layer_bytes": 4850000000,
              "dedup_saved_bytes": 0,
              "warnings": [{"code": "fat32_single_file_risk", "severity": "critical"}]
            }
        """.trimIndent()
        val est = PreflightGuard.parseEstimateResponseJson(raw)
        assertEquals("full_region", est.areaMode)
        assertTrue("fat32_single_file_risk" in est.warningCodes)

        val fat32Verdict = PreflightGuard.evaluate(
            estimate = est,
            storage = PreflightStorageSnapshot(
                availableBytes = 30_000_000_000L,
                totalBytes = 64_000_000_000L,
                isFat32 = true,
                volumeLabel = "SD Card"
            ),
            network = PreflightNetworkSnapshot(connectionType = "wifi", isMetered = false)
        )
        assertEquals(CapacityStatus.HARD_BLOCK, fat32Verdict.capacityStatus)
        assertFalse(fat32Verdict.canProceedImmediately)

        val lowDiskEst = PreflightEstimateResult(
            areaMode = "current_view",
            areaKm2 = 50.0,
            totalBytes = 400_000_000L,
            estimatedZipBytes = 400_000_000L,
            maxSingleLayerBytes = 300_000_000L,
            dedupSavedBytes = 0L,
            warningCodes = emptyList()
        )
        val lowDiskVerdict = PreflightGuard.evaluate(
            estimate = lowDiskEst,
            storage = PreflightStorageSnapshot(availableBytes = 600_000_000L, totalBytes = 64_000_000_000L),
            network = PreflightNetworkSnapshot(connectionType = "wifi", isMetered = false)
        )
        assertEquals(CapacityStatus.HARD_BLOCK, lowDiskVerdict.capacityStatus)
        assertFalse(lowDiskVerdict.canProceedImmediately)
    }

    @Test
    fun testCellularGuardrailsAndLanExemption() {
        val est300Mb = PreflightEstimateResult(
            areaMode = "pace",
            areaKm2 = 200.0,
            totalBytes = 310_000_000L,
            estimatedZipBytes = 310_000_000L,
            maxSingleLayerBytes = 200_000_000L,
            dedupSavedBytes = 15_000_000L,
            warningCodes = emptyList()
        )
        val plentyStorage = PreflightStorageSnapshot(
            availableBytes = 20_000_000_000L,
            totalBytes = 64_000_000_000L
        )

        val cellularBlocked = PreflightGuard.evaluate(
            estimate = est300Mb,
            storage = plentyStorage,
            network = PreflightNetworkSnapshot(connectionType = "cellular", isMetered = true),
            allowMeteredOverride = false
        )
        assertEquals(CellularTier.TIER_2_BLOCKING_CONFIRM, cellularBlocked.cellularTier)
        assertFalse(cellularBlocked.canProceedImmediately)
        assertTrue(cellularBlocked.requiresWifiRecommended)

        val cellularOverridden = PreflightGuard.evaluate(
            estimate = est300Mb,
            storage = plentyStorage,
            network = PreflightNetworkSnapshot(connectionType = "cellular", isMetered = true),
            allowMeteredOverride = true
        )
        assertEquals(CellularTier.TIER_2_BLOCKING_CONFIRM, cellularOverridden.cellularTier)
        assertTrue(cellularOverridden.canProceedImmediately)

        assertTrue(PreflightGuard.isLanUrl("http://192.168.4.1:8092"))
        assertTrue(PreflightGuard.isLanUrl("http://10.0.0.42:8092"))
        assertTrue(PreflightGuard.isLanUrl("http://nosignal-slicer.local:8092"))
        assertFalse(PreflightGuard.isLanUrl("https://cdn.nosignalmaps.org"))

        val lanExempt = PreflightGuard.evaluate(
            estimate = est300Mb,
            storage = plentyStorage,
            network = PreflightNetworkSnapshot(connectionType = "cellular", isMetered = true, isLanTarget = true)
        )
        assertEquals(CellularTier.TIER_0_CLEAR, lanExempt.cellularTier)
        assertTrue(lanExempt.canProceedImmediately)
    }
}

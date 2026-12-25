package com.terrazim.atak

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import javax.xml.parsers.DocumentBuilderFactory
import kotlin.io.path.createTempDirectory
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class AtakSecurityGuardTest {

    private fun pluginRootDir(): File {
        var dir = File(System.getProperty("user.dir")).absoluteFile
        repeat(4) {
            if (File(dir, "app/src/main/AndroidManifest.xml").isFile) {
                return dir
            }
            dir = dir.parentFile ?: return dir
        }
        error("Unable to locate plugins/atak-terrazim root from ${System.getProperty("user.dir")}")
    }

    // -------------------------------------------------------------------------
    // 1. Cleartext Traffic & Network Security Config Hardening
    // -------------------------------------------------------------------------

    @Test
    fun testManifestAndNetworkSecurityConfigForbidGlobalCleartext() {
        val root = pluginRootDir()
        val manifestText = File(root, "app/src/main/AndroidManifest.xml").readText(Charsets.UTF_8)
        assertFalse(manifestText.contains("""usesCleartextTraffic="true""""))
        assertTrue(manifestText.contains("""usesCleartextTraffic="false""""))
        assertTrue(manifestText.contains("""networkSecurityConfig="@xml/network_security_config""""))

        val nscFile = File(root, "app/src/main/res/xml/network_security_config.xml")
        assertTrue(nscFile.isFile, "Expected res/xml/network_security_config.xml")
        val doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(nscFile)
        val baseConfigs = doc.getElementsByTagName("base-config")
        assertEquals(1, baseConfigs.length)
        assertEquals(
            "false",
            baseConfigs.item(0).attributes.getNamedItem("cleartextTrafficPermitted")?.nodeValue
        )

        val domainConfigs = doc.getElementsByTagName("domain-config")
        val allowedCleartextDomains = mutableSetOf<String>()
        for (i in 0 until domainConfigs.length) {
            val el = domainConfigs.item(i)
            val permitted = el.attributes.getNamedItem("cleartextTrafficPermitted")?.nodeValue
            if (permitted == "true") {
                val children = el.childNodes
                for (j in 0 until children.length) {
                    val child = children.item(j)
                    if (child.nodeName == "domain") {
                        assertEquals(
                            "false",
                            child.attributes.getNamedItem("includeSubdomains")?.nodeValue,
                            "Cleartext domain exceptions must not enable includeSubdomains"
                        )
                        allowedCleartextDomains.add(child.textContent.trim())
                    }
                }
            }
        }
        assertEquals(setOf("localhost", "127.0.0.1"), allowedCleartextDomains)
    }

    @Test
    fun testSlicerBaseUrlAllowsHttpsAndLoopbackHttpOnly() {
        assertTrue(AtakSecurityGuard.isAllowedSlicerBaseUrl("https://slicer.example.org"))
        assertTrue(AtakSecurityGuard.isAllowedSlicerBaseUrl("https://192.168.4.1:8443"))
        assertTrue(AtakSecurityGuard.isAllowedSlicerBaseUrl("http://127.0.0.1:8092"))
        assertTrue(AtakSecurityGuard.isAllowedSlicerBaseUrl("http://localhost:8092"))
        assertTrue(AtakSecurityGuard.isAllowedSlicerBaseUrl("http://[::1]:8092"))

        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl("http://example.com:8092"))
        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl("http://192.168.4.1:8092"))
        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl("file:///etc/passwd"))
        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl("javascript:alert(1)"))
        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl("https://user:pass@slicer.example.org"))
        assertFalse(AtakSecurityGuard.isAllowedSlicerBaseUrl(""))
    }

    // -------------------------------------------------------------------------
    // 2. Zip Slip & Zip Bomb Protection
    // -------------------------------------------------------------------------

    @Test
    fun testZipEntrySanitizationRejectsTraversalAbsolutePathsAndControlChars() {
        assertEquals("terrazim_us_co.zim", AtakSecurityGuard.sanitizeZipEntryFileName("terrazim_us_co.zim"))
        assertEquals("terrazim_us_co.zim", AtakSecurityGuard.sanitizeZipEntryFileName("data/terrazim_us_co.zim"))

        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("../../evil.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("sub/../evil.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("/etc/evil.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("\\Windows\\evil.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("C:evil.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName(".hidden.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("bad\u0000name.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName("bad\nname.zim"))
        assertNull(AtakSecurityGuard.sanitizeZipEntryFileName(""))
    }

    @Test
    fun testExtractZimsSafelyExtractsValidPackageAndBlocksZipSlip() {
        val tmpDir = createTempDirectory("atak-sec-zipslip").toFile()
        try {
            // 1. Legitimate TAK Data Package extracts cleanly
            val goodZip = File(tmpDir, "good_mission.zip")
            val goodDest = File(tmpDir, "good_out")
            val zimPayload = "ZIM\u0004valid-payload".toByteArray()
            ZipOutputStream(FileOutputStream(goodZip)).use { zos ->
                zos.putNextEntry(ZipEntry("MANIFEST/manifest.xml"))
                zos.write("<MissionPackageManifest version=\"2\"/>".toByteArray())
                zos.closeEntry()
                zos.putNextEntry(ZipEntry("payload/terrazim_us_co.zim"))
                zos.write(zimPayload)
                zos.closeEntry()
            }
            val extracted = AtakSecurityGuard.extractZimsSafely(goodZip, goodDest)
            assertEquals(1, extracted.size)
            assertEquals("terrazim_us_co.zim", extracted.first().name)
            assertEquals(zimPayload.size.toLong(), extracted.first().length())

            // 2. Zip-Slip traversal entry is rejected with ZipSecurityException and writes zero files
            val evilZip = File(tmpDir, "evil_zipslip.zip")
            val evilDest = File(tmpDir, "evil_out")
            ZipOutputStream(FileOutputStream(evilZip)).use { zos ->
                zos.putNextEntry(ZipEntry("../../escape.zim"))
                zos.write("ZIM\u0004evil".toByteArray())
                zos.closeEntry()
            }
            assertFailsWith<ZipSecurityException> {
                AtakSecurityGuard.extractZimsSafely(evilZip, evilDest)
            }
            assertTrue(evilDest.listFiles().orEmpty().isEmpty(), "Zip-Slip archive must write zero files")
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test
    fun testExtractZimsSafelyBlocksZipBombAndCleansUpTempFiles() {
        val tmpDir = createTempDirectory("atak-sec-zipbomb").toFile()
        try {
            // 1. Single-entry zip bomb: 2 MiB of zeros compresses to ~2 KiB
            val bombZip = File(tmpDir, "bomb.zip")
            val dest = File(tmpDir, "out")
            val twoMiB = ByteArray(2 * 1024 * 1024)
            ZipOutputStream(FileOutputStream(bombZip)).use { zos ->
                zos.putNextEntry(ZipEntry("huge_fake.zim"))
                zos.write(twoMiB)
                zos.closeEntry()
            }
            assertTrue(bombZip.length() < 32 * 1024, "Expected high-ratio compressible zip bomb")

            assertFailsWith<ZipSecurityException> {
                AtakSecurityGuard.extractZimsSafely(
                    zipFile = bombZip,
                    destDir = dest,
                    maxSingleEntryBytes = 64 * 1024L,
                    maxTotalBytes = 128 * 1024L
                )
            }
            assertTrue(dest.listFiles().orEmpty().isEmpty(), "Aborted zip bomb must leave zero files or .tmp debris")

            // 2. Multi-entry cumulative cap rejection
            val multiZip = File(tmpDir, "multi_bomb.zip")
            val multiDest = File(tmpDir, "multi_out")
            val chunk = ByteArray(40 * 1024) { 0x41 }
            ZipOutputStream(FileOutputStream(multiZip)).use { zos ->
                for (i in 1..3) {
                    zos.putNextEntry(ZipEntry("part_$i.zim"))
                    zos.write(chunk)
                    zos.closeEntry()
                }
            }
            assertFailsWith<ZipSecurityException> {
                AtakSecurityGuard.extractZimsSafely(
                    zipFile = multiZip,
                    destDir = multiDest,
                    maxSingleEntryBytes = 64 * 1024L,
                    maxTotalBytes = 90 * 1024L
                )
            }
            assertTrue(
                multiDest.listFiles().orEmpty().isEmpty(),
                "Two-phase staged abort on cumulative cap must leave zero extracted or .tmp files"
            )

            // 3. Entry-count flood rejection
            val floodZip = File(tmpDir, "flood.zip")
            val floodDest = File(tmpDir, "flood_out")
            ZipOutputStream(FileOutputStream(floodZip)).use { zos ->
                for (i in 1..12) {
                    zos.putNextEntry(ZipEntry("dummy_$i.txt"))
                    zos.write("x".toByteArray())
                    zos.closeEntry()
                }
            }
            assertFailsWith<ZipSecurityException> {
                AtakSecurityGuard.extractZimsSafely(
                    zipFile = floodZip,
                    destDir = floodDest,
                    maxEntries = 5
                )
            }
        } finally {
            tmpDir.deleteRecursively()
        }
    }

    @Test
    fun testCopyBoundedAndReadBoundedUtf8EnforceExactCeiling() {
        val exact = ByteArray(1024) { 'a'.code.toByte() }
        val out = ByteArrayOutputStream()
        val copied = AtakSecurityGuard.copyBounded(ByteArrayInputStream(exact), out, 1024L)
        assertEquals(1024L, copied)
        assertEquals(1024, out.size())

        val tooBig = ByteArray(1025) { 'a'.code.toByte() }
        assertFailsWith<ZipSecurityException> {
            AtakSecurityGuard.copyBounded(ByteArrayInputStream(tooBig), ByteArrayOutputStream(), 1024L)
        }
        assertFailsWith<ZipSecurityException> {
            AtakSecurityGuard.readBoundedUtf8(ByteArrayInputStream(tooBig), 1024L)
        }
    }

    // -------------------------------------------------------------------------
    // 3. WebView Air-Gap Origin, Offline CSP Headers & AtakBridge Hardening
    // -------------------------------------------------------------------------

    @Test
    fun testVirtualOriginValidationRequiresExactHttpsTerrazimLocal() {
        assertTrue(AtakSecurityGuard.isAllowedVirtualOrigin("https", "terrazim.local"))
        assertTrue(AtakSecurityGuard.isAllowedVirtualOrigin("HTTPS", "TERRAZIM.LOCAL", 443, null))
        assertTrue(AtakSecurityGuard.isAllowedVirtualUrlString("https://terrazim.local/index.html"))
        assertTrue(AtakSecurityGuard.isAllowedVirtualUrlString("https://terrazim.local/tiles/terrain-lidar/17/1/2.webp"))

        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("http://terrazim.local/index.html"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("https://evil.example/index.html"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("https://terrazim.local.evil.example/"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("https://terrazim.local:8443/index.html"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("https://user@terrazim.local/index.html"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("file:///sdcard/index.html"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString("javascript:alert(1)"))
        assertFalse(AtakSecurityGuard.isAllowedVirtualUrlString(null))
    }

    @Test
    fun testOfflineSecurityHeadersContainNosniffAndStrictMapLibreCsp() {
        val headers = AtakSecurityGuard.buildOfflineSecurityHeaders(mapOf("Content-Length" to "42"))
        assertEquals("nosniff", headers["X-Content-Type-Options"])
        assertEquals("https://terrazim.local", headers["Access-Control-Allow-Origin"])
        assertEquals("no-referrer", headers["Referrer-Policy"])
        assertEquals("no-store", headers["Cache-Control"])
        assertEquals("42", headers["Content-Length"])

        val csp = headers["Content-Security-Policy"]
        assertNotNull(csp)
        assertTrue(csp.contains("default-src 'self'"))
        assertTrue(csp.contains("script-src 'self'"))
        assertTrue(csp.contains("connect-src 'self'"))
        assertTrue(csp.contains("img-src 'self' data: blob:"))
        assertTrue(csp.contains("worker-src 'self' blob:"))
        assertTrue(csp.contains("object-src 'none'"))
        assertTrue(csp.contains("frame-ancestors 'none'"))
        assertFalse(csp.contains("http://"), "CSP must never permit external HTTP origins")
        assertFalse(csp.contains("https://*"), "CSP must never permit wildcard HTTPS origins")
    }

    @Test
    fun testAtakBridgeCoordinateZoomAndCotXmlValidation() {
        assertTrue(AtakSecurityGuard.isValidPanCoordinates(37.7459, -119.5332))
        assertTrue(AtakSecurityGuard.isValidPanCoordinates(-90.0, 180.0))
        assertFalse(AtakSecurityGuard.isValidPanCoordinates(90.1, 0.0))
        assertFalse(AtakSecurityGuard.isValidPanCoordinates(0.0, -180.1))
        assertFalse(AtakSecurityGuard.isValidPanCoordinates(Double.NaN, -105.0))
        assertFalse(AtakSecurityGuard.isValidPanCoordinates(39.0, Double.POSITIVE_INFINITY))

        assertTrue(AtakSecurityGuard.isValidPanZoom(0.0))
        assertTrue(AtakSecurityGuard.isValidPanZoom(17.0))
        assertTrue(AtakSecurityGuard.isValidPanZoom(22.0))
        assertFalse(AtakSecurityGuard.isValidPanZoom(-0.1))
        assertFalse(AtakSecurityGuard.isValidPanZoom(22.1))
        assertFalse(AtakSecurityGuard.isValidPanZoom(Double.NaN))

        val goodCot = """<event version="2.0" uid="t1" type="a-f-G-U-C" how="m-g"><point lat="37.7" lon="-119.5" hae="1200" ce="10" le="10"/></event>"""
        assertTrue(AtakSecurityGuard.isSafeCotXmlPayload(goodCot))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload(""))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload(null))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload("<!DOCTYPE foo [<!ENTITY xxe SYSTEM \"file:///etc/passwd\">]><event/>"))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload("<event>\u0000</event>"))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload("<notAnEvent/>"))
        assertFalse(AtakSecurityGuard.isSafeCotXmlPayload("<event>" + "a".repeat(AtakSecurityGuard.MAX_COT_XML_BYTES + 1) + "</event>"))
    }

    @Test
    fun testDropDownReceiverAndMissionListenerWireHardeningContracts() {
        val root = pluginRootDir()
        val receiverSrc = File(root, "app/src/main/java/com/terrazim/atak/TerraZimDropDownReceiver.kt")
            .readText(Charsets.UTF_8)
        assertTrue(receiverSrc.contains("shouldOverrideUrlLoading"))
        assertTrue(receiverSrc.contains("allowFileAccessFromFileURLs = false"))
        assertTrue(receiverSrc.contains("allowUniversalAccessFromFileURLs = false"))
        assertTrue(receiverSrc.contains("AtakSecurityGuard.buildOfflineSecurityHeaders"))
        assertTrue(receiverSrc.contains("isBridgeCallerAuthorized()"))
        assertTrue(receiverSrc.contains("isCotBridgeReadEnabled()"))
        assertTrue(receiverSrc.contains("isCotBridgePublishEnabled()"))
        assertTrue(receiverSrc.contains("removeJavascriptInterface"))
        assertFalse(
            receiverSrc.contains(""""Access-Control-Allow-Origin" to "*""""),
            "WebView responses must scope ACAO to https://terrazim.local, not wildcard *"
        )

        val listenerSrc = File(root, "app/src/main/java/com/terrazim/atak/MissionPackageZimListener.kt")
            .readText(Charsets.UTF_8)
        assertTrue(listenerSrc.contains("AtakSecurityGuard.copyBounded"))
        assertTrue(listenerSrc.contains("AtakSecurityGuard.isSafeZipEntryPath"))
        assertTrue(listenerSrc.contains("AtakSecurityGuard.isAllowedSlicerBaseUrl"))
        assertFalse(
            listenerSrc.contains("zis.copyTo("),
            "MissionPackageZimListener must never perform unbounded zis.copyTo extraction"
        )
        assertFalse(
            listenerSrc.contains("input.copyTo("),
            "MissionPackageZimListener must never perform unbounded HTTP input.copyTo download"
        )
    }
}

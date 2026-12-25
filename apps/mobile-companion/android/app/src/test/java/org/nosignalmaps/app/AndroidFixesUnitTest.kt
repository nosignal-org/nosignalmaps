package org.nosignalmaps.app

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * Unit tests for P0/P1/P2 Android fixes:
 * - P0-2: Bootstrap catalog parsing without fabricating `/v1/catalog.json/downloads/...` URLs
 * - P0-4: Range slice JSON payload matching Rust `RemoteSourceConfig::S3Compatible`
 * - P0-6 / P2-2: RFC1918 gating, generic Unicast DNS-SD search domain / SRV wire parser, and raw HTTP probe parsing
 * - P0-7: External-over-internal ZIM deduplication and WorkManager progress throttling
 * - P0-9: Hotspot gateway IP selection preferring AP `192.168.x.1` over STA `wlan0`
 * - P1-2: GPX XML snapshot closure while recording
 */
class AndroidFixesUnitTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    @Test
    fun extractCatalogPacksParsesBootstrapCatalogWithoutFabricatedUrls() {
        val catalogJson = JSONObject(
            """
            {
              "schema": "nosignal.catalog.v1",
              "packs": [
                {
                  "filename": "terrazim_us-ca-yosemite.zim",
                  "title": "Yosemite 3D Terrain + LiDAR",
                  "category": "terrain",
                  "region": "us-ca-yosemite",
                  "region_group": "us-west",
                  "size_bytes": 1689123456,
                  "blake3_root": "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
                  "seeded_sites": ["seed-east-01", "hq-seed-01"],
                  "sliceable": true,
                  "tiers": ["terrain-base", "terrain-lidar"]
                },
                {
                  "filename": "personal_tracks_secret.zim",
                  "title": "Should Be Filtered"
                }
              ]
            }
            """.trimIndent()
        )

        val bootstrapPacks = NoSignalNativePlugin.extractCatalogPacks(
            catalog = catalogJson,
            sourceUrl = "https://bootstrap.nosignalmaps.com/v1/catalog.json",
            isOriginServer = false
        )
        assertEquals(1, bootstrapPacks.size)
        val p = bootstrapPacks[0]
        assertEquals("terrazim_us-ca-yosemite.zim", p.getString("filename"))
        assertEquals("Yosemite 3D Terrain + LiDAR", p.getString("title"))
        assertEquals("terrain", p.getString("category"))
        assertEquals("us-west", p.getString("regionGroup"))
        assertEquals(1689123456L, p.getLong("sizeBytes"))
        assertEquals("abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789", p.getString("blake3Root"))
        assertTrue(p.getBoolean("sliceable"))
        assertEquals("bootstrap", p.getString("sourceKind"))
        assertEquals("", p.optString("url", ""))
        assertFalse(p.optString("url", "").contains("catalog.json/downloads"))
        val seededSites = p.getJSONArray("seededSites")
        assertEquals(2, seededSites.length())
        assertEquals("seed-east-01", seededSites.getString(0))
        val tiers = p.getJSONArray("tiers")
        assertEquals(2, tiers.length())
        assertEquals("terrain-lidar", tiers.getString(1))

        // Origin HTTP server DOES synthesize `/downloads/<filename>` when no explicit URL is set
        val originPacks = NoSignalNativePlugin.extractCatalogPacks(
            catalog = catalogJson,
            sourceUrl = "http://192.168.50.10:8093",
            isOriginServer = true
        )
        assertEquals(1, originPacks.size)
        assertEquals("http://192.168.50.10:8093/downloads/terrazim_us-ca-yosemite.zim", originPacks[0].getString("url"))
        assertEquals("lan", originPacks[0].getString("sourceKind"))
    }

    @Test
    fun normalizeBootstrapPreservesDirectAddrs() {
        val raw = JSONObject(
            """
            {
              "schema": "nosignal.bootstrap.v1",
              "channel": "stable",
              "catalog_seq": 3,
              "catalog_url": "https://bootstrap.nosignalmaps.com/v1/catalog.json",
              "mesh_seeds": [
                {
                  "endpoint_id": "abcd1234",
                  "relay_url": "https://relay.nosignalmaps.com/",
                  "direct_addrs": ["192.168.50.10:11204"],
                  "role": "seed"
                }
              ],
              "http_mirrors": [],
              "publisher_pubkey": "001122",
              "signature_alg": "ed25519",
              "signature": "deadbeef"
            }
            """.trimIndent()
        )
        val normalized = NoSignalNativePlugin.normalizeBootstrapToJs(raw)
        val seeds = normalized.getJSONArray("meshSeeds")
        assertEquals(1, seeds.length())
        val seed0 = seeds.getJSONObject(0)
        assertEquals("abcd1234", seed0.getString("endpointId"))
        assertEquals("https://relay.nosignalmaps.com/", seed0.getString("relayUrl"))
        assertEquals("192.168.50.10:11204", seed0.getJSONArray("directAddrs").getString(0))
    }

    @Test
    fun buildRangeSliceRequestJsonMatchesRustRemoteSourceConfig() {
        val poly = JSONArray(
            """[[-119.7, 37.6], [-119.4, 37.6], [-119.4, 37.85], [-119.7, 37.85]]"""
        )
        val req = NoSignalNativePlugin.buildRangeSliceRequestJson(
            url = "https://r2.example/terrazim_yosemite.zim?sig=1",
            idxUrl = "https://r2.example/terrazim_yosemite.zim.idx?sig=2",
            sliceFilename = "yosemite_valley.zim",
            sliceTitle = "Yosemite Valley",
            polygon = poly,
            maxZoom = 15
        )
        val source = req.getJSONObject("source")
        assertEquals("s3_compatible", source.getString("provider"))
        assertEquals("https://r2.example/terrazim_yosemite.zim?sig=1", source.getString("presigned_url"))
        assertEquals("https://r2.example/terrazim_yosemite.zim.idx?sig=2", source.getString("idx_presigned_url"))
        assertFalse(source.has("kind"))
        assertFalse(source.has("zim_url"))
        assertEquals(15, req.getInt("max_zoom"))
        assertEquals(4, req.getJSONArray("polygon").length())
        val derivedBbox = req.getJSONArray("bbox")
        assertEquals(-119.7, derivedBbox.getDouble(0), 1e-6)
        assertEquals(37.6, derivedBbox.getDouble(1), 1e-6)
        assertEquals(-119.4, derivedBbox.getDouble(2), 1e-6)
        assertEquals(37.85, derivedBbox.getDouble(3), 1e-6)
    }

    @Test
    fun lanDiscoveryRfc1918AndGenericDnsSdHelpersWork() {
        assertTrue(LanDiscoveryManager.isRfc1918Ip("10.0.0.5"))
        assertTrue(LanDiscoveryManager.isRfc1918Ip("192.168.43.1"))
        assertTrue(LanDiscoveryManager.isRfc1918Ip("172.16.0.10"))
        assertTrue(LanDiscoveryManager.isRfc1918Ip("172.31.255.1"))
        assertFalse(LanDiscoveryManager.isRfc1918Ip("172.32.0.1"))
        assertFalse(LanDiscoveryManager.isRfc1918Ip("1.1.1.1"))
        assertFalse(LanDiscoveryManager.isRfc1918Ip("8.8.8.8"))

        // DHCP search domain parsing & generic hostname construction
        val domains = LanDiscoveryManager.parseSearchDomains("home.arpa, .corp.example., local, home.arpa")
        assertEquals(listOf("home.arpa", "corp.example", "local"), domains)
        assertEquals(emptyList<String>(), LanDiscoveryManager.parseSearchDomains(null))
        assertEquals(emptyList<String>(), LanDiscoveryManager.parseSearchDomains("   "))

        val hosts = LanDiscoveryManager.buildGenericLocalHostnames(domains)
        assertEquals(
            listOf("nosignalmesh.local", "nosignalmesh.home.arpa", "nosignalmesh.corp.example"),
            hosts
        )
        assertTrue(LanDiscoveryManager.isHostInSearchDomains("nas.home.arpa", domains))
        assertFalse(LanDiscoveryManager.isHostInSearchDomains("example.org", domains))
        assertEquals(listOf(8093, 8094, 443), LanDiscoveryManager.STANDARD_PROBE_PORTS)

        val parsed200 = LanDiscoveryManager.parseHttpProbeResponse(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"status\":\"ok\"}"
        )
        assertEquals(200, parsed200?.statusCode)
        assertTrue(parsed200?.bodySnippet?.contains("\"ok\"") == true)

        val parsed401 = LanDiscoveryManager.parseHttpProbeResponse(
            "HTTP/1.1 401 Unauthorized\r\n\r\n{\"error\":\"AUTH_REQUIRED\"}"
        )
        assertEquals(401, parsed401?.statusCode)

        // IPv6 host bracketing, %scope stripping, and local/private IPv6 checks
        assertEquals("fe80::1", LanDiscoveryManager.stripScopeId("fe80::1%wlan0"))
        assertEquals("[fe80::1]", LanDiscoveryManager.formatHostForUrl("fe80::1%wlan0"))
        assertEquals("[fd00::1]", LanDiscoveryManager.formatHostForUrl("fd00::1"))
        assertEquals("[::1]", LanDiscoveryManager.formatHostForUrl("[::1]"))
        assertEquals("http://[fd00::1]:8093", LanDiscoveryManager.buildBaseUrl("http", "fd00::1", 8093))
        assertEquals("https://[fd00::1]", LanDiscoveryManager.buildBaseUrl("https", "fd00::1", 443))
        assertEquals("http://[fe80::1]:8094", LanDiscoveryManager.buildBaseUrl("http", "fe80::1%wlan0", 8094))
        assertTrue(LanDiscoveryManager.isLocalOrPrivateIpv6("::1"))
        assertTrue(LanDiscoveryManager.isLocalOrPrivateIpv6("fd12:3456::1"))
        assertTrue(LanDiscoveryManager.isLocalOrPrivateIpv6("fe80::1%wlan0"))
        assertFalse(LanDiscoveryManager.isLocalOrPrivateIpv6("2606:4700:4700::1111"))
    }

    @Test
    fun parseDnsSrvResponseExtractsSrvRecordsWithCompression() {
        // Build minimal RFC 1035 / RFC 2782 DNS response with 1 question and 1 compressed SRV answer:
        // QNAME: _nosignalmesh._tcp.home.arpa (at offset 12)
        // AN: pointer 0xC00C -> SRV priority=10, weight=5, port=8093, target=nas.home.arpa
        fun writeLabels(out: ByteArrayOutputStream, fqdn: String) {
            for (label in fqdn.split('.')) {
                val bytes = label.toByteArray(Charsets.US_ASCII)
                out.write(bytes.size)
                out.write(bytes)
            }
            out.write(0)
        }
        fun writeU16(out: ByteArrayOutputStream, v: Int) {
            out.write((v shr 8) and 0xFF)
            out.write(v and 0xFF)
        }
        fun writeU32(out: ByteArrayOutputStream, v: Int) {
            out.write((v shr 24) and 0xFF)
            out.write((v shr 16) and 0xFF)
            out.write((v shr 8) and 0xFF)
            out.write(v and 0xFF)
        }

        val pkt = ByteArrayOutputStream()
        writeU16(pkt, 0x1234) // ID
        writeU16(pkt, 0x8180) // Flags: response, no error (rcode=0)
        writeU16(pkt, 1)      // QDCOUNT = 1
        writeU16(pkt, 1)      // ANCOUNT = 1
        writeU16(pkt, 0)      // NSCOUNT = 0
        writeU16(pkt, 0)      // ARCOUNT = 0

        // Question at offset 12
        writeLabels(pkt, "_nosignalmesh._tcp.home.arpa")
        writeU16(pkt, LanDiscoveryManager.DNS_TYPE_SRV) // QTYPE = SRV (33)
        writeU16(pkt, 1)                                // QCLASS = IN

        // Answer: NAME = compression pointer to offset 12 (0xC00C)
        writeU16(pkt, 0xC00C)
        writeU16(pkt, LanDiscoveryManager.DNS_TYPE_SRV) // TYPE = SRV
        writeU16(pkt, 1)                                // CLASS = IN
        writeU32(pkt, 120)                              // TTL

        val rdata = ByteArrayOutputStream()
        writeU16(rdata, 10)   // priority
        writeU16(rdata, 5)    // weight
        writeU16(rdata, 8093) // port
        writeLabels(rdata, "nas.home.arpa")
        val rdataBytes = rdata.toByteArray()
        writeU16(pkt, rdataBytes.size)
        pkt.write(rdataBytes)

        val records = LanDiscoveryManager.parseDnsSrvResponse(pkt.toByteArray())
        assertEquals(1, records.size)
        assertEquals(
            LanDiscoveryManager.SrvRecord(priority = 10, weight = 5, port = 8093, target = "nas.home.arpa"),
            records[0]
        )

        // Malformed / NXDOMAIN packets return empty list safely
        assertEquals(emptyList<LanDiscoveryManager.SrvRecord>(), LanDiscoveryManager.parseDnsSrvResponse(ByteArray(4)))
        val nxdomain = pkt.toByteArray().also { it[3] = 0x83.toByte() } // rcode=3 (NXDOMAIN)
        assertEquals(emptyList<LanDiscoveryManager.SrvRecord>(), LanDiscoveryManager.parseDnsSrvResponse(nxdomain))
    }

    @Test
    fun safDeduplicationPrefersExternalAndNewerOverBundledInternal() {
        val internalDir = tempFolder.newFolder("internal_dedup")
        val externalDir = tempFolder.newFolder("external_dedup")

        val internalCopy = File(internalDir, "openmapzim_world_base.zim").apply {
            writeBytes(ByteArray(100))
            setLastModified(2_000_000L)
        }
        val externalCopy = File(externalDir, "openmapzim_world_base.zim").apply {
            writeBytes(ByteArray(200))
            setLastModified(1_000_000L)
        }

        val selected = SafZimStorageManager.selectPreferredZimCandidates(
            listOf(
                SafZimStorageManager.CandidateZimFile(internalCopy, null, "internal", isExternal = false),
                SafZimStorageManager.CandidateZimFile(externalCopy, null, "internal", isExternal = true)
            )
        )
        assertEquals(1, selected.size)
        assertEquals(externalCopy.absolutePath, selected[0].file.absolutePath)
    }

    @Test
    fun progressThrottlingEnforces500msOr1MiBThreshold() {
        assertTrue(ZimDownloadWorker.shouldEmitProgressUpdate(0L, 10L, 0L, 65_536L))
        assertFalse(ZimDownloadWorker.shouldEmitProgressUpdate(1000L, 1200L, 0L, 65_536L))
        assertTrue(ZimDownloadWorker.shouldEmitProgressUpdate(1000L, 1500L, 0L, 65_536L))
        assertTrue(ZimDownloadWorker.shouldEmitProgressUpdate(1000L, 1100L, 0L, 1024L * 1024L))
    }

    @Test
    fun hotspotGatewaySelectorPrefersAp192OverClientWlan0() {
        // Only STA wlan0 on 10.0.0.42 is up -> must return null so retry loop waits for ap0!
        val staOnly = listOf(
            NoSignalDropHotspotManager.InterfaceAddressEntry("wlan0", "10.0.0.42")
        )
        assertNull(NoSignalDropHotspotManager.selectHotspotGatewayIp(staOnly))

        // Once ap0 gets 192.168.187.1, selector picks it immediately over wlan0
        val withAp = listOf(
            NoSignalDropHotspotManager.InterfaceAddressEntry("wlan0", "10.0.0.42"),
            NoSignalDropHotspotManager.InterfaceAddressEntry("ap0", "192.168.187.1")
        )
        assertEquals("192.168.187.1", NoSignalDropHotspotManager.selectHotspotGatewayIp(withAp))
    }

    @Test
    fun trackGpxSnapshotClosesUnfinishedTrackCleanly() {
        val gpx = tempFolder.newFile("active_track.gpx")
        gpx.writeText(
            """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="NoSignalMaps Android"><trk><name>t1</name><trkseg>
  <trkpt lat="37.745" lon="-119.593"><ele>1210.0</ele><time>2026-12-23T12:00:00Z</time></trkpt>
"""
        )
        val snap = TrackForegroundService.readGpxXmlSnapshot(gpx)
        assertTrue(snap.trimEnd().endsWith("</trkseg></trk></gpx>"))
    }

    @Test
    fun extractCatalogPacksParsesTerrainUhdBoxesParentsAndOfficialPubkeyPin() {
        val catalog = JSONObject(
            """
            {
              "packs": [
                {
                  "filename": "nosignal_terrain_uhd_ca_yosemite.zim",
                  "title": "UHD 1m: Yosemite",
                  "url": "/downloads/nosignal_terrain_uhd_ca_yosemite.zim",
                  "idx_url": "/downloads/nosignal_terrain_uhd_ca_yosemite.zim.idx",
                  "layerType": "terrain-uhd",
                  "tierZooms": { "terrain-lidar": [16, 17] },
                  "uhdBounds": [[-119.9, 37.5, -119.2, 38.2]],
                  "overlaysBasePacks": ["us-ca"]
                }
              ]
            }
            """.trimIndent()
        )
        val packs = NoSignalNativePlugin.extractCatalogPacks(
            catalog = catalog,
            sourceUrl = "http://nosignalmesh.local:8093",
            isOriginServer = true
        )
        assertEquals(1, packs.size)
        assertEquals("terrain-uhd", packs[0].getString("layerKind"))
        val boxes = packs[0].getJSONArray("uhdCoverageBoxes")
        assertEquals(1, boxes.length())
        assertEquals(4, boxes.getJSONArray(0).length())
        assertEquals("us-ca", packs[0].getJSONArray("overlaysBasePacks").getString(0))

        assertEquals(64, NoSignalNativePlugin.OFFICIAL_BOOTSTRAP_PUBKEY_HEX.length)
        assertTrue(NoSignalNativePlugin.isOfficialBootstrapUrl("https://bootstrap.nosignalmaps.com/v1/bootstrap.json"))
        assertFalse(NoSignalNativePlugin.isOfficialBootstrapUrl("https://custom.example.org/bootstrap.json"))
    }
}

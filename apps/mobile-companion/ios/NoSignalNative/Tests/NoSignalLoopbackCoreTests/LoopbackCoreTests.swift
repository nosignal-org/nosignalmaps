import Foundation
import XCTest
@testable import NoSignalLoopbackCore

final class LoopbackCoreTests: XCTestCase {
    func testHttpRangeParserCases() {
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: nil, totalSize: 1000), .full)
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=0-99", totalSize: 1000), .partial(start: 0, end: 99))
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=900-5000", totalSize: 1000), .partial(start: 900, end: 999))
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=500-", totalSize: 1000), .partial(start: 500, end: 999))
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=-256", totalSize: 1000), .partial(start: 744, end: 999))
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=1000-1050", totalSize: 1000), .unsatisfiable(totalSize: 1000))
        XCTAssertEqual(HttpRangeParser.parse(rangeHeader: "bytes=500-200", totalSize: 1000), .unsatisfiable(totalSize: 1000))
        XCTAssertEqual(
            HttpRangeParser.contentRangeHeader(start: 0, end: 99, totalSize: 1000),
            "bytes 0-99/1000"
        )
    }

    func testZimIdxClusterFallbackReaderAndLoopback206Range() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        // Build synthetic binary archive + `.zim.idx` sidecar
        let zimURL = tmpDir.appendingPathComponent("nosignal_terrain_us-ut-zion.zim")
        let idxURL = tmpDir.appendingPathComponent("nosignal_terrain_us-ut-zion.zim.idx")

        let tilePayload = Data("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ".utf8)
        var rawZim = Data(repeating: 0xAA, count: 512)
        let tileOffset = 512
        rawZim.append(tilePayload)
        rawZim.append(Data(repeating: 0xBB, count: 256))
        try rawZim.write(to: zimURL)

        let idxJson: [String: Any] = [
            "schema": "nosignal.zim-idx.v1",
            "zim_filename": "nosignal_terrain_us-ut-zion.zim",
            "region": "us-ut-zion",
            "title": "Zion National Park",
            "bounds": [-113.22, 37.14, -112.82, 37.50],
            "tile_count": 1,
            "tiers": [
                "terrain-rgb": [
                    "14/3047/6335": [tileOffset, tilePayload.count]
                ]
            ]
        ]
        let idxData = try JSONSerialization.data(withJSONObject: idxJson)
        try idxData.write(to: idxURL)

        let reader = try ZimIdxClusterFallbackReader(zimURL: zimURL, idxURL: idxURL)
        XCTAssertTrue(reader.hasEntry(path: "tiles/terrain-rgb/14/3047/6335.webp"))
        XCTAssertEqual(reader.summary.region, "us-ut-zion")

        let server = LoopbackZimServer()
        server.registerArchive(reader)
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }
        XCTAssertGreaterThan(port, 0)

        // 1. Verify /api/catalog.json
        let catalogURL = URL(string: "http://127.0.0.1:\(port)/api/catalog.json")!
        let (catData, catResp) = try await URLSession.shared.data(from: catalogURL)
        let catHTTP = try XCTUnwrap(catResp as? HTTPURLResponse)
        XCTAssertEqual(catHTTP.statusCode, 200)
        let catObj = try XCTUnwrap(JSONSerialization.jsonObject(with: catData) as? [String: Any])
        XCTAssertEqual(catObj["schema"] as? String, "nosignal.catalog.v1")
        let packs = try XCTUnwrap(catObj["packs"] as? [[String: Any]])
        XCTAssertEqual(packs.count, 1)
        XCTAssertEqual(packs.first?["content_base"] as? String, "/content/nosignal_terrain_us-ut-zion/")

        // 2. Verify /content/<id>/<path> HTTP 206 Partial Content
        let tileURL = URL(string: "http://127.0.0.1:\(port)/content/nosignal_terrain_us-ut-zion/tiles/terrain-rgb/14/3047/6335.webp")!
        var req = URLRequest(url: tileURL)
        req.setValue("bytes=10-19", forHTTPHeaderField: "Range")
        let (partData, partResp) = try await URLSession.shared.data(for: req)
        let partHTTP = try XCTUnwrap(partResp as? HTTPURLResponse)
        XCTAssertEqual(partHTTP.statusCode, 206)
        XCTAssertEqual(String(data: partData, encoding: .utf8), "ABCDEFGHIJ")
        XCTAssertEqual(
            partHTTP.value(forHTTPHeaderField: "Content-Range"),
            "bytes 10-19/\(tilePayload.count)"
        )

        // 3. Verify /downloads/<filename> HTTP 206 Range
        let dlURL = URL(string: "http://127.0.0.1:\(port)/downloads/nosignal_terrain_us-ut-zion.zim")!
        var dlReq = URLRequest(url: dlURL)
        dlReq.setValue("bytes=512-521", forHTTPHeaderField: "Range")
        let (dlData, dlResp) = try await URLSession.shared.data(for: dlReq)
        let dlHTTP = try XCTUnwrap(dlResp as? HTTPURLResponse)
        XCTAssertEqual(dlHTTP.statusCode, 206)
        XCTAssertEqual(String(data: dlData, encoding: .utf8), "0123456789")

        // 4. Verify 416 on unsatisfiable range
        var badReq = URLRequest(url: tileURL)
        badReq.setValue("bytes=99999-100000", forHTTPHeaderField: "Range")
        let (_, badResp) = try await URLSession.shared.data(for: badReq)
        let badHTTP = try XCTUnwrap(badResp as? HTTPURLResponse)
        XCTAssertEqual(badHTTP.statusCode, 416)
    }

    func testTiersParsingAndBasemapLoopbackServing() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let zimURL = tmpDir.appendingPathComponent("world_base.zim")
        let idxURL = tmpDir.appendingPathComponent("world_base.zim.idx")
        let webpBytes = Data("RIFF\u{00}\u{00}\u{00}\u{00}WEBPBASE".utf8)
        var raw = Data(repeating: 0x00, count: 128)
        raw.append(webpBytes)
        try raw.write(to: zimURL)

        let idxObj: [String: Any] = [
            "schema": "nosignal.zim-idx.v1",
            "zim_filename": "world_base.zim",
            "region": "world",
            "title": "Offline World Base Map",
            "tile_count": 1,
            "tiers": [
                "terrain-lidar": ["14/1/2": [128, webpBytes.count]],
                "basemap": ["0/0/0": [128, webpBytes.count]]
            ]
        ]
        try JSONSerialization.data(withJSONObject: idxObj).write(to: idxURL)

        let reader = try ZimIdxClusterFallbackReader(zimURL: zimURL, idxURL: idxURL)
        XCTAssertEqual(reader.summary.tiers, ["basemap", "terrain-lidar"])

        let server = LoopbackZimServer()
        server.registerArchive(reader)
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        let (catData, _) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/api/catalog.json")!)
        let catObj = try XCTUnwrap(JSONSerialization.jsonObject(with: catData) as? [String: Any])
        let packs = try XCTUnwrap(catObj["packs"] as? [[String: Any]])
        XCTAssertEqual(packs.first?["tiers"] as? [String], ["basemap", "terrain-lidar"])
        XCTAssertEqual(packs.first?["archive_id"] as? String, "world_base")

        let (tileData, tileResp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/content/world_base/tiles/basemap/0/0/0.webp")!)
        let tileHTTP = try XCTUnwrap(tileResp as? HTTPURLResponse)
        XCTAssertEqual(tileHTTP.statusCode, 200)
        XCTAssertEqual(tileHTTP.value(forHTTPHeaderField: "Content-Type"), "image/webp")
        XCTAssertEqual(tileData, webpBytes)
    }

    func testRemoteCatalogDownloadsHtmlAndJsonParsing() throws {
        let html = """
        <!doctype html><html><body>
          <a href="../">../</a>
          <a href="sample_world_base.zim">sample_world_base.zim</a>
          <a href="sample_world_base.zim.idx">sample_world_base.zim.idx</a>
          <a href="nosignal_terrain_us-ut-zion.zim">nosignal_terrain_us-ut-zion.zim</a>
          <a href="nosignal_terrain_us-ut-zion.zim.idx">nosignal_terrain_us-ut-zion.zim.idx</a>
          <a href="nosignal_imagery_us_ut_z13.zim">nosignal_imagery_us_ut_z13.zim</a>
          <a href="nosignal_ui_ham.zim">nosignal_ui_ham.zim</a>
          <a href="ignore_me.txt">ignore_me.txt</a>
        </body></html>
        """
        let packs = RemoteCatalogParser.parseDownloadsDirectoryHTML(
            html: html,
            baseURL: "https://maps.example.org/"
        )
        XCTAssertEqual(packs.count, 4)
        let byName = Dictionary(uniqueKeysWithValues: packs.map { ($0.filename, $0) })

        let world = try XCTUnwrap(byName["sample_world_base.zim"])
        XCTAssertEqual(world.project, "basemap")
        XCTAssertEqual(world.url, "https://maps.example.org/downloads/sample_world_base.zim")
        XCTAssertEqual(world.idxUrl, "https://maps.example.org/downloads/sample_world_base.zim.idx")

        let zion = try XCTUnwrap(byName["nosignal_terrain_us-ut-zion.zim"])
        XCTAssertEqual(zion.project, "terrain")
        XCTAssertEqual(zion.region, "us-ut-zion")
        XCTAssertEqual(zion.idxUrl, "https://maps.example.org/downloads/nosignal_terrain_us-ut-zion.zim.idx")

        let imagery = try XCTUnwrap(byName["nosignal_imagery_us_ut_z13.zim"])
        XCTAssertEqual(imagery.project, "imagery")
        XCTAssertNil(imagery.idxUrl)

        let viewer = try XCTUnwrap(byName["nosignal_ui_ham.zim"])
        XCTAssertEqual(viewer.project, "viewer")

        let jsonStr = """
        {"archives":[{"filename":"region_a.zim","url":"/downloads/region_a.zim","idx_url":"/downloads/region_a.zim.idx","size_bytes":12345,"tiers":["terrain-base"]}]}
        """
        let jsonPacks = try XCTUnwrap(RemoteCatalogParser.parseCatalogJSON(data: Data(jsonStr.utf8), baseURL: "https://maps.example.org"))
        XCTAssertEqual(jsonPacks.count, 1)
        XCTAssertEqual(jsonPacks[0].url, "https://maps.example.org/downloads/region_a.zim")
        XCTAssertEqual(jsonPacks[0].idxUrl, "https://maps.example.org/downloads/region_a.zim.idx")
        XCTAssertEqual(jsonPacks[0].sizeBytes, 12345)
        XCTAssertEqual(jsonPacks[0].tiers, ["terrain-base"])
    }

    func testInfoPlistComplianceValidator() throws {
        let goodPlist = """
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
            <key>CFBundleDisplayName</key>
            <string>NoSignalMaps</string>
            <key>NSCameraUsageDescription</key>
            <string>Used only when you tap Scan QR to import a NoSignalDrop or NoSignalMesh ticket.</string>
            <key>NSLocationWhenInUseUsageDescription</key>
            <string>Centers the offline terrain map on your GPS position.</string>
            <key>NSLocationAlwaysAndWhenInUseUsageDescription</key>
            <string>Records continuous personal GPS tracks during an active track recording.</string>
            <key>NSLocalNetworkUsageDescription</key>
            <string>Used only when you explicitly scan or connect to local NoSignalMesh nodes.</string>
            <key>NSFaceIDUsageDescription</key>
            <string>Used to unlock local NoSignalMaps operator controls.</string>
            <key>ITSAppUsesNonExemptEncryption</key>
            <false/>
            <key>UIApplicationSceneManifest</key>
            <dict>
                <key>UIApplicationSupportsMultipleScenes</key>
                <false/>
            </dict>
            <key>NSBonjourServices</key>
            <array>
                <string>_nosignaldrop._tcp</string>
                <string>_nosignalmesh._tcp</string>
                <string>_openmapzim._tcp</string>
            </array>
            <key>CFBundleURLTypes</key>
            <array>
                <dict>
                    <key>CFBundleURLSchemes</key>
                    <array>
                        <string>nosignalmaps</string>
                        <string>nosignalmesh</string>
                    </array>
                </dict>
            </array>
            <key>NSAppTransportSecurity</key>
            <dict>
                <key>NSAllowsLocalNetworking</key>
                <true/>
                <key>NSAllowsArbitraryLoads</key>
                <false/>
            </dict>
        </dict>
        </plist>
        """
        let goodReport = try InfoPlistComplianceValidator.validate(plistData: Data(goodPlist.utf8))
        XCTAssertTrue(goodReport.isCompliant)
        XCTAssertTrue(goodReport.missingKeys.isEmpty)
        XCTAssertTrue(goodReport.violations.isEmpty)

        let badPlist = """
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
            <key>NSAppTransportSecurity</key>
            <dict>
                <key>NSAllowsArbitraryLoads</key>
                <true/>
            </dict>
        </dict>
        </plist>
        """
        let badReport = try InfoPlistComplianceValidator.validate(plistData: Data(badPlist.utf8))
        XCTAssertFalse(badReport.isCompliant)
        XCTAssertFalse(badReport.missingKeys.isEmpty)
        XCTAssertFalse(badReport.violations.isEmpty)
    }

    func testLanServerProbeClassifierCatalogDownloadsMeshNodeAndRejections() {
        let catalogJson = """
        {"packs":[{"filename":"nosignal_terrain_demo.zim","url":"/downloads/nosignal_terrain_demo.zim","project":"terrain"}]}
        """
        let catalogHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8091",
            host: "192.168.1.50",
            port: 8091,
            path: "/api/catalog.json",
            statusCode: 200,
            headers: ["Content-Type": "application/json"],
            bodyData: Data(catalogJson.utf8),
            source: "lan_probe"
        )
        XCTAssertNotNil(catalogHit)
        XCTAssertEqual(catalogHit?.kind, "catalog")
        XCTAssertEqual(catalogHit?.packCount, 1)
        XCTAssertFalse(catalogHit?.authRequired ?? true)

        let downloadsHtml = """
        <html><body>
          <a href="nosignal_basemap_world.zim">nosignal_basemap_world.zim</a>
          <a href="nosignal_basemap_world.zim.idx">nosignal_basemap_world.zim.idx</a>
          <a href="nosignal_terrain_demo.zim">nosignal_terrain_demo.zim</a>
        </body></html>
        """
        let downloadsHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8091",
            host: "192.168.1.50",
            port: 8091,
            path: "/downloads/",
            statusCode: 200,
            headers: ["Content-Type": "text/html"],
            bodyData: Data(downloadsHtml.utf8),
            source: "lan_probe"
        )
        XCTAssertNotNil(downloadsHit)
        XCTAssertEqual(downloadsHit?.kind, "downloads")
        XCTAssertEqual(downloadsHit?.packCount, 2)
        XCTAssertFalse(downloadsHit?.authRequired ?? true)

        let authMeshHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8113",
            host: "192.168.1.50",
            port: 8113,
            path: "/api/node/health",
            statusCode: 401,
            headers: [
                "Access-Control-Expose-Headers": "Content-Range, X-NoSignal-Manifest-Root, X-NoSignal-Drop-Url"
            ],
            bodyData: Data("{\"code\":\"AUTH_REQUIRED\"}".utf8),
            source: "lan_probe"
        )
        XCTAssertNotNil(authMeshHit)
        XCTAssertEqual(authMeshHit?.kind, "mesh_node")
        XCTAssertTrue(authMeshHit?.authRequired ?? false)

        // Fast-path: 401 with NoSignalMesh headers on /api/catalog.json identifies node in 1 request
        let fastAuthHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8113",
            host: "192.168.1.50",
            port: 8113,
            path: "/api/catalog.json",
            statusCode: 401,
            headers: [
                "Access-Control-Expose-Headers": "X-NoSignal-Manifest-Root, X-TerraZIM-Blake3-Root"
            ],
            bodyData: Data("{\"code\":\"AUTH_REQUIRED\"}".utf8),
            source: "lan_probe"
        )
        XCTAssertNotNil(fastAuthHit)
        XCTAssertEqual(fastAuthHit?.kind, "mesh_node")
        XCTAssertTrue(fastAuthHit?.authRequired ?? false)

        // Reject unrelated HTTP servers (router/printer/generic 401 or 200)
        XCTAssertNil(
            LanServerProbeClassifier.classifyHttpProbe(
                baseUrl: "http://192.168.1.1:8091",
                host: "192.168.1.1",
                port: 8091,
                path: "/api/node/health",
                statusCode: 401,
                headers: ["Server": "GenericRouter/1.0"],
                bodyData: Data("Unauthorized".utf8),
                source: "lan_probe"
            )
        )
        XCTAssertNil(
            LanServerProbeClassifier.classifyHttpProbe(
                baseUrl: "http://192.168.1.2:8091",
                host: "192.168.1.2",
                port: 8091,
                path: "/downloads/",
                statusCode: 200,
                headers: ["Content-Type": "text/html"],
                bodyData: Data("<html><body>No maps here</body></html>".utf8),
                source: "lan_probe"
            )
        )

        XCTAssertTrue(LanServerProbeClassifier.isPrivateRFC1918("192.168.1.10"))
        XCTAssertTrue(LanServerProbeClassifier.isPrivateRFC1918("172.16.0.5"))
        XCTAssertFalse(LanServerProbeClassifier.isPrivateRFC1918("8.8.8.8"))
        XCTAssertFalse(LanServerProbeClassifier.isPrivateRFC1918("100.64.0.1"))
    }

    func testSeedBootstrapVerifierCrossLanguageEd25519AndSecurityGates() throws {
        let trustedPub = "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c"
        let signedJson = #"{"catalog_seq":7,"catalog_url":"https://bootstrap.nosignalmaps.com/v1/catalog.json","channel":"prod","expires_at":"2027-12-20T16:00:00Z","http_mirrors":[{"id":"public-r2","label":"Public R2","priority":10,"url":"https://maps.nosignalmaps.com"},{"id":"archive-org","label":"Archive Org","priority":30,"url":"https://archive.org/download/nosignalmaps-flagship-packs"}],"issued_at":"2026-12-20T16:00:00Z","mesh_seeds":[{"endpoint_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","relay_url":"https://relay.example.org","role":"seed"}],"publisher_pubkey":"8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c","schema":"nosignal.bootstrap.v1","seed_gate":{"requires_token":true,"url":"https://seed.nosignalmaps.com"},"signature":"03fd5be7083a6aed4fba219ea56dbcec37fe7685e47b4c0d3c49887316c807f95ac99d4514af75973a32aa0f06f4d9dcb2dcb32730fe3a8abfdaf7e257e3a80d","signature_alg":"ed25519"}"#
        let validNow = ISO8601DateFormatter().date(from: "2026-12-21T00:00:00Z")!

        let verified = try SeedBootstrapVerifier.verify(
            rawJsonData: Data(signedJson.utf8),
            trustedPubkeyHexes: [trustedPub],
            minCatalogSeq: 7,
            now: validNow
        )
        XCTAssertEqual(verified.catalogSeq, 7)
        XCTAssertEqual(verified.channel, "prod")
        XCTAssertEqual(verified.meshSeeds.count, 1)
        XCTAssertEqual(verified.httpMirrors.count, 2)
        XCTAssertEqual(verified.seedGate?.requiresToken, true)

        // Rollback rejected
        XCTAssertThrowsError(
            try SeedBootstrapVerifier.verify(
                rawJsonData: Data(signedJson.utf8),
                trustedPubkeyHexes: [trustedPub],
                minCatalogSeq: 8,
                now: validNow
            )
        )

        // Untrusted key rejected
        XCTAssertThrowsError(
            try SeedBootstrapVerifier.verify(
                rawJsonData: Data(signedJson.utf8),
                trustedPubkeyHexes: [String(repeating: "f", count: 64)],
                minCatalogSeq: 0,
                now: validNow
            )
        )

        // Expiry rejected
        let expiredNow = ISO8601DateFormatter().date(from: "2028-01-01T00:00:00Z")!
        XCTAssertThrowsError(
            try SeedBootstrapVerifier.verify(
                rawJsonData: Data(signedJson.utf8),
                trustedPubkeyHexes: [trustedPub],
                minCatalogSeq: 0,
                now: expiredNow
            )
        )

        // Tamper rejected
        let tampered = signedJson.replacingOccurrences(of: "\"catalog_seq\":7", with: "\"catalog_seq\":99")
        XCTAssertThrowsError(
            try SeedBootstrapVerifier.verify(
                rawJsonData: Data(tampered.utf8),
                trustedPubkeyHexes: [trustedPub],
                minCatalogSeq: 0,
                now: validNow
            )
        )

        // Raw R2 and IP-literal relay invariants
        XCTAssertThrowsError(try SeedBootstrapVerifier.validateNonPrivateR2HttpsUrl("https://pub-123.r2.dev"))
        XCTAssertThrowsError(try SeedBootstrapVerifier.validateNonPrivateR2HttpsUrl("https://acct.r2.cloudflarestorage.com/bucket"))
        XCTAssertThrowsError(try SeedBootstrapVerifier.validateRelayUrl("https://192.0.2.10:3340"))
    }

    func testSeedGateLeaseRequestCanonicalSigning() throws {
        #if canImport(CryptoKit)
        let client = SeedGateLeaseClient(identityURL: FileManager.default.temporaryDirectory.appendingPathComponent("test_sg_id_\(UUID().uuidString).json"))
        let key = try client.loadOrCreatePrivateKey()
        let fixedDate = ISO8601DateFormatter().date(from: "2026-12-20T16:00:00Z")!
        let body = try SeedGateLeaseClient.buildSignedLeaseRequestBody(
            privateKey: key,
            filename: "nosignal_terrain_demo.zim",
            blake3Root: String(repeating: "a", count: 64),
            inviteToken: "beta-token",
            relayUrl: "https://relay.example.org",
            now: fixedDate,
            nonce: "0123456789abcdef0123456789abcdef"
        )
        let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
        XCTAssertEqual(obj["signature_alg"] as? String, "ed25519")
        XCTAssertEqual(obj["network_mode"] as? String, "internet_mesh")
        XCTAssertEqual(obj["relay_mode"] as? String, "default")
        XCTAssertEqual(obj["invite_token"] as? String, "beta-token")

        let sigHex = try XCTUnwrap(obj["signature"] as? String)
        let sigData = try XCTUnwrap(SeedBootstrapVerifier.hexToData(sigHex))
        let canonical = try SeedBootstrapVerifier.canonicalPayloadBytes(from: body)
        XCTAssertTrue(key.publicKey.isValidSignature(sigData, for: canonical))
        #endif
    }

    func testMeshAddrParsingAndAuthFreeDiscoveryClassification() throws {
        let addrJson = """
        {
          "endpoint_id": "\(String(repeating: "a", count: 64))",
          "seeded_blobs": [
            {"filename": "nosignal_terrain_demo.zim", "size_bytes": 123456, "blake3_root": "\(String(repeating: "b", count: 64))"},
            {"filename": "nosignal_terrain_demo.zim.idx", "size_bytes": 4096, "blake3_root": "\(String(repeating: "c", count: 64))"},
            {"filename": "personal_tracks_secret.zim", "size_bytes": 999, "blake3_root": "\(String(repeating: "d", count: 64))"}
          ]
        }
        """
        let parsed = try XCTUnwrap(
            RemoteCatalogParser.parseMeshAddrJSON(data: Data(addrJson.utf8), baseURL: "http://192.168.1.50:8113")
        )
        XCTAssertEqual(parsed.packs.count, 1)
        XCTAssertEqual(parsed.packs[0].filename, "nosignal_terrain_demo.zim")
        XCTAssertEqual(parsed.packs[0].idxUrl, "http://192.168.1.50:8113/downloads/nosignal_terrain_demo.zim.idx")
        XCTAssertEqual(parsed.packs[0].blake3Root, String(repeating: "b", count: 64))

        let hit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8113",
            host: "192.168.1.50",
            port: 8113,
            path: "/api/mesh/addr",
            statusCode: 200,
            headers: ["Content-Type": "application/json"],
            bodyData: Data(addrJson.utf8),
            source: "lan_probe"
        )
        XCTAssertNotNil(hit)
        XCTAssertFalse(hit?.authRequired ?? true)
        XCTAssertEqual(hit?.kind, "mesh_node")
        XCTAssertEqual(hit?.packCount, 1)
    }

    private func lonLatToTile(lon: Double, lat: Double, z: Int) -> (x: Int, y: Int) {
        let n = pow(2.0, Double(z))
        let x = Int(floor((lon + 180.0) / 360.0 * n))
        let latRad = lat * Double.pi / 180.0
        let y = Int(floor((1.0 - log(tan(latRad) + 1.0 / cos(latRad)) / Double.pi) / 2.0 * n))
        return (x, y)
    }

    func testRangeSlicePlannerPaceAndPolygonFiltering() throws {
        // Zion center: (-113.0263, 37.2982)
        let centerLon = -113.0263
        let centerLat = 37.2982
        let z16Center = lonLatToTile(lon: centerLon, lat: centerLat, z: 16)
        let z16Far = lonLatToTile(lon: centerLon + 0.35, lat: centerLat, z: 16) // ~19 mi away (outside 1 mi P ring)
        let z13Mid = lonLatToTile(lon: centerLon + 0.25, lat: centerLat, z: 13) // ~14 mi away (inside 25 mi C ring)
        let z10Outer = lonLatToTile(lon: centerLon + 1.1, lat: centerLat, z: 10) // ~60 mi away (inside 100 mi E ring)
        let z10VeryFar = lonLatToTile(lon: -107.0, lat: 41.0, z: 10) // >350 mi away (outside all rings)
        let z16PolyOnly = lonLatToTile(lon: -111.9, lat: 40.76, z: 16) // inside test polygon near SLC

        let idxJSON = """
        {
          "schema": "terrazim.zim-idx.v1",
          "zim_filename": "nosignal_terrain_ut.zim",
          "size_bytes": 10000000,
          "region": "us-ut",
          "title": "Utah Terrain Test",
          "bounds": [-114.0, 37.0, -109.0, 42.0],
          "tile_count": 6,
          "tiers": {
            "terrain-base": {
              "10/\(z10Outer.x)/\(z10Outer.y)": [100, 1000],
              "10/\(z10VeryFar.x)/\(z10VeryFar.y)": [1100, 500000],
              "13/\(z13Mid.x)/\(z13Mid.y)": [501100, 2000]
            },
            "terrain-lidar": {
              "16/\(z16Center.x)/\(z16Center.y)": [503100, 1500],
              "16/\(z16Far.x)/\(z16Far.y)": [504600, 250000],
              "16/\(z16PolyOnly.x)/\(z16PolyOnly.y)": [754600, 1200]
            },
            "imagery": {
              "0/0/0": [755800, 500]
            }
          }
        }
        """

        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("nsm_slice_test_\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }
        let idxURL = tmpDir.appendingPathComponent("nosignal_terrain_ut.zim.idx")
        try Data(idxJSON.utf8).write(to: idxURL)

        let rings = [
            SlicePaceRing(id: "P", radiusMi: 1, minZoom: 15, maxZoom: 16),
            SlicePaceRing(id: "A", radiusMi: 5, minZoom: 14, maxZoom: 15),
            SlicePaceRing(id: "C", radiusMi: 25, minZoom: 12, maxZoom: 13),
            SlicePaceRing(id: "E", radiusMi: 100, minZoom: 8, maxZoom: 11),
        ]

        // 1. PACE only
        let pacePlan = try ZimRangeSlicePlanner.planSlice(
            idxFileURL: idxURL,
            spec: AreaSliceSpec(paceCenterLon: centerLon, paceCenterLat: centerLat, paceRings: rings)
        )
        XCTAssertEqual(pacePlan.totalArchiveTiles, 7)
        XCTAssertEqual(pacePlan.header.title, "Utah Terrain Test")
        XCTAssertEqual(pacePlan.header.sizeBytes, 10_000_000)
        XCTAssertEqual(pacePlan.selectedTileCount, 4)
        let paceKeys = Set(pacePlan.spans.flatMap(\.tiles).map { "\($0.tier):\($0.z)/\($0.x)/\($0.y)" })
        XCTAssertTrue(paceKeys.contains("terrain-base:10/\(z10Outer.x)/\(z10Outer.y)"))
        XCTAssertTrue(paceKeys.contains("terrain-base:13/\(z13Mid.x)/\(z13Mid.y)"))
        XCTAssertTrue(paceKeys.contains("terrain-lidar:16/\(z16Center.x)/\(z16Center.y)"))
        XCTAssertTrue(paceKeys.contains("imagery:0/0/0"))
        XCTAssertFalse(paceKeys.contains("terrain-base:10/\(z10VeryFar.x)/\(z10VeryFar.y)"))
        XCTAssertFalse(paceKeys.contains("terrain-lidar:16/\(z16Far.x)/\(z16Far.y)"))
        XCTAssertFalse(paceKeys.contains("terrain-lidar:16/\(z16PolyOnly.x)/\(z16PolyOnly.y)"))
        // tightBounds MUST stay clamped to requested PACE circle even with imagery:0/0/0 included
        let tb = try XCTUnwrap(pacePlan.tightBounds)
        XCTAssertLessThan(tb[2] - tb[0], 10.0)
        // terrain-base:13 + terrain-lidar:16 center coalesce (gap=0), imagery:0/0/0 is separate (>64KiB gap)
        XCTAssertEqual(pacePlan.spans.count, 3)
        XCTAssertEqual(pacePlan.coalescedTransferBytes, 5000)
        XCTAssertGreaterThan(pacePlan.savingsPct, 99.0)

        // 2. PACE + Polygon union
        let poly: [[Double]] = [[-112.0, 40.7], [-111.8, 40.7], [-111.8, 40.85], [-112.0, 40.85]]
        let unionPlan = try ZimRangeSlicePlanner.planSlice(
            idxFileURL: idxURL,
            spec: AreaSliceSpec(paceCenterLon: centerLon, paceCenterLat: centerLat, paceRings: rings, polygon: poly)
        )
        XCTAssertEqual(unionPlan.selectedTileCount, 5)
        let unionKeys = Set(unionPlan.spans.flatMap(\.tiles).map { "\($0.tier):\($0.z)/\($0.x)/\($0.y)" })
        XCTAssertTrue(unionKeys.contains("terrain-lidar:16/\(z16PolyOnly.x)/\(z16PolyOnly.y)"))
    }

    func testRangeSliceArchiveServesThroughLoopbackServer() throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("nsm_slice_srv_\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let zimURL = tmpDir.appendingPathComponent("ut_slice_abcd1234.zim")
        let idxURL = tmpDir.appendingPathComponent("ut_slice_abcd1234.zim.idx")
        let tilePayload = Data("RIFF_FAKE_WEBP_TILE".utf8)
        var archiveBytes = Data("NSMSLIC1".utf8)
        let offset = UInt64(archiveBytes.count)
        archiveBytes.append(tilePayload)
        try archiveBytes.write(to: zimURL)

        let idxJSON = """
        {
          "schema": "terrazim.zim-idx.v1",
          "zim_filename": "ut_slice_abcd1234.zim",
          "zim_version": "6.3",
          "size_bytes": \(archiveBytes.count),
          "region": "us-ut",
          "title": "Utah Slice Test",
          "bounds": [-113.1, 37.2, -112.9, 37.4],
          "tile_count": 1,
          "tiers": {
            "imagery": {
              "12/762/1590": [\(offset), \(tilePayload.count)]
            },
            "terrain-base": {
              "8/47/99": [\(offset), \(tilePayload.count)],
              "13/1524/3180": [\(offset), \(tilePayload.count)]
            },
            "terrain-lidar": {
              "14/3048/6360": [\(offset), \(tilePayload.count)],
              "15/6096/12720": [\(offset), \(tilePayload.count)]
            }
          }
        }
        """
        try Data(idxJSON.utf8).write(to: idxURL)

        let reader = try ZimIdxClusterFallbackReader(zimURL: zimURL)
        XCTAssertEqual(reader.summary.tierZooms?["imagery"], [12, 12])
        XCTAssertEqual(reader.summary.tierZooms?["terrain-base"], [8, 13])
        XCTAssertEqual(reader.summary.tierZooms?["terrain-lidar"], [14, 15])
        let server = LoopbackZimServer()
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }
        server.registerArchive(reader)

        let url = URL(string: "http://127.0.0.1:\(port)/content/ut_slice_abcd1234/tiles/imagery/12/762/1590.webp")!
        let exp = expectation(description: "fetch sliced tile")
        var fetchedData: Data?
        var statusCode = 0
        URLSession.shared.dataTask(with: url) { data, resp, _ in
            statusCode = (resp as? HTTPURLResponse)?.statusCode ?? 0
            fetchedData = data
            exp.fulfill()
        }.resume()
        wait(for: [exp], timeout: 5.0)
        XCTAssertEqual(statusCode, 200)
        XCTAssertEqual(fetchedData, tilePayload)
    }

    func testMetadataInspectorDetectsTrailsBoundsAndTileTiersWithoutIdx() throws {
        let mapConfig: [String: Any] = [
            "title": "Zion Trails & Roads",
            "region": "us-ut-zion",
            "project": "trails",
            "bounds": [-113.22, 37.14, -112.82, 37.50],
            "minZoom": 8,
            "baseMaxZoom": 13,
            "lidarMinZoom": 14,
            "lidarMaxZoom": 15,
            "sources": [
                "trails": "data/trails_roads.geojson",
                "terrainBase": "tiles/terrain-base/{z}/{x}/{y}.webp",
                "terrainLidar": "tiles/terrain-lidar/{z}/{x}/{y}.webp"
            ]
        ]
        let cfgData = try JSONSerialization.data(withJSONObject: mapConfig)
        let entries: [String: Data] = [
            "map-config.json": cfgData,
            "data/trails_roads.geojson": Data("{\"type\":\"FeatureCollection\",\"features\":[]}".utf8)
        ]

        let meta = ZimMetadataInspector.inspect(
            hasEntry: { entries[$0] != nil },
            readEntryData: { entries[$0] },
            knownEntryPaths: [
                "data/trails_roads.geojson",
                "tiles/imagery/10/190/396.webp",
                "tiles/imagery/12/762/1587.webp"
            ]
        )
        XCTAssertEqual(meta.title, "Zion Trails & Roads")
        XCTAssertEqual(meta.region, "us-ut-zion")
        XCTAssertEqual(meta.bounds, [-113.22, 37.14, -112.82, 37.50])
        XCTAssertEqual(meta.tiers, ["imagery", "terrain-base", "terrain-lidar", "trails"])
        XCTAssertEqual(meta.tierZooms["imagery"], [10, 12])
        XCTAssertEqual(meta.tierZooms["terrain-base"], [8, 13])
        XCTAssertEqual(meta.tierZooms["terrain-lidar"], [14, 15])
    }

    func testMetadataInspectorDetectsFourSegmentImageryTiles() throws {
        let mapConfig: [String: Any] = [
            "schema": "terrazim.imagery-config.v1",
            "region": "us-ut-zion",
            "title": "Zion Imagery",
            "bounds": [-113.02, 37.18, -112.88, 37.31],
            "minZoom": 0,
            "maxZoom": 19
        ]
        let cfgData = try JSONSerialization.data(withJSONObject: mapConfig)
        let entries: [String: Data] = ["map-config.json": cfgData]

        let meta = ZimMetadataInspector.inspect(
            hasEntry: { entries[$0] != nil },
            readEntryData: { entries[$0] },
            knownEntryPaths: [
                "tiles/10/190/397.webp",
                "tiles/14/3048/6359.webp"
            ]
        )
        XCTAssertEqual(meta.region, "us-ut-zion")
        XCTAssertEqual(meta.bounds, [-113.02, 37.18, -112.88, 37.31])
        XCTAssertEqual(meta.tiers, ["imagery"])
        XCTAssertEqual(meta.tierZooms["imagery"], [0, 19])

        // Also works without map-config.json via 4-segment path scan
        let bareMeta = ZimMetadataInspector.inspect(
            hasEntry: { _ in false },
            readEntryData: { _ in nil },
            knownEntryPaths: [
                "tiles/11/381/794.webp",
                "tiles/13/1524/3180.webp"
            ]
        )
        XCTAssertEqual(bareMeta.tiers, ["imagery"])
        XCTAssertEqual(bareMeta.tierZooms["imagery"], [11, 13])
    }

    func testMetadataInspectorDetectsMarineZimS102BathyAndEncTiers() throws {
        let mapConfig: [String: Any] = [
            "region": "us-se-fl-keys",
            "title": "MarineZIM FL & Keys",
            "bounds": [-83.6, 24.3, -79.8, 28.6],
            "vectorMaxZoom": 15,
            "terrainMaxZoom": 13,
            "s102MinZoom": 14,
            "s102MaxZoom": 15,
            "hasS102": true,
            "datums": ["depths": "MLLW", "clearances": "MHW"],
            "sources": [
                "vector": "tiles/{z}/{x}/{y}.pbf",
                "terrain": "terrain/{z}/{x}/{y}.webp",
                "terrainS102": "terrain-s102/{z}/{x}/{y}.webp"
            ]
        ]
        let cfgData = try JSONSerialization.data(withJSONObject: mapConfig)
        let entries: [String: Data] = ["map-config.json": cfgData]

        let meta = ZimMetadataInspector.inspect(
            hasEntry: { entries[$0] != nil },
            readEntryData: { entries[$0] }
        )
        XCTAssertEqual(meta.region, "us-se-fl-keys")
        XCTAssertEqual(meta.bounds, [-83.6, 24.3, -79.8, 28.6])
        XCTAssertEqual(meta.tiers, ["marine-bathy", "marine-enc", "marine-s102"])
        XCTAssertEqual(meta.tierZooms["marine-s102"], [14, 15])
        XCTAssertEqual(meta.tierZooms["marine-bathy"], [0, 13])
        XCTAssertEqual(meta.tierZooms["marine-enc"], [0, 15])

        // Also detects from bare entry paths without map-config.json
        let bareMeta = ZimMetadataInspector.inspect(
            hasEntry: { _ in false },
            readEntryData: { _ in nil },
            knownEntryPaths: [
                "terrain/12/1108/1719.webp",
                "terrain-s102/14/4470/7038.webp",
                "tiles/14/4470/7038.pbf"
            ]
        )
        XCTAssertEqual(bareMeta.tiers, ["marine-bathy", "marine-enc", "marine-s102"])
        XCTAssertEqual(bareMeta.tierZooms["marine-s102"], [14, 14])
        XCTAssertEqual(bareMeta.tierZooms["marine-bathy"], [12, 12])
        XCTAssertEqual(bareMeta.tierZooms["marine-enc"], [14, 14])
    }

    func testZstdCompressedZimClustersStandard32AndExtended64Bit() throws {
        // Synthetic openZIM 6.3 archives with comp=5 (Zstd) clusters containing map-config.json & data/trails_roads.geojson
        let z32B64 = "WklNBAYAAwAAAAAAAAAAAAAAAAAAAAAAAgAAAAEAAABiAAAAAAAAAAAAAAAAAAAAvgAAAAAAAABQAAAAAAAAAAAAAAAAAAAAvwEAAAAAAABhcHBsaWNhdGlvbi9qc29uAAByAAAAAAAAAJ0AAAAAAAAAAAAAQwAAAAAAAAAAAAAAAGRhdGEvdHJhaWxzX3JvYWRzLmdlb2pzb24AAAAAAEMAAAAAAAAAAAEAAABtYXAtY29uZmlnLmpzb24AAMYAAAAAAAAABSi1L/0EWF0HAJLOLiaQp+n///+/bq/VZDFNrh5b7aXb/nZlsZLYi/dtNdv/VizF2Pb5OzH+LWxYfQ7otGUFgdbNeSaHkGvcnxqWFj4Xg+RizHnSLijpNEyA2vVzvaG20ZIBpWfyt+5R/hSZGBkmkSg4EIwZSy4GcRAguQYOhDFjWbo95/Bu81x/nuNW6HMIDty6WH2eKx5yjZVsqMqivU+uWaPl6Lm+ZHLI8Fx/67pRCFoDZambHjyTa+TQn5QCUCilHpRSAQERAGVmLf7Qiwa+gAPtwpDwNFfnZCnjtRcNjg02SfCzj0qDwmmj2uTU1ERslgH6KQeyAAAAAAAAAAAAAAAAAAAAAA=="
        let z64B64 = "WklNBAYAAwAAAAAAAAAAAAAAAAAAAAAAAgAAAAEAAABiAAAAAAAAAAAAAAAAAAAAvgAAAAAAAABQAAAAAAAAAAAAAAAAAAAAwQEAAAAAAABhcHBsaWNhdGlvbi9qc29uAAByAAAAAAAAAJ0AAAAAAAAAAAAAQwAAAAAAAAAAAAAAAGRhdGEvdHJhaWxzX3JvYWRzLmdlb2pzb24AAAAAAEMAAAAAAAAAAAEAAABtYXAtY29uZmlnLmpzb24AAMYAAAAAAAAAFSi1L/0EWG0HAEIOLieQp+n/////8+7KTRbT5Oqx1V667XZdoeySe/G+rWb734ql6NzeTwIx/i1sWH0Q6LRlhUDr5jyVQ8g17k8NSwufiiWp1nKetAtLOg0VoHb9VG+ofbR0QOmp/K17lD9FFiNjiUQBgljrYFIxBEKQpBpAkrUOhun2nMO7zVP9eY47QZ9DcODWxerzVPGQa7xkQ10W7X1yzRotR091JpVDhqf6W9eNQtAaKEvd9OCpXCOH/mQAKIwHIyAUAGVmLf7Qiwa+gAPtwpDwNFfnZCnjtRcNjg02SfCzj0qDwmmj2uTU1MCJD7QBMB4AFucYNN0AAAAAAAAAAAAAAAAAAAAA"

        for (label, b64, expectExt) in [("32-bit", z32B64, false), ("64-bit", z64B64, true)] {
            let tmpURL = FileManager.default.temporaryDirectory
                .appendingPathComponent("test_zstd_\(label)_\(UUID().uuidString).zim")
            defer { try? FileManager.default.removeItem(at: tmpURL) }
            let raw = try XCTUnwrap(Data(base64Encoded: b64))
            try raw.write(to: tmpURL)

            let reader = try ZimIdxClusterFallbackReader(zimURL: tmpURL)
            XCTAssertEqual(reader.summary.region, "us-ut-test", label)
            XCTAssertEqual(reader.summary.title, "Zstd Test", label)
            XCTAssertEqual(reader.summary.tiers, ["trails"], label)

            let cfg = try XCTUnwrap(try reader.readEntry(path: "map-config.json"), label)
            let cfgObj = try XCTUnwrap(JSONSerialization.jsonObject(with: cfg.data) as? [String: Any], label)
            XCTAssertEqual(cfgObj["region"] as? String, "us-ut-test", label)

            let geo = try XCTUnwrap(try reader.readEntry(path: "data/trails_roads.geojson"), label)
            let fc = try XCTUnwrap(JSONSerialization.jsonObject(with: geo.data) as? [String: Any], label)
            let feats = try XCTUnwrap(fc["features"] as? [[String: Any]], label)
            XCTAssertEqual(feats.count, 1, label)

            let stats = try XCTUnwrap(reader.clusterStats(for: "data/trails_roads.geojson"), label)
            XCTAssertEqual(stats.compression, 5, label)
            XCTAssertEqual(stats.extended, expectExt, label)
            XCTAssertGreaterThan(stats.decompressedBytes, 0, label)
        }
    }

    func testRealLocalZstdArchivesIfPresent() throws {
        let trailsURL = URL(fileURLWithPath: "/tmp/nosignal_media_zims/terrazim_trails_us-ut-zion.orig_zstd.zim")
        if FileManager.default.fileExists(atPath: trailsURL.path) {
            let reader = try ZimIdxClusterFallbackReader(zimURL: trailsURL)
            XCTAssertTrue(reader.summary.tiers.contains("trails"), "tiers=\(reader.summary.tiers)")
            let cfg = try XCTUnwrap(try reader.readEntry(path: "map-config.json"))
            XCTAssertFalse(cfg.data.isEmpty)
            let geo = try XCTUnwrap(try reader.readEntry(path: "data/trails_roads.geojson"))
            let fc = try XCTUnwrap(JSONSerialization.jsonObject(with: geo.data) as? [String: Any])
            let feats = try XCTUnwrap(fc["features"] as? [[String: Any]])
            XCTAssertEqual(feats.count, 215)
            if let st = reader.clusterStats(for: "data/trails_roads.geojson") {
                print("ZSTD_TRAILS_STATS comp=\(st.compression) ext=\(st.extended) compBytes=\(st.compressedBytes) decBytes=\(st.decompressedBytes) features=\(feats.count)")
            }
        }

        let marineURL = URL(fileURLWithPath: "/tmp/nosignal_media_zims/marinezim_us_se_fl_keys_20261214.zim")
        if FileManager.default.fileExists(atPath: marineURL.path) {
            let t0 = Date()
            let reader = try ZimIdxClusterFallbackReader(zimURL: marineURL)
            let initMs = Int(Date().timeIntervalSince(t0) * 1000)
            XCTAssertTrue(reader.summary.tiers.contains("marine-s102"), "tiers=\(reader.summary.tiers)")
            XCTAssertTrue(reader.summary.tiers.contains("marine-bathy"), "tiers=\(reader.summary.tiers)")
            XCTAssertTrue(reader.summary.tiers.contains("marine-enc"), "tiers=\(reader.summary.tiers)")
            let cfg = try XCTUnwrap(try reader.readEntry(path: "map-config.json"))
            XCTAssertFalse(cfg.data.isEmpty)
            let tile = try XCTUnwrap(try reader.readEntry(path: "terrain-s102/14/4470/7038.webp"))
            XCTAssertGreaterThan(tile.data.count, 1000)
            XCTAssertEqual(String(data: tile.data.prefix(4), encoding: .ascii), "RIFF")
            if let st = reader.clusterStats(for: "terrain-s102/14/4470/7038.webp") {
                print("ZSTD_MARINE_STATS initMs=\(initMs) comp=\(st.compression) ext=\(st.extended) compBytes=\(st.compressedBytes) decBytes=\(st.decompressedBytes) tileBytes=\(tile.data.count) tiers=\(reader.summary.tiers)")
            }
        }
    }

    func testMarineUhdOverlayMetadataLoopbackAndIdxRange() async throws {
        let mapConfig: [String: Any] = [
            "project": "marinezim",
            "layerKind": "marine-s102-uhd",
            "region": "us-se-fl-keys",
            "title": "FL Keys UHD S-102",
            "bounds": [-82.70, 24.44, -80.28, 27.66],
            "s102MinZoom": 16,
            "s102MaxZoom": 17,
            "hasS102": true,
            "datums": ["depths": "MLLW"],
            "coverageUrl": "coverage.geojson",
            "uhdCoverageBoxes": [
                [-81.75, 24.44, -81.71, 24.48],
                [-82.68, 27.60, -82.63, 27.64]
            ],
            "sources": [
                "terrainS102": "terrain-s102/{z}/{x}/{y}.webp"
            ]
        ]
        let cfgData = try JSONSerialization.data(withJSONObject: mapConfig)
        let entries: [String: Data] = [
            "map-config.json": cfgData,
            "coverage.geojson": Data("{\"type\":\"FeatureCollection\",\"features\":[]}".utf8)
        ]

        // 1. ZimMetadataInspector detects marine-s102 ONLY (no false marine-bathy / marine-enc)
        let meta = ZimMetadataInspector.inspect(
            hasEntry: { entries[$0] != nil },
            readEntryData: { entries[$0] },
            knownEntryPaths: [
                "terrain-s102/16/17888/28154.webp",
                "terrain-s102/17/35776/56308.webp"
            ]
        )
        XCTAssertEqual(meta.layerKind, "marine-s102-uhd")
        XCTAssertEqual(meta.coverageUrl, "coverage.geojson")
        XCTAssertEqual(meta.uhdCoverageBoxes?.count, 2)
        XCTAssertEqual(meta.tiers, ["marine-s102"])
        XCTAssertEqual(meta.tierZooms["marine-s102"], [16, 17])

        // 2. Auto-detect coverage.geojson even if omitted from map-config.json
        let bareMeta = ZimMetadataInspector.inspect(
            hasEntry: { $0 == "coverage.geojson" },
            readEntryData: { _ in nil },
            knownEntryPaths: ["terrain-s102/17/35776/56308.webp"]
        )
        XCTAssertEqual(bareMeta.coverageUrl, "coverage.geojson")
        XCTAssertEqual(bareMeta.tiers, ["marine-s102"])
        XCTAssertEqual(bareMeta.tierZooms["marine-s102"], [17, 17])

        // 3. Sparse .zim.idx resolves terrain-s102/{16,17} and terrain/12 via resolveIdxRange + LoopbackZimServer
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("nsm_uhd_test_\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let zimURL = tmpDir.appendingPathComponent("marinezim_s102_uhd_us_se_fl_keys.zim")
        let idxURL = tmpDir.appendingPathComponent("marinezim_s102_uhd_us_se_fl_keys.zim.idx")
        let tile16 = Data("RIFF_Z16_WEBP_TILE".utf8)
        let tile17 = Data("RIFF_Z17_WEBP_TILE".utf8)
        let bathy12 = Data("RIFF_Z12_BATHY_WEBP".utf8)
        var raw = Data(repeating: 0x00, count: 64)
        let off16 = raw.count
        raw.append(tile16)
        let off17 = raw.count
        raw.append(tile17)
        let off12 = raw.count
        raw.append(bathy12)
        try raw.write(to: zimURL)

        let idxObj: [String: Any] = [
            "schema": "nosignal.zim-idx.v1",
            "zim_filename": "marinezim_s102_uhd_us_se_fl_keys.zim",
            "region": "us-se-fl-keys",
            "title": "FL Keys UHD S-102",
            "layer_kind": "marine-s102-uhd",
            "coverage_url": "coverage.geojson",
            "coverage_boxes": [
                [-81.75, 24.44, -81.71, 24.48],
                [-82.68, 27.60, -82.63, 27.64]
            ],
            "bounds": [-82.70, 24.44, -80.28, 27.66],
            "tile_count": 3,
            "tiers": [
                "terrain-s102": [
                    "16/17888/28154": [off16, tile16.count],
                    "17/35776/56308": [off17, tile17.count]
                ],
                "terrain": [
                    "12/1108/1719": [off12, bathy12.count]
                ]
            ]
        ]
        try JSONSerialization.data(withJSONObject: idxObj).write(to: idxURL)

        let reader = try ZimIdxClusterFallbackReader(zimURL: zimURL, idxURL: idxURL)
        XCTAssertEqual(reader.summary.layerKind, "marine-s102-uhd")
        XCTAssertEqual(reader.summary.coverageUrl, "coverage.geojson")
        XCTAssertEqual(reader.summary.uhdCoverageBoxes?.count, 2)
        XCTAssertEqual(reader.summary.tierZooms?["terrain-s102"], [16, 17])
        XCTAssertEqual(reader.summary.tierZooms?["marine-s102"], [16, 17])
        XCTAssertTrue(reader.summary.tiers.contains("marine-s102"))
        XCTAssertTrue(reader.hasEntry(path: "terrain-s102/16/17888/28154.webp"))
        XCTAssertTrue(reader.hasEntry(path: "terrain-s102/17/35776/56308.webp"))
        XCTAssertTrue(reader.hasEntry(path: "terrain/12/1108/1719.webp"))

        let dict = reader.summary.toDictionary()
        XCTAssertEqual(dict["layerKind"] as? String, "marine-s102-uhd")
        XCTAssertEqual(dict["coverageUrl"] as? String, "coverage.geojson")
        XCTAssertEqual((dict["uhdCoverageBoxes"] as? [[Double]])?.count, 2)

        let server = LoopbackZimServer()
        server.registerArchive(reader)
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        let (catData, _) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/api/catalog.json")!)
        let catObj = try XCTUnwrap(JSONSerialization.jsonObject(with: catData) as? [String: Any])
        let packs = try XCTUnwrap(catObj["packs"] as? [[String: Any]])
        let pack = try XCTUnwrap(packs.first)
        XCTAssertEqual(pack["layer_kind"] as? String, "marine-s102-uhd")
        XCTAssertEqual(pack["coverage_url"] as? String, "/content/marinezim_s102_uhd_us_se_fl_keys/coverage.geojson")
        XCTAssertEqual((pack["coverage_boxes"] as? [[Double]])?.count, 2)
        XCTAssertEqual((pack["tier_zooms"] as? [String: [Int]])?["terrain-s102"], [16, 17])

        let (t16Data, t16Resp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/content/marinezim_s102_uhd_us_se_fl_keys/terrain-s102/16/17888/28154.webp")!)
        XCTAssertEqual((t16Resp as? HTTPURLResponse)?.statusCode, 200)
        XCTAssertEqual((t16Resp as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type"), "image/webp")
        XCTAssertEqual(t16Data, tile16)

        let (t17Data, t17Resp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/content/marinezim_s102_uhd_us_se_fl_keys/terrain-s102/17/35776/56308.webp")!)
        XCTAssertEqual((t17Resp as? HTTPURLResponse)?.statusCode, 200)
        XCTAssertEqual((t17Resp as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type"), "image/webp")
        XCTAssertEqual(t17Data, tile17)

        let (b12Data, b12Resp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/content/marinezim_s102_uhd_us_se_fl_keys/terrain/12/1108/1719.webp")!)
        XCTAssertEqual((b12Resp as? HTTPURLResponse)?.statusCode, 200)
        XCTAssertEqual(b12Data, bathy12)
    }

    func testRangeSlicePlannerMarineS102Z17AndRemoteCatalogUhdFields() throws {
        // USNS Vandenberg center: (-81.733, 24.458)
        let centerLon = -81.733
        let centerLat = 24.458
        let z16Hit = lonLatToTile(lon: centerLon, lat: centerLat, z: 16)
        let z17Hit = lonLatToTile(lon: centerLon, lat: centerLat, z: 17)
        let z17Far = lonLatToTile(lon: -82.655, lat: 27.620, z: 17) // ~225 mi away (Tampa Skyway)

        let idxJSON = """
        {
          "schema": "nosignal.zim-idx.v1",
          "zim_filename": "marinezim_s102_uhd_us_se_fl_keys.zim",
          "layer_kind": "marine-s102-uhd",
          "size_bytes": 200000,
          "region": "us-se-fl-keys",
          "title": "FL Keys UHD S-102",
          "bounds": [-82.70, 24.44, -80.28, 27.66],
          "tile_count": 3,
          "tiers": {
            "terrain-s102": {
              "16/\(z16Hit.x)/\(z16Hit.y)": [100, 3000],
              "17/\(z17Hit.x)/\(z17Hit.y)": [3100, 3200],
              "17/\(z17Far.x)/\(z17Far.y)": [100000, 3500]
            }
          }
        }
        """
        let tmpURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("nsm_s102_slice_\(UUID().uuidString).zim.idx")
        defer { try? FileManager.default.removeItem(at: tmpURL) }
        try Data(idxJSON.utf8).write(to: tmpURL)

        let rings = [
            SlicePaceRing(id: "P", radiusMi: 1, minZoom: 16, maxZoom: 17),
            SlicePaceRing(id: "A", radiusMi: 5, minZoom: 15, maxZoom: 16)
        ]
        let plan = try ZimRangeSlicePlanner.planSlice(
            idxFileURL: tmpURL,
            spec: AreaSliceSpec(
                paceCenterLon: centerLon,
                paceCenterLat: centerLat,
                paceRings: rings,
                allowedTiers: ["terrain-s102"]
            )
        )
        XCTAssertEqual(plan.selectedTileCount, 2)
        let keys = Set(plan.spans.flatMap(\.tiles).map { "\($0.tier):\($0.z)/\($0.x)/\($0.y)" })
        XCTAssertTrue(keys.contains("terrain-s102:16/\(z16Hit.x)/\(z16Hit.y)"))
        XCTAssertTrue(keys.contains("terrain-s102:17/\(z17Hit.x)/\(z17Hit.y)"))
        XCTAssertFalse(keys.contains("terrain-s102:17/\(z17Far.x)/\(z17Far.y)"))

        let jsonStr = """
        {
          "packs": [
            {
              "filename": "marinezim_s102_uhd_us_se_fl_keys.zim",
              "url": "/downloads/marinezim_s102_uhd_us_se_fl_keys.zim",
              "idx_url": "/downloads/marinezim_s102_uhd_us_se_fl_keys.zim.idx",
              "layer_kind": "marine-s102-uhd",
              "tiers": ["marine-s102"],
              "tier_zooms": {"marine-s102": [16, 17]},
              "uhd_coverage_boxes": [[-81.75, 24.44, -81.71, 24.48]]
            }
          ]
        }
        """
        let parsed = try XCTUnwrap(
            RemoteCatalogParser.parseCatalogJSON(data: Data(jsonStr.utf8), baseURL: "https://maps.example.org")
        )
        XCTAssertEqual(parsed.count, 1)
        XCTAssertEqual(parsed[0].project, "marinezim")
        XCTAssertEqual(parsed[0].layerKind, "marine-s102-uhd")
        XCTAssertEqual(parsed[0].tierZooms?["marine-s102"], [16, 17])
        XCTAssertEqual(parsed[0].uhdCoverageBoxes, [[-81.75, 24.44, -81.71, 24.48]])
        let remoteDict = parsed[0].toDictionary()
        XCTAssertEqual(remoteDict["layerKind"] as? String, "marine-s102-uhd")
        XCTAssertEqual((remoteDict["tierZooms"] as? [String: [Int]])?["marine-s102"], [16, 17])
        XCTAssertEqual((remoteDict["uhdCoverageBoxes"] as? [[Double]])?.count, 1)
    }

    func testTerrainUhdZ16Z17InspectionCatalogMdnsAndBootstrapPinning() throws {
        // Exact map-config.json emitted by `terrazim/uhd_lidar.py` (no `sources` block, multi-box `uhdBounds`)
        let uhdConfig = """
        {
          "schema": "terrazim.map-config.v1",
          "packId": "nosignal_terrain_uhd_pnw_cascades_olympics",
          "layerKind": "terrazim",
          "layerType": "terrain-uhd",
          "region": "pnw_cascades_olympics",
          "title": "UHD 1m: Cascades & Olympics",
          "bounds": [-124.75, 45.8, -120.2, 49.0],
          "uhdBounds": [[-124.75, 47.4, -123.0, 48.2], [-122.4, 45.8, -120.2, 49.0]],
          "minZoom": 16,
          "maxZoom": 17,
          "uhdLidarMaxZoom": 17,
          "hasLidar": true,
          "overlaysBasePacks": ["us-wa"],
          "tilePathTemplate": "tiles/terrain-lidar/{z}/{x}/{y}.webp"
        }
        """
        let inspected = ZimMetadataInspector.inspect(
            hasEntry: { $0 == "map-config.json" },
            readEntryData: { $0 == "map-config.json" ? Data(uhdConfig.utf8) : nil }
        )
        XCTAssertEqual(inspected.layerKind, "terrain-uhd")
        XCTAssertEqual(inspected.tiers, ["terrain-lidar"])
        XCTAssertFalse(inspected.tiers.contains("terrain-base"))
        XCTAssertEqual(inspected.tierZooms["terrain-lidar"], [16, 17])
        XCTAssertEqual(inspected.uhdCoverageBoxes?.count, 2)

        // Catalog parsing for terrain-uhd with multi-box `uhdBounds` & `overlaysBasePacks`
        let catJson = """
        {
          "packs": [
            {
              "filename": "nosignal_terrain_uhd_ca_yosemite.zim",
              "url": "/downloads/nosignal_terrain_uhd_ca_yosemite.zim",
              "idx_url": "/downloads/nosignal_terrain_uhd_ca_yosemite.zim.idx",
              "layer_kind": "terrazim",
              "layerType": "terrain-uhd",
              "tier_zooms": {"terrain-lidar": [16, 17]},
              "uhdBounds": [[-119.9, 37.5, -119.2, 38.2]],
              "overlaysBasePacks": ["us-ca"]
            }
          ]
        }
        """
        let parsed = try XCTUnwrap(
            RemoteCatalogParser.parseCatalogJSON(data: Data(catJson.utf8), baseURL: "https://maps.example.org")
        )
        XCTAssertEqual(parsed.count, 1)
        XCTAssertEqual(parsed[0].layerKind, "terrain-uhd")
        XCTAssertEqual(parsed[0].tierZooms?["terrain-lidar"], [16, 17])
        XCTAssertEqual(parsed[0].uhdCoverageBoxes, [[-119.9, 37.5, -119.2, 38.2]])
        XCTAssertEqual(parsed[0].overlaysBasePacks, ["us-ca"])

        // Aligned mDNS discovery & pinned official Ed25519 bootstrap pubkey
        XCTAssertTrue(LanServerDiscovery.bonjourServiceTypes.contains("_nosignalmesh._tcp"))
        XCTAssertTrue(LanServerDiscovery.bonjourServiceTypes.contains("_openmapzim._tcp"))
        XCTAssertTrue(LanServerDiscovery.defaultProbePorts.contains(8093))
        XCTAssertTrue(LanServerDiscovery.defaultProbePorts.contains(8094))
        XCTAssertTrue(LanServerDiscovery.defaultProbePorts.contains(443))
        XCTAssertTrue(LanServerDiscovery.defaultProbePorts.contains(8091))
        XCTAssertTrue(SeedBootstrapVerifier.isHex64(SeedBootstrapVerifier.defaultOfficialPubkeyHex))
        XCTAssertTrue(SeedBootstrapVerifier.isOfficialBootstrapURL("https://bootstrap.nosignalmaps.com/v1/bootstrap.json"))
        XCTAssertFalse(SeedBootstrapVerifier.isOfficialBootstrapURL("https://selfhosted.example.org/bootstrap.json"))
    }

    func testLoopbackCorsOriginAllowlistAndRejection() async throws {
        // Static allowlist checks
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("capacitor://localhost"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("ionic://localhost"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("http://localhost"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("http://localhost:5173"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("http://127.0.0.1:8091"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("https://localhost:8443"))
        XCTAssertTrue(LoopbackZimServer.isAllowedCorsOrigin("http://[::1]:8080"))

        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("https://evil.example"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("http://localhost.evil.example"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("null"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("capacitor://evil.example"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("http://user@localhost"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin("http://localhost/path"))
        XCTAssertFalse(LoopbackZimServer.isAllowedCorsOrigin(""))

        let server = LoopbackZimServer()
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }
        let catalogURL = URL(string: "http://127.0.0.1:\(port)/api/catalog.json")!

        // 1. Disallowed cross-origin request rejected with 403 and no ACAO header
        var evilReq = URLRequest(url: catalogURL)
        evilReq.setValue("https://evil.example", forHTTPHeaderField: "Origin")
        let (_, evilResp) = try await URLSession.shared.data(for: evilReq)
        let evilHTTP = try XCTUnwrap(evilResp as? HTTPURLResponse)
        XCTAssertEqual(evilHTTP.statusCode, 403)
        XCTAssertNil(evilHTTP.value(forHTTPHeaderField: "Access-Control-Allow-Origin"))
        XCTAssertEqual(evilHTTP.value(forHTTPHeaderField: "X-Content-Type-Options"), "nosniff")

        // 2. Disallowed OPTIONS preflight also rejected with 403
        var evilOpt = URLRequest(url: catalogURL)
        evilOpt.httpMethod = "OPTIONS"
        evilOpt.setValue("https://evil.example", forHTTPHeaderField: "Origin")
        let (_, evilOptResp) = try await URLSession.shared.data(for: evilOpt)
        let evilOptHTTP = try XCTUnwrap(evilOptResp as? HTTPURLResponse)
        XCTAssertEqual(evilOptHTTP.statusCode, 403)

        // 3. Allowed Capacitor origin reflected exactly (never "*") with Vary: Origin
        var capReq = URLRequest(url: catalogURL)
        capReq.setValue("capacitor://localhost", forHTTPHeaderField: "Origin")
        let (_, capResp) = try await URLSession.shared.data(for: capReq)
        let capHTTP = try XCTUnwrap(capResp as? HTTPURLResponse)
        XCTAssertEqual(capHTTP.statusCode, 200)
        XCTAssertEqual(capHTTP.value(forHTTPHeaderField: "Access-Control-Allow-Origin"), "capacitor://localhost")
        XCTAssertEqual(capHTTP.value(forHTTPHeaderField: "Vary"), "Origin")
        XCTAssertEqual(capHTTP.value(forHTTPHeaderField: "X-Content-Type-Options"), "nosniff")

        // 4. Request without Origin omits wildcard "*"
        let (_, bareResp) = try await URLSession.shared.data(from: catalogURL)
        let bareHTTP = try XCTUnwrap(bareResp as? HTTPURLResponse)
        XCTAssertEqual(bareHTTP.statusCode, 200)
        XCTAssertNil(bareHTTP.value(forHTTPHeaderField: "Access-Control-Allow-Origin"))
    }

    func testLoopbackDownloadStreamsInBoundedChunks() async throws {
        final class ChunkTrackingMockReader: ZimArchiveReader, @unchecked Sendable {
            let summary: ZimCatalogSummary
            let payload: Data
            private let lock = NSLock()
            private(set) var readCalls = 0
            private(set) var maxChunkRequested: UInt64 = 0

            init(filename: String, payload: Data) {
                self.payload = payload
                self.summary = ZimCatalogSummary(
                    archiveId: "stream_test",
                    filename: filename,
                    title: "Stream Test",
                    region: "test",
                    sizeBytes: UInt64(payload.count),
                    hasSpatialIndex: false,
                    tiers: ["terrain-base"]
                )
            }

            func hasEntry(path: String) -> Bool { false }
            func readEntry(path: String) throws -> ZimEntryPayload? { nil }

            func readRawRange(offset: UInt64, length: UInt64) throws -> Data? {
                lock.lock()
                readCalls += 1
                if length > maxChunkRequested { maxChunkRequested = length }
                lock.unlock()
                let start = Int(offset)
                let end = min(payload.count, start + Int(length))
                guard start < end else { return Data() }
                return payload[start..<end]
            }
        }

        // 1.25 MiB synthetic archive (> 2x 512 KiB chunk size => requires 3 streamed reads)
        let totalSize = 1_310_720
        var synthetic = Data(count: totalSize)
        synthetic.withUnsafeMutableBytes { ptr in
            guard let base = ptr.baseAddress?.assumingMemoryBound(to: UInt8.self) else { return }
            for i in 0..<totalSize {
                base[i] = UInt8((i &* 31 &+ 7) & 0xFF)
            }
        }

        let reader = ChunkTrackingMockReader(filename: "stream_test.zim", payload: synthetic)
        let server = LoopbackZimServer()
        server.registerArchive(reader)
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        let dlURL = URL(string: "http://127.0.0.1:\(port)/downloads/stream_test.zim")!
        let (downloaded, resp) = try await URLSession.shared.data(from: dlURL)
        let http = try XCTUnwrap(resp as? HTTPURLResponse)
        XCTAssertEqual(http.statusCode, 200)
        XCTAssertEqual(downloaded.count, totalSize)
        XCTAssertEqual(downloaded, synthetic)
        XCTAssertGreaterThanOrEqual(reader.readCalls, 3)
        XCTAssertLessThanOrEqual(reader.maxChunkRequested, LoopbackZimServer.downloadStreamChunkSize)
    }

    func testLoopbackUiPackRoutesHealthAndExposeHeaders() async throws {
        final class MockUiZimReader: ZimArchiveReader, @unchecked Sendable {
            let summary: ZimCatalogSummary
            init() {
                self.summary = ZimCatalogSummary(
                    archiveId: "openmapzim_viewer",
                    filename: "openmapzim_viewer.zim",
                    title: "Offline 3D Viewer",
                    region: "global",
                    sizeBytes: 1024,
                    hasSpatialIndex: false,
                    tiers: []
                )
            }
            func hasEntry(path: String) -> Bool { path == "index.html" || path == "ui-profile.json" }
            func readEntry(path: String) throws -> ZimEntryPayload? {
                if path == "index.html" {
                    return ZimEntryPayload(path: "index.html", mimeType: "text/html; charset=utf-8", data: Data("<html><body>Viewer</body></html>".utf8))
                }
                if path == "ui-profile.json" {
                    return ZimEntryPayload(path: "ui-profile.json", mimeType: "application/json", data: Data(#"{"id":"demo"}"#.utf8))
                }
                return nil
            }
            func readRawRange(offset: UInt64, length: UInt64) throws -> Data? { nil }
        }

        let server = LoopbackZimServer()
        server.registerArchive(MockUiZimReader())
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        // 1. /api/health
        let (healthData, healthResp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/api/health")!)
        let healthHTTP = try XCTUnwrap(healthResp as? HTTPURLResponse)
        XCTAssertEqual(healthHTTP.statusCode, 200)
        let healthObj = try XCTUnwrap(JSONSerialization.jsonObject(with: healthData) as? [String: Any])
        XCTAssertEqual(healthObj["ok"] as? Bool, true)
        XCTAssertEqual(healthObj["archive_count"] as? Int, 1)

        // 2. /ui/<id>/ serves index.html with loopback CSP and Access-Control-Expose-Headers
        let (uiData, uiResp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/ui/openmapzim_viewer/")!)
        let uiHTTP = try XCTUnwrap(uiResp as? HTTPURLResponse)
        XCTAssertEqual(uiHTTP.statusCode, 200)
        XCTAssertEqual(uiHTTP.value(forHTTPHeaderField: "Content-Security-Policy"), LoopbackZimServer.uiZimCsp)
        let expose = uiHTTP.value(forHTTPHeaderField: "Access-Control-Expose-Headers") ?? ""
        XCTAssertTrue(expose.contains("Content-Range"))
        XCTAssertTrue(expose.contains("Content-Length"))
        XCTAssertTrue(String(data: uiData, encoding: .utf8)?.contains("Viewer") == true)

        // 3. /zim/<id>/ alias works
        let (_, zimResp) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/zim/openmapzim_viewer/ui-profile.json")!)
        XCTAssertEqual((zimResp as? HTTPURLResponse)?.statusCode, 200)

        // 4. /api/catalog.json includes ui_packs, archives, and viewer_url
        let (catData, _) = try await URLSession.shared.data(from: URL(string: "http://127.0.0.1:\(port)/api/catalog.json")!)
        let catObj = try XCTUnwrap(JSONSerialization.jsonObject(with: catData) as? [String: Any])
        XCTAssertEqual(catObj["viewer_url"] as? String, "/ui/openmapzim_viewer/")
        let uiPacks = try XCTUnwrap(catObj["ui_packs"] as? [[String: Any]])
        XCTAssertEqual(uiPacks.count, 1)
        XCTAssertEqual(uiPacks[0]["ui_base"] as? String, "/ui/openmapzim_viewer/")
    }

    func testIPv6HostFormattingAndResolveURL() {
        XCTAssertEqual(RemoteCatalogParser.formatHostForURL("fd00::1"), "[fd00::1]")
        XCTAssertEqual(RemoteCatalogParser.formatHostForURL("fe80::1%en0"), "[fe80::1]")
        XCTAssertEqual(RemoteCatalogParser.formatHostForURL("[::1]"), "[::1]")
        XCTAssertEqual(RemoteCatalogParser.formatHostForURL("192.168.1.10"), "192.168.1.10")
        XCTAssertEqual(
            RemoteCatalogParser.resolveURL("/downloads/demo.zim", baseURL: "http://[fd00::1]:8093/api/catalog.json"),
            "http://[fd00::1]:8093/downloads/demo.zim"
        )
        XCTAssertEqual(
            RemoteCatalogParser.resolveURL("/downloads/demo.zim", baseURL: "http://[::1]:8094"),
            "http://[::1]:8094/downloads/demo.zim"
        )
    }

    func testStreetZimIdxPlanAndNsmslic1GzipPbfLoopbackServing() throws {
        let tmpDir = FileManager.default.temporaryDirectory
            .appendingPathComponent("nsm_streetzim_test_\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        // Gzip-framed synthetic vector tile payload (0x1F 0x8B magic)
        let gzipPbf = Data([
            0x1F, 0x8B, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x03,
            0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00
        ])

        var sliceBytes = Data("NSMSLIC1".utf8)
        let z8Off = UInt64(sliceBytes.count)
        sliceBytes.append(gzipPbf)
        let z12Off = UInt64(sliceBytes.count)
        sliceBytes.append(gzipPbf)

        let zimURL = tmpDir.appendingPathComponent("zion_slice_streets.zim")
        let idxURL = tmpDir.appendingPathComponent("zion_slice_streets.zim.idx")
        try sliceBytes.write(to: zimURL)

        let idxJSON = """
        {
          "schema": "terrazim.zim-idx.v1",
          "zim_filename": "zion_slice_streets.zim",
          "zim_version": "6.3",
          "size_bytes": \(sliceBytes.count),
          "region": "us-ut",
          "title": "Zion OSM Streets Slice",
          "bounds": [-113.1, 37.1, -112.8, 37.4],
          "tile_count": 2,
          "layer_kind": "streets",
          "tiers": {
            "streets": {
              "8/47/99": [\(z8Off), \(gzipPbf.count)],
              "12/762/1590": [\(z12Off), \(gzipPbf.count)]
            }
          }
        }
        """
        try Data(idxJSON.utf8).write(to: idxURL)

        // 1. Verify ZimRangeSlicePlanner selects `streets` z8..z14 tiles for Zion bbox
        let spec = AreaSliceSpec(bbox: [-113.05, 37.15, -112.85, 37.35])
        let plan = try ZimRangeSlicePlanner.planSlice(idxFileURL: idxURL, spec: spec)
        XCTAssertEqual(plan.header.layerKind, "streets")
        XCTAssertEqual(plan.selectedTileCount, 2)
        XCTAssertEqual(plan.spans.count, 1)

        // 2. Verify ZimIdxClusterFallbackReader + LoopbackZimServer serve both 4-segment and 5-segment .pbf paths with gzip
        let reader = try ZimIdxClusterFallbackReader(zimURL: zimURL)
        XCTAssertEqual(reader.summary.layerKind, "streets")
        XCTAssertTrue(reader.summary.tiers.contains("streets"))

        let server = LoopbackZimServer()
        server.registerArchive(reader)

        let catResp = server.routeRequest(headerData: Data("GET /api/catalog.json HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".utf8))
        let catStr = try XCTUnwrap(String(data: catResp, encoding: .utf8))
        XCTAssertTrue(catStr.contains(#""project":"streetzim""#), "catalog missing project=streetzim: \(catStr)")
        XCTAssertTrue(catStr.contains(#""layer_kind":"streets""#), "catalog missing layer_kind=streets: \(catStr)")

        for reqPath in [
            "/content/zion_slice_streets/tiles/12/762/1590.pbf",
            "/content/zion_slice_streets/tiles/streets/12/762/1590.pbf",
            "/zim/zion_slice_streets/tiles/8/47/99.mvt"
        ] {
            let rawResp = server.routeRequest(headerData: Data("GET \(reqPath) HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".utf8))
            let sep = Data("\r\n\r\n".utf8)
            let range = try XCTUnwrap(rawResp.range(of: sep))
            let headStr = try XCTUnwrap(String(data: rawResp[..<range.lowerBound], encoding: .utf8))
            let body = rawResp[range.upperBound...]
            XCTAssertTrue(headStr.hasPrefix("HTTP/1.1 200 OK"), "expected 200 on \(reqPath), got: \(headStr)")
            XCTAssertTrue(headStr.contains("Content-Type: application/x-protobuf"), "missing protobuf CT on \(reqPath)")
            XCTAssertTrue(headStr.contains("Content-Encoding: gzip"), "missing gzip CE on \(reqPath)")
            XCTAssertEqual(Data(body), gzipPbf)
        }
    }

    func testRoutingAddressesAndStreetsParityInLoopbackServerAndRemoteCatalogParser() throws {
        // 1. ZimMetadataInspector parses hasRouting/routingModes (camelCase & snake_case) and layerKind
        let routingUtCfg = """
        {
          "title": "Utah Offline Routing (SZCI v3)",
          "region": "us_ut",
          "project": "routing",
          "layerKind": "routing",
          "hasRouting": true,
          "routingModes": ["drive", "walk", "bike"],
          "bounds": [-114.05, 37.0, -109.04, 42.0]
        }
        """
        let routingUtMeta = ZimMetadataInspector.inspect(
            hasEntry: { $0 == "map-config.json" },
            readEntryData: { $0 == "map-config.json" ? Data(routingUtCfg.utf8) : nil }
        )
        XCTAssertEqual(routingUtMeta.layerKind, "routing")
        XCTAssertEqual(routingUtMeta.hasRouting, true)
        XCTAssertEqual(routingUtMeta.routingModes, ["drive", "walk", "bike"])
        XCTAssertTrue(routingUtMeta.tiers.contains("routing"))

        let routingHwCfg = """
        {
          "title": "US Highways Arterial Routing",
          "region": "us_highways",
          "has_routing": true,
          "routing_modes": ["drive"]
        }
        """
        let routingHwMeta = ZimMetadataInspector.inspect(
            hasEntry: { $0 == "map-config.json" },
            readEntryData: { $0 == "map-config.json" ? Data(routingHwCfg.utf8) : nil }
        )
        XCTAssertEqual(routingHwMeta.layerKind, "routing")
        XCTAssertEqual(routingHwMeta.hasRouting, true)
        XCTAssertEqual(routingHwMeta.routingModes, ["drive"])
        XCTAssertTrue(routingHwMeta.tiers.contains("routing"))

        let addrCfg = """
        {
          "title": "Utah Overture Addresses",
          "region": "us_ut",
          "project": "addresses",
          "layerKind": "addresses"
        }
        """
        let addrMeta = ZimMetadataInspector.inspect(
            hasEntry: { $0 == "map-config.json" },
            readEntryData: { $0 == "map-config.json" ? Data(addrCfg.utf8) : nil }
        )
        XCTAssertEqual(addrMeta.layerKind, "addresses")
        XCTAssertNil(addrMeta.hasRouting)
        XCTAssertNil(addrMeta.routingModes)
        XCTAssertTrue(addrMeta.tiers.contains("addresses"))

        // 2. LoopbackZimServer emits project, layer_kind, has_routing, and routing_modes in /api/catalog.json
        final class MockPackReader: ZimArchiveReader, @unchecked Sendable {
            let summary: ZimCatalogSummary
            init(_ summary: ZimCatalogSummary) { self.summary = summary }
            func hasEntry(path: String) -> Bool { false }
            func readEntry(path: String) throws -> ZimEntryPayload? { nil }
            func readRawRange(offset: UInt64, length: UInt64) throws -> Data? { nil }
        }

        let server = LoopbackZimServer()
        server.registerArchive(MockPackReader(ZimCatalogSummary(
            archiveId: "nosignal_routing_us_ut_2026-12",
            filename: "nosignal_routing_us_ut_2026-12.zim",
            title: "Utah Routing",
            region: "us_ut",
            sizeBytes: 180_000_000,
            tiers: ["routing"],
            layerKind: "routing",
            hasRouting: true,
            routingModes: ["drive", "walk", "bike"]
        )))
        server.registerArchive(MockPackReader(ZimCatalogSummary(
            archiveId: "nosignal_routing_us_highways_2026-12",
            filename: "nosignal_routing_us_highways_2026-12.zim",
            title: "US Highways Routing",
            region: "us_highways",
            sizeBytes: 95_000_000,
            tiers: ["routing"],
            layerKind: nil,
            hasRouting: true,
            routingModes: ["drive"]
        )))
        server.registerArchive(MockPackReader(ZimCatalogSummary(
            archiveId: "nosignal_addresses_us_ut_2026-12",
            filename: "nosignal_addresses_us_ut_2026-12.zim",
            title: "Utah Addresses",
            region: "us_ut",
            sizeBytes: 12_000_000,
            tiers: ["addresses"],
            layerKind: nil
        )))
        server.registerArchive(MockPackReader(ZimCatalogSummary(
            archiveId: "nosignal_streets_us_ut_2026-12",
            filename: "nosignal_streets_us_ut_2026-12.zim",
            title: "Utah Streets",
            region: "us_ut",
            sizeBytes: 150_000_000,
            tiers: ["streets"],
            layerKind: "streets"
        )))

        let rawResp = server.routeRequest(headerData: Data("GET /api/catalog.json HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".utf8))
        let sep = Data("\r\n\r\n".utf8)
        let sepRange = try XCTUnwrap(rawResp.range(of: sep))
        let catObj = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(rawResp[sepRange.upperBound...])) as? [String: Any])
        let packs = try XCTUnwrap(catObj["packs"] as? [[String: Any]])
        XCTAssertEqual(packs.count, 4)
        let byFile = Dictionary(uniqueKeysWithValues: packs.compactMap { p -> (String, [String: Any])? in
            guard let fn = p["filename"] as? String else { return nil }
            return (fn, p)
        })

        let rUt = try XCTUnwrap(byFile["nosignal_routing_us_ut_2026-12.zim"])
        XCTAssertEqual(rUt["project"] as? String, "routing")
        XCTAssertEqual(rUt["layer_kind"] as? String, "routing")
        XCTAssertEqual(rUt["has_routing"] as? Bool, true)
        XCTAssertEqual(rUt["routing_modes"] as? [String], ["drive", "walk", "bike"])

        let rHw = try XCTUnwrap(byFile["nosignal_routing_us_highways_2026-12.zim"])
        XCTAssertEqual(rHw["project"] as? String, "routing")
        XCTAssertEqual(rHw["layer_kind"] as? String, "routing")
        XCTAssertEqual(rHw["has_routing"] as? Bool, true)
        XCTAssertEqual(rHw["routing_modes"] as? [String], ["drive"])

        let aUt = try XCTUnwrap(byFile["nosignal_addresses_us_ut_2026-12.zim"])
        XCTAssertEqual(aUt["project"] as? String, "addresses")
        XCTAssertEqual(aUt["layer_kind"] as? String, "addresses")
        XCTAssertNil(aUt["has_routing"])
        XCTAssertNil(aUt["routing_modes"])

        let sUt = try XCTUnwrap(byFile["nosignal_streets_us_ut_2026-12.zim"])
        XCTAssertEqual(sUt["project"] as? String, "streetzim")
        XCTAssertEqual(sUt["layer_kind"] as? String, "streets")
        XCTAssertNil(sUt["has_routing"])

        // 3. RemoteCatalogParser classifies project and strips region prefixes cleanly
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "nosignal_routing_us_ut_2026-12.zim"), "routing")
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "nosignal_routing_us_highways_2026-12.zim"), "routing")
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "nosignal_addresses_us_ut_2026-12.zim"), "addresses")
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "overture_addresses_us_ut_2026-12.zim"), "addresses")
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "nosignal_streets_us_ut_2026-12.zim"), "streetzim")
        XCTAssertEqual(RemoteCatalogParser.inferProject(filename: "osm-us-ut.zim"), "streetzim")

        XCTAssertEqual(RemoteCatalogParser.inferRegion(filename: "nosignal_routing_us_ut_2026-12.zim"), "us_ut_2026-12")
        XCTAssertEqual(RemoteCatalogParser.inferRegion(filename: "nosignal_routing_us_highways_2026-12.zim"), "us_highways_2026-12")
        XCTAssertEqual(RemoteCatalogParser.inferRegion(filename: "nosignal_addresses_us_ut_2026-12.zim"), "us_ut_2026-12")
        XCTAssertEqual(RemoteCatalogParser.inferRegion(filename: "nosignal_streets_us_ut_2026-12.zim"), "us_ut_2026-12")

        let html = """
        <html><body>
          <a href="nosignal_routing_us_ut_2026-12.zim">nosignal_routing_us_ut_2026-12.zim</a>
          <a href="nosignal_routing_us_highways_2026-12.zim">nosignal_routing_us_highways_2026-12.zim</a>
          <a href="nosignal_addresses_us_ut_2026-12.zim">nosignal_addresses_us_ut_2026-12.zim</a>
          <a href="nosignal_streets_us_ut_2026-12.zim">nosignal_streets_us_ut_2026-12.zim</a>
          <a href="nosignal_streets_us_ut_2026-12.zim.idx">nosignal_streets_us_ut_2026-12.zim.idx</a>
        </body></html>
        """
        let htmlPacks = RemoteCatalogParser.parseDownloadsDirectoryHTML(html: html, baseURL: "https://maps.example.org")
        let htmlByFile = Dictionary(uniqueKeysWithValues: htmlPacks.map { ($0.filename, $0) })
        XCTAssertEqual(htmlByFile["nosignal_routing_us_ut_2026-12.zim"]?.project, "routing")
        XCTAssertEqual(htmlByFile["nosignal_routing_us_ut_2026-12.zim"]?.region, "us_ut_2026-12")
        XCTAssertEqual(htmlByFile["nosignal_routing_us_highways_2026-12.zim"]?.project, "routing")
        XCTAssertEqual(htmlByFile["nosignal_routing_us_highways_2026-12.zim"]?.region, "us_highways_2026-12")
        XCTAssertEqual(htmlByFile["nosignal_addresses_us_ut_2026-12.zim"]?.project, "addresses")
        XCTAssertEqual(htmlByFile["nosignal_addresses_us_ut_2026-12.zim"]?.region, "us_ut_2026-12")
        XCTAssertEqual(htmlByFile["nosignal_streets_us_ut_2026-12.zim"]?.project, "streetzim")
        XCTAssertEqual(htmlByFile["nosignal_streets_us_ut_2026-12.zim"]?.region, "us_ut_2026-12")
        XCTAssertEqual(
            htmlByFile["nosignal_streets_us_ut_2026-12.zim"]?.idxUrl,
            "https://maps.example.org/downloads/nosignal_streets_us_ut_2026-12.zim.idx"
        )
    }
}

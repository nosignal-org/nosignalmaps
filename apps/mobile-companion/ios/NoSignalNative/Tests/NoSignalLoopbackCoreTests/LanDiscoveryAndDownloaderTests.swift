import Foundation
import XCTest
#if canImport(CryptoKit)
import CryptoKit
#endif
@testable import NoSignalLoopbackCore
@testable import NoSignalCapacitorPlugin

final class LanDiscoveryAndDownloaderTests: XCTestCase {

    func testLanServerProbeClassifierRecognizesMeshHealthAndPorts() {
        // Verify expanded default probe ports include Mission Slicer (:8092), Mesh (:8093/:8094), and Drop (:8095)
        for port in [8092, 8093, 8094, 8095, 8111, 8113, 8091, 8090, 443] {
            XCTAssertTrue(
                LanServerDiscovery.defaultProbePorts.contains(port),
                "Expected defaultProbePorts to include \(port)"
            )
        }

        // /api/mesh/health returning 200 OK with node_connected / site_name
        let healthBody = Data(#"{"ok":true,"node_connected":true,"site_name":"seeder-01"}"#.utf8)
        let okHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.50:8093",
            host: "192.168.1.50",
            port: 8093,
            path: "/api/mesh/health",
            statusCode: 200,
            headers: ["Content-Type": "application/json"],
            bodyData: healthBody,
            source: "lan_probe"
        )
        XCTAssertNotNil(okHit)
        XCTAssertEqual(okHit?.kind, "mesh_node")
        XCTAssertEqual(okHit?.authRequired, false)
        XCTAssertEqual(okHit?.baseUrl, "http://192.168.1.50:8093")

        // /api/mesh/health returning 401 should still surface as authRequired mesh_node
        let authHit = LanServerProbeClassifier.classifyHttpProbe(
            baseUrl: "http://192.168.1.51:8094",
            host: "192.168.1.51",
            port: 8094,
            path: "/api/mesh/health",
            statusCode: 401,
            headers: [:],
            bodyData: Data(#"{"error":"AUTH_REQUIRED"}"#.utf8),
            source: "bonjour"
        )
        XCTAssertNotNil(authHit)
        XCTAssertEqual(authHit?.kind, "mesh_node")
        XCTAssertEqual(authHit?.authRequired, true)
    }

    func testBackgroundDownloaderSucceedsWhenIdxReturns404AndRegistersBeforeCompleted() throws {
        final class MockZimOnlyReader: ZimArchiveReader, @unchecked Sendable {
            let summary: ZimCatalogSummary
            let payload: Data
            init(filename: String, payload: Data) {
                self.payload = payload
                self.summary = ZimCatalogSummary(
                    archiveId: filename.replacingOccurrences(of: ".zim", with: ""),
                    filename: filename,
                    title: "Mock ZIM Without Idx",
                    region: "test",
                    sizeBytes: UInt64(payload.count),
                    hasSpatialIndex: false,
                    tiers: ["terrain-base"]
                )
            }
            func hasEntry(path: String) -> Bool { false }
            func readEntry(path: String) throws -> ZimEntryPayload? { nil }
            func readRawRange(offset: UInt64, length: UInt64) throws -> Data? {
                let s = Int(offset)
                let e = min(payload.count, s + Int(length))
                guard s < e else { return Data() }
                return payload[s..<e]
            }
        }

        let payload = Data("ZIM\u{04}MOCK_ARCHIVE_WITHOUT_IDX_SIDECAR_0123456789".utf8)
        let filename = "cuj_no_idx_\(UUID().uuidString.prefix(8)).zim"
        let server = LoopbackZimServer()
        server.registerArchive(MockZimOnlyReader(filename: filename, payload: payload))
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        let zimURL = URL(string: "http://127.0.0.1:\(port)/downloads/\(filename)")!
        // `.zim.idx` is NOT registered on LoopbackZimServer -> returns HTTP 404!
        let idxURL = URL(string: "http://127.0.0.1:\(port)/downloads/\(filename).idx")!
        let jobId = "cuj_test_no_idx_\(UUID().uuidString.prefix(8))"

        let regStateLock = NSLock()
        var registeredBeforeCompleted = false
        var statusDuringRegistration: String?
        let exp = expectation(description: "download completes despite 404 .zim.idx")

        _ = try BackgroundZimDownloader.shared.startDownload(
            id: jobId,
            sourceURL: zimURL,
            filename: filename,
            idxURL: idxURL,
            requiresUnmetered: false,
            registerHandler: { localURL in
                regStateLock.lock()
                statusDuringRegistration = BackgroundZimDownloader.shared.status(for: jobId)?.state
                registeredBeforeCompleted = (statusDuringRegistration != "completed")
                regStateLock.unlock()
                let bytes = try Data(contentsOf: localURL)
                XCTAssertEqual(bytes, payload)
            },
            completion: { result in
                if case .failure(let err) = result {
                    XCTFail("Expected download to succeed when .zim.idx returns 404, got: \(err)")
                }
                exp.fulfill()
            }
        )

        wait(for: [exp], timeout: 10.0)
        let finalStatus = BackgroundZimDownloader.shared.status(for: jobId)
        XCTAssertEqual(finalStatus?.state, "completed")
        XCTAssertNotNil(finalStatus?.localPath)
        XCTAssertTrue(registeredBeforeCompleted, "registerHandler MUST execute before status transitions to 'completed' (saw state=\(statusDuringRegistration ?? "nil"))")

        if let path = finalStatus?.localPath {
            try? FileManager.default.removeItem(atPath: path)
            try? FileManager.default.removeItem(atPath: path + ".idx")
        }
    }

    func testBackgroundDownloaderMarksFailedWhenRegistrationThrows() throws {
        final class MockReader: ZimArchiveReader, @unchecked Sendable {
            let summary: ZimCatalogSummary
            let payload: Data
            init(filename: String, payload: Data) {
                self.payload = payload
                self.summary = ZimCatalogSummary(
                    archiveId: "fail_reg",
                    filename: filename,
                    title: "Fail Reg Test",
                    region: "test",
                    sizeBytes: UInt64(payload.count),
                    hasSpatialIndex: false,
                    tiers: ["terrain-base"]
                )
            }
            func hasEntry(path: String) -> Bool { false }
            func readEntry(path: String) throws -> ZimEntryPayload? { nil }
            func readRawRange(offset: UInt64, length: UInt64) throws -> Data? {
                let s = Int(offset)
                let e = min(payload.count, s + Int(length))
                guard s < e else { return Data() }
                return payload[s..<e]
            }
        }

        struct RegistrationFailure: LocalizedError {
            var errorDescription: String? { "Invalid ZIM header: bad magic" }
        }

        let payload = Data("BAD_MAGIC_BYTES".utf8)
        let filename = "cuj_reg_fail_\(UUID().uuidString.prefix(8)).zim"
        let server = LoopbackZimServer()
        server.registerArchive(MockReader(filename: filename, payload: payload))
        let port = try server.start(preferredPort: 0)
        defer { server.stop() }

        let zimURL = URL(string: "http://127.0.0.1:\(port)/downloads/\(filename)")!
        let jobId = "cuj_test_reg_fail_\(UUID().uuidString.prefix(8))"
        let exp = expectation(description: "download fails when registration throws")
        var downloadedPath: String?

        _ = try BackgroundZimDownloader.shared.startDownload(
            id: jobId,
            sourceURL: zimURL,
            filename: filename,
            idxURL: nil,
            requiresUnmetered: false,
            registerHandler: { localURL in
                downloadedPath = localURL.path
                throw RegistrationFailure()
            },
            completion: { result in
                if case .success = result {
                    XCTFail("Expected completion failure when registerHandler throws")
                }
                exp.fulfill()
            }
        )

        wait(for: [exp], timeout: 10.0)
        let finalStatus = BackgroundZimDownloader.shared.status(for: jobId)
        XCTAssertEqual(finalStatus?.state, "failed")
        XCTAssertTrue(finalStatus?.error?.contains("Invalid ZIM header") == true)

        if let path = downloadedPath {
            try? FileManager.default.removeItem(atPath: path)
        }
    }

    func testPullMeshBlobFallbackAndInputValidation() {
        let bridge = NoSignalNativeBridge()
        // Without NoSignalMeshFFI linked on macOS and no test executor, returns clean unsupported_ios fallback
        let res = bridge.pullMeshBlob(
            id: "mesh_mac_1",
            blake3Root: String(repeating: "a", count: 64),
            filename: "sample.zim",
            sizeBytes: 1024,
            meshSeeds: [["endpointId": String(repeating: "b", count: 64)]]
        )
        XCTAssertEqual(res["id"] as? String, "mesh_mac_1")
        XCTAssertEqual(res["status"] as? String, "unsupported_ios")

        // With executor installed, bad BLAKE3 root, personal_tracks filename, and empty seeds fail closed
        bridge.meshBlobPullExecutor = { _, _, _, _, outPath, _ in
            MeshBlobPullResult(
                outputPath: outPath,
                bytesWritten: 0,
                blake3Root: String(repeating: "a", count: 64),
                transportPath: "iroh_direct",
                peerEndpointId: String(repeating: "b", count: 64),
                elapsedMs: 1
            )
        }
        defer { bridge.meshBlobPullExecutor = nil }

        let badRoot = bridge.pullMeshBlob(
            id: "mesh_bad_root",
            blake3Root: "not_hex",
            filename: "sample.zim",
            sizeBytes: 10,
            meshSeeds: [["endpointId": String(repeating: "b", count: 64)]]
        )
        XCTAssertEqual(badRoot["status"] as? String, "failed")

        let badPriv = bridge.pullMeshBlob(
            id: "mesh_priv",
            blake3Root: String(repeating: "a", count: 64),
            filename: "personal_tracks_2026.zim",
            sizeBytes: 10,
            meshSeeds: [["endpointId": String(repeating: "b", count: 64)]]
        )
        XCTAssertEqual(badPriv["status"] as? String, "failed")

        let noSeeds = bridge.pullMeshBlob(
            id: "mesh_no_seeds",
            blake3Root: String(repeating: "a", count: 64),
            filename: "sample.zim",
            sizeBytes: 10,
            meshSeeds: []
        )
        XCTAssertEqual(noSeeds["status"] as? String, "failed")
    }

    func testPullMeshBlobRegistersBeforeCompletedAndPropagatesMountFailure() throws {
        let bridge = NoSignalNativeBridge()
        let okFilename = "cuj_mesh_ok_\(UUID().uuidString.prefix(8)).zim"
        let missingFilename = "cuj_mesh_missing_\(UUID().uuidString.prefix(8)).zim"
        let rootHex = String(repeating: "c", count: 64)
        let peerHex = String(repeating: "d", count: 64)

        var capturedOutputPath: String?
        var capturedSeedsJson: String?

        // 1. Happy path: file is written -> registered BEFORE state becomes "completed"
        bridge.meshBlobPullExecutor = { _, root, _, seedsJson, outPath, onProgress in
            capturedOutputPath = outPath
            capturedSeedsJson = seedsJson
            onProgress(16, 32)
            try Data("NSMSLIC1SAMPLE_PAYLOAD_BYTES".utf8).write(to: URL(fileURLWithPath: outPath))
            return MeshBlobPullResult(
                outputPath: outPath,
                bytesWritten: 28,
                blake3Root: root,
                transportPath: "iroh_relay",
                peerEndpointId: peerHex,
                elapsedMs: 12
            )
        }
        defer {
            bridge.meshBlobPullExecutor = nil
            if let path = capturedOutputPath {
                try? FileManager.default.removeItem(atPath: path)
            }
        }

        let okJobId = "mesh_pull_ok_\(UUID().uuidString.prefix(8))"
        let startedOk = bridge.pullMeshBlob(
            id: okJobId,
            blake3Root: rootHex,
            filename: okFilename,
            sizeBytes: 28,
            meshSeeds: [[
                "endpointId": peerHex,
                "relayUrl": "https://use1-1.relay.n0.iroh-canary.iroh.link/",
                "directAddrs": ["192.168.1.50:11204"]
            ]]
        )
        XCTAssertEqual(startedOk["status"] as? String, "started")
        XCTAssertEqual(startedOk["transportPath"] as? String, "iroh_p2p")

        let deadline1 = Date().addingTimeInterval(5.0)
        var okStatus = bridge.getDownloadStatus(id: okJobId)
        while Date() < deadline1, okStatus?.state == "downloading" || okStatus?.state == "starting" {
            Thread.sleep(forTimeInterval: 0.05)
            okStatus = bridge.getDownloadStatus(id: okJobId)
        }
        XCTAssertEqual(okStatus?.state, "completed")
        XCTAssertTrue(capturedSeedsJson?.contains("\"endpoint_id\":\"\(peerHex)\"") == true)
        XCTAssertTrue(capturedSeedsJson?.contains("\"relay_url\"") == true)
        let expectedId = (okFilename as NSString).deletingPathExtension
        XCTAssertTrue(
            bridge.listRegisteredZims().contains(where: { $0.archiveId == expectedId }),
            "Archive must already be registered before state transitions to completed"
        )

        // 2. Registration failure path: executor leaves no file on disk -> registerZimFile throws -> state == "failed"
        bridge.meshBlobPullExecutor = { _, root, _, _, outPath, _ in
            try? FileManager.default.removeItem(atPath: outPath)
            return MeshBlobPullResult(
                outputPath: outPath,
                bytesWritten: 0,
                blake3Root: root,
                transportPath: "iroh_relay",
                peerEndpointId: peerHex,
                elapsedMs: 5
            )
        }

        let failJobId = "mesh_pull_fail_\(UUID().uuidString.prefix(8))"
        let startedFail = bridge.pullMeshBlob(
            id: failJobId,
            blake3Root: rootHex,
            filename: missingFilename,
            sizeBytes: 32,
            meshSeeds: [["endpointId": peerHex]]
        )
        XCTAssertEqual(startedFail["status"] as? String, "started")

        let deadline2 = Date().addingTimeInterval(5.0)
        var failStatus = bridge.getDownloadStatus(id: failJobId)
        while Date() < deadline2, failStatus?.state == "downloading" || failStatus?.state == "starting" {
            Thread.sleep(forTimeInterval: 0.05)
            failStatus = bridge.getDownloadStatus(id: failJobId)
        }
        XCTAssertEqual(failStatus?.state, "failed", "Missing/unmountable ZIM must fail cleanly when registerZimFile throws")
        XCTAssertNotNil(failStatus?.error)
    }

    func testSeedBootstrapDecodesTransferPolicyAndClientVersionsAndValidatesReleaseUrls() throws {
        #if canImport(CryptoKit)
        let priv = Curve25519.Signing.PrivateKey()
        let pubHex = SeedBootstrapVerifier.dataToHex(priv.publicKey.rawRepresentation)

        func signManifest(_ base: [String: Any]) throws -> Data {
            var payload = base
            let canonical = try JSONSerialization.data(
                withJSONObject: payload,
                options: [.sortedKeys, .withoutEscapingSlashes]
            )
            let sig = try priv.signature(for: canonical)
            payload["signature_alg"] = "ed25519"
            payload["signature"] = SeedBootstrapVerifier.dataToHex(sig)
            return try JSONSerialization.data(
                withJSONObject: payload,
                options: [.sortedKeys, .withoutEscapingSlashes]
            )
        }

        let validBase: [String: Any] = [
            "schema": "nosignal.bootstrap.v1",
            "channel": "prod",
            "catalog_seq": 4,
            "issued_at": "2026-12-25T00:00:00Z",
            "expires_at": "2028-12-25T00:00:00Z",
            "mesh_seeds": [],
            "http_mirrors": [
                [
                    "id": "public-r2",
                    "label": "Cloudflare R2",
                    "url": "https://maps.nosignalmaps.com",
                    "priority": 10
                ]
            ],
            "catalog_url": "https://bootstrap.nosignalmaps.com/v1/catalog.json",
            "transfer_policy": [
                "hybrid_r2_webseed_enabled": true,
                "allow_r2_for_metered": true,
                "r2_max_concurrent_streams": 4
            ],
            "client_versions": [
                "map_ios": [
                    "latest": "0.1.1",
                    "min_recommended": "0.1.0",
                    "min_seed_gate": "0.1.0",
                    "release_url": "https://nosignalmaps.com/testflight",
                    "notes": "Build 5 R2 mirror reliability fixes"
                ]
            ],
            "publisher_pubkey": pubHex
        ]

        let signedData = try signManifest(validBase)
        let verified = try SeedBootstrapVerifier.verify(
            rawJsonData: signedData,
            trustedPubkeyHexes: [pubHex],
            minCatalogSeq: 3
        )
        XCTAssertEqual(verified.catalogSeq, 4)
        XCTAssertEqual(verified.transferPolicy?.allowR2ForMetered, true)
        XCTAssertEqual(verified.transferPolicy?.hybridR2WebseedEnabled, true)
        XCTAssertEqual(verified.transferPolicy?.r2MaxConcurrentStreams, 4)
        XCTAssertEqual(verified.clientVersions?.mapIos?.latest, "0.1.1")
        XCTAssertEqual(verified.clientVersions?.mapIos?.releaseUrl, "https://nosignalmaps.com/testflight")

        let dict = verified.toDictionary()
        let tpDict = try XCTUnwrap(dict["transferPolicy"] as? [String: Any])
        XCTAssertEqual(tpDict["allow_r2_for_metered"] as? Bool, true)
        XCTAssertEqual(tpDict["hybrid_r2_webseed_enabled"] as? Bool, true)
        let cvDict = try XCTUnwrap(dict["clientVersions"] as? [String: Any])
        let iosDict = try XCTUnwrap(cvDict["map_ios"] as? [String: Any])
        XCTAssertEqual(iosDict["latest"] as? String, "0.1.1")
        XCTAssertEqual(iosDict["release_url"] as? String, "https://nosignalmaps.com/testflight")

        // Raw *.r2.dev URL inside client_versions.release_url MUST be rejected.
        var badBase = validBase
        badBase["client_versions"] = [
            "map_ios": [
                "latest": "0.1.1",
                "min_recommended": "0.1.0",
                "min_seed_gate": "0.1.0",
                "release_url": "https://pub-deadbeef.r2.dev/app.ipa"
            ]
        ]
        let badSignedData = try signManifest(badBase)
        XCTAssertThrowsError(
            try SeedBootstrapVerifier.verify(
                rawJsonData: badSignedData,
                trustedPubkeyHexes: [pubHex],
                minCatalogSeq: 3
            )
        )
        #endif
    }

    func testRemoteCatalogParserBootstrapManifestDoesNotFabricateDownloadsUrlAndParsesR2Key() throws {
        let catalogJson = """
        {
          "schema": "nosignal.catalog.v1",
          "packs": [
            {
              "filename": "nosignal_streets_us_ut_2026-12.zim",
              "title": "Utah Streets",
              "region": "us_ut",
              "project": "streetzim",
              "r2_key": "/packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim",
              "sliceable": true,
              "sidecar_bytes": 123456
            },
            {
              "filename": "nosignal_terrain_us_ut.zim",
              "title": "Utah Terrain",
              "region": "us_ut",
              "project": "terrain",
              "url": "https://maps.nosignalmaps.com/packs/maps/terrain/2026-12/nosignal_terrain_us_ut.zim",
              "idx_url": "https://maps.nosignalmaps.com/packs/maps/terrain/2026-12/nosignal_terrain_us_ut.zim.idx"
            }
          ]
        }
        """

        let bootstrapPacks = try XCTUnwrap(
            RemoteCatalogParser.parseCatalogJSON(
                data: Data(catalogJson.utf8),
                baseURL: "https://bootstrap.nosignalmaps.com/v1/catalog.json"
            )
        )
        XCTAssertEqual(bootstrapPacks.count, 2)

        // Pack without explicit url in static bootstrap catalog MUST NOT fabricate /downloads/ URL
        XCTAssertEqual(bootstrapPacks[0].url, "")
        XCTAssertEqual(bootstrapPacks[0].r2Key, "packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim")
        XCTAssertEqual(bootstrapPacks[0].sliceable, true)
        let d0 = bootstrapPacks[0].toDictionary()
        XCTAssertEqual(d0["r2Key"] as? String, "packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim")
        XCTAssertEqual(d0["sliceable"] as? Bool, true)

        // Pack with explicit absolute HTTPS url/idx_url preserves them verbatim
        XCTAssertEqual(bootstrapPacks[1].url, "https://maps.nosignalmaps.com/packs/maps/terrain/2026-12/nosignal_terrain_us_ut.zim")
        XCTAssertEqual(bootstrapPacks[1].idxUrl, "https://maps.nosignalmaps.com/packs/maps/terrain/2026-12/nosignal_terrain_us_ut.zim.idx")

        // LAN /api/catalog.json continues resolving omitted url to /downloads/<filename>
        let lanPacks = try XCTUnwrap(
            RemoteCatalogParser.parseCatalogJSON(
                data: Data(catalogJson.utf8),
                baseURL: "http://192.168.1.50:8093/api/catalog.json"
            )
        )
        XCTAssertEqual(lanPacks[0].url, "http://192.168.1.50:8093/downloads/nosignal_streets_us_ut_2026-12.zim")
    }

    func testRangeSliceRequestSetsIdentityAcceptEncodingAndUnmeteredFlags() throws {
        let url = try XCTUnwrap(URL(string: "https://maps.nosignalmaps.com/packs/maps/streets/2026-12/sample.zim"))
        let cellReq = ZimRangeSliceDownloader.makeRangeRequest(
            url: url,
            start: 1024,
            endInclusive: 2047,
            requiresUnmetered: false
        )
        XCTAssertEqual(cellReq.value(forHTTPHeaderField: "Range"), "bytes=1024-2047")
        XCTAssertEqual(cellReq.value(forHTTPHeaderField: "Accept-Encoding"), "identity")
        XCTAssertTrue(cellReq.allowsExpensiveNetworkAccess)
        XCTAssertTrue(cellReq.allowsConstrainedNetworkAccess)

        let wifiReq = ZimRangeSliceDownloader.makeRangeRequest(
            url: url,
            start: 0,
            endInclusive: 511,
            requiresUnmetered: true
        )
        XCTAssertEqual(wifiReq.value(forHTTPHeaderField: "Range"), "bytes=0-511")
        XCTAssertEqual(wifiReq.value(forHTTPHeaderField: "Accept-Encoding"), "identity")
        XCTAssertFalse(wifiReq.allowsExpensiveNetworkAccess)
        XCTAssertFalse(wifiReq.allowsConstrainedNetworkAccess)
    }

    func testRemoteCatalogParserNormalizesR2StreetsRoutingAddressesMarineAndLayerKindFallback() throws {
        let catalogJson = """
        {
          "packs": [
            {
              "filename": "nosignal_streets_us_ut_2026-12.zim",
              "project": "streets",
              "layer_kind": "streets",
              "r2_key": "packs/maps/streets/2026-12/nosignal_streets_us_ut_2026-12.zim",
              "size_bytes": 152000000,
              "bounds": [-114.053, 36.9979, -109.0411, 42.0016],
              "sliceable": true
            },
            {
              "filename": "nosignal_routing_us_ut_2026-12.zim",
              "project": "routing",
              "layer_kind": "routing",
              "has_routing": true,
              "routing_modes": ["drive", "walk", "bike"],
              "size_bytes": 80944050,
              "bounds": [-114.053, 36.9979, -109.0411, 42.0016],
              "sliceable": false
            },
            {
              "filename": "nosignal_addresses_us_ut_2026-12.zim",
              "project": "addresses",
              "layer_kind": "addresses",
              "size_bytes": 12400000,
              "bounds": [-114.053, 36.9979, -109.0411, 42.0016],
              "sliceable": false
            },
            {
              "filename": "marinezim_us_se_fl_keys.zim",
              "project": "marine",
              "layer_kind": "marinezim",
              "size_bytes": 95000000
            },
            {
              "filename": "nosignal_lands_us_ut.zim",
              "project": "lands",
              "layer_kind": "boundaries",
              "size_bytes": 14000000
            },
            {
              "filename": "custom_graph_pack.zim",
              "project": "terrain",
              "layer_kind": "routing",
              "size_bytes": 5000000
            },
            {
              "filename": "custom_addr_pack.zim",
              "layer_kind": "addresses",
              "size_bytes": 4000000
            }
          ]
        }
        """

        let packs = try XCTUnwrap(
            RemoteCatalogParser.parseCatalogJSON(
                data: Data(catalogJson.utf8),
                baseURL: "https://bootstrap.nosignalmaps.com/v1/catalog.json"
            )
        )
        XCTAssertEqual(packs.count, 7)

        // R2 "streets" normalizes to canonical "streetzim"
        XCTAssertEqual(packs[0].project, "streetzim")
        XCTAssertEqual(packs[0].layerKind, "streets")

        // Routing preserves project + hasRouting + routingModes in struct & dictionary
        XCTAssertEqual(packs[1].project, "routing")
        XCTAssertEqual(packs[1].hasRouting, true)
        XCTAssertEqual(packs[1].routingModes, ["drive", "walk", "bike"])
        let rtDict = packs[1].toDictionary()
        XCTAssertEqual(rtDict["project"] as? String, "routing")
        XCTAssertEqual(rtDict["hasRouting"] as? Bool, true)
        XCTAssertEqual(rtDict["routingModes"] as? [String], ["drive", "walk", "bike"])

        // Addresses preserved
        XCTAssertEqual(packs[2].project, "addresses")

        // "marine" -> "marinezim", "lands" -> "boundaries"
        XCTAssertEqual(packs[3].project, "marinezim")
        XCTAssertEqual(packs[4].project, "boundaries")

        // Generic/missing project falls back to layer_kind
        XCTAssertEqual(packs[5].project, "routing")
        XCTAssertEqual(packs[6].project, "addresses")
    }
}

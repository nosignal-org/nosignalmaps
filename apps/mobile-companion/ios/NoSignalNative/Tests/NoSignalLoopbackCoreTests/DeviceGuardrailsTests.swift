import Foundation
import XCTest
@testable import NoSignalLoopbackCore

final class DeviceGuardrailsTests: XCTestCase {
    func testStorageProbeReturnsValidVolumeInfo() {
        let info = DeviceStorageProbe.probe(directoryURL: FileManager.default.temporaryDirectory)
        XCTAssertGreaterThan(info.totalBytes, 0)
        XCTAssertGreaterThan(info.availableBytes, 0)
        XCTAssertGreaterThanOrEqual(info.safeReserveBytes, DeviceStorageInfo.minSafeReserveBytes)
        XCTAssertLessThanOrEqual(info.safeReserveBytes, DeviceStorageInfo.maxSafeReserveBytes)
        XCTAssertGreaterThan(info.maxSingleFileBytes, 0)
        XCTAssertFalse(info.volumeLabel.isEmpty)
        let dict = info.toDictionary()
        XCTAssertEqual(dict["availableBytes"] as? Int64, info.availableBytes)
        XCTAssertEqual(dict["totalBytes"] as? Int64, info.totalBytes)
        XCTAssertEqual(dict["safeReserveBytes"] as? Int64, info.safeReserveBytes)
        XCTAssertEqual(dict["isFat32"] as? Bool, info.isFat32)
        XCTAssertEqual(dict["maxSingleFileBytes"] as? Int64, info.maxSingleFileBytes)
    }

    func testSafeReserveClamping() {
        XCTAssertEqual(
            DeviceStorageInfo.computeSafeReserveBytes(totalBytes: 2 * 1024 * 1024 * 1024),
            DeviceStorageInfo.minSafeReserveBytes
        )
        XCTAssertEqual(
            DeviceStorageInfo.computeSafeReserveBytes(totalBytes: 10 * 1024 * 1024 * 1024),
            1 * 1024 * 1024 * 1024
        )
        XCTAssertEqual(
            DeviceStorageInfo.computeSafeReserveBytes(totalBytes: 256 * 1024 * 1024 * 1024),
            DeviceStorageInfo.maxSafeReserveBytes
        )
    }

    func testNetworkStatusMeteredDerivation() {
        let cell = DeviceNetworkStatus(connectionType: "cellular", isExpensive: true, isConstrained: false)
        XCTAssertTrue(cell.isMetered)
        XCTAssertTrue(cell.connected)

        let wifiLowData = DeviceNetworkStatus(connectionType: "wifi", isExpensive: false, isConstrained: true)
        XCTAssertTrue(wifiLowData.isMetered)

        let unmeteredWifi = DeviceNetworkStatus(connectionType: "wifi", isExpensive: false, isConstrained: false)
        XCTAssertFalse(unmeteredWifi.isMetered)
        XCTAssertTrue(unmeteredWifi.connected)

        let offline = DeviceNetworkStatus(connectionType: "none", isExpensive: false, isConstrained: false)
        XCTAssertFalse(offline.connected)
    }
}

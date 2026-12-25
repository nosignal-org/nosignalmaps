// swift-tools-version: 5.9
import Foundation
import PackageDescription

let packageRoot = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
let libzimRelPath = "Frameworks/Libzim.xcframework"
let hasLibzimXCFramework = FileManager.default.fileExists(
    atPath: packageRoot.appendingPathComponent(libzimRelPath).path
)
let meshFfiRelPath = "Frameworks/NoSignalMeshFFI.xcframework"
let hasNoSignalMeshXCFramework = FileManager.default.fileExists(
    atPath: packageRoot.appendingPathComponent(meshFfiRelPath).path
)

var pluginDependencies: [Target.Dependency] = [
    "NoSignalLoopbackCore"
]
var packageTargets: [Target] = [
    .target(
        name: "CZstd",
        dependencies: [],
        path: "Sources/CZstd",
        publicHeadersPath: "include",
        cSettings: [
            .define("ZSTD_DISABLE_ASM", to: "1")
        ]
    ),
    .target(
        name: "NoSignalLoopbackCore",
        dependencies: ["CZstd"],
        path: "Sources/NoSignalLoopbackCore"
    )
]

if hasLibzimXCFramework {
    pluginDependencies.append(.target(name: "Libzim", condition: .when(platforms: [.iOS])))
    packageTargets.append(
        .binaryTarget(
            name: "Libzim",
            path: "Frameworks/Libzim.xcframework"
        )
    )
}

if hasNoSignalMeshXCFramework {
    pluginDependencies.append(.target(name: "NoSignalMeshFFI", condition: .when(platforms: [.iOS])))
    packageTargets.append(
        .binaryTarget(
            name: "NoSignalMeshFFI",
            path: "Frameworks/NoSignalMeshFFI.xcframework"
        )
    )
}

packageTargets.append(
    .target(
        name: "NoSignalCapacitorPlugin",
        dependencies: pluginDependencies,
        path: "Sources/NoSignalCapacitorPlugin"
    )
)

packageTargets.append(
    .testTarget(
        name: "NoSignalLoopbackCoreTests",
        dependencies: ["NoSignalLoopbackCore", "NoSignalCapacitorPlugin"],
        path: "Tests/NoSignalLoopbackCoreTests"
    )
)

let package = Package(
    name: "NoSignalNative",
    platforms: [
        .iOS(.v15),
        .macOS(.v13)
    ],
    products: [
        .library(
            name: "NoSignalLoopbackCore",
            targets: ["NoSignalLoopbackCore"]
        ),
        .library(
            name: "NoSignalCapacitorPlugin",
            targets: ["NoSignalCapacitorPlugin"]
        )
    ],
    targets: packageTargets
)

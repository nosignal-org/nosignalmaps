import Foundation

public struct InfoPlistComplianceReport: Sendable, Equatable {
    public let isCompliant: Bool
    public let missingKeys: [String]
    public let violations: [String]

    public init(isCompliant: Bool, missingKeys: [String], violations: [String]) {
        self.isCompliant = isCompliant
        self.missingKeys = missingKeys
        self.violations = violations
    }
}

public enum InfoPlistComplianceValidator {
    public static let requiredUsageKeys: [String] = [
        "NSCameraUsageDescription",
        "NSLocationWhenInUseUsageDescription",
        "NSLocationAlwaysAndWhenInUseUsageDescription",
        "NSLocalNetworkUsageDescription",
        "NSFaceIDUsageDescription"
    ]

    public static let requiredBonjourServices: [String] = [
        "_nosignaldrop._tcp",
        "_nosignalmesh._tcp",
        "_openmapzim._tcp"
    ]

    public static let requiredUrlSchemes: [String] = [
        "nosignalmaps",
        "nosignalmesh"
    ]

    public static func validate(plistData: Data) throws -> InfoPlistComplianceReport {
        let parsed = try PropertyListSerialization.propertyList(from: plistData, options: [], format: nil)
        guard let dict = parsed as? [String: Any] else {
            return InfoPlistComplianceReport(
                isCompliant: false,
                missingKeys: requiredUsageKeys + [
                    "CFBundleDisplayName",
                    "ITSAppUsesNonExemptEncryption",
                    "UIApplicationSceneManifest",
                    "NSAppTransportSecurity",
                    "NSBonjourServices",
                    "CFBundleURLTypes"
                ],
                violations: ["Info.plist root is not a dictionary"]
            )
        }

        var missing: [String] = []
        var violations: [String] = []

        for key in requiredUsageKeys {
            guard let val = dict[key] as? String, !val.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                missing.append(key)
                continue
            }
        }

        if let displayName = dict["CFBundleDisplayName"] as? String {
            if displayName != "NoSignalMaps" {
                violations.append("CFBundleDisplayName must be \"NoSignalMaps\" (got \"\(displayName)\")")
            }
        } else {
            missing.append("CFBundleDisplayName")
        }

        if dict["ITSAppUsesNonExemptEncryption"] as? Bool == nil {
            missing.append("ITSAppUsesNonExemptEncryption")
        }

        if dict["UIApplicationSceneManifest"] as? [String: Any] == nil {
            missing.append("UIApplicationSceneManifest")
        }

        if let ats = dict["NSAppTransportSecurity"] as? [String: Any] {
            let allowsLocal = (ats["NSAllowsLocalNetworking"] as? Bool) ?? false
            if !allowsLocal {
                violations.append("NSAppTransportSecurity.NSAllowsLocalNetworking must be true")
            }
            if let arbitrary = ats["NSAllowsArbitraryLoads"] as? Bool, arbitrary {
                violations.append("NSAppTransportSecurity.NSAllowsArbitraryLoads must NOT be true")
            }
        } else {
            missing.append("NSAppTransportSecurity")
        }

        if let bonjour = dict["NSBonjourServices"] as? [String] {
            for svc in requiredBonjourServices where !bonjour.contains(svc) {
                violations.append("NSBonjourServices missing required service \(svc)")
            }
        } else {
            missing.append("NSBonjourServices")
        }

        if let urlTypes = dict["CFBundleURLTypes"] as? [[String: Any]] {
            let schemes = urlTypes.flatMap { ($0["CFBundleURLSchemes"] as? [String]) ?? [] }.map { $0.lowercased() }
            for scheme in requiredUrlSchemes where !schemes.contains(scheme) {
                violations.append("CFBundleURLTypes missing required scheme \(scheme)")
            }
            if schemes.contains(where: { $0.contains("terrazim") }) {
                violations.append("CFBundleURLTypes must not contain legacy terrazim scheme")
            }
        } else {
            missing.append("CFBundleURLTypes")
        }

        return InfoPlistComplianceReport(
            isCompliant: missing.isEmpty && violations.isEmpty,
            missingKeys: missing,
            violations: violations
        )
    }
}

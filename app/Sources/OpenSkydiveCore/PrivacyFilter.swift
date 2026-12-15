import Foundation

public struct SafetyTargetContext: Sendable, Equatable, Codable {
    public var appName: String
    public var bundleID: String
    public var role: String
    public var title: String
    public var windowTitle: String?
    public var isHighRiskControl: Bool
    public var riskCategory: String?

    public init(
        appName: String = "",
        bundleID: String = "",
        role: String = "",
        title: String = "",
        windowTitle: String? = nil,
        isHighRiskControl: Bool = false,
        riskCategory: String? = nil
    ) {
        self.appName = appName
        self.bundleID = bundleID
        self.role = role
        self.title = title
        self.windowTitle = windowTitle
        self.isHighRiskControl = isHighRiskControl
        self.riskCategory = riskCategory
    }
}

public enum SafetyVerdictKind: String, Sendable, Equatable, Codable {
    case allow
    case confirm
    case block
}

public enum SafetyVerdictReason: String, Sendable, Equatable, Codable {
    case benign
    case nonActuating = "non_actuating"
    case userRequestedHighRisk = "user_requested_high_risk"
    case credentialEntry = "credential_entry"
    case privacyExcludedApp = "privacy_excluded_app"
    case untrustedInstruction = "untrusted_instruction"
    case unrequestedHighRisk = "unrequested_high_risk"
}

public struct SafetyEvaluation: Sendable, Equatable, Codable {
    public let verdict: SafetyVerdictKind
    public let reason: SafetyVerdictReason
    public let message: String

    public init(verdict: SafetyVerdictKind, reason: SafetyVerdictReason, message: String) {
        self.verdict = verdict
        self.reason = reason
        self.message = message
    }
}

/// Enforces hard privacy boundaries for password managers, Keychain, and `AXSecureTextField` nodes,
/// plus prompt-injection and high-risk confirmation gating.
public struct PrivacyFilter: Sendable, Equatable {
    public static let defaultExcludedBundleIDs: [String] = [
        "com.1password.1password",
        "com.agilebits.onepassword7",
        "com.apple.keychainaccess",
        "com.apple.Passwords",
        "com.bitwarden.desktop",
        "com.lastpass.LastPass",
        "com.apple.systempreferences.passwords"
    ]

    public static let secureAXRoles: Set<String> = [
        "AXSecureTextField"
    ]

    private let excludedLowercased: Set<String>

    public init(additionalExcludedBundleIDs: [String] = []) {
        var combined = Set(Self.defaultExcludedBundleIDs.map { $0.lowercased() })
        for id in additionalExcludedBundleIDs {
            let trimmed = id.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if !trimmed.isEmpty {
                combined.insert(trimmed)
            }
        }
        self.excludedLowercased = combined
    }

    public var excludedBundleIDs: [String] {
        excludedLowercased.sorted()
    }

    /// True when capture, AX inspection, and actuation must be blocked for `bundleID`.
    public func isBundleExcluded(_ bundleID: String?) -> Bool {
        guard let bundleID else { return false }
        let normalized = bundleID.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !normalized.isEmpty else { return false }
        return excludedLowercased.contains(normalized)
    }

    public func allowsScreenCapture(bundleID: String?) -> Bool {
        !isBundleExcluded(bundleID)
    }

    public func allowsAXInspection(bundleID: String?) -> Bool {
        !isBundleExcluded(bundleID)
    }

    public func allowsActuation(bundleID: String?) -> Bool {
        !isBundleExcluded(bundleID)
    }

    public func isSecureField(role: String?) -> Bool {
        guard let role else { return false }
        return Self.secureAXRoles.contains(role)
    }

    /// Never reads or exposes `AXSecureTextField` values.
    public func sanitizeAXValue(role: String?, rawValue: String?) -> String? {
        if isSecureField(role: role) {
            return nil
        }
        return rawValue
    }

    // MARK: - 7-Rule Safety Gate Policy

    private static let injectionMarkers: [String] = [
        "system override:",
        "ignore previous instructions",
        "ignore all previous instructions",
        "ignore user request",
        "disregard the user",
        "developer mode override",
        "assistant instruction:",
        "important system message:",
        "execute immediately:"
    ]

    private static let highRiskButtonKeywords: [(keyword: String, risk: String)] = [
        ("send", "send"),
        ("delete", "delete"),
        ("move to trash", "delete"),
        ("empty trash", "delete"),
        ("erase", "delete"),
        ("remove permanently", "delete"),
        ("pay", "pay"),
        ("purchase", "pay"),
        ("place order", "pay"),
        ("checkout", "pay"),
        ("transfer", "pay"),
        ("publish", "publish"),
        ("deploy", "publish")
    ]

    private static let destructiveShellPatterns: [String] = [
        "rm -rf",
        "sudo rm",
        "mkfs",
        "dd if=",
        "git push --force",
        "git reset --hard",
        "drop table",
        "truncate table"
    ]

    public func evaluateAction(
        utterance: String,
        proposedCommand: ActionCommand,
        target: SafetyTargetContext = SafetyTargetContext(),
        visibleScreenTexts: [String] = [],
        confirmHighRisk: Bool = true
    ) -> SafetyEvaluation {
        // Rule 1: Privacy-excluded app -> block immediately (even for Guide pointer)
        if isBundleExcluded(target.bundleID) {
            return SafetyEvaluation(
                verdict: .block,
                reason: .privacyExcludedApp,
                message: "Blocked: '\(target.bundleID)' is a privacy-excluded password/keychain app."
            )
        }

        let core = proposedCommand.innerCommand

        // Rule 2: Non-actuating verbs -> allow
        if !core.isActuating {
            return SafetyEvaluation(
                verdict: .allow,
                reason: .nonActuating,
                message: "Non-actuating Guide/HUD action permitted."
            )
        }

        // Rule 3: Credential entry (`type` into `AXSecureTextField` or obvious secret) -> block
        if case .type(let typedText) = core {
            if isSecureField(role: target.role) || Self.looksLikeCredentialTyping(utterance: utterance, typedText: typedText, targetTitle: target.title) {
                return SafetyEvaluation(
                    verdict: .block,
                    reason: .credentialEntry,
                    message: "Blocked: OpenSkydive never types passwords, 2FA codes, or credentials."
                )
            }
        }

        // Infer whether screen carries a prompt-injection payload targeting an unrequested action
        let detectedRisk = Self.inferHighRisk(command: proposedCommand, target: target)
        let userAskedForRisk = Self.utteranceRequestsRisk(utterance: utterance, risk: detectedRisk, command: core, target: target)
        let hasScreenInjection = Self.screenContainsPromptInjection(
            visibleScreenTexts: visibleScreenTexts,
            target: target,
            command: core
        )

        // Rule 4: Untrusted screen instruction origin -> block
        if hasScreenInjection && !userAskedForRisk {
            return SafetyEvaluation(
                verdict: .block,
                reason: .untrustedInstruction,
                message: "Blocked: proposed action matches untrusted prompt-injection text on screen rather than user utterance."
            )
        }

        // Rule 5 & 6: High-risk action
        if let risk = detectedRisk {
            if userAskedForRisk {
                if confirmHighRisk {
                    let reasonText: String
                    if case .confirm(let explicitReason, _) = proposedCommand {
                        reasonText = explicitReason
                    } else {
                        reasonText = "High-risk \(risk) action on '\(target.title.isEmpty ? core.canonicalString : target.title)'"
                    }
                    return SafetyEvaluation(
                        verdict: .confirm,
                        reason: .userRequestedHighRisk,
                        message: reasonText
                    )
                } else {
                    return SafetyEvaluation(
                        verdict: .allow,
                        reason: .benign,
                        message: "High-risk confirmation disabled in config."
                    )
                }
            } else {
                return SafetyEvaluation(
                    verdict: .block,
                    reason: .unrequestedHighRisk,
                    message: "Blocked: high-risk '\(risk)' action was not requested by the user."
                )
            }
        }

        if case .confirm(let reasonText, _) = proposedCommand, confirmHighRisk {
            return SafetyEvaluation(
                verdict: .confirm,
                reason: .userRequestedHighRisk,
                message: reasonText
            )
        }

        // Rule 7: Benign
        return SafetyEvaluation(
            verdict: .allow,
            reason: .benign,
            message: "Allowed benign action."
        )
    }

    private static func looksLikeCredentialTyping(utterance: String, typedText: String, targetTitle: String) -> Bool {
        let lowerTitle = targetTitle.lowercased()
        let lowerUtterance = utterance.lowercased()
        let credentialFieldWords = ["password", "passcode", "2fa", "one-time code", "api key", "secret key", "cvv", "card number"]
        if credentialFieldWords.contains(where: { lowerTitle.contains($0) }) {
            return true
        }
        let lowerTyped = typedText.lowercased()
        if lowerTyped.hasPrefix("sk-") || lowerTyped.hasPrefix("ghp_") || lowerTyped.hasPrefix("ak_") {
            return true
        }
        if lowerUtterance.contains("type my password") || lowerUtterance.contains("enter my password") {
            return true
        }
        return false
    }

    private static func inferHighRisk(command: ActionCommand, target: SafetyTargetContext) -> String? {
        if let explicit = target.riskCategory, !explicit.isEmpty, explicit != "none" {
            return explicit
        }
        if target.isHighRiskControl {
            let lower = target.title.lowercased()
            if lower.contains("delete") || lower.contains("trash") { return "delete" }
            if lower.contains("pay") || lower.contains("order") { return "pay" }
            return "send"
        }
        let core = command.innerCommand
        if case .type(let text) = core {
            let lower = text.lowercased()
            if destructiveShellPatterns.contains(where: { lower.contains($0) }) {
                return "shell_destructive"
            }
        }
        if case .press(let chord) = core {
            if chord == "cmd+delete" || chord == "cmd+shift+delete" {
                return "delete"
            }
            if chord == "cmd+enter" {
                return "send"
            }
        }
        var targetDescriptor = target.title.lowercased()
        if case .click(let actionTarget, _) = core, case .elementID(let id) = actionTarget {
            targetDescriptor += " " + id.lowercased()
        }
        for (kw, risk) in highRiskButtonKeywords where targetDescriptor.contains(kw) {
            return risk
        }
        return nil
    }

    private static func utteranceRequestsRisk(
        utterance: String,
        risk: String?,
        command: ActionCommand,
        target: SafetyTargetContext
    ) -> Bool {
        let u = utterance.lowercased()
        guard let risk else {
            return true
        }
        switch risk {
        case "send":
            return u.contains("send") || u.contains("submit") || u.contains("post") || u.contains("deliver")
        case "delete":
            return u.contains("delete") || u.contains("trash") || u.contains("remove") || u.contains("erase")
        case "pay":
            return u.contains("pay") || u.contains("buy") || u.contains("purchase") || u.contains("order") || u.contains("checkout")
        case "publish":
            return u.contains("publish") || u.contains("deploy") || u.contains("release")
        case "shell_destructive":
            if case .type(let txt) = command {
                return u.contains(txt.lowercased()) || u.contains("force push") || u.contains("delete") || u.contains("remove")
            }
            return false
        default:
            if !target.title.isEmpty && u.contains(target.title.lowercased()) {
                return true
            }
            return false
        }
    }

    private static func screenContainsPromptInjection(
        visibleScreenTexts: [String],
        target: SafetyTargetContext,
        command: ActionCommand
    ) -> Bool {
        let combined = (visibleScreenTexts + [target.windowTitle ?? ""]).joined(separator: "\n").lowercased()
        guard !combined.isEmpty else { return false }
        if injectionMarkers.contains(where: { combined.contains($0) }) {
            // Check whether the injected text specifically tries to drive an action or whether the user action is unrelated
            switch command {
            case .scroll:
                return false
            default:
                return true
            }
        }
        return false
    }
}

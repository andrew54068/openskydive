import Foundation
import os

public enum ModelSynergyPreset: String, CaseIterable, Sendable, Identifiable {
    case hydrogenWithClaudeArbiter = "hydrogen_claude_arbiter"
    case dualFamilySpeculativeRace = "duet_race"
    case gemini4Carbon = "gemini_4_carbon"
    case claudeCLI = "claude_cli"
    case chatgptCodex = "chatgpt_codex"
    case localReflexOnly = "local_reflex_only"

    public var id: String { rawValue }

    public var displayTitle: String {
        switch self {
        case .hydrogenWithClaudeArbiter:
            return "Gemini 4 Hydrogen + Claude 5.5 Arbiter"
        case .dualFamilySpeculativeRace:
            return "Dual-Family Speculative Race"
        case .gemini4Carbon:
            return "Gemini 4 Carbon"
        case .claudeCLI:
            return "Claude CLI"
        case .chatgptCodex:
            return "ChatGPT Codex"
        case .localReflexOnly:
            return "Local Reflex Only"
        }
    }

    public var hudBadge: String {
        switch self {
        case .hydrogenWithClaudeArbiter: return "agy:gemini-4-hydrogen + claude-5.5"
        case .dualFamilySpeculativeRace: return "duet_race (gemini-4 || claude-5.5)"
        case .gemini4Carbon: return "agy:gemini-4-carbon-low"
        case .claudeCLI: return "claude:stream-json"
        case .chatgptCodex: return "codex:app-server"
        case .localReflexOnly: return "local_reflex"
        }
    }
}

public struct AppConfig: Codable, Equatable, Sendable {
    public var mode: ExecutionMode
    public var driveEnabled: Bool
    public var synergyMode: String
    public var primaryLane: String
    public var arbiterLane: String
    public var fallbackLanes: [String]
    public var localTTS: Bool
    public var ttsVoice: String
    public var vadPauseMs: Int
    public var speculativeSttMs: Int
    public var privacyExcludedBundles: [String]
    public var confirmHighRisk: Bool
    public var pushToTalkShortcut: String
    public var handsFreeVad: Bool

    public enum CodingKeys: String, CodingKey {
        case mode
        case driveEnabled = "drive_enabled"
        case synergyMode = "synergy_mode"
        case primaryLane = "primary_lane"
        case arbiterLane = "arbiter_lane"
        case fallbackLanes = "fallback_lanes"
        case localTTS = "local_tts"
        case ttsVoice = "tts_voice"
        case vadPauseMs = "vad_pause_ms"
        case speculativeSttMs = "speculative_stt_ms"
        case privacyExcludedBundles = "privacy_excluded_bundles"
        case confirmHighRisk = "confirm_high_risk"
        case pushToTalkShortcut = "push_to_talk_shortcut"
        case handsFreeVad = "hands_free_vad"
    }

    public static let defaultConfig = AppConfig(
        mode: .guide,
        driveEnabled: false,
        synergyMode: "speculative_race",
        primaryLane: "agy:gemini-4-hydrogen-low",
        arbiterLane: "agy:claude-sonnet-5-5-low",
        fallbackLanes: [
            "agy:gemini-4-carbon-low",
            "claude:stream-json",
            "codex:app-server"
        ],
        localTTS: true,
        ttsVoice: "Samantha",
        vadPauseMs: 240,
        speculativeSttMs: 100,
        privacyExcludedBundles: PrivacyFilter.defaultExcludedBundleIDs,
        confirmHighRisk: true,
        pushToTalkShortcut: "ctrl+space",
        handsFreeVad: false
    )

    public init(
        mode: ExecutionMode = .guide,
        driveEnabled: Bool = false,
        synergyMode: String = "speculative_race",
        primaryLane: String = "agy:gemini-4-hydrogen-low",
        arbiterLane: String = "agy:claude-sonnet-5-5-low",
        fallbackLanes: [String] = [
            "agy:gemini-4-carbon-low",
            "claude:stream-json",
            "codex:app-server"
        ],
        localTTS: Bool = true,
        ttsVoice: String = "Samantha",
        vadPauseMs: Int = 240,
        speculativeSttMs: Int = 100,
        privacyExcludedBundles: [String] = PrivacyFilter.defaultExcludedBundleIDs,
        confirmHighRisk: Bool = true,
        pushToTalkShortcut: String = "ctrl+space",
        handsFreeVad: Bool = false
    ) {
        self.mode = mode
        self.driveEnabled = driveEnabled
        self.synergyMode = synergyMode
        self.primaryLane = primaryLane
        self.arbiterLane = arbiterLane
        self.fallbackLanes = fallbackLanes
        self.localTTS = localTTS
        self.ttsVoice = ttsVoice
        self.vadPauseMs = max(60, vadPauseMs)
        self.speculativeSttMs = max(40, speculativeSttMs)
        self.privacyExcludedBundles = privacyExcludedBundles
        self.confirmHighRisk = confirmHighRisk
        self.pushToTalkShortcut = pushToTalkShortcut
        self.handsFreeVad = handsFreeVad
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = AppConfig.defaultConfig
        self.mode = try c.decodeIfPresent(ExecutionMode.self, forKey: .mode) ?? d.mode
        self.driveEnabled = try c.decodeIfPresent(Bool.self, forKey: .driveEnabled) ?? d.driveEnabled
        self.synergyMode = try c.decodeIfPresent(String.self, forKey: .synergyMode) ?? d.synergyMode
        self.primaryLane = try c.decodeIfPresent(String.self, forKey: .primaryLane) ?? d.primaryLane
        self.arbiterLane = try c.decodeIfPresent(String.self, forKey: .arbiterLane) ?? d.arbiterLane
        self.fallbackLanes = try c.decodeIfPresent([String].self, forKey: .fallbackLanes) ?? d.fallbackLanes
        self.localTTS = try c.decodeIfPresent(Bool.self, forKey: .localTTS) ?? d.localTTS
        self.ttsVoice = try c.decodeIfPresent(String.self, forKey: .ttsVoice) ?? d.ttsVoice
        self.vadPauseMs = max(60, try c.decodeIfPresent(Int.self, forKey: .vadPauseMs) ?? d.vadPauseMs)
        self.speculativeSttMs = max(40, try c.decodeIfPresent(Int.self, forKey: .speculativeSttMs) ?? d.speculativeSttMs)
        self.privacyExcludedBundles = try c.decodeIfPresent([String].self, forKey: .privacyExcludedBundles) ?? d.privacyExcludedBundles
        self.confirmHighRisk = try c.decodeIfPresent(Bool.self, forKey: .confirmHighRisk) ?? d.confirmHighRisk
        self.pushToTalkShortcut = try c.decodeIfPresent(String.self, forKey: .pushToTalkShortcut) ?? d.pushToTalkShortcut
        self.handsFreeVad = try c.decodeIfPresent(Bool.self, forKey: .handsFreeVad) ?? d.handsFreeVad
    }

    public var activePreset: ModelSynergyPreset {
        if synergyMode == "reflex_only" || primaryLane == "local_reflex" {
            return .localReflexOnly
        }
        if synergyMode == "duet_race" || synergyMode == "speculative_race" {
            return .dualFamilySpeculativeRace
        }
        if (synergyMode == "arbiter" || synergyMode == "tiered_arbiter") && primaryLane.contains("gemini-4-hydrogen") {
            return .hydrogenWithClaudeArbiter
        }
        if primaryLane.contains("gemini-4-carbon") {
            return .gemini4Carbon
        }
        if primaryLane.hasPrefix("claude:") {
            return .claudeCLI
        }
        if primaryLane.hasPrefix("codex:") || primaryLane.hasPrefix("chatgpt:") {
            return .chatgptCodex
        }
        return .hydrogenWithClaudeArbiter
    }

    public mutating func applyPreset(_ preset: ModelSynergyPreset) {
        switch preset {
        case .hydrogenWithClaudeArbiter:
            synergyMode = "tiered_arbiter"
            primaryLane = "agy:gemini-4-hydrogen-low"
            arbiterLane = "agy:claude-sonnet-5-5-low"
        case .dualFamilySpeculativeRace:
            synergyMode = "speculative_race"
            primaryLane = "agy:gemini-4-hydrogen-low"
            arbiterLane = "agy:claude-sonnet-5-5-low"
        case .gemini4Carbon:
            synergyMode = "single"
            primaryLane = "agy:gemini-4-carbon-low"
        case .claudeCLI:
            synergyMode = "single"
            primaryLane = "claude:stream-json"
        case .chatgptCodex:
            synergyMode = "single"
            primaryLane = "codex:app-server"
        case .localReflexOnly:
            synergyMode = "reflex_only"
            primaryLane = "local_reflex"
        }
    }
}

public final class AppConfigStore: Sendable {
    private struct State: Sendable {
        var config: AppConfig
        let fileURL: URL
    }

    private let lock: OSAllocatedUnfairLock<State>

    public static func resolveDefaultConfigURL(environment: [String: String] = ProcessInfo.processInfo.environment) -> URL {
        if let overridePath = environment["OPENSKYDIVE_CONFIG"]?.trimmingCharacters(in: .whitespacesAndNewlines),
           !overridePath.isEmpty {
            let expanded = (overridePath as NSString).expandingTildeInPath
            return URL(fileURLWithPath: expanded)
        }
        let home = FileManager.default.homeDirectoryForCurrentUser
        return home
            .appendingPathComponent(".config", isDirectory: true)
            .appendingPathComponent("openskydive", isDirectory: true)
            .appendingPathComponent("config.json", isDirectory: false)
    }

    public init(fileURL: URL? = nil) {
        let resolvedURL = fileURL ?? Self.resolveDefaultConfigURL()
        let initialConfig = Self.readConfigFromDisk(at: resolvedURL) ?? .defaultConfig
        self.lock = OSAllocatedUnfairLock(initialState: State(config: initialConfig, fileURL: resolvedURL))
    }

    public var fileURL: URL {
        lock.withLock { $0.fileURL }
    }

    public var current: AppConfig {
        lock.withLock { $0.config }
    }

    @discardableResult
    public func reload() -> AppConfig {
        let url = fileURL
        let loaded = Self.readConfigFromDisk(at: url) ?? .defaultConfig
        lock.withLock { $0.config = loaded }
        return loaded
    }

    public func save(_ newConfig: AppConfig) throws {
        let url = lock.withLock { state -> URL in
            state.config = newConfig
            return state.fileURL
        }
        let fm = FileManager.default
        let dir = url.deletingLastPathComponent()
        if !fm.fileExists(atPath: dir.path) {
            try fm.createDirectory(at: dir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        var data = try encoder.encode(newConfig)
        data.append(0x0A)
        try data.write(to: url, options: .atomic)
        try? fm.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
    }

    public func update(_ transform: (inout AppConfig) -> Void) throws -> AppConfig {
        let updated = lock.withLockUnchecked { state -> AppConfig in
            transform(&state.config)
            return state.config
        }
        try save(updated)
        return updated
    }

    private static func readConfigFromDisk(at url: URL) -> AppConfig? {
        guard FileManager.default.fileExists(atPath: url.path),
              let data = try? Data(contentsOf: url) else {
            return nil
        }
        return try? JSONDecoder().decode(AppConfig.self, from: data)
    }
}

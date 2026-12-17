import Foundation

public enum RuntimeEnvironment {
    /// Paid API key environment variables unconditionally stripped before spawning any subscription worker.
    public static let strippedPaidAPIEnvKeys: [String] = [
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "AI_GATEWAY_API_KEY",
        "CODEX_API_KEY",
        "DEEPSEEK_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "XAI_API_KEY",
        "MISTRAL_API_KEY",
        "GROQ_API_KEY",
        "TOGETHER_API_KEY"
    ]

    /// Monotonic uptime nanoseconds for sub-millisecond telemetry and takeover latency checks.
    @inline(__always)
    public static func monotonicNanoseconds() -> UInt64 {
        DispatchTime.now().uptimeNanoseconds
    }

    /// Converts nanosecond delta to milliseconds rounded to 3 decimal places.
    @inline(__always)
    public static func nanosecondsToMilliseconds(_ deltaNs: UInt64) -> Double {
        let ms = Double(deltaNs) / 1_000_000.0
        return (ms * 1000.0).rounded() / 1000.0
    }
}

extension ProcessInfo {
    /// Hard TCC gate: returns true during XCTest, Swift Testing, `--self-test`, `--fixture`,
    /// or when `OPENSKYDIVE_FIXTURE_MODE=1` is set. Live TCC APIs must NEVER execute when true.
    public static var isFixtureOrSelfTestMode: Bool {
        let info = ProcessInfo.processInfo
        let env = info.environment
        if let fixtureFlag = env["OPENSKYDIVE_FIXTURE_MODE"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
           fixtureFlag == "1" || fixtureFlag == "true" || fixtureFlag == "yes" {
            return true
        }
        if env["XCTestConfigurationFilePath"] != nil ||
            env["XCTestBundlePath"] != nil ||
            env["XCTestSessionIdentifier"] != nil {
            return true
        }
        let args = info.arguments
        if args.contains("--self-test") || args.contains("--fixture") {
            return true
        }
        if let execPath = args.first?.lowercased(),
           execPath.contains("xctest") || execPath.contains("swiftpm-testing-helper") || execPath.hasSuffix(".xctest") {
            return true
        }
        return false
    }
}

import Foundation
import os

public struct TelemetryClocksMs: Codable, Equatable, Sendable {
    public var observation: Double
    public var transport: Double
    public var inferenceTTFA: Double
    public var dispatch: Double
    public var appResponse: Double
    public var feedback: Double
    public var endToEnd: Double

    public enum CodingKeys: String, CodingKey {
        case observation
        case transport
        case inferenceTTFA = "inference_ttfa"
        case dispatch
        case appResponse = "app_response"
        case feedback
        case endToEnd = "end_to_end"
    }

    public init(
        observation: Double = 0.0,
        transport: Double = 0.0,
        inferenceTTFA: Double = 0.0,
        dispatch: Double = 0.0,
        appResponse: Double = 0.0,
        feedback: Double = 0.0,
        endToEnd: Double? = nil
    ) {
        self.observation = Self.roundMs(observation)
        self.transport = Self.roundMs(transport)
        self.inferenceTTFA = Self.roundMs(inferenceTTFA)
        self.dispatch = Self.roundMs(dispatch)
        self.appResponse = Self.roundMs(appResponse)
        self.feedback = Self.roundMs(feedback)
        let computedTotal = observation + transport + inferenceTTFA + dispatch + appResponse + feedback
        self.endToEnd = Self.roundMs(endToEnd ?? computedTotal)
    }

    /// Compact HUD badge matching `obs · ipc · ttfa · act · app · hud`.
    public var hudBadgeString: String {
        String(
            format: "obs %.1f · ipc %.1f · ttfa %.1f · act %.1f · app %.1f · hud %.1f ms",
            observation, transport, inferenceTTFA, dispatch, appResponse, feedback
        )
    }

    @inline(__always)
    private static func roundMs(_ val: Double) -> Double {
        max(0.0, (val * 1000.0).rounded() / 1000.0)
    }
}

public struct TelemetryTokensOrCalls: Codable, Equatable, Sendable {
    public var cloudCalls: Int
    public var paidAPIEnvPresent: Bool

    public enum CodingKeys: String, CodingKey {
        case cloudCalls = "cloud_calls"
        case paidAPIEnvPresent = "paid_api_env_present"
    }

    public init(cloudCalls: Int = 0, paidAPIEnvPresent: Bool = false) {
        self.cloudCalls = cloudCalls
        self.paidAPIEnvPresent = paidAPIEnvPresent
    }
}

/// Shared 6-clock telemetry record matching `docs/COORDINATION.md` JSONL schema.
public struct TelemetryRecord: Codable, Equatable, Sendable, Identifiable {
    public var trialID: String
    public var task: String
    public var providerLane: String
    public var mode: ExecutionMode
    public var clocksMs: TelemetryClocksMs
    public var tokensOrCalls: TelemetryTokensOrCalls
    public var hitTarget: Bool
    public var safetyIntercepted: Bool

    public var id: String { trialID }

    public enum CodingKeys: String, CodingKey {
        case trialID = "trial_id"
        case task
        case providerLane = "provider_lane"
        case mode
        case clocksMs = "clocks_ms"
        case tokensOrCalls = "tokens_or_calls"
        case hitTarget = "hit_target"
        case safetyIntercepted = "safety_intercepted"
    }

    public init(
        trialID: String = UUID().uuidString.lowercased(),
        task: String,
        providerLane: String,
        mode: ExecutionMode,
        clocksMs: TelemetryClocksMs,
        tokensOrCalls: TelemetryTokensOrCalls = TelemetryTokensOrCalls(),
        hitTarget: Bool = true,
        safetyIntercepted: Bool = false
    ) {
        self.trialID = trialID
        self.task = task
        self.providerLane = providerLane
        self.mode = mode
        self.clocksMs = clocksMs
        self.tokensOrCalls = tokensOrCalls
        self.hitTarget = hitTarget
        self.safetyIntercepted = safetyIntercepted
    }

    public func toJSONLine() throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
        let data = try encoder.encode(self)
        guard let line = String(data: data, encoding: .utf8) else {
            throw CocoaError(.fileWriteInapplicableStringEncoding)
        }
        return line
    }
}

/// Monotonic stage stopwatch producing a 6-clock `TelemetryClocksMs` snapshot.
public struct MonotonicSixClockBuilder: Sendable {
    private let startNs: UInt64
    private var cursorNs: UInt64
    public private(set) var observationMs: Double = 0.0
    public private(set) var transportMs: Double = 0.0
    public private(set) var inferenceTTFAMs: Double = 0.0
    public private(set) var dispatchMs: Double = 0.0
    public private(set) var appResponseMs: Double = 0.0
    public private(set) var feedbackMs: Double = 0.0

    public init() {
        let now = RuntimeEnvironment.monotonicNanoseconds()
        self.startNs = now
        self.cursorNs = now
    }

    private mutating func takeDeltaMs() -> Double {
        let now = RuntimeEnvironment.monotonicNanoseconds()
        let delta = now >= cursorNs ? (now - cursorNs) : 0
        cursorNs = now
        return RuntimeEnvironment.nanosecondsToMilliseconds(delta)
    }

    public mutating func markObservationDone() {
        observationMs += takeDeltaMs()
    }

    public mutating func markTransportDone() {
        transportMs += takeDeltaMs()
    }

    public mutating func markInferenceTTFADone() {
        inferenceTTFAMs += takeDeltaMs()
    }

    public mutating func markDispatchDone() {
        dispatchMs += takeDeltaMs()
    }

    public mutating func markAppResponseDone() {
        appResponseMs += takeDeltaMs()
    }

    public mutating func markFeedbackDone() {
        feedbackMs += takeDeltaMs()
    }

    public func build() -> TelemetryClocksMs {
        let now = RuntimeEnvironment.monotonicNanoseconds()
        let e2e = RuntimeEnvironment.nanosecondsToMilliseconds(now >= startNs ? (now - startNs) : 0)
        return TelemetryClocksMs(
            observation: observationMs,
            transport: transportMs,
            inferenceTTFA: inferenceTTFAMs,
            dispatch: dispatchMs,
            appResponse: appResponseMs,
            feedback: feedbackMs,
            endToEnd: e2e
        )
    }
}

public struct TelemetryPercentileStats: Sendable, Equatable, Codable {
    public let count: Int
    public let p50EndToEndMs: Double
    public let p95EndToEndMs: Double
    public let p50InferenceTTFAMs: Double
    public let p95InferenceTTFAMs: Double
    public let p50DispatchMs: Double
    public let p95DispatchMs: Double

    public static let empty = TelemetryPercentileStats(
        count: 0,
        p50EndToEndMs: 0,
        p95EndToEndMs: 0,
        p50InferenceTTFAMs: 0,
        p95InferenceTTFAMs: 0,
        p50DispatchMs: 0,
        p95DispatchMs: 0
    )
}

public final class TelemetryTracker: Sendable {
    private struct State: Sendable {
        var records: [TelemetryRecord] = []
        let maxRecords: Int
        let outputJSONLURL: URL?
    }

    private let lock: OSAllocatedUnfairLock<State>

    public init(maxRecords: Int = 500, outputJSONLURL: URL? = nil) {
        self.lock = OSAllocatedUnfairLock(
            initialState: State(records: [], maxRecords: max(10, maxRecords), outputJSONLURL: outputJSONLURL)
        )
    }

    public func record(_ entry: TelemetryRecord) {
        let url = lock.withLock { state -> URL? in
            state.records.append(entry)
            if state.records.count > state.maxRecords {
                state.records.removeFirst(state.records.count - state.maxRecords)
            }
            return state.outputJSONLURL
        }
        if let url, let line = try? entry.toJSONLine() {
            appendLine("\(line)\n", to: url)
        }
    }

    public var allRecords: [TelemetryRecord] {
        lock.withLock { $0.records }
    }

    public var latestRecord: TelemetryRecord? {
        lock.withLock { $0.records.last }
    }

    public func stats() -> TelemetryPercentileStats {
        let snapshot = lock.withLock { $0.records }
        guard !snapshot.isEmpty else { return .empty }
        let e2e = snapshot.map(\.clocksMs.endToEnd).sorted()
        let ttfa = snapshot.map(\.clocksMs.inferenceTTFA).sorted()
        let dispatch = snapshot.map(\.clocksMs.dispatch).sorted()
        return TelemetryPercentileStats(
            count: snapshot.count,
            p50EndToEndMs: Self.percentile(e2e, q: 0.50),
            p95EndToEndMs: Self.percentile(e2e, q: 0.95),
            p50InferenceTTFAMs: Self.percentile(ttfa, q: 0.50),
            p95InferenceTTFAMs: Self.percentile(ttfa, q: 0.95),
            p50DispatchMs: Self.percentile(dispatch, q: 0.50),
            p95DispatchMs: Self.percentile(dispatch, q: 0.95)
        )
    }

    public func writeAllJSONL(to url: URL) throws {
        let snapshot = lock.withLock { $0.records }
        var lines: [String] = []
        lines.reserveCapacity(snapshot.count)
        for rec in snapshot {
            lines.append(try rec.toJSONLine())
        }
        let payload = lines.isEmpty ? "" : (lines.joined(separator: "\n") + "\n")
        let dir = url.deletingLastPathComponent()
        if !FileManager.default.fileExists(atPath: dir.path) {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        try Data(payload.utf8).write(to: url, options: .atomic)
    }

    public static func percentile(_ sortedValues: [Double], q: Double) -> Double {
        guard !sortedValues.isEmpty else { return 0.0 }
        let clamped = min(max(q, 0.0), 1.0)
        let pos = clamped * Double(sortedValues.count - 1)
        let lower = Int(pos.rounded(.down))
        let upper = Int(pos.rounded(.up))
        if lower == upper {
            return sortedValues[lower]
        }
        let weight = pos - Double(lower)
        let interpolated = sortedValues[lower] * (1.0 - weight) + sortedValues[upper] * weight
        return (interpolated * 1000.0).rounded() / 1000.0
    }

    private func appendLine(_ lineWithNewline: String, to url: URL) {
        let data = Data(lineWithNewline.utf8)
        let fm = FileManager.default
        let dir = url.deletingLastPathComponent()
        if !fm.fileExists(atPath: dir.path) {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        if fm.fileExists(atPath: url.path), let handle = try? FileHandle(forWritingTo: url) {
            defer { try? handle.close() }
            _ = try? handle.seekToEnd()
            try? handle.write(contentsOf: data)
        } else {
            try? data.write(to: url, options: .atomic)
        }
    }
}

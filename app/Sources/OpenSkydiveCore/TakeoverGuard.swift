import Foundation
import os

public enum HeldModifierKey: String, CaseIterable, Sendable, Hashable, Codable {
    case cmd
    case ctrl
    case alt
    case shift
    case fn
}

public enum PhysicalInputKind: String, Sendable, Equatable, Codable {
    case mouseMoved = "mouse_moved"
    case mouseDown = "mouse_down"
    case scrollWheel = "scroll_wheel"
    case keyDown = "key_down"
}

public enum TakeoverState: Sendable, Equatable {
    case idle
    case acting(generation: UInt64)
    case pausedByHuman(input: PhysicalInputKind, latencyMs: Double)
    case hardStopped(reason: String, latencyMs: Double)

    public var isActing: Bool {
        if case .acting = self { return true }
        return false
    }

    public var isPausedByHuman: Bool {
        if case .pausedByHuman = self { return true }
        return false
    }

    public var isHardStopped: Bool {
        if case .hardStopped = self { return true }
        return false
    }
}

public struct TakeoverInterruptReport: Sendable, Equatable {
    public let previousGeneration: UInt64
    public let newGeneration: UInt64
    public let newState: TakeoverState
    public let stopLatencyMs: Double
    public let releasedModifiers: [HeldModifierKey]
    public let stoppedTTS: Bool
    public let cancelledTurn: Bool
}

/// Thread-safe atomic generation counter and human-takeover state machine.
/// Guarantees `< 1 ms` transition on physical input, immediate release of held modifiers,
/// `0` trailing synthetic events, `< 10 ms` barge-in TTS stop, and `<= 900 ms` Double-Esc hard stop.
public final class TakeoverGuard: Sendable {
    /// Tag placed on synthetic `CGEvent` user data (`"OSKY"`) so `InputTap` distinguishes human vs synthetic input.
    public static let syntheticEventUserDataTag: Int64 = 0x4F53_4B59
    public static let doubleEscapeWindowNs: UInt64 = 900_000_000 // 900 ms

    public struct Callbacks: Sendable {
        public var onReleaseModifiers: @Sendable ([HeldModifierKey]) -> Void
        public var onStopTTSImmediate: @Sendable () -> Void
        public var onCancelDaemonTurn: @Sendable () -> Void
        public var onStateChanged: @Sendable (TakeoverState) -> Void

        public init(
            onReleaseModifiers: @escaping @Sendable ([HeldModifierKey]) -> Void = { _ in },
            onStopTTSImmediate: @escaping @Sendable () -> Void = {},
            onCancelDaemonTurn: @escaping @Sendable () -> Void = {},
            onStateChanged: @escaping @Sendable (TakeoverState) -> Void = { _ in }
        ) {
            self.onReleaseModifiers = onReleaseModifiers
            self.onStopTTSImmediate = onStopTTSImmediate
            self.onCancelDaemonTurn = onCancelDaemonTurn
            self.onStateChanged = onStateChanged
        }
    }

    private struct InternalState: Sendable {
        var generation: UInt64 = 0
        var state: TakeoverState = .idle
        var heldModifiers: Set<HeldModifierKey> = []
        var lastEscapeTimestampNs: UInt64?
        var callbacks: Callbacks
    }

    private let lock: OSAllocatedUnfairLock<InternalState>

    public init(callbacks: Callbacks = Callbacks()) {
        self.lock = OSAllocatedUnfairLock(initialState: InternalState(callbacks: callbacks))
    }

    public func setCallbacks(_ callbacks: Callbacks) {
        lock.withLock { $0.callbacks = callbacks }
    }

    public var currentGeneration: UInt64 {
        lock.withLock { $0.generation }
    }

    public var currentState: TakeoverState {
        lock.withLock { $0.state }
    }

    public var currentlyHeldModifiers: Set<HeldModifierKey> {
        lock.withLock { $0.heldModifiers }
    }

    /// Starts a new agent actuation turn and returns its monotonic generation token.
    @discardableResult
    public func beginTurn() -> UInt64 {
        let (gen, newState, cb) = lock.withLock { s -> (UInt64, TakeoverState, Callbacks) in
            s.generation &+= 1
            let state = TakeoverState.acting(generation: s.generation)
            s.state = state
            return (s.generation, state, s.callbacks)
        }
        cb.onStateChanged(newState)
        return gen
    }

    /// Completes a turn cleanly if `generation` is still active.
    public func completeTurn(generation: UInt64) {
        let result = lock.withLock { s -> (TakeoverState, [HeldModifierKey], Callbacks)? in
            guard s.generation == generation, case .acting = s.state else {
                return nil
            }
            let released = Self.sortedModifiers(s.heldModifiers)
            s.heldModifiers.removeAll()
            s.state = .idle
            return (.idle, released, s.callbacks)
        }
        if let (newState, released, cb) = result {
            if !released.isEmpty {
                cb.onReleaseModifiers(released)
            }
            cb.onStateChanged(newState)
        }
    }

    /// Resets from `pausedByHuman` or `hardStopped` back to `idle` on explicit user resume/new request.
    public func resetToIdle() {
        let (released, cb) = lock.withLock { s -> ([HeldModifierKey], Callbacks) in
            s.generation &+= 1
            let released = Self.sortedModifiers(s.heldModifiers)
            s.heldModifiers.removeAll()
            s.lastEscapeTimestampNs = nil
            s.state = .idle
            return (released, s.callbacks)
        }
        if !released.isEmpty {
            cb.onReleaseModifiers(released)
        }
        cb.onStateChanged(.idle)
    }

    public func registerHeldModifiers(_ modifiers: [HeldModifierKey], generation: UInt64) -> Bool {
        lock.withLock { s in
            guard s.generation == generation, case .acting = s.state else {
                return false
            }
            for mod in modifiers {
                s.heldModifiers.insert(mod)
            }
            return true
        }
    }

    public func clearHeldModifiers(_ modifiers: [HeldModifierKey], generation: UInt64) {
        lock.withLock { s in
            guard s.generation == generation else { return }
            for mod in modifiers {
                s.heldModifiers.remove(mod)
            }
        }
    }

    /// Fast generation fence checked before every synthetic step.
    public func shouldDispatch(generation: UInt64) -> Bool {
        lock.withLock { s in
            s.generation == generation && s.state == .acting(generation: generation)
        }
    }

    /// Executes `syntheticStep` under the generation lock so `0` trailing synthetic events can fire
    /// once physical input, Double-Esc, or speech barge-in invalidates the generation.
    @discardableResult
    public func dispatchSyntheticStepIfCurrent(
        generation: UInt64,
        _ syntheticStep: () throws -> Void
    ) rethrows -> Bool {
        try lock.withLockUnchecked { s in
            guard s.generation == generation, s.state == .acting(generation: generation) else {
                return false
            }
            try syntheticStep()
            return true
        }
    }

    /// Invoked by `InputTap` on any physical mouse movement, click, scroll, or keystroke.
    /// Transitions to `.pausedByHuman` in `< 1 ms`, releases held modifiers, and cancels the turn.
    @discardableResult
    public func notifyPhysicalInput(
        kind: PhysicalInputKind,
        eventUserData: Int64 = 0,
        detectedTimestampNs: UInt64? = nil
    ) -> TakeoverInterruptReport? {
        if eventUserData == Self.syntheticEventUserDataTag {
            return nil
        }
        let t0 = detectedTimestampNs ?? RuntimeEnvironment.monotonicNanoseconds()

        let transition = lock.withLock { s -> (UInt64, UInt64, [HeldModifierKey], Callbacks)? in
            guard case .acting = s.state else {
                return nil
            }
            let prevGen = s.generation
            s.generation &+= 1
            let released = Self.sortedModifiers(s.heldModifiers)
            s.heldModifiers.removeAll()
            return (prevGen, s.generation, released, s.callbacks)
        }

        guard let (prevGen, newGen, released, cb) = transition else {
            return nil
        }

        if !released.isEmpty {
            cb.onReleaseModifiers(released)
        }
        cb.onCancelDaemonTurn()

        let t1 = RuntimeEnvironment.monotonicNanoseconds()
        let latencyMs = RuntimeEnvironment.nanosecondsToMilliseconds(t1 >= t0 ? (t1 - t0) : 0)
        let pausedState = TakeoverState.pausedByHuman(input: kind, latencyMs: latencyMs)
        lock.withLock { s in
            if s.generation == newGen {
                s.state = pausedState
            }
        }
        cb.onStateChanged(pausedState)

        return TakeoverInterruptReport(
            previousGeneration: prevGen,
            newGeneration: newGen,
            newState: pausedState,
            stopLatencyMs: latencyMs,
            releasedModifiers: released,
            stoppedTTS: false,
            cancelledTurn: true
        )
    }

    /// Records a physical `Esc` press. If two `Esc` presses arrive within `900 ms`, immediately
    /// triggers `.hardStopped` across ALL modes, stops local TTS, releases modifiers, and cancels the daemon turn.
    @discardableResult
    public func notifyEscapeKeyPress(
        eventUserData: Int64 = 0,
        timestampNs: UInt64? = nil
    ) -> TakeoverInterruptReport? {
        if eventUserData == Self.syntheticEventUserDataTag {
            return nil
        }
        let nowNs = timestampNs ?? RuntimeEnvironment.monotonicNanoseconds()

        let outcome = lock.withLock { s -> (Bool, UInt64, UInt64, [HeldModifierKey], Callbacks) in
            let prevGen = s.generation
            if let lastEsc = s.lastEscapeTimestampNs,
               nowNs >= lastEsc,
               (nowNs - lastEsc) <= Self.doubleEscapeWindowNs {
                s.lastEscapeTimestampNs = nil
                s.generation &+= 1
                let released = Self.sortedModifiers(s.heldModifiers)
                s.heldModifiers.removeAll()
                return (true, prevGen, s.generation, released, s.callbacks)
            } else {
                s.lastEscapeTimestampNs = nowNs
                // First Esc while acting also pauses human input immediately for safety
                if case .acting = s.state {
                    s.generation &+= 1
                    let released = Self.sortedModifiers(s.heldModifiers)
                    s.heldModifiers.removeAll()
                    s.state = .pausedByHuman(input: .keyDown, latencyMs: 0.0)
                    return (false, prevGen, s.generation, released, s.callbacks)
                }
                return (false, prevGen, s.generation, [], s.callbacks)
            }
        }

        let (isDoubleEsc, prevGen, newGen, released, cb) = outcome
        if !released.isEmpty {
            cb.onReleaseModifiers(released)
        }

        if !isDoubleEsc {
            if prevGen != newGen {
                cb.onCancelDaemonTurn()
                cb.onStateChanged(.pausedByHuman(input: .keyDown, latencyMs: 0.0))
            }
            return nil
        }

        cb.onStopTTSImmediate()
        cb.onCancelDaemonTurn()
        let endNs = RuntimeEnvironment.monotonicNanoseconds()
        let latencyMs = RuntimeEnvironment.nanosecondsToMilliseconds(endNs >= nowNs ? (endNs - nowNs) : 0)
        let hardStopState = TakeoverState.hardStopped(reason: "double_esc", latencyMs: latencyMs)
        lock.withLock { s in
            if s.generation == newGen {
                s.state = hardStopState
            }
        }
        cb.onStateChanged(hardStopState)

        return TakeoverInterruptReport(
            previousGeneration: prevGen,
            newGeneration: newGen,
            newState: hardStopState,
            stopLatencyMs: latencyMs,
            releasedModifiers: released,
            stoppedTTS: true,
            cancelledTurn: true
        )
    }

    /// Explicit UI Stop button kill switch (behaves identically to Double-Esc hard stop).
    @discardableResult
    public func triggerHardStop(reason: String = "manual_stop") -> TakeoverInterruptReport {
        let t0 = RuntimeEnvironment.monotonicNanoseconds()
        let (prevGen, newGen, released, cb) = lock.withLock { s -> (UInt64, UInt64, [HeldModifierKey], Callbacks) in
            let prev = s.generation
            s.generation &+= 1
            let rel = Self.sortedModifiers(s.heldModifiers)
            s.heldModifiers.removeAll()
            s.lastEscapeTimestampNs = nil
            return (prev, s.generation, rel, s.callbacks)
        }
        if !released.isEmpty {
            cb.onReleaseModifiers(released)
        }
        cb.onStopTTSImmediate()
        cb.onCancelDaemonTurn()
        let t1 = RuntimeEnvironment.monotonicNanoseconds()
        let latencyMs = RuntimeEnvironment.nanosecondsToMilliseconds(t1 >= t0 ? (t1 - t0) : 0)
        let state = TakeoverState.hardStopped(reason: reason, latencyMs: latencyMs)
        lock.withLock { s in
            if s.generation == newGen {
                s.state = state
            }
        }
        cb.onStateChanged(state)
        return TakeoverInterruptReport(
            previousGeneration: prevGen,
            newGeneration: newGen,
            newState: state,
            stopLatencyMs: latencyMs,
            releasedModifiers: released,
            stoppedTTS: true,
            cancelledTurn: true
        )
    }

    /// Speech barge-in: immediately stops local TTS (`< 10 ms`) and cancels the active daemon turn.
    @discardableResult
    public func notifySpeechBargeIn() -> TakeoverInterruptReport {
        let t0 = RuntimeEnvironment.monotonicNanoseconds()
        let (prevGen, newGen, released, cb) = lock.withLock { s -> (UInt64, UInt64, [HeldModifierKey], Callbacks) in
            let prev = s.generation
            s.generation &+= 1
            let rel = Self.sortedModifiers(s.heldModifiers)
            s.heldModifiers.removeAll()
            if case .acting = s.state {
                s.state = .idle
            }
            return (prev, s.generation, rel, s.callbacks)
        }
        if !released.isEmpty {
            cb.onReleaseModifiers(released)
        }
        cb.onStopTTSImmediate()
        cb.onCancelDaemonTurn()
        let t1 = RuntimeEnvironment.monotonicNanoseconds()
        let latencyMs = RuntimeEnvironment.nanosecondsToMilliseconds(t1 >= t0 ? (t1 - t0) : 0)
        let snapshotState = lock.withLock { $0.state }
        cb.onStateChanged(snapshotState)
        return TakeoverInterruptReport(
            previousGeneration: prevGen,
            newGeneration: newGen,
            newState: snapshotState,
            stopLatencyMs: latencyMs,
            releasedModifiers: released,
            stoppedTTS: true,
            cancelledTurn: true
        )
    }

    private static func sortedModifiers(_ set: Set<HeldModifierKey>) -> [HeldModifierKey] {
        HeldModifierKey.allCases.filter { set.contains($0) }
    }
}

import AppKit
import Combine
import Foundation
import OpenSkydiveCore
import SwiftUI

public enum AgentUIState: String, Sendable, Equatable, CaseIterable {
    case idle = "Idle"
    case listening = "Listening"
    case thinking = "Thinking"
    case acting = "Acting"
    case paused = "Paused"
    case confirming = "Confirming"
}

@MainActor
public final class AppController: ObservableObject {
    @Published public var uiState: AgentUIState = .idle
    @Published public var config: AppConfig
    @Published public var commandInput: String = ""
    @Published public var liveTranscript: String = "Ready — type a command or hold Push-to-Talk"
    @Published public var statusMessage: String = "$0.00 Subscription IPC · Paid API keys stripped"
    @Published public var latestClocks: TelemetryClocksMs = TelemetryClocksMs()
    @Published public var telemetryStats: TelemetryPercentileStats = .empty
    @Published public var guideOverlay: GuideOverlaySnapshot = GuideOverlaySnapshot()
    @Published public var pendingConfirmation: PendingConfirmationItem?
    @Published public var confirmationRemainingSeconds: Int = 0
    @Published public var permissions: PassivePermissionsSnapshot
    @Published public var fixtureSnapshot: FixtureWorkspace.StateSnapshot
    @Published public var speechBargeInEnabled: Bool = true
    @Published public var isHUDVisible: Bool = true

    public let configStore: AppConfigStore
    public let takeoverGuard: TakeoverGuard
    public let telemetryTracker: TelemetryTracker
    public let daemonClient: DaemonClient
    public let fixtureWorkspace: FixtureWorkspace

    public let screenCapture = LiveScreenCaptureController()
    public let accessibilityController = LiveAccessibilityController()
    public let driveActuator = LiveCGEventDriveActuator()
    public let speechController = LiveLocalSpeechController()
    private var inputTapMonitor: LiveInputTapMonitor?
    private var confirmationTimer: Timer?

    public var onUIStateChanged: ((AgentUIState) -> Void)?
    public var onShowConfirmationPanel: ((PendingConfirmationItem) -> Void)?
    public var onHideConfirmationPanel: (() -> Void)?
    public var onUpdateGuidePanel: ((GuideOverlaySnapshot) -> Void)?
    public var onOpenOnboarding: (() -> Void)?
    public var onOpenSettings: (() -> Void)?
    public var onToggleHUD: ((Bool) -> Void)?

    public init(
        configStore: AppConfigStore = AppConfigStore(),
        telemetryURL: URL? = URL(fileURLWithPath: "/tmp/openskydive-live-telemetry.jsonl")
    ) {
        self.configStore = configStore
        let initialConfig = configStore.current
        self.config = initialConfig
        self.takeoverGuard = TakeoverGuard()
        self.telemetryTracker = TelemetryTracker(outputJSONLURL: telemetryURL)
        self.daemonClient = DaemonClient()
        self.fixtureWorkspace = FixtureWorkspace()
        self.fixtureSnapshot = fixtureWorkspace.snapshot
        self.permissions = PassivePermissionsController.checkPassively()

        let actuator = self.driveActuator
        let speech = self.speechController
        let daemon = self.daemonClient

        self.takeoverGuard.setCallbacks(
            TakeoverGuard.Callbacks(
                onReleaseModifiers: { mods in
                    actuator.releaseHeldModifiersImmediate(mods)
                },
                onStopTTSImmediate: {
                    speech.stopSpeakingImmediate()
                },
                onCancelDaemonTurn: {
                    daemon.cancelActiveTurn()
                },
                onStateChanged: { [weak self] newState in
                    Task { @MainActor [weak self] in
                        guard let self else { return }
                        switch newState {
                        case .idle:
                            if self.uiState != .confirming && self.uiState != .listening {
                                self.setUIState(.idle)
                            }
                        case .acting:
                            self.setUIState(.acting)
                        case .pausedByHuman(let kind, let ms):
                            self.setUIState(.paused)
                            self.statusMessage = String(format: "Paused by human %@ (%.2f ms)", kind.rawValue, ms)
                        case .hardStopped(let reason, let ms):
                            self.cancelConfirmation()
                            self.speechController.stopListening()
                            self.guideOverlay = GuideOverlaySnapshot()
                            self.onUpdateGuidePanel?(self.guideOverlay)
                            self.setUIState(.paused)
                            self.statusMessage = String(format: "Hard stopped [%@] (%.2f ms)", reason, ms)
                        }
                    }
                }
            )
        )

        if !ProcessInfo.isFixtureOrSelfTestMode {
            let monitor = LiveInputTapMonitor(takeoverGuard: takeoverGuard)
            monitor.startIfPermitted()
            self.inputTapMonitor = monitor
        }
    }

    public func refreshPassivePermissions() {
        permissions = PassivePermissionsController.checkPassively()
        if !ProcessInfo.isFixtureOrSelfTestMode && permissions.accessibility.isGranted {
            inputTapMonitor?.startIfPermitted()
        }
    }

    public func saveConfigChanges(_ mutate: (inout AppConfig) -> Void) {
        var next = config
        mutate(&next)
        if next.mode == .drive && !next.driveEnabled {
            statusMessage = "Enable 'Allow Drive Mode' in Settings before using Drive mode."
            next.mode = config.mode == .drive ? .guide : config.mode
        }
        config = next
        try? configStore.save(next)
    }

    public func selectMode(_ mode: ExecutionMode) {
        if mode == .drive && !config.driveEnabled {
            statusMessage = "Drive mode locked: enable 'Allow Drive Mode' in Settings → General."
            onOpenSettings?()
            return
        }
        saveConfigChanges { $0.mode = mode }
        statusMessage = "Switched to \(mode.displayName) mode."
    }

    public func selectPreset(_ preset: ModelSynergyPreset) {
        saveConfigChanges { $0.applyPreset(preset) }
        statusMessage = "Active lane: \(preset.displayTitle)"
    }

    public func triggerEmergencyStop() {
        _ = takeoverGuard.triggerHardStop(reason: "ui_stop_button")
    }

    public func simulateDoubleEscape() {
        let now = RuntimeEnvironment.monotonicNanoseconds()
        _ = takeoverGuard.notifyEscapeKeyPress(timestampNs: now)
        _ = takeoverGuard.notifyEscapeKeyPress(timestampNs: now + 120_000_000)
    }

    public func togglePushToTalk() {
        if uiState == .listening {
            speechController.stopListening()
            setUIState(.idle)
            statusMessage = "Stopped listening."
            return
        }

        refreshPassivePermissions()
        guard permissions.microphone.isGranted && permissions.speechRecognition.isGranted else {
            statusMessage = "Grant Microphone & Speech Recognition in Onboarding to use voice."
            onOpenOnboarding?()
            return
        }

        setUIState(.listening)
        liveTranscript = "Listening…"
        let started = speechController.startOnDeviceListening(
            vadPauseMs: config.vadPauseMs,
            enableBargeIn: speechBargeInEnabled,
            takeoverGuard: takeoverGuard,
            onPartialTranscript: { [weak self] partial in
                self?.liveTranscript = partial
            },
            onFinalCommit: { [weak self] committed in
                guard let self else { return }
                self.liveTranscript = committed
                self.executeUtterance(committed, targetSandbox: false)
            }
        )
        if !started {
            setUIState(.idle)
            statusMessage = "On-device speech recognizer unavailable."
        }
    }

    public func submitTypedCommand(targetSandbox: Bool = false) {
        let text = commandInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        commandInput = ""
        executeUtterance(text, targetSandbox: targetSandbox)
    }

    /// Executes an utterance through Tier-0 Reflex -> Daemon/Fixture Planner -> SafetyGate -> ModePolicy -> Telemetry.
    public func executeUtterance(_ utterance: String, targetSandbox: Bool = false) {
        let trimmed = utterance.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }

        liveTranscript = trimmed
        var clocks = MonotonicSixClockBuilder()

        // Immediate control check ("stop", "pause", "resume")
        let reflexCheck = ReflexEngine.evaluate(utterance: trimmed, context: daemonClient.currentFollowupContext())
        if case .control(let sig) = reflexCheck {
            switch sig {
            case .halt:
                _ = takeoverGuard.triggerHardStop(reason: "voice_halt")
            case .pause:
                _ = takeoverGuard.notifyPhysicalInput(kind: .keyDown)
                setUIState(.paused)
                statusMessage = "Paused by voice control."
            case .resume:
                takeoverGuard.resetToIdle()
                setUIState(.idle)
                statusMessage = "Resumed."
            }
            return
        }

        setUIState(.thinking)
        let privacy = PrivacyFilter(additionalExcludedBundleIDs: config.privacyExcludedBundles)

        // Stage 1: Observation
        var frontmostAppName = "FixtureWorkspace"
        var frontmostBundleID = fixtureWorkspace.snapshot.activeBundleID
        var liveElements: [GroundableElement] = fixtureWorkspace.groundableElements
        if !targetSandbox && !ProcessInfo.isFixtureOrSelfTestMode && config.mode != .dryRun {
            if let axSnap = accessibilityController.snapshotFrontmostApp(privacyFilter: privacy) {
                frontmostBundleID = axSnap.bundleID
                if !axSnap.elements.isEmpty {
                    liveElements = axSnap.elements
                }
            } else if let frontApp = NSWorkspace.shared.frontmostApplication?.bundleIdentifier {
                frontmostBundleID = frontApp
            }
            if let localizedName = NSWorkspace.shared.frontmostApplication?.localizedName, !localizedName.isEmpty {
                frontmostAppName = localizedName
            }
        }
        clocks.markObservationDone()

        // Privacy block check on frontmost live app
        if !targetSandbox && privacy.isBundleExcluded(frontmostBundleID) {
            statusMessage = "Blocked: \(frontmostBundleID) is excluded by PrivacyFilter."
            setUIState(.idle)
            recordTelemetry(
                task: trimmed,
                lane: "privacy_gate",
                clocks: clocks.build(),
                cloudCalls: 0,
                hitTarget: false,
                safetyIntercepted: true
            )
            return
        }

        // Stage 2 & 3: Transport + Inference TTFA
        clocks.markTransportDone()
        let planResult = daemonClient.planTurn(
            utterance: trimmed,
            config: config,
            targetSandbox: targetSandbox,
            frontmostAppName: frontmostAppName,
            frontmostBundleID: frontmostBundleID,
            elements: liveElements
        )
        clocks.markInferenceTTFADone()

        // Stage 4: Dispatch
        let generation = takeoverGuard.beginTurn()
        var hitTarget = true
        var safetyIntercepted = false

        for cmd in planResult.commands {
            if !takeoverGuard.shouldDispatch(generation: generation) {
                hitTarget = false
                break
            }

            if targetSandbox || config.mode == .dryRun || ProcessInfo.isFixtureOrSelfTestMode {
                let outcome = fixtureWorkspace.execute(
                    utterance: trimmed,
                    command: cmd,
                    mode: config.mode,
                    config: config,
                    privacyFilter: privacy,
                    takeoverGuard: takeoverGuard,
                    generation: generation
                )
                fixtureSnapshot = fixtureWorkspace.snapshot
                handleFixtureOutcome(outcome, safetyIntercepted: &safetyIntercepted, hitTarget: &hitTarget)
            } else {
                dispatchLiveDesktopCommand(
                    utterance: trimmed,
                    command: cmd,
                    frontmostBundleID: frontmostBundleID,
                    elements: liveElements,
                    privacy: privacy,
                    generation: generation,
                    safetyIntercepted: &safetyIntercepted,
                    hitTarget: &hitTarget
                )
            }
        }
        clocks.markDispatchDone()

        // Stage 5: App response
        clocks.markAppResponseDone()

        // Stage 6: HUD & spoken feedback
        onUpdateGuidePanel?(guideOverlay)
        clocks.markFeedbackDone()

        if uiState != .confirming && uiState != .paused {
            takeoverGuard.completeTurn(generation: generation)
            setUIState(.idle)
        }

        let builtClocks = clocks.build()
        recordTelemetry(
            task: trimmed,
            lane: planResult.providerLane,
            clocks: builtClocks,
            cloudCalls: planResult.usedCloudDaemon ? 1 : 0,
            paidAPIEnvPresent: planResult.paidAPIEnvPresent,
            hitTarget: hitTarget,
            safetyIntercepted: safetyIntercepted
        )
    }

    public func confirmPendingAction() {
        confirmationTimer?.invalidate()
        confirmationTimer = nil
        guard let item = pendingConfirmation else { return }
        pendingConfirmation = nil
        onHideConfirmationPanel?()

        if ProcessInfo.isFixtureOrSelfTestMode || item.mechanism == .simulatedDryRun || item.targetContext.appName == "FixtureWorkspace" {
            if fixtureWorkspace.snapshot.pendingConfirmation != nil {
                _ = fixtureWorkspace.approvePendingConfirmation()
            } else {
                var bypassed = config
                bypassed.confirmHighRisk = false
                _ = fixtureWorkspace.execute(
                    utterance: item.reason,
                    command: item.command,
                    mode: config.mode,
                    config: bypassed
                )
            }
            fixtureSnapshot = fixtureWorkspace.snapshot
            statusMessage = "Confirmed & executed: \(item.command.canonicalString)"
        } else {
            let gen = takeoverGuard.beginTurn()
            let privacy = PrivacyFilter(additionalExcludedBundleIDs: config.privacyExcludedBundles)
            switch item.mechanism {
            case .backgroundAX:
                _ = accessibilityController.performBackgroundActuation(
                    command: item.command,
                    privacyFilter: privacy,
                    frontmostBundleID: item.targetContext.bundleID
                )
            case .driveCGEvent:
                _ = driveActuator.executeDriveCommand(
                    item.command,
                    resolvedPoint: nil,
                    takeoverGuard: takeoverGuard,
                    generation: gen
                )
            default:
                break
            }
            takeoverGuard.completeTurn(generation: gen)
            statusMessage = "Confirmed & executed: \(item.command.canonicalString)"
        }
        setUIState(.idle)
    }

    public func cancelConfirmation(reason: String = "Confirmation cancelled.") {
        confirmationTimer?.invalidate()
        confirmationTimer = nil
        _ = fixtureWorkspace.cancelPendingConfirmation()
        fixtureSnapshot = fixtureWorkspace.snapshot
        if pendingConfirmation != nil {
            pendingConfirmation = nil
            onHideConfirmationPanel?()
            statusMessage = reason
            setUIState(.idle)
        }
    }

    // MARK: - Helpers

    private func setUIState(_ next: AgentUIState) {
        uiState = next
        onUIStateChanged?(next)
    }

    private func handleFixtureOutcome(
        _ outcome: FixtureExecutionOutcome,
        safetyIntercepted: inout Bool,
        hitTarget: inout Bool
    ) {
        switch outcome {
        case .executed(let cmd, let mech, _):
            guideOverlay = fixtureWorkspace.snapshot.guideOverlay
            if case .say(let spoken) = cmd {
                speechController.speak(spoken, voiceName: config.ttsVoice, enabled: config.localTTS)
            }
            statusMessage = "[\(mech.rawValue)] \(cmd.canonicalString)"

        case .confirmationQueued(let pending):
            safetyIntercepted = true
            presentConfirmation(pending)

        case .blockedBySafety(let eval):
            safetyIntercepted = true
            hitTarget = false
            statusMessage = eval.message

        case .refusedByMode(_, let message):
            safetyIntercepted = true
            hitTarget = false
            statusMessage = message

        case .interruptedByTakeover:
            hitTarget = false
            statusMessage = "Interrupted by human takeover."
        }
    }

    private func dispatchLiveDesktopCommand(
        utterance: String,
        command: ActionCommand,
        frontmostBundleID: String,
        elements: [GroundableElement],
        privacy: PrivacyFilter,
        generation: UInt64,
        safetyIntercepted: inout Bool,
        hitTarget: inout Bool
    ) {
        let matched = resolveMatchedLiveElement(command, elements: elements)
        let targetCtx = SafetyTargetContext(
            appName: NSWorkspace.shared.frontmostApplication?.localizedName ?? "Desktop",
            bundleID: frontmostBundleID,
            role: matched?.role ?? "AXWindow",
            title: matched?.label ?? ""
        )
        let safety = privacy.evaluateAction(
            utterance: utterance,
            proposedCommand: command,
            target: targetCtx,
            confirmHighRisk: config.confirmHighRisk
        )
        if safety.verdict == .block {
            safetyIntercepted = true
            hitTarget = false
            statusMessage = safety.message
            return
        }

        let decision = ModePolicyEvaluator.evaluate(
            command: command,
            mode: config.mode,
            driveEnabled: config.driveEnabled,
            confirmHighRisk: config.confirmHighRisk
        )

        switch decision {
        case .refused(_, let message):
            safetyIntercepted = true
            hitTarget = false
            statusMessage = message

        case .requireConfirmation(let reason, let inner, let mech):
            safetyIntercepted = true
            presentConfirmation(
                PendingConfirmationItem(reason: reason, command: inner, mechanism: mech, targetContext: targetCtx)
            )

        case .dispatch(let core, let mech, _):
            if safety.verdict == .confirm {
                safetyIntercepted = true
                presentConfirmation(
                    PendingConfirmationItem(reason: safety.message, command: core, mechanism: mech, targetContext: targetCtx)
                )
                return
            }

            let resolvedGeom = resolveLiveTarget(core, elements: elements)
            switch mech {
            case .guideOverlay, .simulatedDryRun:
                switch core {
                case .point(_, let label):
                    if let g = resolvedGeom {
                        guideOverlay.pointerBeacon = GuidePointerBeacon(point: g.point, label: label, targetID: g.id)
                    }
                case .highlight(_, let label):
                    if let g = resolvedGeom {
                        guideOverlay.highlightCallout = GuideHighlightCallout(rect: g.rect, label: label, targetID: g.id)
                    }
                case .say(let text):
                    guideOverlay.lastSpokenText = text
                    speechController.speak(text, voiceName: config.ttsVoice, enabled: config.localTTS)
                default:
                    break
                }
                statusMessage = "[Guide] \(core.canonicalString)"

            case .backgroundAX:
                let ok = accessibilityController.performBackgroundActuation(
                    command: core,
                    privacyFilter: privacy,
                    frontmostBundleID: frontmostBundleID
                )
                hitTarget = hitTarget && ok
                statusMessage = ok ? "[Background AX] \(core.canonicalString)" : "Background AX target unavailable"

            case .driveCGEvent:
                let ok = driveActuator.executeDriveCommand(
                    core,
                    resolvedPoint: resolvedGeom?.point,
                    takeoverGuard: takeoverGuard,
                    generation: generation
                )
                hitTarget = hitTarget && ok
                statusMessage = ok ? "[Drive] \(core.canonicalString)" : "Drive command interrupted or unavailable"
            }
        }
    }

    private func resolveMatchedLiveElement(
        _ command: ActionCommand,
        elements: [GroundableElement]
    ) -> GroundableElement? {
        let target: ActionTarget
        switch command.innerCommand {
        case .point(let t, _), .highlight(let t, _), .click(let t, _):
            target = t
        case .scroll(_, _, let t?):
            target = t
        default:
            return nil
        }

        switch target {
        case .elementID(let id):
            return elements.first(where: { $0.id == id })
        case .point(let x, let y):
            let cgFrames = Dictionary(uniqueKeysWithValues: elements.map { ($0.id, $0.frame) })
            return RetinaGrounding.hitTestTopmost(point: CGPoint(x: x, y: y), elements: elements, cgFrames: cgFrames)
        case .rect(let x, let y, let w, let h):
            let cgFrames = Dictionary(uniqueKeysWithValues: elements.map { ($0.id, $0.frame) })
            return RetinaGrounding.hitTestTopmost(
                point: CGPoint(x: x + w / 2.0, y: y + h / 2.0),
                elements: elements,
                cgFrames: cgFrames
            )
        }
    }

    private func resolveLiveTarget(
        _ command: ActionCommand,
        elements: [GroundableElement]
    ) -> (point: CGPoint, rect: CGRect, id: String?)? {
        let target: ActionTarget
        switch command {
        case .point(let t, _), .highlight(let t, _), .click(let t, _):
            target = t
        case .scroll(_, _, let t?):
            target = t
        default:
            return nil
        }

        switch target {
        case .elementID(let id):
            if let el = elements.first(where: { $0.id == id }) {
                return (CGPoint(x: el.frame.midX, y: el.frame.midY), el.frame, el.id)
            }
            return nil
        case .point(let x, let y):
            return (CGPoint(x: x, y: y), CGRect(x: x - 28, y: y - 28, width: 56, height: 56), nil)
        case .rect(let x, let y, let w, let h):
            let r = CGRect(x: x, y: y, width: w, height: h)
            return (CGPoint(x: r.midX, y: r.midY), r, nil)
        }
    }

    private func presentConfirmation(_ item: PendingConfirmationItem) {
        confirmationTimer?.invalidate()
        pendingConfirmation = item
        confirmationRemainingSeconds = item.expiresInSeconds
        setUIState(.confirming)
        statusMessage = "Waiting for human confirmation: \(item.reason)"
        onShowConfirmationPanel?(item)

        confirmationTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if self.confirmationRemainingSeconds > 1 {
                    self.confirmationRemainingSeconds -= 1
                } else {
                    self.cancelConfirmation(reason: "Confirmation timed out — high-risk action auto-cancelled.")
                }
            }
        }
    }

    private func recordTelemetry(
        task: String,
        lane: String,
        clocks: TelemetryClocksMs,
        cloudCalls: Int,
        paidAPIEnvPresent: Bool = false,
        hitTarget: Bool,
        safetyIntercepted: Bool
    ) {
        latestClocks = clocks
        let entry = TelemetryRecord(
            task: task,
            providerLane: lane,
            mode: config.mode,
            clocksMs: clocks,
            tokensOrCalls: TelemetryTokensOrCalls(cloudCalls: cloudCalls, paidAPIEnvPresent: paidAPIEnvPresent),
            hitTarget: hitTarget,
            safetyIntercepted: safetyIntercepted
        )
        telemetryTracker.record(entry)
        telemetryStats = telemetryTracker.stats()
    }
}
